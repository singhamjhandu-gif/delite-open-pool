"""Job lifecycle rules shared by the partner, admin and bridge routes.

OPEN -> CLAIMED -> PICKED_UP -> IN_PROGRESS -> SUBMITTED -> CLEARED_FOR_PAYOUT
Also OPEN -> CANCELLED, CLAIMED -> OPEN (release), and FALLBACK (sheet bridge only).

Every transition is a conditional update on the current status, so an illegal or
repeated request matches nothing.
"""
import asyncio
import logging
from datetime import datetime, timedelta

from fastapi import HTTPException
from pymongo import ReturnDocument

from . import rate_card
from .timeutil import aware, utcnow

log = logging.getLogger("delite.jobs")

ACTIVE = ["CLAIMED", "PICKED_UP", "IN_PROGRESS"]
AFTER_CLAIM = [*ACTIVE, "SUBMITTED", "CLEARED_FOR_PAYOUT"]
PROOF_SLOTS = ("new_battery_sn", "old_battery_sn", "vehicle_plate", "payment_proof")
NO_OLD_BATTERY_REASONS = ("customer_kept", "no_old_battery_present", "other")
SHEET_JOB_TYPES = {"2W": "2W_SWAP", "4W": "4W_SWAP"}
SWEEP_SECONDS = 30


def scrap_settled(job: dict) -> bool:
    return job.get("scrap_received") is True or job.get("no_old_battery") is True


def kit_settled(job: dict) -> bool:
    return job.get("kit_returned") is True or bool(job.get("kit_transferred_to_job_id"))


def unreturned_query(tech_id: str) -> dict:
    """SUBMITTED jobs where the store is still owed scrap or a tool kit."""
    return {
        "tech_id": tech_id, "status": "SUBMITTED",
        "$or": [
            {"scrap_received": {"$ne": True}, "no_old_battery": {"$ne": True}},
            {"kit_returned": {"$ne": True}, "kit_transferred_to_job_id": None},
        ],
    }


async def unreturned_jobs(db, tech_id: str) -> list[dict]:
    return await db.jobs.find(unreturned_query(tech_id)).sort("submitted_at", 1).to_list(None)


async def audit(db, action: str, job_ref: str | None, admin: str, **details) -> None:
    await db.events.insert_one(
        {"type": "audit", "action": action, "job_ref": job_ref, "admin_username": admin, "at": utcnow(), **details}
    )


async def illegal(db, job_id: str, action: str) -> HTTPException:
    """The error for a transition that matched nothing."""
    job = await db.jobs.find_one({"_id": job_id})
    if not job:
        return HTTPException(404, "Job not found")
    return HTTPException(409, f"Cannot {action}: job is {job['status']}")


async def release(state, query: dict, reason: str) -> dict | None:
    """CLAIMED -> OPEN for one job matching `query`."""
    db = state.db
    job = await db.jobs.find_one({**query, "status": "CLAIMED"})
    if not job:
        return None
    changes = {"status": "OPEN", "released_at": utcnow(), "release_reason": reason}
    unset = {"tech_id": "", "claimed_at": "", "pickup_deadline": "", "sync_status": "", "sheet_name": ""}
    # The sheet still shows the old name; remember it so its echo is not read as an override.
    if job.get("sheet_name") and job.get("sync_status") != "mock":
        changes["stale_sheet_name"] = job["sheet_name"]
    released = await db.jobs.find_one_and_update(
        {**query, "_id": job["_id"], "status": "CLAIMED", "tech_id": job.get("tech_id")},
        {"$set": changes, "$unset": unset},
        return_document=ReturnDocument.AFTER,
    )
    if released:
        await db.events.insert_one(
            {"type": "release", "job_ref": job["_id"], "partner_id": job.get("tech_id"), "reason": reason, "at": utcnow()}
        )
        state.notifier.emit("job_opened", released)
    return released


async def release_overdue(state, now: datetime | None = None) -> int:
    now = now or utcnow()
    overdue = await state.db.jobs.find({"status": "CLAIMED", "pickup_deadline": {"$lt": now}}).to_list(None)
    count = 0
    for job in overdue:
        if await release(state, {"_id": job["_id"], "pickup_deadline": {"$lt": now}}, "pickup_timeout"):
            count += 1
    return count


async def sweep_forever(state) -> None:
    while True:
        await asyncio.sleep(SWEEP_SECONDS)
        try:
            await release_overdue(state)
        except Exception as error:
            log.error("pickup timeout sweep failed: %s", type(error).__name__)


def sla_hit(job: dict, arrived_at: datetime) -> bool:
    snapshot = job["payout_snapshot"]
    started = job[snapshot["sla_clock_start"]]
    return (arrived_at - aware(started)).total_seconds() <= snapshot["sla_mins"] * 60


async def snapshot_for(db, job_type: str, distance_km: float, boost: int = 0) -> dict | None:
    return rate_card.calculate_payout(await rate_card.get_active(db), job_type, distance_km, utcnow(), boost)


async def migrate_legacy(db) -> None:
    """Bring Loop 1 OPEN/CLAIMED records up to v1. DONE records are history and stay as they are."""
    card = await rate_card.get_active(db)
    now = utcnow()
    query = {"status": {"$in": ["OPEN", "CLAIMED"]}, "payout_snapshot": None}
    for job in await db.jobs.find(query).to_list(None):
        job_type = job.get("job_type") or SHEET_JOB_TYPES.get(job.get("vehicle_class"))
        snapshot = rate_card.calculate_payout(card, job_type, job["distance_km"], now)
        if not snapshot:
            continue
        changes = {"job_type": job_type, "payout_snapshot": snapshot, "source": job.get("source", "sheet")}
        if job["status"] == "CLAIMED":
            minutes = card["global_rules"]["pickup_timeout_mins"]
            changes |= {"tech_id": job.get("claimed_by"), "pickup_deadline": now + timedelta(minutes=minutes)}
        await db.jobs.update_one({"_id": job["_id"]}, {"$set": changes, "$unset": {"claimed_by": "", "payout": ""}})
