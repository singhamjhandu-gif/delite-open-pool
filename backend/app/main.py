import asyncio
import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from . import jobs, rate_card
from .config import DB_NAME, Settings
from .db import connect, ensure_indexes
from .notifications import Notifier
from .routes import admin, admin_jobs, bridge, partner
from .security import hash_secret
from .sheet_bridge import SheetBridge
from .storage import LocalDiskStorage

log = logging.getLogger("delite")


async def bootstrap(app: FastAPI) -> None:
    settings, db = app.state.settings, app.state.db
    await ensure_indexes(db)
    await rate_card.ensure_default(db)
    await jobs.migrate_legacy(db)
    if settings.admin_username and len(settings.admin_password) >= 10:
        await db.admins.update_one(
            {"_id": settings.admin_username},
            {"$set": {"password_hash": hash_secret(settings.admin_password)}},
            upsert=True,
        )
    elif settings.admin_password:
        log.warning("Admin not created: set ADMIN_USERNAME and an ADMIN_PASSWORD of 10+ characters.")


async def seed_demo(app: FastAPI) -> None:
    """SEED_DEMO=1 fills the in-memory database for previews. Ignored for real databases."""
    settings = app.state.settings
    if os.getenv("SEED_DEMO") != "1" or not settings.mongo_uri.startswith("mongomock://") or settings.sheet_bridge_url:
        return
    from seed import demo_pin, seed

    pin = demo_pin()
    await seed(app.state.db, pin)
    print(f"\n  DEMO partner logins 0000000001 / 0000000002, PIN {pin}\n", flush=True)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        try:
            await bootstrap(app)
            await seed_demo(app)
        except Exception as error:  # keep /health up so the outage is visible
            log.error("database bootstrap failed: %s", type(error).__name__)
        sweeper = asyncio.create_task(jobs.sweep_forever(app.state))
        try:
            yield
        finally:
            sweeper.cancel()

    app = FastAPI(title="Delite Partner API", lifespan=lifespan)
    app.state.settings = settings
    app.state.client, app.state.db = connect(settings.mongo_uri)
    app.state.bridge = SheetBridge(settings.sheet_bridge_url, settings.bridge_secret)
    app.state.storage = LocalDiskStorage(settings.upload_dir)
    app.state.notifier = Notifier(settings.alert_webhook_url)
    for module in (partner, admin, admin_jobs, bridge):
        app.include_router(module.router)

    memory = settings.mongo_uri.startswith("mongomock://")

    @app.get("/health")
    async def health():
        try:
            if not memory:
                await app.state.db.command("ping")
            ok = True
        except Exception:
            ok = False
        body = {
            "status": "ok" if ok else "degraded",
            "db": {"connected": ok, "name": DB_NAME, "mode": "memory" if memory else "mongodb"},
            "sheet_bridge": "mock" if app.state.bridge.mock else "configured",
        }
        return JSONResponse(body, status_code=200 if ok else 503)

    return app
