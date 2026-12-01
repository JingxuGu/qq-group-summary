from pathlib import Path
import httpx
import pytest

from app import portal
from app.accounts import Accounts
from app.account_models import public_address


@pytest.mark.asyncio
async def test_two_account_boundaries(tmp_path):
    store = Accounts.initialize(tmp_path)
    store.create("owner","test-password-one",bootstrap=True)
    store.configure(1,"custom","https://example.org/v1","owner-model","owner-secret")
    portal.app.state.store = store
    transport = httpx.ASGITransport(app=portal.app,client=("10.48.9.12",1024))
    async with httpx.AsyncClient(transport=transport,base_url="https://lan") as a, httpx.AsyncClient(transport=transport,base_url="https://lan") as b:
        assert (await a.get("/api/v1/summaries")).status_code == 401
        assert (await a.post("/account/login")).status_code == 403
        for client in (a,b):client.headers["X-Folio-Request"]="1"
        login = await a.post("/account/login",json={"username":"owner","password":"test-password-one"})
        assert all(flag in login.headers["set-cookie"].lower() for flag in ("httponly","secure","samesite=strict"))
        token=(await a.post("/account/invite")).json()["invite"]
        user={"username":"reader","password":"test-password-two","invite":token}
        assert (await b.post("/account/register",json=user)).status_code==200
        assert (await b.post("/account/register",json=user)).status_code==400
        assert (await b.post("/account/invite")).status_code==403
        owner=(await a.get("/account/me")).json()
        assert owner["settings"]["key_saved"] and "owner-secret" not in str(owner)
        other=(await b.get("/account/me")).json()
        assert other["settings"]["provider"]=="local" and not other["settings"]["key_saved"]
        assert "owner-model" not in str(other)
        assert b"owner-secret" not in store.path.read_bytes()
        with pytest.raises(ValueError):
            store.configure(1,"custom","https://other.example/v1","other-model","")
        await b.post("/account/logout")
        assert (await b.get("/account/me")).status_code==401
        assert (await a.get("/account/me")).status_code==200


def test_custom_endpoint_excludes_nonpublic_addresses():
    with pytest.raises(ValueError):
        public_address("127.0.0.1",443)


def test_key_preview_masks_old_and_replaced_credentials(tmp_path):
    store = Accounts.initialize(tmp_path)
    uid = store.create("owner", "test-password-one", bootstrap=True)
    assert store.settings(uid)["key_preview"] == ""
    url = "https://example.org/v1"
    store.configure(uid, "custom", url, "model", "sk-12345678901234567890abcd")
    store.configure(uid, "custom", url, "another-model", "")
    assert store.settings(uid)["key_preview"] == "sk-123**********abcd"
    store.configure(uid, "custom", url, "model", "short")
    assert store.settings(uid)["key_preview"] == "**********"


@pytest.mark.asyncio
async def test_local_qwen_validates_new_api_model_before_replacing_token(tmp_path):
    from types import SimpleNamespace
    from fastapi import HTTPException
    from app.account_models import LOCAL_BASE_URL, LOCAL_MODEL

    store = Accounts.initialize(tmp_path)
    uid = store.create("owner", "test-password-one", bootstrap=True)
    responses = [
        httpx.Response(200, json={"data": [{"id": LOCAL_MODEL}]}),
        httpx.Response(503), httpx.Response(401),
        httpx.Response(200, json={"data": [{"id": "another-model"}]}),
    ]

    def models(request):
        assert str(request.url) == LOCAL_BASE_URL + "/models"
        assert request.headers["Authorization"].startswith("Bearer ")
        return responses.pop(0)

    async with httpx.AsyncClient(transport=httpx.MockTransport(models)) as client:
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(client=client, store=store)))
        async def save(key):
            await portal.local_credential(request, portal.LocalCredential(api_key=key), {"id": uid})

        await save("first-token")
        for status in (503, 400, 400):
            with pytest.raises(HTTPException) as error:
                await save("replacement")
            assert error.value.status_code == status
        provider = store.provider_for(uid)
        assert (provider.base_url, provider.model, provider.api_key) == (LOCAL_BASE_URL, LOCAL_MODEL, "first-token")


@pytest.mark.asyncio
async def test_public_signup_profile_password_and_recovery(tmp_path):
    store = Accounts.initialize(tmp_path)
    store.create("owner","owner-password-123",bootstrap=True)
    portal.app.state.store = store
    transport = httpx.ASGITransport(app=portal.app,client=("10.48.9.12",1024))
    options = dict(transport=transport,base_url="https://lan",headers={"X-Folio-Request":"1"})
    credentials = {"username":"reader","password":"first-password-123"}
    async with httpx.AsyncClient(**options) as a, httpx.AsyncClient(**options) as b:
        assert (await a.get("/register")).status_code == 200
        assert (await a.post("/account/register",json=credentials)).status_code == 200
        assert not (await a.get("/account/me")).json()["owner"]
        assert (await b.post("/account/register",json=credentials)).status_code == 400
        assert (await b.post("/account/login",json=credentials)).status_code == 200
        profile = {"username":"reader","display_name":"读者"}
        assert (await a.put("/account/profile",json=profile)).json() == profile
        profile["username"] = "reader.two"
        assert (await a.put("/account/profile",json=profile)).status_code == 400
        assert (await a.put("/account/profile",json=profile|{"current":credentials["password"]})).json() == profile
        assert (await b.get("/account/me")).json()["username"] == "reader.two"
        assert (await a.put("/account/profile",json=profile|{"username":"owner","current":credentials["password"]})).status_code==400
        assert (await a.put("/account/password",json={"current":"incorrect","new":"second-password-123"})).status_code==400
        assert (await a.put("/account/password",json={"current":credentials["password"],"new":"second-password-123"})).status_code==200
        assert (await b.get("/account/me")).status_code == 401
        assert (await a.get("/account/me")).json()["display_name"] == "读者"
        assert (await b.post("/account/login",json={"username":"reader.two","password":credentials["password"]})).status_code==401
        assert (await a.post("/account/recovery-code",json={"current":"wrong"})).status_code==400
        old=(await a.post("/account/recovery-code",json={"current":"second-password-123"})).json()["code"]
        code=(await a.post("/account/recovery-code",json={"current":"second-password-123"})).json()["code"]
        assert (await a.get("/account/me")).json()["has_recovery"]
        assert code.encode() not in store.path.read_bytes()
        reset={"username":"reader.two","code":code,"password":"reset-password-123"}
        assert (await b.post("/account/reset-password",json=reset|{"code":old})).status_code==400
        assert (await b.post("/account/reset-password",json=reset)).status_code==200
        assert (await b.post("/account/reset-password",json=reset)).status_code==400
        assert (await a.get("/account/me")).status_code==401
        assert (await b.post("/account/login",json={"username":"reader.two","password":reset["password"]})).status_code==200
        assert not (await b.get("/account/me")).json()["has_recovery"]
        assert (await b.post("/account/logout")).status_code==200
        assert (await b.get("/account/me")).status_code==401


def test_existing_account_migration_and_owner_bootstrap(tmp_path):
    store=Accounts.initialize(tmp_path)
    with pytest.raises(ValueError):
        store.create("reader","valid-password-123")
    store.create("owner","valid-password-123",bootstrap=True)
    token=store.session(1)
    with store.db() as db:
        db.execute("DROP TABLE profiles")
    upgraded=Accounts.initialize(tmp_path)
    assert upgraded.principal(token)["username"]=="owner"
    assert upgraded.principal(token)["display_name"]==""
