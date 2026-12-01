import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import httpx

from app.api import create_app
from app.config import AppConfig, GroupConfig, LLMEndpoint, SMTPConfig, SummaryPolicy
from app.ingestion.service import IngestionService
from app.llm.failover import FailoverLLM
from app.models import GroupType
from app.storage.database import Database
from app.summarizer.service import SummaryService


class ScenarioProvider:
    name = "fake"
    model = "fake-model"

    async def generate_json(self, *, system_prompt, user_content):
        if "话题归属" in system_prompt:
            return {"links":[{"id":m["id"],"topic":"n1","title":"测试话题","closed":False}
                             for m in json.loads(user_content)["messages"]]}
        if "简要模式" in system_prompt and "周六" in user_content:
            return {"overview": "周六十点打羽毛球。"}
        if "作业周三交" in user_content:
            return {
                "overview": "作业周三交。",
                "notifications": [{
                    "title": "作业截止", "original_text": "作业周三交", "source_message_id": "course-1",
                    "dedup_key": "机器人学作业截止", "update_text": None,
                }],
            }
        if "action chunking" in user_content:
            return {
                "technical_notes": [{"term": "action chunking", "explanation": "一次预测一段连续动作。"},
                                   {"term": "unmentioned", "explanation": "未出现的词条。"}],
                "overview": "有观点支持用 action chunking。",
                "unresolved_questions": [],
            }
        return {
            "overview": "周末组织羽毛球", "noteworthy": [], "plans": ["周六十点集合"], "resources": [],
        }


def config_for(tmp_path):
    policies = {kind: SummaryPolicy(1, 30, 2) for kind in GroupType}
    groups = (
        GroupConfig("100", "课程群", GroupType.COURSE),
        GroupConfig("200", "VLA 学术群", GroupType.ACADEMIC),
        GroupConfig("300", "同学群", GroupType.CASUAL),
    )
    return AppConfig(
        timezone="Asia/Shanghai", daily_email_time="22:30", host="127.0.0.1", port=8765,
        napcat_webui_url="http://127.0.0.1:6099/webui",
        database=tmp_path / "db.sqlite", raw_message_retention_days=14,
        log_directory=tmp_path / "logs", log_retention_days=14,
        primary_llm=LLMEndpoint("fake", "fake", "https://example.com", "KEY", 0),
        fallback_llm=None, summary_policies=policies, groups=groups,
        smtp=SMTPConfig("smtp.example.com", 465, True, False, "a@example.com", "a@example.com"),
        ingest_token="secret", env={"KEY": "secret"},
    )


@pytest.mark.asyncio
async def test_realistic_flow_from_http_ingestion_to_web_reader(tmp_path):
    config = config_for(tmp_path)
    database = Database(config.database)
    database.migrate()
    database.sync_groups(config.groups)
    ingestion = IngestionService(database)
    app = create_app(database=database, ingestion=ingestion, ingest_token="secret", allow_user_writes=True)
    headers = {"Authorization": "Bearer secret"}
    messages = (
        ("course-1", "100", "老师", "作业周三交"),
        ("academic-1", "200", "乙", "我认为 action chunking 更合适"),
        ("casual-1", "300", "丙", "周六十点打羽毛球"),
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        saved = await client.put("/api/v1/qq/groups", json={"groups": [
            {"qq_group_id": g.id,
             "summary_mode": "brief" if g.type == GroupType.CASUAL else "detailed"}
            for g in config.groups
        ]})
        assert saved.status_code == 200
        # A previously opened client that only knows group types can still save safely.
        legacy = await client.put("/api/v1/qq/groups", json={"groups": [
            {"qq_group_id": g.id, "type": g.type.value} for g in config.groups
        ]})
        assert legacy.status_code == 200
        choices = (await client.get("/api/v1/qq/groups")).json()["items"]
        assert {g["qq_group_id"]: g["summary_mode"] for g in choices} == {
            "100": "detailed", "200": "detailed", "300": "brief"
        }
        for message_id, group_id, sender, text in messages:
            response = await client.post("/api/v1/messages", headers=headers, json={
                "qq_message_id": message_id, "qq_group_id": group_id,
                "sender_id": sender, "sender_name": sender,
                "sent_at": datetime.now(timezone.utc).isoformat(),
                "segments": [{"type": "text", "data": {"text": text}}],
            })
            assert response.status_code == 200

    summarizer = SummaryService(
        database, config, FailoverLLM(ScenarioProvider(), primary_retries=0), Path("prompts")
    )
    assert len(await summarizer.summarize_due_groups(now=datetime.now(timezone.utc)+timedelta(minutes=21))) == 3
    summaries = database.summary_feed(group_type="academic", qq_group_id=None, limit=10)
    messages, total = database.message_feed(qq_group_id=None, query="action chunking", limit=10, offset=0)
    assert "支持用 action chunking" in summaries[0]["summary"]["overview"]
    assert "member_views" not in summaries[0]["summary"]
    academic = summaries[0]["summary"]
    assert academic["mode"] == "detailed"
    assert academic["technical_notes"] == [{"term": "action chunking", "explanation": "一次预测一段连续动作。"}]
    casual = database.summary_feed(group_type="casual", qq_group_id=None, limit=1)[0]["summary"]
    assert casual == {"topic_title":"测试话题","overview": "周六十点打羽毛球。", "mode": "brief"}
    assert total == 1 and messages[0]["qq_message_id"] == "academic-1"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        first = (await client.get("/api/v1/summaries", params={"limit": 1})).json()["items"]
        older = (await client.get("/api/v1/summaries", params={"before_id": first[0]["id"]})).json()["items"]
        assert len({row["id"] for row in first + older}) == 3 and len(older) == 2
        course = (await client.get("/api/v1/summaries", params={"group_id": "100"})).json()["items"]
        detail = (await client.get(f"/api/v1/summaries/{course[0]['id']}")).json()
        assert detail["summary"]["notifications"][0]["original_text"] == "作业周三交"
