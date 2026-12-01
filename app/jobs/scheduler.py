from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from app.config import AppConfig
from app.storage.database import Database
from app.summarizer.service import SummaryService


logger = logging.getLogger(__name__)


def build_scheduler(
    config: AppConfig, database: Database, summarizer: SummaryService
) -> AsyncIOScheduler:
    scheduler = AsyncIOScheduler(timezone=config.tzinfo)

    async def summarize_job() -> None:
        try:
            await summarizer.summarize_due_groups()
        except Exception:
            logger.exception("阶段摘要任务失败，消息仍保持 pending")

    def cleanup_job() -> None:
        before = datetime.now(timezone.utc) - timedelta(days=config.raw_message_retention_days)
        try:
            deleted = database.cleanup_summarized_messages(before=before)
            logger.info("原始消息清理完成 deleted=%s", deleted)
        except Exception:
            logger.exception("原始消息清理失败")

    scheduler.add_job(
        summarize_job, IntervalTrigger(minutes=1), id="summarize", max_instances=1, coalesce=True
    )
    scheduler.add_job(
        cleanup_job,
        CronTrigger(hour=3, minute=15, timezone=config.tzinfo),
        id="cleanup",
        max_instances=1,
        coalesce=True,
    )
    return scheduler
