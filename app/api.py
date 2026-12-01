from __future__ import annotations

import html
import secrets
import sqlite3
import json
from datetime import datetime
from pathlib import Path
from typing import Any, Awaitable, Callable, Literal

from fastapi import FastAPI, Header, HTTPException, Request, status
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from app.ingestion.service import IngestionService
from app.llm.provider import LocalModelUnavailable
from app.models import SummaryMode, IncomingMessage, MessageSegment
from app.qq_login import NapCatWebUIGateway, QQLoginUnavailable
from app.storage.database import ConcurrentSummaryError, Database, UnknownGroupError


class SegmentPayload(BaseModel):
    model_config = ConfigDict(extra="allow")
    type: str = Field(min_length=1)
    data: dict[str, Any] = Field(default_factory=dict)


class MessagePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    qq_message_id: str = Field(min_length=1)
    qq_group_id: str = Field(min_length=1)
    sender_id: str = Field(min_length=1)
    sender_name: str = Field(min_length=1)
    sent_at: datetime
    received_at: datetime | None = None
    segments: list[SegmentPayload] = Field(min_length=1)


class QQStatusPayload(BaseModel):
    connected: bool
    qq_id: str = ""
    nickname: str = ""
    platform: str = "onebot"


class BridgeGroupPayload(BaseModel):
    qq_group_id: str = Field(min_length=1)
    name: str = Field(min_length=1)


class BridgeGroupsPayload(BaseModel):
    groups: list[BridgeGroupPayload]


class GroupActivityPayload(BridgeGroupPayload):
    occurred_at: datetime


class GroupSelectionPayload(BaseModel):
    qq_group_id: str = Field(min_length=1)
    summary_mode: SummaryMode | None = None


class MessageSelection(BaseModel):
    kind: Literal["message"]
    id: int = Field(gt=0)
    start: int = Field(ge=0)
    end: int = Field(gt=0)


class SummarySelection(BaseModel):
    kind: Literal["summary"]
    text: str = Field(min_length=1, max_length=1200)


class FollowupMessage(BaseModel):
    selection: MessageSelection | SummarySelection | None = None
    question: str = Field(min_length=1,max_length=1200)
    previous_turn: int = Field(ge=0)
    request_id: str = Field(pattern=r"^[a-zA-Z0-9-]{16,64}$")


class PreferenceMessage(BaseModel):
    message: str = Field(min_length=1,max_length=1200)
    revision: int = Field(ge=0)


class GroupSelectionsPayload(BaseModel):
    groups: list[GroupSelectionPayload]


def create_app(
    *,
    database: Database,
    ingestion: IngestionService,
    ingest_token: str,
    scheduler_running: Callable[[], bool] = lambda: True,
    lifespan: Any = None,
    web_directory: Path | None = None,
    qq_media=None,
    napcat_webui_url: str = "http://127.0.0.1:6099/webui",
    qq_login_gateway: NapCatWebUIGateway | None = None,
    allow_user_writes: bool = False,
    followup_answer: Callable | None = None,
    preference_requested: Callable | None = None,
    preference_editor: Callable | None = None,
    summarize_now: Callable[[], Awaitable[list[int]]] | None = None,
) -> FastAPI:
    app = FastAPI(title="QQ Group Summary", version="0.1.0", lifespan=lifespan)

    @app.middleware("http")
    async def prevent_stale_web_ui(request: Request, call_next):
        response = await call_next(request)
        if request.url.path == "/ui" or request.url.path.startswith("/ui/assets/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    if web_directory is not None:
        app.mount("/ui/assets", StaticFiles(directory=web_directory / "assets"), name="ui-assets")

        @app.get("/", include_in_schema=False)
        def root() -> RedirectResponse:
            return RedirectResponse("/ui")

        @app.get("/ui", include_in_schema=False)
        def web_ui() -> FileResponse:
            return FileResponse(web_directory / "index.html")

        @app.get("/ui/privacy", include_in_schema=False)
        def privacy_notice() -> FileResponse:
            return FileResponse(web_directory / "privacy.html")

    @app.get("/health/live")
    def live() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/health/ready")
    def ready() -> dict[str, str]:
        if not database.is_writable() or not scheduler_running():
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="service not ready")
        return {"status": "ready"}

    @app.get("/api/v1/dashboard")
    def dashboard() -> dict[str, object]:
        return database.dashboard_snapshot()

    @app.get("/api/v1/summaries")
    def summaries(
        group_id: str | None = None,
        limit: int = 50, compact: bool = False, before_id: int | None = None,
        summary_mode: SummaryMode | None = None, is_read: bool | None = None,
    ) -> dict[str, object]:
        result = {"items": database.summary_feed(
            group_type=None, qq_group_id=group_id, summary_mode=summary_mode, is_read=is_read,
            limit=min(max(limit, 1), 200), compact=compact, before_id=before_id,
        )}

        if is_read is False:
            result["generation_errors"] = database.pending_generation_errors(group_id)
        return result

    @app.get("/api/v1/groups/{group_id}/preference")
    def group_preference(group_id: str):
        try:
            return database.preference(group_id)
        except UnknownGroupError as exc:
            raise HTTPException(404,"Group not found") from exc

    @app.post("/api/v1/groups/{group_id}/preference")
    async def edit_preference(group_id: str, body: PreferenceMessage):
        if not allow_user_writes:
            raise HTTPException(403)
        if not body.message.strip():
            raise HTTPException(400,"Enter a preference.")
        previous = group_preference(group_id)
        conflict = "This preference was updated elsewhere. Review it and send your message again."
        if previous["revision"] != body.revision:
            raise HTTPException(409,conflict)
        if not preference_editor:
            raise HTTPException(503,"Preference editor unavailable.")
        try:
            preference = await preference_editor(previous,body.message.strip())
        except Exception as exc:
            raise HTTPException(503,"Could not update the preference. Try again.") from exc
        if not database.save_preference(group_id,body.revision,preference):
            raise HTTPException(409,conflict)
        return preference.model_dump() | {"revision":body.revision+1}

    @app.get("/api/v1/summaries/groups")
    def reading_groups():
        return {"items": database.reading_groups()}

    @app.put("/api/v1/summaries/{summary_id}/read")
    def mark_read(summary_id: int, expected_count: int | None = None):
        if not allow_user_writes:
            raise HTTPException(403)
        if not database.mark_summary_read(summary_id, expected_count):
            if expected_count is not None and database.summary_detail(summary_id):
                raise HTTPException(409, "Topic updated while opening; reopen to read the latest version.")
            raise HTTPException(404, "Summary not found")
        return {"read": True}

    @app.get("/api/v1/summaries/{summary_id}")
    def summary_detail(summary_id: int, sources: bool = False, navigation: bool = False,
                       group_id: str | None = None, summary_mode: SummaryMode | None = None) -> dict[str, object]:
        item = database.summary_detail(summary_id, sources=sources)
        if item is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="summary not found")
        if navigation:
            item["reading_order"] = database.reading_order(group_id, summary_mode)
        return item

    @app.get("/api/v1/summaries/{summary_id}/messages/{message_id}/images/{index}")
    async def original_image(summary_id: int, message_id: int, index: int):
        source = database.summary_image(summary_id, message_id, index)
        if source is None:
            raise HTTPException(404, "Image not found in this summary")
        if qq_media is None:
            raise HTTPException(503, "QQ image service is unavailable")
        return await qq_media.original(source, index)

    @app.post("/api/v1/summaries/{summary_id}/conversation")
    async def ask_summary(summary_id: int, body: FollowupMessage):
        if not allow_user_writes:
            raise HTTPException(403)
        question = body.question.strip()
        if not question:
            raise HTTPException(400,"Enter a question.")
        detail = summary_detail(summary_id,sources=True)
        selection = body.selection.model_dump() if body.selection else None
        history = detail["conversation"]
        for turn in history:
            if turn["request_id"] == body.request_id:
                if turn["question"] != question or turn["selection"] != selection:
                    raise HTTPException(409,"Request already used")
                return turn
        if len(history) != body.previous_turn:
            raise HTTPException(409,"Conversation changed")
        excerpt = None
        if isinstance(body.selection, MessageSelection):
            ref = body.selection
            message = next((m for m in detail["messages"] if m["id"] == ref.id), None)
            if not message or not (ref.start < ref.end <= len(message["text"]) and ref.end-ref.start <= 1200):
                raise HTTPException(422, "The selected message is unavailable. Select it again.")
            excerpt = {**selection, "text": message["text"][ref.start:ref.end], "sender": message["sender_name"]}
        elif selection:
            excerpt = selection
        detail["selected_passage"] = excerpt
        current = group_preference(detail["qq_group_id"])
        detail["group_preference"] = current
        if followup_answer is None:
            raise HTTPException(503,"Summary assistant unavailable")
        try:
            change = None
            if preference_requested and await preference_requested(question):
                message = question
                if excerpt:
                    message = json.dumps({"request": question, "quoted_material": excerpt["text"]}, ensure_ascii=False)
                pref = await preference_editor(current, message)
                change = (current["revision"], pref)
                answer = {"answer": pref.instructions, "basis": "preference", "citations": []}
            else:
                answer = await followup_answer(detail,question)
        except Exception as exc:
            raise HTTPException(503,"Could not generate a verified answer. Please retry.") from exc
        try:
            turn = database.save_followup(summary_id,body.request_id,body.previous_turn,question,answer,selection,change)
        except ConcurrentSummaryError as exc:
            raise HTTPException(409,"Conversation changed") from exc
        if turn is None:
            raise HTTPException(404,"Summary not found")
        return turn

    @app.delete("/api/v1/summaries")
    def clear_summary_archive() -> dict[str, object]:
        if not allow_user_writes:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Clearing summaries requires localhost access")
        return {"status": "cleared", "archived": database.archive_summary_feed()}

    @app.post("/api/v1/summaries/run")
    async def run_summaries() -> dict[str, object]:
        if not allow_user_writes:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Immediate summaries require localhost access")
        if summarize_now is None:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Summary service is unavailable")
        try:
            batch_ids = await summarize_now()
        except LocalModelUnavailable as exc:
            raise HTTPException(503, f"{exc} Pending messages will be retried automatically.") from exc
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Summary generation failed. Messages remain pending and can be retried.",
            ) from exc
        return {"status": "completed", "created": len(batch_ids)}

    @app.get("/api/v1/messages")
    def messages(group_id: str | None = None, q: str | None = None, limit: int = 100, offset: int = 0) -> dict[str, object]:
        items, total = database.message_feed(
            qq_group_id=group_id, query=q, limit=min(max(limit, 1), 200), offset=max(offset, 0)
        )
        return {"items": items, "total": total, "offset": max(offset, 0)}

    @app.get("/api/v1/messages/groups")
    def message_groups(q: str | None = None) -> dict[str, object]:
        return {"items": database.message_groups(query=q)}

    @app.get("/api/v1/subscription/unsubscribe", response_class=HTMLResponse)
    def unsubscribe_page(token: str) -> HTMLResponse:
        safe_token = html.escape(token, quote=True)
        page = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Unsubscribe · QQ Group Summary</title>
<style>body{{margin:0;background:#edf2f4;color:#102c4c;font:16px/1.6 system-ui,sans-serif}}main{{max-width:560px;margin:12vh auto;padding:42px;background:#fff;border:1px solid #b9c8d1;box-shadow:12px 12px 0 #dce6eb}}h1{{font-size:36px;line-height:1.1}}button{{padding:13px 18px;border:0;background:#9b3a36;color:#fff;font-weight:700;cursor:pointer}}a{{color:#1769d2}}</style></head><body><main><p>QQ GROUP SUMMARY</p><h1>Stop daily summary emails?</h1><p>This will disable future digest emails for the subscribed address. It will not delete saved QQ messages or summaries.</p><form method="post" action="/api/v1/subscription/unsubscribe?token={safe_token}"><button type="submit">Unsubscribe</button></form><p><a href="/ui">Return to summaries</a></p></main></body></html>"""
        return HTMLResponse(page, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})

    @app.post("/api/v1/subscription/unsubscribe", response_class=HTMLResponse)
    def unsubscribe_with_token(token: str) -> HTMLResponse:
        changed = database.unsubscribe_email(token=token)
        if changed:
            title = "You have been unsubscribed"
            detail = "No more QQ group summary emails will be sent."
            response_status = status.HTTP_200_OK
        else:
            title = "This unsubscribe link is no longer valid"
            detail = "The subscription may already be inactive or replaced by a newer subscription."
            response_status = status.HTTP_400_BAD_REQUEST
        page = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{title} · QQ Group Summary</title>
<style>body{{margin:0;background:#edf2f4;color:#102c4c;font:16px/1.6 system-ui,sans-serif}}main{{max-width:560px;margin:12vh auto;padding:42px;background:#fff;border:1px solid #b9c8d1;box-shadow:12px 12px 0 #dce6eb}}h1{{font-size:36px;line-height:1.1}}a{{color:#1769d2}}</style></head><body><main><p>QQ GROUP SUMMARY</p><h1>{title}</h1><p>{detail}</p><p><a href="/ui">Return to summaries</a></p></main></body></html>"""
        return HTMLResponse(page, status_code=response_status, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})

    @app.get("/api/v1/qq/status")
    def qq_status() -> dict[str, object]:
        value = database.get_setting("qq_connection_status")
        status_data = json.loads(value) if value else {"connected": False, "qq_id": "", "nickname": "", "platform": "onebot"}
        return status_data

    @app.get("/api/v1/qq/login")
    def qq_login() -> dict[str, object]:
        if qq_login_gateway is None or not qq_login_gateway.configured:
            return {
                "available": False, "logged_in": False, "offline": True,
                "qr_code": "", "error": "QQ login is not configured on this server",
            }
        try:
            return qq_login_gateway.snapshot()
        except QQLoginUnavailable as exc:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc

    @app.post("/api/v1/qq/login/refresh")
    def refresh_qq_login() -> dict[str, object]:
        if not allow_user_writes:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="QQ login requires localhost access")
        if qq_login_gateway is None or not qq_login_gateway.configured:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="QQ login is not configured")
        try:
            return qq_login_gateway.refresh_qr_code()
        except QQLoginUnavailable as exc:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc

    @app.get("/api/v1/qq/groups")
    def qq_groups() -> dict[str, object]:
        return {"items": database.available_groups()}

    @app.put("/api/v1/qq/groups")
    def update_qq_groups(payload: GroupSelectionsPayload) -> dict[str, object]:
        if not allow_user_writes:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Group changes require localhost access")
        try:
            database.replace_group_subscriptions(
                [(item.qq_group_id, item.summary_mode) for item in payload.groups]
            )
        except (UnknownGroupError, ValueError) as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
        return {"status": "saved", "selected": len(payload.groups)}

    @app.post("/api/v1/bridge/status")
    def update_qq_status(payload: QQStatusPayload, authorization: str | None = Header(default=None)) -> dict[str, str]:
        expected = f"Bearer {ingest_token}"
        if authorization is None or not secrets.compare_digest(authorization, expected):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid token")
        data = payload.model_dump() | {"updated_at": datetime.now().astimezone().isoformat()}
        database.set_setting("qq_connection_status", json.dumps(data, ensure_ascii=False))
        return {"status": "saved"}

    @app.post("/api/v1/bridge/groups")
    def update_group_catalog(
        payload: BridgeGroupsPayload, authorization: str | None = Header(default=None)
    ) -> dict[str, object]:
        expected = f"Bearer {ingest_token}"
        if authorization is None or not secrets.compare_digest(authorization, expected):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid token")
        database.sync_available_groups([item.model_dump() for item in payload.groups])
        return {"status": "saved", "groups": len(payload.groups)}

    @app.post("/api/v1/bridge/activity")
    def update_group_activity(
        payload: GroupActivityPayload, authorization: str | None = Header(default=None)
    ) -> dict[str, object]:
        expected = f"Bearer {ingest_token}"
        if authorization is None or not secrets.compare_digest(authorization, expected):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid token")
        selected = database.record_group_activity(
            payload.qq_group_id, payload.name, payload.occurred_at
        )
        return {"status": "saved", "selected": selected}

    @app.post("/api/v1/messages")
    def receive_message(payload: MessagePayload, authorization: str | None = Header(default=None)) -> dict[str, object]:
        expected = f"Bearer {ingest_token}"
        if authorization is None or not secrets.compare_digest(authorization, expected):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid token")
        message = IncomingMessage(
            qq_message_id=payload.qq_message_id,
            qq_group_id=payload.qq_group_id,
            sender_id=payload.sender_id,
            sender_name=payload.sender_name,
            sent_at=payload.sent_at,
            received_at=payload.received_at or datetime.now().astimezone(),
            segments=tuple(MessageSegment(item.type, item.data) for item in payload.segments),
        )
        try:
            result = ingestion.ingest(message)
        except UnknownGroupError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="group not configured") from exc
        except sqlite3.OperationalError as exc:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="database temporarily unavailable") from exc
        return {
            "status": "duplicate" if result.duplicate else "stored",
            "message_id": result.message_id,
            "is_noise": result.is_noise,
        }

    return app
