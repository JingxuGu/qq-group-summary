from __future__ import annotations

import os
import secrets

from dataclasses import dataclass
from contextlib import asynccontextmanager
from pathlib import Path

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from fastapi import FastAPI, Request, Response

from app.api import create_app
from app.config import AppConfig, load_config
from app.ingestion.service import IngestionService
from app.jobs.scheduler import build_scheduler
from app.llm.failover import FailoverLLM
from app.llm.provider import provider_from_config
from app.qq_login import NapCatWebUIGateway
from app.storage.database import Database
from app.qq_media import QQMedia
from app.summarizer.conversation import answer_followup, requests_preference
from app.summarizer.service import SummaryService


@dataclass(slots=True)
class Runtime:
    config: AppConfig
    database: Database
    summarizer: SummaryService
    scheduler: AsyncIOScheduler
    app: FastAPI


def build_runtime(config_path: str | Path = "config.yaml") -> Runtime:
    config = load_config(config_path)
    database = Database(config.database)
    database.migrate()
    database.set_setting("raw_message_retention_days", str(config.raw_message_retention_days))
    primary = provider_from_config(config.primary_llm, config.api_key_for(config.primary_llm))
    fallback = None
    fallback_retries = 0
    if config.fallback_llm:
        fallback = provider_from_config(config.fallback_llm, config.api_key_for(config.fallback_llm))
        fallback_retries = config.fallback_llm.retries
    llm = FailoverLLM(
        primary,
        primary_retries=config.primary_llm.retries,
        fallback=fallback,
        fallback_retries=fallback_retries,
        retry_delay=1.0,
    )
    root = Path(config_path).resolve().parent
    code_root = Path(__file__).resolve().parents[1]
    prompt_directory = root / "prompts"
    if not prompt_directory.exists():
        prompt_directory = code_root / "prompts"
    account_root = os.environ.get("FOLIO_ACCOUNTS_DIR")
    summary_llm = llm
    router_llm = None
    if account_root:
        from app.accounts import Accounts
        from app.account_models import PersonalLLM

        accounts = Accounts(Path(account_root))
        uid = int(os.environ["FOLIO_ACCOUNT_ID"])
        llm = PersonalLLM(accounts, uid)
        summary_llm = PersonalLLM(accounts, uid, summary_fallback=True)
        router_llm = PersonalLLM(accounts, uid, local_only=True)
    media = QQMedia(config.env)
    summarizer = SummaryService(database, config, summary_llm, prompt_directory, router_llm=router_llm, media=media)
    scheduler = build_scheduler(config, database, summarizer)
    ingestion = IngestionService(database)
    qq_login_gateway = NapCatWebUIGateway(
        config.napcat_webui_url, config.napcat_webui_token
    ) if config.napcat_webui_token else None

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        if not scheduler.running:
            scheduler.start()
        try:
            yield
        finally:
            if scheduler.running:
                scheduler.shutdown(wait=False)

    app = create_app(
        database=database,
        ingestion=ingestion,
        ingest_token=config.ingest_token,
        scheduler_running=lambda: scheduler.running,
        lifespan=lifespan,
        web_directory=code_root / "web",
        qq_media=media,
        napcat_webui_url=config.napcat_webui_url,
        qq_login_gateway=qq_login_gateway,
        allow_user_writes=config.host in {"127.0.0.1", "::1", "localhost"},
        followup_answer=lambda detail,question: answer_followup(llm,detail,question),
        preference_editor=summarizer.edit_preference,
        preference_requested=lambda question: requests_preference(summarizer.router.llm, question),
        summarize_now=lambda: summarizer.summarize_due_groups(force=True),
    )
    if account_root:
        gate_dir = Path(account_root) if os.environ["FOLIO_ACCOUNT_ID"] == "1" else root
        gate = (gate_dir / "backend.key").read_bytes().strip()
        if not gate:
            raise RuntimeError("Missing internal portal credential")

        @app.middleware("http")
        async def private_backend(request: Request, call_next):
            path = request.url.path
            bridge_write = request.method == "POST" and path in {
                "/api/v1/messages", "/api/v1/bridge/status", "/api/v1/bridge/groups", "/api/v1/bridge/activity",
            }
            if not bridge_write and path not in {"/health/ready", "/health/live"}:
                if not secrets.compare_digest(gate, request.headers.get("X-Folio-Backend", "").encode()):
                    return Response(status_code=403)
            return await call_next(request)
    runtime = Runtime(config, database, summarizer, scheduler, app)
    app.state.runtime = runtime
    return runtime
