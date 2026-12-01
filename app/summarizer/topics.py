"""Route a small group-local batch. The model suggests links; SQLite owns their identity."""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from pathlib import Path

from pydantic import BaseModel, Field

from app.summarizer.image_text import recognize
from app.summarizer.preferences import SearchTerm
from app.storage.database import ConcurrentSummaryError, Database


class Link(BaseModel):
    id: int
    topic: str = Field(min_length=1, max_length=30)
    title: str = Field(default="", max_length=100)
    closed: bool
    continues_image: bool | None = None


class Routing(BaseModel):
    links: list[Link]


class Update(BaseModel):
    text: str = Field(min_length=1, max_length=1200)
    material: bool
    lookup_terms: list[SearchTerm] = Field(default_factory=list,max_length=2)


def reply_target(raw):
    for segment in json.loads(raw):
        if segment["type"] in {"reply", "quote"}:
            data = segment["data"]
            return str(data.get("id") or data.get("message_id") or "")
    return ""


class TopicRouter:
    def __init__(self, database: Database, llm, prompts: Path, *, media=None):
        self.db = database
        self.llm = llm
        self.media = media
        self.prompt = (prompts / "topic-routing.txt").read_text(encoding="utf-8")

    def queue(self, group_id):
        with self.db.connect() as db:
            return db.execute("""
                SELECT m.*, g.qq_group_id FROM messages m JOIN groups g ON g.id=m.group_id
                WHERE m.group_id=? AND is_noise=0 AND summary_batch_id IS NULL
                AND topic_id IS NULL ORDER BY sent_at,m.id LIMIT 12
            """, (group_id,)).fetchall()

    async def route(self, group_id, rows):
        rows = [dict(r) for r in rows]
        preceding = {}
        with self.db.connect() as db:
            for row in rows:
                if row["message_type"] not in {"text", "mixed"} or reply_target(row["segments_json"]):
                    continue
                # Look across scheduler ticks, including previously skipped images.
                cutoff = datetime.fromisoformat(row["sent_at"]) - timedelta(minutes=2)
                prev = db.execute("""
                    SELECT m.*,g.qq_group_id,b.archived_at FROM messages m JOIN groups g ON g.id=m.group_id
                    LEFT JOIN summary_batches b ON b.id=m.summary_batch_id
                    WHERE m.group_id=? AND m.sent_at>=? AND (m.sent_at,m.id)<(?,?)
                    ORDER BY m.sent_at DESC,m.id DESC LIMIT 1
                """, (group_id,cutoff.isoformat(),row["sent_at"],row["id"])).fetchone()
                if (prev and prev["archived_at"] is None and prev["message_type"] == "image"
                        and prev["sender_id"] == row["sender_id"]):
                    preceding[row["id"]] = dict(prev)
        pictures = {r["id"]:r for r in [*preceding.values(), *rows]}
        for picture in pictures.values():
            if (self.media and picture["image_ocr"] is None
                    and any(s["type"] == "image" for s in json.loads(picture["segments_json"]))):
                picture["image_ocr"] = await recognize(self.media, picture)
                if picture["image_ocr"] is not None:
                    with self.db.transaction() as db:
                        db.execute("UPDATE messages SET image_ocr=? WHERE group_id=? AND id=? AND image_ocr IS NULL",
                                   (picture["image_ocr"],group_id,picture["id"]))
        start = datetime.fromisoformat(rows[0]["sent_at"])
        quotes = {row["id"]: reply_target(row["segments_json"]) for row in rows}
        with self.db.connect() as db:
            candidates = db.execute("""
                SELECT t.* FROM topics t LEFT JOIN summary_batches b ON b.id=t.batch_id
                WHERE t.group_id=? AND b.archived_at IS NULL AND t.last_at>=?
                ORDER BY t.last_at DESC LIMIT 10
            """, (group_id,(start-timedelta(days=1)).isoformat())).fetchall()
            known = {f"t{r['id']}": r for r in candidates}
            for prev in preceding.values():
                if prev["topic_id"]:
                    topic = db.execute("SELECT * FROM topics WHERE id=? AND group_id=?",
                                       (prev["topic_id"],group_id)).fetchone()
                    known[f"t{topic['id']}"] = topic
            anchored = {}
            for row_id, quote in quotes.items():
                if not quote:
                    continue
                topic = db.execute("""
                    SELECT t.* FROM topics t
                    LEFT JOIN summary_batches b ON b.id=t.batch_id
                    WHERE t.group_id=? AND b.archived_at IS NULL AND t.id IN (
                        SELECT topic_id FROM messages WHERE group_id=? AND qq_message_id=?
                        UNION ALL
                        SELECT topic_id FROM expired_topic_refs WHERE group_id=? AND qq_message_id=?)
                """, (group_id,group_id,quote,group_id,quote)).fetchone()
                if topic:
                    key = f"t{topic['id']}"
                    known[key] = topic
                    anchored[row_id] = key
            context = []
            for key, topic in known.items():
                recent = db.execute("SELECT text FROM messages WHERE topic_id=? ORDER BY sent_at DESC,id DESC LIMIT 2",
                                    (topic["id"],)).fetchall()
                context.append({"topic":key,"title":topic["title"],"last":topic["last_at"],
                                "recent":[r["text"][:120] for r in reversed(recent)]})
        local_ids = {r["qq_message_id"]:r["id"] for r in rows}
        entries = [{"id":r["id"],"sender":r["sender_name"][:40],"time":r["sent_at"],
                    "reply":anchored.get(r["id"]) or local_ids.get(quotes[r["id"]]),
                    "text":r["text"] if len(r["text"])<=400 else r["text"][:240]+"…"+r["text"][-155:]} for r in rows]
        for entry in entries:
            picture = pictures[entry["id"]]
            if picture["image_ocr"]:
                entry["image_text"] = picture["image_ocr"][:1000]
            prev = preceding.get(entry["id"])
            if prev:
                entry["previous_image"] = {"id":prev["id"], "image_text":(pictures[prev["id"]]["image_ocr"] or "")[:1000]}
        def validate(data):
            links = Routing.model_validate(data).links
            if sorted(x.id for x in links) != sorted(r["id"] for r in rows):
                raise ValueError("Incomplete routing")
            for link in links:
                if link.id in preceding and link.continues_image is None:
                    raise ValueError("Missing image continuity decision")
                if link.topic == "skip" or link.topic in known:
                    continue
                if not re.fullmatch(r"n[1-9][0-9]*", link.topic) or not link.title.strip():
                    raise ValueError("Invalid new topic")
            return {link.id:link for link in links}
        links, _ = await self.llm.generate_validated(
            system_prompt=self.prompt, user_content=json.dumps({"topics":context,"messages":entries},ensure_ascii=False),
            validate=validate)
        with self.db.transaction() as db:
            ids = {key:r["id"] for key,r in known.items()}
            assigned = {}
            for row in rows:
                link = links[row["id"]]
                key = anchored.get(row["id"]) or assigned.get(quotes[row["id"]]) or link.topic
                prev = preceding.get(row["id"]) if link.continues_image else None
                if prev:
                    image_key = assigned.get(prev["qq_message_id"])
                    if prev["topic_id"]:
                        image_key = f"t{prev['topic_id']}"
                    if image_key:
                        key = image_key
                if key != "skip" and key not in ids:
                    ids[key] = db.execute("INSERT INTO topics(group_id,title,last_at) VALUES(?,?,?)",
                                          (group_id,link.title.strip(),row["sent_at"])).lastrowid
                topic_id = ids.get(key)
                if key in known and db.execute("""
                    SELECT 1 FROM topics t JOIN summary_batches b ON b.id=t.batch_id
                    WHERE t.id=? AND b.archived_at IS NOT NULL
                """, (topic_id,)).fetchone():
                    raise ConcurrentSummaryError("Topic archived during routing")
                changed = db.execute("""
                    UPDATE messages SET topic_id=?,is_noise=? WHERE group_id=? AND id=?
                    AND topic_id IS NULL AND summary_batch_id IS NULL AND is_noise=0
                """, (topic_id,int(key=="skip"),group_id,row["id"])).rowcount
                if changed != 1:
                    raise ConcurrentSummaryError("Routing already changed")
                if topic_id:
                    if prev and prev["topic_id"] is None and prev["qq_message_id"] not in assigned:
                        changed = db.execute("""UPDATE messages SET topic_id=?,is_noise=0 WHERE id=? AND group_id=?
                                     AND is_noise=1 AND topic_id IS NULL AND summary_batch_id IS NULL""",
                                   (topic_id,prev["id"],group_id)).rowcount
                        if changed != 1:
                            raise ConcurrentSummaryError("Image routing changed")
                    db.execute("""UPDATE topics SET closed=CASE WHEN last_at<=? THEN ? ELSE closed END,
                                  last_at=max(last_at,?), version=version+1 WHERE id=?""",
                               (row["sent_at"],int(link.closed),row["sent_at"],topic_id))
                    assigned[row["qq_message_id"]] = key
