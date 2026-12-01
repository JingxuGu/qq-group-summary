import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.config import AppConfig, GroupConfig, LLMEndpoint, SMTPConfig, SummaryPolicy
from app.ingestion.service import IngestionService
from app.llm.failover import FailoverLLM
from app.llm.provider import LLMError
from app.models import GroupType, IncomingMessage, MessageSegment
from app.storage.database import Database
from app.summarizer.service import SummaryService


class FakeProvider:
    def __init__(self, name, responses):
        self.name = name
        self.model = f"{name}-model"
        self.responses = list(responses)
        self.calls = 0

    async def generate_json(self, *, system_prompt, user_content):
        if "话题归属" in system_prompt:
            return {"links":[{"id":m["id"],"topic":"n1","title":"测试话题","closed":False}
                             for m in json.loads(user_content)["messages"]]}
        self.calls += 1
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def make_config(tmp_path, group_type=GroupType.ACADEMIC):
    policies = {kind: SummaryPolicy(2, 30, 2) for kind in GroupType}
    return AppConfig(
        timezone="Asia/Shanghai", daily_email_time="22:30", host="127.0.0.1", port=8765,
        napcat_webui_url="http://127.0.0.1:6099/webui",
        database=tmp_path / "db.sqlite", raw_message_retention_days=14,
        log_directory=tmp_path / "logs", log_retention_days=14,
        primary_llm=LLMEndpoint("qwen", "qwen", "https://example.com", "KEY", 1),
        fallback_llm=LLMEndpoint("glm", "glm", "https://example.com", "KEY2", 0),
        summary_policies=policies, groups=(GroupConfig("100", "测试群", group_type),),
        smtp=SMTPConfig("smtp.example.com", 465, True, False, "a@b.com", "a@b.com"),
        ingest_token="token", env={"KEY": "x", "KEY2": "y"},
    )


def add_messages(database, count=2):
    service = IngestionService(database)
    now = datetime.now(timezone.utc)
    for index in range(count):
        service.ingest(IncomingMessage(
            qq_message_id=f"m{index}", qq_group_id="100", sender_id=str(index), sender_name=f"成员{index}",
            sent_at=now - timedelta(minutes=count-index),
            segments=(MessageSegment("text", {"text": f"观点 {index}"}),),
        ))


@pytest.fixture
def database(tmp_path):
    db = Database(tmp_path / "db.sqlite")
    db.migrate()
    return db


@pytest.mark.asyncio
async def test_count_alone_does_not_publish_but_topic_silence_does(tmp_path, database):
    config = make_config(tmp_path)
    database.sync_groups(config.groups)
    add_messages(database)
    primary = FakeProvider("qwen", [{
        "overview": "讨论两个观点"
    }])
    service = SummaryService(database, config, FailoverLLM(primary, primary_retries=0), Path("prompts"))
    assert await service.summarize_group(1, now=datetime.now(timezone.utc)) is None
    batch_id = await service.summarize_group(1, now=datetime.now(timezone.utc)+timedelta(minutes=21))
    assert batch_id == 1
    assert database.pending_messages(1) == []


@pytest.mark.asyncio
async def test_primary_retries_then_fallback(tmp_path, database):
    config = make_config(tmp_path, GroupType.CASUAL)
    database.sync_groups(config.groups)
    add_messages(database)
    primary = FakeProvider("qwen", [LLMError("down"), LLMError("down")])
    fallback = FakeProvider("glm", [{"overview": "有用信息"}])
    llm = FailoverLLM(primary, primary_retries=1, fallback=fallback, fallback_retries=0)
    batch_id = await SummaryService(database, config, llm, Path("prompts")).summarize_group(
        1, now=datetime.now(timezone.utc)+timedelta(minutes=21)
    )
    assert batch_id == 1
    assert primary.calls == 2
    assert fallback.calls == 1


@pytest.mark.asyncio
async def test_all_provider_failures_leave_messages_pending(tmp_path, database):
    config = make_config(tmp_path)
    database.sync_groups(config.groups)
    add_messages(database)
    primary = FakeProvider("qwen", [LLMError("down")])
    with pytest.raises(LLMError):
        await SummaryService(database, config, FailoverLLM(primary, primary_retries=0), Path("prompts")).summarize_group(
            1, now=datetime.now(timezone.utc)+timedelta(minutes=21)
        )
    assert len(database.pending_messages(1)) == 2


@pytest.mark.asyncio
async def test_force_flushes_below_threshold(tmp_path, database):
    config = make_config(tmp_path, GroupType.COURSE)
    database.sync_groups(config.groups)
    add_messages(database, 1)
    primary = FakeProvider("qwen", [{"notifications": [], "overview": "答疑"}])
    batch_id = await SummaryService(database, config, FailoverLLM(primary, primary_retries=0), Path("prompts")).summarize_group(
        1, now=datetime.now(timezone.utc), force=True
    )
    assert batch_id == 1


@pytest.mark.asyncio
async def test_course_summary_cannot_claim_unknown_source_message(tmp_path, database):
    config = make_config(tmp_path, GroupType.COURSE)
    database.sync_groups(config.groups)
    add_messages(database, 1)
    primary = FakeProvider("qwen", [{
        "notifications": [{
            "title": "通知", "original_text": "不存在", "source_message_id": "not-real",
            "dedup_key": "通知", "update_text": None,
        }],
        "overview": "一条通知",
    }])
    service = SummaryService(database, config, FailoverLLM(primary, primary_retries=0), Path("prompts"))
    with pytest.raises(LLMError, match="all providers failed"):
        await service.summarize_group(1, now=datetime.now(timezone.utc), force=True)
    assert len(database.pending_messages(1)) == 1


@pytest.mark.asyncio
async def test_interleaved_topics_followup_and_late_quote(tmp_path, database):
    config = make_config(tmp_path)
    database.sync_groups(config.groups)
    start = datetime(2026,11,1,9,tzinfo=timezone.utc)
    def send(number, minute, text, reply=None):
        segments = [MessageSegment("quote", {"id":str(reply)})] if reply else []
        segments.append(MessageSegment("text", {"text":text}))
        IngestionService(database).ingest(IncomingMessage(
            str(number),"100","A","甲",start+timedelta(minutes=minute),tuple(segments)))

    class Router:
        name = model = "local-test"
        async def generate_json(self, *,system_prompt,user_content):
            links = []
            for m in json.loads(user_content)["messages"]:
                # Deliberately suggest another thread on every explicit reply.
                key = "n2" if "聚餐" in m["text"] or m["reply"] else "n1"
                links.append({"id":m["id"],"topic":key,"title":"聚餐" if key=="n2" else "标定",
                              "closed":"解决" in m["text"]})
            return {"links":links}

    provider = FakeProvider("summary", [{"overview":"标定问题已解决"},{"overview":"聚餐待定"},
                                      {"text":"重复确认","material":False},{"text":"采用新标定值","material":True}])
    def service():
        return SummaryService(database,config,FailoverLLM(provider,primary_retries=0),Path("prompts"),
                              router_llm=FailoverLLM(Router(),primary_retries=0))
    async def tick(minute):
        return await service().summarize_due_groups(now=start+timedelta(minutes=minute))
    send(1,0,"标定误差如何处理？")
    send(2,1,"聚餐订在哪里？")
    send(3,2,"解决了",1)
    assert await tick(4)==[]
    send(4,4,"另一台呢？",3)
    assert await tick(6)==[]
    send(5,7,"另一台也解决了",4)
    assert await tick(10)==[1]
    assert [m["text"] for m in database.summary_detail(1,sources=True)["messages"]] == [
        "标定误差如何处理？","解决了","另一台呢？","另一台也解决了"]
    assert await tick(21)==[2]
    database.mark_summary_read(1)
    send(6,1450,"收到",1)
    assert await tick(1470)==[]
    send(7,1480,"补充确认，同样条件结果一致",1)
    assert await tick(1500)==[1]
    assert database.summary_detail(1)["read_at"] is not None
    send(8,1510,"今天改用新的标定值，已解决",1)
    assert await tick(1513)==[1]
    detail=database.summary_detail(1,sources=True)
    assert detail["read_at"] is None and detail["message_count"]==6
    assert [u["text"] for u in detail["summary"]["updates"]] == ["重复确认","采用新标定值"]
    assert not database.mark_summary_read(1,4)
    assert await tick(1540)==[]

    database.cleanup_summarized_messages(before=start+timedelta(days=16))
    assert database.summary_detail(1,sources=True)["messages"] == []
    provider.responses.append({"text":"复验通过","material":True})
    send(9,25000,"数周后复验通过，标定问题已解决",1)
    assert await tick(25003)==[1]
    detail = database.summary_detail(1,sources=True)
    assert detail["message_count"]==7 and len(detail["messages"])==1


@pytest.mark.asyncio
async def test_account_summary_fallback_and_recovery(tmp_path, database):
    from app.account_models import PersonalLLM
    from app.llm.provider import LocalModelUnavailable

    config = make_config(tmp_path)
    database.sync_groups(config.groups)
    add_messages(database)
    custom = FakeProvider("custom", [LLMError("offline"), LLMError("offline"), {"overview":"API restored"}])
    custom.local = False
    local = FakeProvider("local-qwen", [LLMError("busy"), {"overview":"Locally generated summary"}])
    local.local = True

    class Accounts:
        def provider_for(self, uid):
            return custom

        def local_provider(self):
            return local

    llm = PersonalLLM(Accounts(), 1, summary_fallback=True)
    router = FailoverLLM(FakeProvider("router", []), primary_retries=0)
    service = SummaryService(database, config, llm, Path("prompts"), router_llm=router)
    with pytest.raises(LocalModelUnavailable, match="configured API failed"):
        await service.summarize_due_groups(force=True)
    assert len(database.pending_messages(1)) == 2
    errors = database.pending_generation_errors("100")
    assert len(errors) == 1 and errors[0]["stage"] == "summary" and "research" in errors[0]["reason"]
    assert database.pending_generation_errors("200") == []
    batch, = await service.summarize_due_groups(force=True)
    assert database.pending_generation_errors() == []
    detail = database.summary_detail(batch)
    assert detail["provider"] == "local-qwen" and detail["summary"]["used_fallback"]
    _, result = await llm.generate_validated(system_prompt="summary", user_content="", validate=lambda d:d)
    assert result.provider == "custom" and result.attempts == 1 and not result.used_fallback
    assert local.calls == 2


@pytest.mark.asyncio
async def test_local_routing_failure_visible_before_first_summary(tmp_path, database):
    from app.llm.provider import LocalModelUnavailable

    config = make_config(tmp_path)
    database.sync_groups(config.groups)
    add_messages(database)
    generator = FailoverLLM(FakeProvider("custom", [{"overview":"ok"}]), primary_retries=0)

    class Busy:
        async def generate_validated(self, **kw):
            raise LocalModelUnavailable("Local Qwen is unavailable.")

    service = SummaryService(database, config, generator, Path("prompts"), router_llm=Busy())
    assert await service.summarize_due_groups() == []
    assert database.pending_generation_errors("100")[0]["stage"] == "routing"
    service.router.llm = generator
    await service.summarize_due_groups(force=True)
    assert database.pending_generation_errors("100") == []


@pytest.mark.asyncio
async def test_only_source_backed_open_questions_reach_the_reader(tmp_path, database):
    config = make_config(tmp_path)
    database.sync_groups(config.groups)
    with database.transaction() as db:
        db.execute("UPDATE groups SET summary_mode='detailed' WHERE id=1")
    ing = IngestionService(database)
    question = '需要团队报名吗？'
    ing.ingest(IncomingMessage("m1","100","a","甲",datetime.now(timezone.utc),
                              (MessageSegment("text",{"text":question}),)))
    provider = FakeProvider("model",[{"overview":"群友询问报名方式。","unresolved_questions":[
        {"question":question,"source_message_id":"m1","quote":question},
        {"question":"经费是多少？","source_message_id":"m1","quote":"经费是多少？"},
        {"question":"截止日是哪天？","source_message_id":"absent","quote":question}]}])
    llm = FailoverLLM(provider,primary_retries=0)
    batch = await SummaryService(database,config,llm,Path("prompts")).summarize_group(
        1, now=datetime.now(timezone.utc), force=True)
    summary = database.summary_detail(batch)["summary"]
    assert summary["unresolved_questions"] == [question]
    assert not {"qa_summary","member_views","noteworthy","technical_notes"}.intersection(summary)


@pytest.mark.asyncio
@pytest.mark.parametrize("split,sender,seconds,related,expected", [
    (False, "alice", 31, True, 2), (True, "alice", 31, True, 2),
    (True, "alice", 31, False, 1), (True, "bob", 31, False, 1),
    (True, "alice", 130, False, 1),
])
async def test_caption_after_skipped_picture(tmp_path, database, monkeypatch, split, sender, seconds, related, expected):
    config = make_config(tmp_path)
    database.sync_groups(config.groups)
    ingest = IngestionService(database).ingest
    start = datetime.now(timezone.utc)
    ingest(IncomingMessage("photo", "100", "alice", "同名", start, (MessageSegment("image"),)))
    ocr_calls = []

    async def recognize(media, source):
        ocr_calls.append(source["id"])
        return "Meeting starts at 8"

    monkeypatch.setattr("app.summarizer.topics.recognize", recognize)

    class PictureProvider(FakeProvider):
        async def generate_json(self, *, system_prompt, user_content):
            if "话题归属" in system_prompt:
                links = []
                for m in json.loads(user_content)["messages"]:
                    image = m["text"] == "[图片]"
                    if image:
                        assert "Meeting starts" in m["image_text"]
                    else:
                        assert ("previous_image" in m) == (seconds <= 120 and sender == "alice")
                    links.append({"id": m["id"], "topic": "skip" if image else "n1", "title": "时间",
                                  "continues_image": related, "closed": False})
                return {"links": links}
            assert ("Meeting starts" in user_content) == related
            return {"overview": "在讨论时间。"}

    service = SummaryService(database, config, FailoverLLM(PictureProvider("model", []), primary_retries=0),
                             Path("prompts"), media=object())
    if split:
        await service.summarize_group(1, now=start)
    ingest(IncomingMessage("comment", "100", sender, "同名", start + timedelta(seconds=seconds),
                           (MessageSegment("text", {"text": "这个时间太早了"}),)))
    batch = await service.summarize_group(1, now=start + timedelta(hours=1))
    detail = database.summary_detail(batch, sources=True)
    assert detail["message_count"] == expected
    assert len(detail["messages"]) == expected
    assert len(ocr_calls) == 1
