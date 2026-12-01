"""LAN summary reader and protected QQ setup. The private backend owns ingestion and scheduling."""
from contextlib import asynccontextmanager
from ipaddress import ip_address, ip_network
from pathlib import Path
from secrets import compare_digest

import httpx
from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, Response

from app.api import GroupSelectionsPayload
from app.models import SummaryMode

WEB = Path(__file__).resolve().parents[1] / "web"
MANAGEMENT_KEY = WEB.parent / "data" / ".lan-qq-access"
LAN_NETWORKS = tuple(map(ip_network, ("10.48.0.0/20", "10.52.0.0/19", "10.54.224.0/19")))
CARD_FIELDS = ("id", "ended_at", "group_name", "group_type", "summary_mode", "message_count", "summary")


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with httpx.AsyncClient(base_url="http://127.0.0.1:18765", trust_env=False, timeout=10) as client:
        app.state.backend = client
        yield


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)


@app.middleware("http")
async def local_network_only(request: Request, call_next):
    if not request.client or not any(ip_address(request.client.host) in network for network in LAN_NETWORKS):
        return Response(status_code=403)
    response = await call_next(request)
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@app.get("/")
@app.get("/ui")
def reader():
    page = (WEB / "index.html").read_text(encoding="utf-8")
    return HTMLResponse(page.replace('data-surface="private"', 'data-surface="reader"', 1))


@app.get("/ui/privacy")
def privacy():
    return FileResponse(WEB / "privacy.html")


@app.get("/ui/assets/{name}")
def asset(name: str):
    if name not in {"reader.js", "reader.css", "folio-cover.jpg", "app.js", "styles.css"}:
        raise HTTPException(404)
    return FileResponse(WEB / "assets" / name)


@app.get("/api/v1/summaries")
async def summaries(request: Request,
                    limit: int = Query(13, ge=1, le=200), before_id: int | None = None,
                    compact: bool = False, summary_mode: SummaryMode | None = None):
    params = {"limit": limit, "compact": str(compact).lower()}
    if summary_mode is not None:
        params["summary_mode"] = summary_mode.value
    if before_id is not None:
        params["before_id"] = before_id
    try:
        result = await request.app.state.backend.get("/api/v1/summaries", params=params)
        result.raise_for_status()
    except httpx.HTTPError as exc:
        raise HTTPException(503, "Summary archive is temporarily unavailable") from exc
    return {"items": [{key: item[key] for key in CARD_FIELDS if key in item}
                      for item in result.json()["items"]]}


def require_management_key(x_folio_access: str = Header(default="")) -> None:
    try:
        expected = MANAGEMENT_KEY.read_bytes().strip()
    except OSError as exc:
        raise HTTPException(503, "QQ management is not configured") from exc
    if not expected or not compare_digest(expected, x_folio_access.encode()):
        raise HTTPException(401, "Management code required")


qq = APIRouter(prefix="/api/v1/qq", dependencies=[Depends(require_management_key)])


async def qq_backend(request: Request, method: str, action: str, **kwargs):
    try:
        reply = await request.app.state.backend.request(method, "/api/v1/qq/" + action, **kwargs)
    except httpx.HTTPError as exc:
        raise HTTPException(503, "QQ connection is temporarily unavailable") from exc
    return Response(reply.content, status_code=reply.status_code, media_type="application/json")


@qq.get("/status")
async def qq_status(request: Request):
    return await qq_backend(request, "GET", "status")


@qq.get("/login")
async def qq_login(request: Request):
    return await qq_backend(request, "GET", "login")


@qq.post("/login/refresh")
async def refresh_login(request: Request):
    return await qq_backend(request, "POST", "login/refresh")


@qq.get("/groups")
async def qq_groups(request: Request):
    return await qq_backend(request, "GET", "groups")


@qq.put("/groups")
async def save_groups(request: Request, payload: GroupSelectionsPayload):
    return await qq_backend(request, "PUT", "groups", json=payload.model_dump(mode="json", exclude_none=True))


app.include_router(qq)
