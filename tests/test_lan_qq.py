import httpx
import pytest

from app import lan_reader


@pytest.mark.asyncio
async def test_lan_qq_management_is_scoped_and_proxies_group_choices(tmp_path, monkeypatch):
    key = tmp_path / "key"
    key.write_text("owner")
    monkeypatch.setattr(lan_reader, "MANAGEMENT_KEY", key)
    calls = []

    def backend(request):
        calls.append((request.method, request.url.path, request.content))
        return httpx.Response(200, json={"ok": True})

    transport = httpx.ASGITransport(app=lan_reader.app, client=("10.48.1.2", 1234))
    async with httpx.AsyncClient(transport=httpx.MockTransport(backend), base_url="http://private") as private:
        monkeypatch.setattr(lan_reader.app.state, "backend", private, raising=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://lan") as client:
            choices = {"groups": [{"qq_group_id": "123", "summary_mode": "detailed"}]}
            assert (await client.get("/api/v1/qq/login")).status_code == 401
            assert (await client.put("/api/v1/qq/groups", json=choices)).status_code == 401
            assert not calls
            client.headers["X-Folio-Access"] = "owner"
            for path in ("status", "groups", "login"):
                assert (await client.get(f"/api/v1/qq/{path}")).status_code == 200
            assert (await client.post("/api/v1/qq/login/refresh")).status_code == 200
            assert (await client.put("/api/v1/qq/groups", json=choices)).status_code == 200
            assert calls[-1][:2] == ("PUT", "/api/v1/qq/groups")
            import json
            assert json.loads(calls[-1][2]) == choices
            assert (await client.get("/api/v1/messages")).status_code == 404
