import logging
from contextlib import asynccontextmanager

from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from fastapi import FastAPI
from fastapi.responses import JSONResponse

from app import webhook
from app.bot.runner import BotRuntime
from app.config import get_settings
from app.jobs import JobStore
from app.limiter import RateLimiter
from app.routes import router as send_router
from app.routes_kb import router as kb_router
from app.sender import Sender
from app.storage.kb import KnowledgeBase
from app.targets import TargetRegistry
from app.worker import DeliveryQueue

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s"
)
log = logging.getLogger("tg-bot-mirror")


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    app.state.settings = settings

    bot = Bot(
        token=settings.tg_bot_token,
        default=DefaultBotProperties(parse_mode=None),
    )
    kb: KnowledgeBase | None = None
    try:
        me = await bot.get_me()
        log.info("bot @%s (id=%s) ready", me.username, me.id)

        registry = TargetRegistry(settings.chats_file, settings.allowed_user_ids)
        if registry.issues:
            log.warning(
                "%d problem(s) in %s - see GET /targets",
                len(registry.issues),
                settings.chats_file,
            )
        kb = KnowledgeBase(settings.storage_root)
        await kb.open()

        app.state.bot = bot
        app.state.registry = registry
        app.state.kb = kb
        app.state.jobs = JobStore(settings.job_ttl_seconds)
        app.state.limiter = RateLimiter(
            settings.global_rate_per_sec, settings.per_chat_per_minute
        )
        app.state.queue = DeliveryQueue(
            sender=Sender(bot, app.state.limiter, settings),
            jobs=app.state.jobs,
            workers=settings.workers,
        )
        await app.state.queue.start()

        # Inbound half: polling task or a registered webhook feeding the same bot.
        runtime = BotRuntime(bot, kb, registry, settings)
        app.state.runtime = runtime
        await runtime.start()
    except Exception:
        # Startup failed: release what was already opened, otherwise the real
        # traceback drowns in "Unclosed client session" noise.
        if kb is not None:
            await kb.close()
        queue = getattr(app.state, "queue", None)
        if queue is not None:
            await queue.stop()
        await bot.session.close()
        raise

    try:
        yield
    finally:
        await runtime.stop()
        await app.state.queue.stop()
        await kb.close()
        await bot.session.close()  # closes the HTTP session, not the bot itself
        log.info("shut down")


app = FastAPI(
    title="tg-bot-mirror",
    description=(
        "HTTP relay plus knowledge base: JSON in, Telegram messages out to many"
        " chats; /save in chat, notes out over HTTP."
    ),
    version="0.2.0",
    lifespan=lifespan,
)
app.include_router(send_router)
app.include_router(kb_router)
# Registered only in webhook mode: the endpoint accepts updates, and an
# unprotected one would let anyone forge a message from an allowed user.
if get_settings().tg_mode == "webhook":
    webhook.register(app, get_settings())


@app.get("/healthz", include_in_schema=False)
async def healthz() -> JSONResponse:
    settings = app.state.settings
    return JSONResponse(
        {
            "status": "ok",
            "mode": settings.tg_mode,
            "queue_depth": app.state.queue.depth,
            "users": len(app.state.registry.allowed_user_ids),
        }
    )
