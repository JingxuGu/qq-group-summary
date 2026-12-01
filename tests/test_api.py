from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest

from app.api import create_app
from app.config import GroupConfig
from app.ingestion.service import IngestionService
from app.models import GroupType
from app.storage.database import Database


def build_client(tmp_path):
    database = Database(tmp_path / "db.sqlite")
    database.migrate()
    database.sync_groups((GroupConfig("100", "课程群", GroupType.COURSE),))
    app = create_app(database=database, ingestion=IngestionService(database), ingest_token="secret")
    return app, database


def payload(group_id="100"):
    return {
        "qq_message_id": "m1", "qq_group_id": group_id, "sender_id": "u1", "sender_name": "甲",
        "sent_at": datetime.now(timezone.utc).isoformat(),
        "segments": [{"type": "text", "data": {"text": "周三交"}}],
    }


@pytest.mark.asyncio
async def test_api_requires_bearer_token(tmp_path):
    app, _ = build_client(tmp_path)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.post("/api/v1/messages", json=payload())).status_code == 401


@pytest.mark.asyncio
async def test_api_stores_and_reports_duplicate(tmp_path):
    app, database = build_client(tmp_path)
    headers = {"Authorization": "Bearer secret"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        first = await client.post("/api/v1/messages", json=payload(), headers=headers)
        second = await client.post("/api/v1/messages", json=payload(), headers=headers)
    assert first.json()["status"] == "stored"
    assert second.json()["status"] == "duplicate"
    assert len(database.pending_messages(1)) == 1


@pytest.mark.asyncio
async def test_message_groups_report_independent_history_counts(tmp_path):
    database = Database(tmp_path / "db.sqlite")
    database.migrate()
    database.sync_groups((
        GroupConfig("100", "Course chat", GroupType.COURSE),
        GroupConfig("200", "Research chat", GroupType.ACADEMIC),
    ))
    app = create_app(database=database, ingestion=IngestionService(database), ingest_token="secret")
    headers = {"Authorization": "Bearer secret"}
    first = payload("100")
    second = payload("200") | {"qq_message_id": "m2", "sender_name": "乙"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        await client.post("/api/v1/messages", json=first, headers=headers)
        await client.post("/api/v1/messages", json=second, headers=headers)
        groups = await client.get("/api/v1/messages/groups")
        filtered = await client.get("/api/v1/messages/groups", params={"q": "乙"})
    assert {item["qq_group_id"]: item["message_count"] for item in groups.json()["items"]} == {"100": 1, "200": 1}
    assert [item["qq_group_id"] for item in filtered.json()["items"]] == ["200"]


@pytest.mark.asyncio
async def test_api_rejects_unconfigured_group(tmp_path):
    app, _ = build_client(tmp_path)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/api/v1/messages", json=payload("999"), headers={"Authorization": "Bearer secret"}
        )
    assert response.status_code == 404


@pytest.mark.asyncio
async def test_user_can_force_pending_summaries_on_localhost(tmp_path):
    database = Database(tmp_path / "db.sqlite")
    database.migrate()
    calls = []

    async def summarize_now():
        calls.append("run")
        return [10, 11]

    app = create_app(
        database=database, ingestion=IngestionService(database), ingest_token="secret",
        allow_user_writes=True, summarize_now=summarize_now,
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/api/v1/summaries/run")
    assert response.json() == {"status": "completed", "created": 2}
    assert calls == ["run"]


@pytest.mark.asyncio
async def test_immediate_summary_is_not_available_on_nonlocal_service(tmp_path):
    app, _ = build_client(tmp_path)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/api/v1/summaries/run")
        clear_response = await client.delete("/api/v1/summaries")
    assert response.status_code == 403
    assert clear_response.status_code == 403


@pytest.mark.asyncio
async def test_summary_index_is_compact_and_detail_is_loaded_separately(tmp_path):
    app, database = build_client(tmp_path)
    headers = {"Authorization": "Bearer secret"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        await client.post("/api/v1/messages", json=payload(), headers=headers)
        batch_id = database.save_summary_batch(
            group_id=1, messages=database.pending_messages(1),
            summary_json='{"notifications":[],"qa_summary":"周三提交"}', tags_json="[]",
            provider="test", model="test", attempts=1,
        )
        compact = await client.get("/api/v1/summaries", params={"compact": "true"})
        detail = await client.get(f"/api/v1/summaries/{batch_id}")
        missing = await client.get("/api/v1/summaries/999999")
    compact_item = compact.json()["items"][0]
    assert compact_item["id"] == batch_id
    assert "summary" not in compact_item and "summary_json" not in compact_item
    assert detail.json()["summary"]["qa_summary"] == "周三提交"
    assert missing.status_code == 404


@pytest.mark.asyncio
async def test_clearing_summary_archive_preserves_messages_and_pending_delivery(tmp_path):
    database = Database(tmp_path / "db.sqlite")
    database.migrate()
    database.sync_groups((GroupConfig("100", "课程群", GroupType.COURSE),))
    ingestion = IngestionService(database)
    app = create_app(
        database=database, ingestion=ingestion, ingest_token="secret", allow_user_writes=True,
    )
    headers = {"Authorization": "Bearer secret"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        await client.post("/api/v1/messages", json=payload(), headers=headers)
        batch_id = database.save_summary_batch(
            group_id=1, messages=database.pending_messages(1),
            summary_json='{"notifications":[],"qa_summary":"周三提交"}', tags_json="[]",
            provider="test", model="test", attempts=1,
        )
        cleared = await client.delete("/api/v1/summaries")
        archive = await client.get("/api/v1/summaries", params={"compact": "true"})
        detail = await client.get(f"/api/v1/summaries/{batch_id}")
    messages, total = database.message_feed(qq_group_id="100", query=None, limit=10, offset=0)
    pending_batches, _ = database.pending_digest()
    assert cleared.json() == {"status": "cleared", "archived": 1}
    assert archive.json()["items"] == [] and detail.status_code == 404
    assert total == 1 and messages[0]["summary_batch_id"] == batch_id
    assert [row["id"] for row in pending_batches] == [batch_id]


@pytest.mark.asyncio
async def test_bridge_reports_connected_qq_without_exposing_write_endpoint(tmp_path):
    database = Database(tmp_path / "db.sqlite")
    database.migrate()
    app = create_app(
        database=database, ingestion=IngestionService(database), ingest_token="secret",
        napcat_webui_url="http://127.0.0.1:6099/webui",
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        denied = await client.post("/api/v1/bridge/status", json={"connected": True, "qq_id": "123"})
        accepted = await client.post(
            "/api/v1/bridge/status", headers={"Authorization": "Bearer secret"},
            json={"connected": True, "qq_id": "123", "nickname": "Reader", "platform": "onebot"},
        )
        status_response = await client.get("/api/v1/qq/status")
    assert denied.status_code == 401
    assert accepted.status_code == 200
    assert status_response.json()["qq_id"] == "123"
    assert "login_url" not in status_response.json()


@pytest.mark.asyncio
async def test_qq_login_is_proxied_without_exposing_server_credential(tmp_path):
    class FakeGateway:
        configured = True

        def snapshot(self):
            return {"available": True, "logged_in": False, "offline": False, "qr_code": "https://example.com/qr", "error": ""}

        def refresh_qr_code(self):
            return {"available": True, "logged_in": False, "offline": False, "qr_code": "https://example.com/new-qr", "error": ""}

    database = Database(tmp_path / "db.sqlite")
    database.migrate()
    app = create_app(
        database=database, ingestion=IngestionService(database), ingest_token="secret",
        qq_login_gateway=FakeGateway(), allow_user_writes=True,
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        initial = await client.get("/api/v1/qq/login")
        refreshed = await client.post("/api/v1/qq/login/refresh")
    assert initial.json()["qr_code"] == "https://example.com/qr"
    assert refreshed.json()["qr_code"] == "https://example.com/new-qr"
    assert "token" not in initial.text.lower()


@pytest.mark.asyncio
async def test_user_selects_synced_groups_sorted_by_latest_activity(tmp_path):
    database = Database(tmp_path / "db.sqlite")
    database.migrate()
    app = create_app(
        database=database, ingestion=IngestionService(database), ingest_token="secret",
        allow_user_writes=True,
    )
    headers = {"Authorization": "Bearer secret"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        synced = await client.post(
            "/api/v1/bridge/groups", headers=headers,
            json={"groups": [
                {"qq_group_id": "100", "name": "Course chat"},
                {"qq_group_id": "200", "name": "Research chat"},
            ]},
        )
        older = await client.post(
            "/api/v1/bridge/activity", headers=headers,
            json={"qq_group_id": "100", "name": "Course chat", "occurred_at": "2026-08-19T10:00:00Z"},
        )
        newer = await client.post(
            "/api/v1/bridge/activity", headers=headers,
            json={"qq_group_id": "200", "name": "Research chat", "occurred_at": "2026-08-19T11:00:00Z"},
        )
        choices = await client.get("/api/v1/qq/groups")
        saved = await client.put(
            "/api/v1/qq/groups",
            json={"groups": [{"qq_group_id": "200", "summary_mode": "detailed"}]},
        )
        selected_activity = await client.post(
            "/api/v1/bridge/activity", headers=headers,
            json={"qq_group_id": "200", "name": "Research chat", "occurred_at": "2026-08-19T12:00:00Z"},
        )
    assert synced.status_code == 200
    assert older.json()["selected"] is False
    assert newer.json()["selected"] is False
    assert [item["qq_group_id"] for item in choices.json()["items"]] == ["200", "100"]
    assert saved.json() == {"status": "saved", "selected": 1}
    assert selected_activity.json()["selected"] is True
    assert database.configured_groups()[0]["summary_mode"] == "detailed"
    assert all("type" not in group for group in choices.json()["items"])


@pytest.mark.asyncio
async def test_activity_placeholder_does_not_replace_a_synced_group_name(tmp_path):
    database = Database(tmp_path / "db.sqlite")
    database.migrate()
    app = create_app(
        database=database, ingestion=IngestionService(database), ingest_token="secret",
    )
    headers = {"Authorization": "Bearer secret"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        await client.post(
            "/api/v1/bridge/groups", headers=headers,
            json={"groups": [{"qq_group_id": "200", "name": "Research chat"}]},
        )
        await client.post(
            "/api/v1/bridge/activity", headers=headers,
            json={"qq_group_id": "200", "name": "200", "occurred_at": "2026-08-19T12:00:00Z"},
        )
        groups = await client.get("/api/v1/qq/groups")
    assert groups.json()["items"][0]["name"] == "Research chat"


@pytest.mark.asyncio
async def test_web_ui_is_user_facing_and_has_no_developer_config_endpoint(tmp_path):
    database = Database(tmp_path / "db.sqlite")
    database.migrate()
    web_directory = Path(__file__).resolve().parents[1] / "web"
    app = create_app(
        database=database, ingestion=IngestionService(database), ingest_token="secret",
        web_directory=web_directory,
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        page = await client.get("/ui")
        script = await client.get("/ui/assets/app.js?v=test")
        developer_config = await client.get("/api/v1/config")
    assert page.status_code == 200
    assert "Connect your QQ account" in page.text
    assert "Show login QR" in page.text
    assert "Search by group name or QQ number" in page.text
    assert 'aria-label="Available QQ groups"' in page.text
    assert '<details class="message-group-card">' in page.text
    assert "Open this group to load its saved history" in page.text
    assert "NapCat" not in page.text
    assert "My OpenAI-compatible API" in page.text
    assert page.headers["cache-control"] == "no-store"
    assert script.headers["cache-control"] == "no-store"
    assert developer_config.status_code == 404


@pytest.mark.asyncio
async def test_summary_mode_filter_uses_batch_mode_for_paging_and_polling(tmp_path):
    app, database = build_client(tmp_path)
    headers = {"Authorization": "Bearer secret"}
    documents = ['{"qa_summary":"old"}', '{"mode":"brief","overview":"short"}',
                 '{"mode":"detailed","overview":"long"}']
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        ids = []
        for i, document in enumerate(documents, start=1):
            message = payload() | {"qq_message_id": str(i), "sent_at": f"2026-08-10T10:00:0{i}Z"}
            await client.post("/api/v1/messages", json=message, headers=headers)
            ids.append(database.save_summary_batch(
                group_id=1, messages=database.pending_messages(1), summary_json=document,
                tags_json="[]", provider="test", model="test", attempts=1,
            ))

        async def page(mode, **params):
            response = await client.get("/api/v1/summaries", params={"summary_mode": mode, **params})
            response.raise_for_status()
            return [(item["id"], item["summary_mode"]) for item in response.json()["items"]]

        assert await page("brief", compact="true", limit=1) == [(ids[1], "brief")]
        assert await page("detailed", limit=1) == [(ids[2], "detailed")]
        assert await page("detailed", before_id=ids[2]) == [(ids[0], "detailed")]
        assert (await client.get("/api/v1/summaries", params={"summary_mode": "course"})).status_code == 422


@pytest.mark.asyncio
async def test_reading_room_tracks_read_status_and_exact_sources(tmp_path):
    _, db = build_client(tmp_path)
    db.sync_groups((GroupConfig("100", "Chat A", GroupType.COURSE),
                    GroupConfig("200", "Chat B", GroupType.CASUAL)))
    app = create_app(database=db, ingestion=IngestionService(db), ingest_token="secret", allow_user_writes=True)
    headers = {"Authorization": "Bearer secret"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        batch_ids = []
        for i, group in enumerate(["100", "200", "100"], start=1):
            body = payload(group) | {"qq_message_id": str(i), "segments":[{"type":"text","data":{"text":f"Line {i}\nNext"}}]}
            await client.post("/api/v1/messages", json=body, headers=headers)
            gid = next(row["id"] for row in db.configured_groups() if row["qq_group_id"] == group)
            batch_ids.append(db.save_summary_batch(group_id=gid, messages=db.pending_messages(gid),
                summary_json='{"mode":"brief","overview":"Summary"}', tags_json="[]", provider="test", model="test", attempts=1))
        groups = (await client.get("/api/v1/summaries/groups")).json()["items"]
        assert {g["qq_group_id"]:g["unread"] for g in groups} == {"100":2,"200":1}
        path = f"/api/v1/summaries/{batch_ids[0]}"
        detail = (await client.get(path, params={"sources": "true"})).json()
        assert [m["text"] for m in detail["messages"]] == ["Line 1\nNext"]
        assert detail["read_at"] is None
        assert (await client.put(path+"/read")).is_success
        when = db.summary_detail(batch_ids[0])["read_at"]
        assert (await client.put(path+"/read")).is_success
        assert db.summary_detail(batch_ids[0])["read_at"] == when
        for flag, expected in [("true", batch_ids[0]), ("false", batch_ids[2])]:
            result = await client.get("/api/v1/summaries", params={"is_read":flag,"group_id":"100","summary_mode":"brief"})
            assert [x["id"] for x in result.json()["items"]] == [expected]
        with db.transaction() as connection:
            connection.execute("DELETE FROM messages WHERE summary_batch_id=?", (batch_ids[0],))
        assert (await client.get(path, params={"sources":"true"})).json()["messages"] == []
        db.archive_summary_feed()
        assert (await client.get(path, params={"sources":"true"})).status_code == 404
        assert (await client.put(path+"/read")).status_code == 404


@pytest.mark.asyncio
async def test_group_preference_is_scoped_and_revision_protected(tmp_path):
    from app.summarizer.preferences import Preference
    _, db = build_client(tmp_path)
    db.sync_groups((GroupConfig("100", "A"), GroupConfig("200", "B")))
    async def edit(previous, message):
        return Preference(instructions=(previous["instructions"] + " " + message).strip(),research=True)
    app = create_app(database=db,ingestion=IngestionService(db),ingest_token="secret",
                     allow_user_writes=True,preference_editor=edit)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://test") as c:
        path = "/api/v1/groups/100/preference"
        assert (await c.get(path)).json()["revision"]==0
        r=await c.post(path,json={"message":"解释术语","revision":0})
        assert r.json()=={"instructions":"解释术语","revision":1,"research":True}
        assert (await c.post(path,json={"message":"旧请求","revision":0})).status_code==409
        assert (await c.post(path,json={"message":"附出处","revision":1})).json()["instructions"]=="解释术语 附出处"
        assert (await c.get("/api/v1/groups/200/preference")).json()["revision"]==0
        assert (await c.get("/api/v1/groups/999/preference")).status_code==404


@pytest.mark.asyncio
async def test_filtered_reading_order_and_image_scope(tmp_path):
    from fastapi.responses import Response

    _, db = build_client(tmp_path)
    db.sync_groups((GroupConfig("100", "A"), GroupConfig("200", "B")))

    class Media:
        async def original(self, source, index):
            assert source["qq_group_id"] == "100" and source["qq_message_id"] == "2" and index == 1
            return Response(b"original", media_type="image/png")

    app = create_app(database=db, ingestion=IngestionService(db), ingest_token="secret", qq_media=Media())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        for i,(group, mode) in enumerate([("100","brief"),("100","brief"),("200","brief"),("100","detailed")], 1):
            body = payload(group) | {"qq_message_id":str(i), "segments":[{"type":"image","data":{}}]*2}
            await c.post("/api/v1/messages", json=body, headers={"Authorization":"Bearer secret"})
            gid = next(g["id"] for g in db.configured_groups() if g["qq_group_id"] == group)
            db.save_summary_batch(group_id=gid,messages=db.pending_messages(gid),summary_json='{"mode":"'+mode+'"}',
                                  tags_json="[]",provider="test",model="test",attempts=1)
        db.mark_summary_read(2)
        detail = (await c.get("/api/v1/summaries/2?sources=true&navigation=true&group_id=100&summary_mode=brief")).json()
        assert detail["reading_order"] == [2,1]
        msg = detail["messages"][0]
        assert msg["image_count"] == 2
        route = f"/api/v1/summaries/2/messages/{msg['id']}/images"
        assert (await c.get(route+"/1")).content == b"original"
        assert (await c.get(route+"/2")).status_code == 404
        assert (await c.get(route.replace("summaries/2","summaries/3")+"/0")).status_code == 404
        db.archive_summary_feed()
        assert (await c.get(route+"/1")).status_code == 404
