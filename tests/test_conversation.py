import json
from datetime import datetime, timezone

import httpx
import pytest

from app.api import create_app
from app.config import GroupConfig
from app.ingestion.service import IngestionService
from app.models import IncomingMessage, MessageSegment
from app.storage.database import Database
from app.summarizer.conversation import answer_followup, evidence


class Model:
    def __init__(self):
        self.calls = []
        self.bad = False

    async def generate_validated(self, *, user_content, validate, **kwargs):
        data = json.loads(user_content)
        self.calls.append(data)
        if not data["messages"]:
            return validate({"basis":"summary","answer":"摘要只记录了校准。","citations":[]}),None
        m = data["messages"][0]
        return validate({"basis":"messages","answer":"周五复测。","citations":[
            {"id":m["id"],"quote":"不存在的引文" if self.bad else "周五复测"}]}), None


@pytest.mark.asyncio
async def test_scoped_persistent_conversation_and_exact_citations(tmp_path):
    db = Database(tmp_path/"test.db")
    db.migrate()
    db.sync_groups([GroupConfig("100","A")])
    ing = IngestionService(db)
    for i,text in enumerate(["📐周五复测。","其他话题私有细节"]):
        ing.ingest(IncomingMessage(str(i),"100","member","甲",datetime.now(timezone.utc),
                                  (MessageSegment("text",{"text":text}),)))
        db.save_summary_batch(group_id=1,messages=db.pending_messages(1),summary_json='{"overview":"校准"}',
                              tags_json="[]",provider="test",model="test",attempts=1)
    model = Model()
    api = create_app(database=db,ingestion=ing,ingest_token="test",allow_user_writes=True,
                     followup_answer=lambda detail,q:answer_followup(model,detail,q))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api),base_url="http://test") as c:
        url = "/api/v1/summaries/1/conversation"
        body = {"question":"什么时候复测？","request_id":"a"*16,"previous_turn":0}
        first = await c.post(url,json=body)
        assert first.status_code==200
        assert first.json()["citations"]==[{"id":1,"start":1,"end":5}]
        assert first.json()==(await c.post(url,json=body)).json()
        assert len(model.calls)==1 and [m["id"] for m in model.calls[0]["messages"]]==[1]
        assert (await c.post(url,json=body|{"request_id":"b"*16})).status_code==409
        body.update(previous_turn=1,request_id="b"*16,question="是谁说的？")
        model.bad=True
        assert (await c.post(url,json=body)).status_code==503
        assert len(db.summary_detail(1,sources=True)["conversation"])==1
        model.bad=False
        assert (await c.post(url,json=body)).json()["turn"]==2
        assert model.calls[-1]["history"][0]["question"]=="什么时候复测？"
        assert db.summary_detail(2,sources=True)["conversation"]==[]
        with db.transaction() as conn:
            conn.execute("DELETE FROM messages WHERE summary_batch_id=1")
        expired=await c.post(url,json=body|{"request_id":"c"*16,"previous_turn":2})
        assert expired.json()["basis"]=="summary" and expired.json()["citations"]==[]
        db.archive_summary_feed()
        assert (await c.post(url,json=body)).status_code==404


def test_evidence_locates_middle_of_long_message():
    messages=[{"id":1,"sender_name":"甲","sent_at":"2026-01-01","text":"甲"*4500+"标定误差"+"乙"*8000}]
    selected=evidence(messages,"标定误差",[])
    assert any("标定误差" in part["text"] for part in selected)
    assert sum(len(p["text"])+70 for p in selected)<=5300


@pytest.mark.asyncio
async def test_quoted_question_and_preference_share_one_thread(tmp_path):
    from app.summarizer.preferences import Preference

    db = Database(tmp_path/"chat.db")
    db.migrate()
    db.sync_groups([GroupConfig("100", "A"), GroupConfig("200", "B")])
    ing = IngestionService(db)
    for i, group in enumerate(("100", "200"), start=1):
        ing.ingest(IncomingMessage(str(i), group, "m", "甲", datetime.now(timezone.utc),
                                   (MessageSegment("text", {"text":"📐周五复测再周五复测"}),)))
        db.save_summary_batch(group_id=i, messages=db.pending_messages(i), summary_json='{"overview":"校准"}',
                              tags_json="[]", provider="test", model="test", attempts=1)
    model = Model()

    async def intent(question):
        return question == "以后总结讲讲时间"

    async def preference(previous, message):
        return Preference(instructions=message, research=False)

    app = create_app(database=db, ingestion=ing, ingest_token="test", allow_user_writes=True,
                     preference_requested=intent, preference_editor=preference,
                     followup_answer=lambda d,q:answer_followup(model,d,q))
    url = "/api/v1/summaries/1/conversation"
    ref = {"kind":"message", "id":1, "start":6, "end":10}
    body = {"question":"这句呢", "previous_turn":0, "request_id":"q"*16, "selection":ref}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        bad = await c.post(url, json=body | {"selection":ref | {"id":2}})
        assert bad.status_code == 422 and not model.calls
        turn = (await c.post(url, json=body)).json()
        assert turn["citations"] == [{"id":1,"start":6,"end":10}]
        assert model.calls[0]["selected_passage"]["text"] == "周五复测"
        assert (await c.post(url, json=body | {"selection":None})).status_code == 409
        save = {"question":"以后总结讲讲时间", "previous_turn":1, "request_id":"p"*16}
        first = (await c.post(url, json=save)).json()
        assert first["basis"] == "preference" and first["turn"] == 2
        assert (await c.post(url, json=save)).json() == first
        assert db.preference("100")["revision"] == 1 and db.preference("200")["revision"] == 0
        assert db.summary_detail(1,sources=True)["conversation"] == [turn,first]
