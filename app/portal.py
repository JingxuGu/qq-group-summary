"""Authenticated LAN frontend. Private backend addresses are assigned by the server."""
import asyncio
import os
import re
import socket
import tempfile
from contextlib import asynccontextmanager
from ipaddress import ip_address
from pathlib import Path
from typing import Literal

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response, JSONResponse
from starlette.background import BackgroundTask
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from app.accounts import Accounts, SESSION_TTL
from app.account_models import LOCAL_BASE_URL, LOCAL_KEY_FILE, LOCAL_MODEL, validate_endpoint, public_address
from app.lan_reader import LAN_NETWORKS
from app.workspaces import backend_port, provision
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
DATA = Path(os.environ.get("FOLIO_ACCOUNTS_DIR", ROOT / "data" / "accounts"))
COOKIE = "__Host-folio"
ROUTES = {
    "summaries/groups": {"GET"}, "summaries": {"GET","DELETE"}, "summaries/run": {"POST"}, "messages": {"GET"},
    "messages/groups": {"GET"}, "qq/status": {"GET"}, "qq/login": {"GET"},
    "qq/login/refresh": {"POST"}, "qq/groups": {"GET","PUT"},
}


@asynccontextmanager
async def lifespan(app):
    app.state.store = Accounts.initialize(DATA)
    app.state.qq_started = set()
    app.state.starts = {}
    async with httpx.AsyncClient(trust_env=False, timeout=240) as client:
        app.state.client = client
        yield


app = FastAPI(lifespan=lifespan, openapi_url=None, docs_url=None, redoc_url=None)


@app.middleware("http")
async def boundary(request: Request, call_next):
    if not request.client or not any(ip_address(request.client.host) in net for net in LAN_NETWORKS):
        return Response(status_code=403)
    if request.method not in {"GET","HEAD"}:
        if request.headers.get("x-folio-request") != "1":
            return JSONResponse({"detail":"Reload the page and try again."}, status_code=403)
    result = await call_next(request)
    result.headers.update({"Cache-Control":"private, no-store", "X-Frame-Options":"DENY",
                           "Referrer-Policy":"no-referrer", "X-Content-Type-Options":"nosniff",
                           "Content-Security-Policy":"default-src 'self'; img-src 'self' data: https://q1.qlogo.cn; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"})
    return result


def principal(request: Request):
    user = request.app.state.store.principal(request.cookies.get(COOKIE, ""))
    if user is None:
        raise HTTPException(401,"Please sign in.")
    return user


@app.get("/")
@app.get("/ui")
def reader(request: Request):
    signed_in = request.app.state.store.principal(request.cookies.get(COOKIE, ""))
    surface = "account" if signed_in else "guest"
    html = (WEB / "index.html").read_text().replace('data-surface="private"', f'data-surface="{surface}"')
    return HTMLResponse(html)


@app.get("/register")
@app.get("/login")
def login_page():
    return FileResponse(WEB / "login.html")


@app.get("/ui/privacy")
def privacy():
    return FileResponse(WEB / "privacy.html")


@app.get("/ui/assets/{name}")
def asset(name: str):
    if name not in {"reader.js", "reader.css", "folio-cover.jpg", "app.js","styles.css","account.js","login.js"}:
        raise HTTPException(404)
    return FileResponse(WEB / "assets" / name)


class Credentials(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str = Field(min_length=3, max_length=32)
    password: str = Field(min_length=1, max_length=128)


class Registration(Credentials):
    invite: str | None = Field(default=None,min_length=16, max_length=100)
    password: str = Field(min_length=12,max_length=128)


def signed_in(token):
    response = JSONResponse({"ok":True})
    response.set_cookie(COOKIE, token, secure=True, httponly=True,
                        samesite="strict", path="/", max_age=SESSION_TTL)
    return response


@app.post("/account/login")
def login(request: Request, body: Credentials):
    store = request.app.state.store
    try:
        token = store.login(body.username,body.password,request.client.host)
    except ValueError as exc:
        raise HTTPException(401,str(exc)) from exc
    return signed_in(token)


@app.post("/account/register")
def register(request: Request, body: Registration):
    store = request.app.state.store
    try:
        store.limit_attempts("register:"+request.client.host)
        uid = store.create(body.username,body.password,invite=body.invite)
    except ValueError as exc:
        raise HTTPException(400,str(exc)) from exc
    return signed_in(store.session(uid))


class PasswordChange(BaseModel):
    current: str = Field(min_length=1,max_length=128)
    new: str = Field(min_length=12,max_length=128)


@app.put("/account/password")
def change_password(request: Request, body: PasswordChange, user=Depends(principal)):
    store = request.app.state.store
    try:
        token = store.change_password(user["id"],body.current,body.new)
    except ValueError as exc:
        raise HTTPException(400,str(exc)) from exc
    return signed_in(token)


@app.post("/account/logout")
def logout(request: Request):
    request.app.state.store.logout(request.cookies.get(COOKIE, ""))
    response = JSONResponse({"ok":True})
    response.delete_cookie(COOKIE,path="/",secure=True,httponly=True,samesite="strict")
    return response


@app.post("/account/invite")
def invite(request: Request,user=Depends(principal)):
    if user["id"] != 1:
        raise HTTPException(403)
    return {"invite":request.app.state.store.invite()}


@app.get("/account/me")
def account(request: Request,user=Depends(principal)):
    return {"username":user["username"], "display_name":user["display_name"],
            "has_recovery":bool(user["has_recovery"]), "owner":user["id"]==1,
            "local_configured":(request.app.state.store.directory / LOCAL_KEY_FILE).is_file(),
            "settings":request.app.state.store.settings(user["id"])}


class ProfileChange(BaseModel):
    username: str = Field(min_length=3,max_length=32)
    display_name: str = Field(max_length=64)
    current: str = Field(default="",max_length=128)


@app.put("/account/profile")
def edit_profile(request: Request, body: ProfileChange, user=Depends(principal)):
    try:
        return request.app.state.store.edit_profile(user["id"],body.username,body.display_name,body.current)
    except ValueError as exc:
        raise HTTPException(400,str(exc)) from exc


class RecoveryRequest(BaseModel):
    current: str = Field(min_length=1,max_length=128)


@app.post("/account/recovery-code")
def recovery_code(request: Request, body: RecoveryRequest, user=Depends(principal)):
    try:
        return {"code":request.app.state.store.issue_recovery_code(user["id"],body.current)}
    except ValueError as exc:
        raise HTTPException(400,str(exc)) from exc


class ResetRequest(Credentials):
    password: str = Field(min_length=12,max_length=128)
    code: str = Field(min_length=1,max_length=128)


@app.post("/account/reset-password")
def reset_password(request: Request, body: ResetRequest):
    store = request.app.state.store
    try:
        store.limit_attempts("recovery:"+request.client.host)
        store.reset_password(body.username,body.code,body.password)
    except ValueError as exc:
        raise HTTPException(400,str(exc)) from exc
    return {"ok":True}


class LocalCredential(BaseModel):
    api_key: str = Field(min_length=1,max_length=1024)


@app.put("/account/local-credential")
async def local_credential(request: Request, body: LocalCredential, user=Depends(principal)):
    if user["id"] != 1:
        raise HTTPException(403)
    key = body.api_key.strip()
    if not key.isascii() or any(ord(c)<33 or ord(c)>126 for c in key) or not key:
        raise HTTPException(400,"Invalid credential")
    try:
        r = await request.app.state.client.get(LOCAL_BASE_URL + "/models",
                                              headers={"Authorization":"Bearer "+key}, timeout=6)
    except httpx.HTTPError as exc:
        raise HTTPException(503, "New API is unavailable.") from exc
    if r.status_code in {401, 403}:
        raise HTTPException(400, "New API rejected this token.")
    if r.status_code != 200:
        raise HTTPException(503, "New API could not verify model access.")
    try:
        models = r.json()["data"]
        has_access = any(model["id"] == LOCAL_MODEL for model in models)
    except (ValueError, KeyError, TypeError) as exc:
        raise HTTPException(503, "New API returned an invalid model list.") from exc
    if not has_access:
        raise HTTPException(400, f"This token does not grant access to {LOCAL_MODEL}.")
    directory = request.app.state.store.directory
    with tempfile.NamedTemporaryFile(dir=directory,delete=False) as f:
        f.write(key.encode())
    os.replace(f.name,directory / LOCAL_KEY_FILE)
    return {"ready": True}


class ModelSettings(BaseModel):
    provider: Literal["local","custom"]
    base_url: str = Field(default="", max_length=1000)
    model: str = Field(default="", max_length=160)
    api_key: str = Field(default="", max_length=2048)


@app.put("/account/model")
def save_model(request: Request, body: ModelSettings, user=Depends(principal)):
    store = request.app.state.store
    try:
        if body.provider == "custom":
            host = urlsplit(validate_endpoint(body.base_url.strip()))
            public_address(host.hostname, host.port or 443)
            if not body.model.strip():
                raise ValueError("Enter a model name.")
        store.configure(user["id"],body.provider,body.base_url.strip().rstrip("/"),body.model.strip(),body.api_key.strip())
    except (ValueError, socket.gaierror) as exc:
        raise HTTPException(400,"Check the public HTTPS endpoint, model name, and API key.") from exc
    return store.settings(user["id"])


@app.post("/account/test")
async def test_model(request: Request,user=Depends(principal)):
    try:
        provider = request.app.state.store.provider_for(user["id"])
        await provider.complete([{"role":"user","content":'Return JSON {"ok":true}.'}])
    except ValueError as exc:
        if request.app.state.store.settings(user["id"])["provider"] == "local":
            raise HTTPException(503,"The site owner needs to configure the local Qwen gateway credential.") from exc
        raise HTTPException(400,"Check the custom API endpoint.") from exc
    except Exception as exc:
        from app.llm.provider import LLMError
        status = str(exc) if isinstance(exc,LLMError) else "Check the saved settings or try later."
        raise HTTPException(503,status) from exc
    return {"ok":True}


@app.api_route("/api/v1/{path:path}",methods=["GET","PUT","POST","DELETE"])
async def workspace(path: str, request: Request, user=Depends(principal)):
    image = re.fullmatch(r"summaries/[1-9][0-9]*/messages/[1-9][0-9]*/images/[0-9]+", path)
    allowed = {"GET"} if image else ROUTES.get(path, set())
    if re.fullmatch(r"summaries/[1-9][0-9]*", path):
        allowed = {"GET"}
    elif re.fullmatch(r"summaries/[1-9][0-9]*/read", path):
        allowed = {"PUT"}
    elif re.fullmatch(r"summaries/[1-9][0-9]*/conversation", path):
        allowed = {"POST"}
    elif re.fullmatch(r"groups/[0-9]+/preference", path):
        allowed = {"GET","POST"}
    if request.method not in allowed:
        raise HTTPException(404)
    uid = user["id"]
    if uid != 1:
        qq_view = path.startswith("qq/")
        lock = request.app.state.starts.setdefault(uid, asyncio.Lock())
        async with lock:
            if (qq_view and uid not in request.app.state.qq_started) or not (DATA/"workspaces"/str(uid)/"config.yaml").exists():
                try:
                    await provision(DATA,uid,qq=qq_view)
                except (OSError,RuntimeError,asyncio.TimeoutError) as exc:
                    raise HTTPException(503,"Could not start your private workspace. Try again shortly.") from exc
                if qq_view:
                    request.app.state.qq_started.add(uid)
    gate_dir = DATA if uid == 1 else DATA/"workspaces"/str(uid)
    headers = {"X-Folio-Backend":(gate_dir/"backend.key").read_text().strip(),
               "Content-Type":"application/json"}
    try:
        if image:
            client = request.app.state.client
            req = client.build_request("GET", f"http://127.0.0.1:{backend_port(uid)}/api/v1/{path}", headers=headers)
            result = await client.send(req, stream=True)
            return StreamingResponse(result.aiter_bytes(), status_code=result.status_code,
                                     media_type=result.headers.get("content-type", "application/octet-stream"),
                                     background=BackgroundTask(result.aclose))
        response = await request.app.state.client.request(request.method,
            f"http://127.0.0.1:{backend_port(uid)}/api/v1/{path}",
            params=request.query_params,headers=headers,content=await request.body())
    except httpx.HTTPError as exc:
        if uid != 1:
            request.app.state.qq_started.discard(uid)
            try:
                await provision(DATA,uid,qq=False)
            except (OSError,RuntimeError,asyncio.TimeoutError):
                pass
        raise HTTPException(503,"Your workspace is starting. Please try again shortly.") from exc
    return Response(response.content,status_code=response.status_code,media_type="application/json")
