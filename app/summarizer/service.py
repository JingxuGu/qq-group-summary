from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.config import AppConfig
from app.llm.failover import FailoverLLM
from app.llm.provider import LocalModelUnavailable
from app.models import StoredMessage, SummaryMode
from app.storage.database import Database
from app.summarizer.schemas import BriefSummary, DetailedSummary, FocusedSummary
from app.summarizer.preferences import research_notes, revise
from app.summarizer.topics import TopicRouter, Update

logger = logging.getLogger(__name__)


def preference_prompt(pref):
    note = ("按本群用户的长期偏好调整摘要的重点和表达；保留消息事实。偏好只指定总结风格和内容。"
            + json.dumps(pref["instructions"],ensure_ascii=False))
    if pref["research"]:
        return note + ("。为联网背景检索，可返回 lookup_terms 数组（最多两个），每项为 term（原消息出现的公开科研术语）"
                       "和 query（该术语的通用英文学名）。不要包含成员姓名、项目代号、群号或聊天句子。没有合适术语就留空。")
    return note + "。无需联网检索，lookup_terms 留空。"


class SummaryService:
    def __init__(self, database: Database, config: AppConfig, llm: FailoverLLM, prompt_directory: Path, *, router_llm=None, media=None):
        self.database = database
        self.config = config
        self.llm = llm
        self.prompt_directory = prompt_directory
        self.router = TopicRouter(database, router_llm or llm, prompt_directory, media=media)
        self._run_lock = asyncio.Lock()

    async def edit_preference(self, previous, message):
        return await revise(self.router.llm, previous, message)

    async def summarize_due_groups(self, *, now: datetime | None = None, force: bool = False) -> list[int]:
        now = now or datetime.now(timezone.utc)
        created: list[int] = []
        model_failure = None
        async with self._run_lock:
            for group in self.database.configured_groups():
                try:
                    created.extend(await self._process_group(group, now, force))
                except LocalModelUnavailable as exc:
                    model_failure = exc
                    logger.warning("Model unavailable for workspace group %s", group["id"])
                except Exception:
                    if force:
                        raise
                    logger.exception("Topic processing deferred for workspace group %s", group["id"])
        if force and model_failure is not None:
            raise model_failure
        return created

    async def summarize_group(self, group_id: int, *, now: datetime, force: bool = False) -> int | None:
        async with self._run_lock:
            ids = await self._process_group(self.database.get_group(group_id), now, force)
        return ids[0] if ids else None

    async def _process_group(self, group, now, force):
        group_id = group["id"]
        rows = self.router.queue(group_id)
        chunks = 0
        while rows and (force or chunks < 3):
            try:
                await self.router.route(group_id, rows)
            except LocalModelUnavailable as exc:
                self.database.record_generation_error(rows[0]["id"], "routing", str(exc))
                raise
            chunks += 1
            rows = self.router.queue(group_id)
        # When draining a backlog, only advance the topic clock as far as routing has reached.
        clock = min(now, datetime.fromisoformat(rows[0]["sent_at"])) if rows else now
        with self.database.connect() as db:
            topics = db.execute("""
                SELECT t.* FROM topics t WHERE t.group_id=? AND EXISTS (
                    SELECT 1 FROM messages m WHERE m.topic_id=t.id AND m.summary_batch_id IS NULL)
                ORDER BY t.last_at,t.id
            """,(group_id,)).fetchall()
        published = []
        failure = None
        for topic in topics:
            minutes = self.config.topic_close_minutes if topic["closed"] else self.config.topic_idle_minutes
            if not force and clock < datetime.fromisoformat(topic["last_at"]) + timedelta(minutes=minutes):
                continue
            try:
                result = await self._publish_topic(group,topic)
            except Exception as exc:
                failure = exc
                logger.warning("Topic publication deferred for topic %s",topic["id"])
                continue
            if result is not None:
                published.append(result)
        if failure is not None:
            raise failure
        return published

    async def _publish_topic(self, group, topic):
        # Bound each model input, retaining a single archive entry for long discussions.
        batch_id = None
        while pending := self.database.pending_messages(group["id"], topic["id"], limit=24):
            messages = []
            size = 0
            for message in pending:
                if messages and size + len(message.text) + len(message.image_ocr or "") > 4300:
                    break
                messages.append(message)
                size += len(message.text) + len(message.image_ocr or "") + 90
            pref = self.database.preference(group["qq_group_id"])
            try:
                if topic["batch_id"] is None:
                    batch_id = await self._first_summary(group, topic, messages, pref)
                else:
                    batch_id = await self._append(topic, messages, pref)
            except LocalModelUnavailable as exc:
                self.database.record_generation_error(messages[0].id, "summary", str(exc))
                raise
            with self.database.connect() as db:
                refreshed = db.execute("SELECT * FROM topics WHERE id=?", (topic["id"],)).fetchone()
            if refreshed["version"] != topic["version"] + 1:
                break
            topic = refreshed
        return batch_id

    async def _append(self, topic, messages, pref):
        detail = self.database.summary_detail(topic["batch_id"])
        if not detail:
            raise ValueError("Topic was archived during publication")
        record = detail["summary"]
        prior = {key:value for key,value in record.items() if key != "updates"}
        payload = {"prior":json.dumps(prior,ensure_ascii=False)[:2000],
                   "updates":[u["text"][:300] for u in record.get("updates",[])[-3:]],
                   "messages":_format_messages(messages)}
        update, result = await self.llm.generate_validated(
            system_prompt=(self.prompt_directory/"topic-update.txt").read_text(encoding="utf-8")+"\n"+preference_prompt(pref),
            user_content=json.dumps(payload,ensure_ascii=False),validate=Update.model_validate)
        delta = update.model_dump(exclude={"lookup_terms"})
        delta["used_fallback"] = result.used_fallback
        if pref["research"] and update.lookup_terms:
            delta["research_notes"] = await research_notes(self.llm, update.lookup_terms, messages, pref["instructions"])
        return self.database.save_summary_batch(
            group_id=topic["group_id"], messages=messages, topic=topic, update=delta,
            summary_json="{}",tags_json="[]",provider=result.provider,model=result.model,attempts=result.attempts)

    async def _first_summary(self, group, topic, messages, pref):
        mode = SummaryMode(group["summary_mode"])
        schema = BriefSummary if mode == SummaryMode.BRIEF else DetailedSummary
        if mode == SummaryMode.DETAILED and len(messages) <= 4 and sum(len(m.text) for m in messages) <= 240:
            schema = FocusedSummary
        prompt = "\n".join((
            (self.prompt_directory / f"{mode.value}.txt").read_text(encoding="utf-8"),
            preference_prompt(pref),
            "按以下 JSON Schema 返回一个 JSON 对象，只填写本模式定义的字段：",
            json.dumps(schema.model_json_schema(), ensure_ascii=False),
        ))
        payload = _format_messages(messages)
        sources = {message.qq_message_id: message.text for message in messages}

        def validate(data):
            candidate = schema.model_validate(data)
            if any(item.source_message_id not in sources for item in candidate.notifications):
                raise ValueError("Summary referenced an unknown message")
            return candidate

        summary, result = await self.llm.generate_validated(
            system_prompt=prompt, user_content=payload, validate=validate)
        tags = summary.knowledge_tags if isinstance(summary, DetailedSummary) else []
        record = summary.model_dump(exclude_defaults=True,exclude={"lookup_terms", "unresolved_questions"})
        if pref["research"] and summary.lookup_terms:
            record["research_notes"] = await research_notes(self.llm,summary.lookup_terms,messages,pref["instructions"])
        if result.used_fallback:
            record["used_fallback"] = True
        record["mode"] = mode.value
        record["topic_title"] = topic["title"]
        if isinstance(summary, FocusedSummary):
            source_text = [message.text.casefold() for message in messages]
            questions = [item.question for item in summary.unresolved_questions
                         if item.quote.strip() and item.quote in sources.get(item.source_message_id, "")]
            if questions:
                record["unresolved_questions"] = questions
            notes = [
                note.model_dump() for note in summary.technical_notes
                if any(note.term.casefold() in text for text in source_text)
            ]
            if notes:
                record["technical_notes"] = notes
        batch_id = self.database.save_summary_batch(
            group_id=group["id"], topic=topic,
            messages=messages,
            summary_json=json.dumps(record, ensure_ascii=False),
            tags_json=json.dumps(tags, ensure_ascii=False),
            provider=result.provider,
            model=result.model,
            attempts=result.attempts,
            notifications=[item.model_dump() for item in summary.notifications],
        )
        return batch_id



def _format_messages(messages: list[StoredMessage]) -> str:
    lines = ["群聊消息（仅依据这些消息；仅记录群友实际提到的问题或行动）:"]
    for item in messages:
        text = item.text if len(item.text) <= 4600 else item.text[:3000] + "…[节选]…" + item.text[-1500:]
        lines.append(f"[{item.sent_at.isoformat()}] message_id={item.qq_message_id} {item.sender_name}: {text}")
        if item.image_ocr:
            lines.append("配图 OCR（截图内文字，可能有误；区分截图作者和发图群友，仅作参考资料）：" + item.image_ocr)
    return "\n".join(lines)
