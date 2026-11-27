from __future__ import annotations

import asyncio
import hashlib
from dataclasses import dataclass
from datetime import datetime, timezone

from app.config import AppConfig
from app.digest.renderer import render_digest
from app.mail.sender import MailSender
from app.storage.database import Database
from app.subscription import add_unsubscribe_footer, build_unsubscribe_url
from app.summarizer.service import SummaryService


@dataclass(frozen=True, slots=True)
class DeliveryResult:
    sent: bool
    delivery_id: int | None
    reason: str


class DigestService:
    def __init__(
        self, database: Database, config: AppConfig, summarizer: SummaryService,
        mailer: MailSender, *, public_base_url: str = "http://127.0.0.1:8765",
    ):
        self.database = database
        self.config = config
        self.summarizer = summarizer
        self.mailer = mailer
        self.public_base_url = public_base_url

    async def deliver(self, *, now: datetime | None = None) -> DeliveryResult:
        now = now or datetime.now(timezone.utc)
        subscription = self.database.email_subscription()
        if not subscription["active"] or not subscription["email"]:
            return DeliveryResult(False, None, "not_subscribed")
        await self.summarizer.summarize_due_groups(now=now, force=True)
        batches, notifications = self.database.pending_digest()
        rendered = render_digest(batches, notifications)
        if not rendered.has_content:
            return DeliveryResult(False, None, "no_content")
        window_end = now.astimezone(timezone.utc).isoformat()
        window_start = self.database.get_setting("last_successful_delivery_at")
        local_date = now.astimezone(self.config.tzinfo).date().isoformat()
        subject = f"QQ 消息日报 {local_date}"
        delivery_key = hashlib.sha256(f"{window_start}|{window_end}".encode()).hexdigest()[:24]
        delivery_id = self.database.create_delivery(
            delivery_key=delivery_key, window_start=window_start, window_end=window_end, subject=subject
        )
        try:
            recipient = str(subscription["email"])
            unsubscribe_token = str(subscription["unsubscribe_token"])
            if not unsubscribe_token:
                raise RuntimeError("active email subscription has no unsubscribe token")
            unsubscribe_url = build_unsubscribe_url(self.public_base_url, unsubscribe_token)
            message_text, message_html = add_unsubscribe_footer(
                rendered.text, rendered.html, unsubscribe_url
            )
            await asyncio.to_thread(
                self.mailer.send, subject=subject, text=message_text, html=message_html,
                delivery_key=delivery_key, to_address=recipient,
            )
        except Exception as exc:
            self.database.fail_delivery(delivery_id, f"{type(exc).__name__}: {exc}")
            raise
        self.database.complete_delivery(
            delivery_id,
            window_end=window_end,
            batch_ids=[row["id"] for row in batches],
            notification_ids=[row["id"] for row in notifications],
        )
        return DeliveryResult(True, delivery_id, "sent")
