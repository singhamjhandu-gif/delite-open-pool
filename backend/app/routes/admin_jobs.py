"""Admin, hub, CS and accounts actions on jobs, rate cards and payouts. One shared admin role."""
import mimetypes
import secrets
import uuid
from datetime import datetime, time, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from .. import jobs, rate_card
from ..security import current_admin
from ..timeutil import IST, aware, utcnow

router = APIRouter(prefix="/api/admin", tags=["admin-jobs"], dependencies=[Depends(current_admin)])


class NewJob(BaseModel):
    job_ref: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,64}$")
    station: str = Field(min_length=1, max_length=32)
    area: str = Field(min_length=1, max_length=80)
    distance_km: float = Field(ge=0, le=500)
    job_type: str = Field(min_length=1, max_length=32)
    battery_class: str | None = Field(default=None, max_length=32)
    battery_weight_kg: float | None = Field(default=None, ge=0, le=200)
    battery_model: str | None = Field(default=None, max_length=80)
    customer_name: str = Field(min_length=1, max_length=80)
    customer_phone: str = Field(pattern=r"^\+?\d{10,13}$")
    maps_url: str = Field(pattern=r"^https://", max_length=500)
    manual_boost_inr: int = Field(default=0, ge=0, le=5000)


class Boost(BaseModel):
    manual_boost_inr: int = Field(ge=0, le=5000)


class DropAndSwap(BaseModel):
    previous_job_id: str
    scrap_received: bool = False
    kit_action: Literal["carry_over", "returned"] = "carry_over"


class Pickup(BaseModel):
    battery_serial_out: str | None = Field(default=None, max_length=64)
    kit_id_out: str | None = Field(default=None, max_length=64)
    drop_and_swap: DropAndSwap | None = None


class Reason(BaseModel):
    reason: str = Field(min_length=3, max_length=300)


class VerifyReturn(BaseModel):
    """Each desk sends what it has checked; the job clears once all three are true."""
    scrap_received: bool | None = None
    scrap_condition_note: str | None = Field(default=None, max_length=300)
    kit_returned: bool | None = None
    payment_verified_in_bank: bool | None = None
    bank_utr_note: str | None = Field(default=None, max_length=100)
    admin_adjustment_inr: int | None = Field(default=None, ge=-100000, le=100000)
    adjustment_reason: str | None = Field(default=None, max_length=300)


class PaidOut(BaseModel):
    paid_out: bool


class PublishCard(rate_card.CardBody):
    base_version: str


class Toggles(BaseModel):
    rain_mode_on: bool | None = None
    peak_mode_minutes: int | None = Field(default=None, ge=0, le=720)


def _plain(value):
    if isinstance(value, datetime):
        return aware(value).isoformat()
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_plain(v) for v in value]
    return value


def admin_view(job: dict, partners: dict) -> dict:
    view = {k: v for k, v in job.items() if k not in ("_id", "proofs")}
    view["id"] = job["_id"]
    view["tech_name"] = partners.get(job.get("tech_id"), {}).get("name")
    view["proofs"] = {slot: {"status": p["status"], "uploaded_at": p["uploaded_at"]} for slot, p in job.get("proofs", {}).items()}
    return _plain(view)


def swap_card(previous: dict) -> dict:
    return {
        "previous_job_id": previous["_id"], "ticket_id": previous.get("ticket_id"),
        "no_old_battery": previous.get("no_old_battery", False),
        "no_old_battery_reason": previous.get("no_old_battery_reason"),
        "has_old_battery_photo": "old_battery_sn" in previous.get("proofs", {}),
        "kit_id_out": previous.get("kit_id_out"),
        "scrap_received": previous.get("scrap_received", False),
    }


async def _partners(db) -> dict:
    return {p["_id"]: p for p in await db.partners.find({}).to_list(None)}


async def _transition(db, job_id: str, from_status: str, update: dict, action: str) -> dict:
    job = await db.jobs.find_one_and_update(
        {"_id": job_id, "status": from_status}, update, return_document=ReturnDocument.AFTER
    )
    if not job:
        raise await jobs.illegal(db, job_id, action)
    return job


@router.get("/jobs")
async def list_jobs(request: Request):
    state = request.app.state
    await jobs.release_overdue(state)
    db = state.db
    found = await db.jobs.find({}).sort("opened_at", -1).limit(200).to_list(200)
    partners = await _partners(db)
    views = []
    for job in found:
        view = admin_view(job, partners)
        if job["status"] == "CLAIMED":
            previous = await jobs.unreturned_jobs(db, job["tech_id"])
            view["drop_and_swap"] = swap_card(previous[0]) if previous else None
        views.append(view)
    return {"jobs": views}


@router.post("/jobs", status_code=201)
async def create_job(body: NewJob, request: Request, admin: str = Depends(current_admin)):
    state = request.app.state
    snapshot = await jobs.snapshot_for(state.db, body.job_type, body.distance_km, body.manual_boost_inr)
    if not snapshot:
        raise HTTPException(400, "The active rate card has no such job type")
    job = body.model_dump(exclude={"job_ref", "manual_boost_inr"})
    job |= {
        "_id": body.job_ref or f"JOB-{uuid.uuid4().hex[:8].upper()}",
        "station": body.station.strip().upper(), "vehicle_class": body.job_type.split("_")[0],
        "status": "OPEN", "source": "admin", "opened_at": utcnow(), "created_by": admin, "payout_snapshot": snapshot,
    }
    try:
        await state.db.jobs.insert_one(job)
    except DuplicateKeyError:
        raise HTTPException(409, "A job with this reference already exists")
    await jobs.audit(state.db, "create_job", job["_id"], admin)
    state.notifier.emit("job_opened", job)
    return admin_view(job, {})


@router.post("/jobs/{job_id}/boost")
async def boost(job_id: str, body: Boost, request: Request, admin: str = Depends(current_admin)):
    state = request.app.state
    job = await state.db.jobs.find_one({"_id": job_id, "status": "OPEN", "payout_snapshot": {"$ne": None}})
    if not job:
        raise await jobs.illegal(state.db, job_id, "boost")
    snapshot = rate_card.with_boost(job["payout_snapshot"], body.manual_boost_inr)
    job = await _transition(state.db, job_id, "OPEN", {"$set": {"payout_snapshot": snapshot}}, "boost")
    await jobs.audit(state.db, "boost", job_id, admin, manual_boost_inr=body.manual_boost_inr)
    state.notifier.emit("job_boosted", job)
    return admin_view(job, {})


@router.post("/jobs/{job_id}/cancel")
async def cancel(job_id: str, request: Request, admin: str = Depends(current_admin)):
    db = request.app.state.db
    changes = {"status": "CANCELLED", "cancelled_at": utcnow(), "cancelled_by": admin}
    job = await _transition(db, job_id, "OPEN", {"$set": changes}, "cancel")
    await jobs.audit(db, "cancel", job_id, admin)
    return admin_view(job, {})


@router.post("/jobs/{job_id}/release")
async def manual_release(job_id: str, request: Request, admin: str = Depends(current_admin)):
    state = request.app.state
    job = await jobs.release(state, {"_id": job_id}, "admin_release")
    if not job:
        raise await jobs.illegal(state.db, job_id, "release")
    await jobs.audit(state.db, "release", job_id, admin)
    return admin_view(job, {})


@router.post("/jobs/{job_id}/confirm-pickup")
async def confirm_pickup(job_id: str, body: Pickup, request: Request, admin: str = Depends(current_admin)):
    state = request.app.state
    db = state.db
    await jobs.release_overdue(state)
    job = await db.jobs.find_one({"_id": job_id, "status": "CLAIMED"})
    if not job:
        raise await jobs.illegal(db, job_id, "confirm pickup")

    pending = await jobs.unreturned_jobs(db, job["tech_id"])
    previous = pending[0] if pending else None
    swap = body.drop_and_swap
    kit_id = body.kit_id_out
    if previous:
        scrap_ok = swap and (swap.scrap_received or jobs.scrap_settled(previous))
        if not swap or swap.previous_job_id != previous["_id"] or not scrap_ok:
            raise HTTPException(409, {"code": "DROP_AND_SWAP", "message": "Complete the Drop-and-Swap checklist",
                                      "drop_and_swap": _plain(swap_card(previous))})
        if swap.kit_action == "carry_over" and not jobs.kit_settled(previous):
            kit_id = previous.get("kit_id_out")

    now = utcnow()
    changes = {
        "status": "PICKED_UP", "picked_up_at": now, "picked_up_by": admin,
        "battery_serial_out": body.battery_serial_out, "kit_id_out": kit_id,
        "start_job_otp": f"{secrets.randbelow(10**4):04d}", "otp_attempts": 0,
    }
    job = await _transition(db, job_id, "CLAIMED", {"$set": changes}, "confirm pickup")

    if previous:
        returned = {}
        if swap.scrap_received and not previous.get("no_old_battery"):
            returned |= {"scrap_received": True, "scrap_received_by": admin, "scrap_received_at": now}
        if not jobs.kit_settled(previous):
            if swap.kit_action == "carry_over":
                returned["kit_transferred_to_job_id"] = job_id
            else:
                returned |= {"kit_returned": True, "kit_returned_by": admin, "kit_returned_at": now}
        # Payment verification is deliberately untouched here.
        if returned:
            await db.jobs.update_one({"_id": previous["_id"], "status": "SUBMITTED"}, {"$set": returned})
            await jobs.audit(db, "drop_and_swap", previous["_id"], admin, next_job_id=job_id, **returned)
            await _try_clear(db, previous["_id"])
    await jobs.audit(db, "confirm_pickup", job_id, admin)
    return admin_view(job, await _partners(db))


@router.post("/jobs/{job_id}/override-otp")
async def override_otp(job_id: str, body: Reason, request: Request, admin: str = Depends(current_admin)):
    db = request.app.state.db
    reason = body.reason.strip()
    if len(reason) < 3:
        raise HTTPException(400, "A reason is required")
    job = await db.jobs.find_one({"_id": job_id, "status": "PICKED_UP"})
    if not job:
        raise await jobs.illegal(db, job_id, "override the OTP")
    now = utcnow()
    changes = {"status": "IN_PROGRESS", "arrived_at": now, "sla_hit": jobs.sla_hit(job, now),
               "otp_override_by": admin, "otp_override_reason": reason}
    job = await _transition(db, job_id, "PICKED_UP", {"$set": changes}, "override the OTP")
    await jobs.audit(db, "override_otp", job_id, admin, reason=reason)
    return admin_view(job, await _partners(db))


async def _try_clear(db, job_id: str) -> dict | None:
    """SUBMITTED -> CLEARED_FOR_PAYOUT, only if scrap, kit and bank payment are all confirmed."""
    job = await db.jobs.find_one({"_id": job_id, "status": "SUBMITTED"})
    if not job or not (jobs.scrap_settled(job) and jobs.kit_settled(job) and job.get("payment_verified_in_bank") is True):
        return None
    adjustment = job.get("admin_adjustment_inr")
    payout = rate_card.final_payable(job["payout_snapshot"], job.get("sla_hit"), adjustment or 0)
    changes = {"status": "CLEARED_FOR_PAYOUT", "cleared_at": utcnow(), "payout_breakdown": payout,
               "final_payable_inr": payout["final_payable_inr"], "paid_out": False}
    if job.get("no_old_battery") and not job.get("scrap_received"):
        changes["scrap_audit_note"] = f"No old battery: {job.get('no_old_battery_reason')}"
    return await db.jobs.find_one_and_update(
        {"_id": job_id, "status": "SUBMITTED", "payment_verified_in_bank": True, "admin_adjustment_inr": adjustment},
        {"$set": changes}, return_document=ReturnDocument.AFTER,
    )


@router.post("/jobs/{job_id}/verify-return")
async def verify_return(job_id: str, body: VerifyReturn, request: Request, admin: str = Depends(current_admin)):
    db = request.app.state.db
    job = await db.jobs.find_one({"_id": job_id, "status": "SUBMITTED"})
    if not job:
        raise await jobs.illegal(db, job_id, "verify the return")
    now = utcnow()
    sent = body.model_dump(exclude_none=True)
    changes = {}
    for flag in ("scrap_received", "kit_returned", "payment_verified_in_bank"):
        if flag in sent:
            changes |= {flag: sent[flag], f"{flag}_by": admin, f"{flag}_at": now}
    for note in ("scrap_condition_note", "bank_utr_note"):
        if note in sent:
            changes[note] = sent[note]
    if "admin_adjustment_inr" in sent:
        amount = sent["admin_adjustment_inr"]
        reason = (body.adjustment_reason or "").strip()
        if amount and not reason:
            raise HTTPException(400, "An adjustment needs an adjustment_reason")
        if rate_card.final_payable(job["payout_snapshot"], job.get("sla_hit"), amount)["final_payable_inr"] < 0:
            raise HTTPException(400, "Adjustment would make the payout negative")
        changes |= {"admin_adjustment_inr": amount, "adjustment_reason": reason or None, "adjusted_by": admin}
    if changes:
        job = await _transition(db, job_id, "SUBMITTED", {"$set": changes}, "verify the return")
        await jobs.audit(db, "verify_return", job_id, admin, changes=sent)
    job = await _try_clear(db, job_id) or await db.jobs.find_one({"_id": job_id})
    return admin_view(job, await _partners(db))


@router.get("/jobs/{job_id}/proofs/{slot}")
async def proof_photo(job_id: str, slot: str, request: Request):
    state = request.app.state
    job = await state.db.jobs.find_one({"_id": job_id})
    proof = (job or {}).get("proofs", {}).get(slot)
    if not proof or not state.storage.path(proof["key"]).is_file():
        raise HTTPException(404, "No photo")
    path = state.storage.path(proof["key"])
    media_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    return FileResponse(path, media_type=media_type, headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


def _settlement_due(cleared_at: datetime) -> str:
    """11:00 AM IST on the day after clearance."""
    day = aware(cleared_at).astimezone(IST).date() + timedelta(days=1)
    return datetime.combine(day, time(11, 0), tzinfo=IST).isoformat()


@router.get("/payouts")
async def payouts(request: Request, include_paid: bool = False):
    db = request.app.state.db
    query = {"status": "CLEARED_FOR_PAYOUT"}
    if not include_paid:
        query["paid_out"] = {"$ne": True}
    found = await db.jobs.find(query).sort("cleared_at", 1).to_list(None)
    partners = await _partners(db)
    rows = [_plain({
        "job_id": job["_id"], "ticket_id": job.get("ticket_id"), "tech_id": job["tech_id"],
        "tech_name": partners.get(job["tech_id"], {}).get("name"),
        "upi_id": partners.get(job["tech_id"], {}).get("upi_id"),
        "items": job["payout_breakdown"], "final_payable_inr": job["final_payable_inr"],
        "adjustment_reason": job.get("adjustment_reason"), "cleared_at": job["cleared_at"],
        "settlement_due": _settlement_due(job["cleared_at"]),
        "paid_out": job.get("paid_out", False), "paid_out_at": job.get("paid_out_at"), "paid_out_by": job.get("paid_out_by"),
    }) for job in found]
    return {"generated_at": utcnow().isoformat(), "total_inr": sum(r["final_payable_inr"] for r in rows), "payouts": rows}


@router.post("/jobs/{job_id}/paid-out")
async def paid_out(job_id: str, body: PaidOut, request: Request, admin: str = Depends(current_admin)):
    db = request.app.state.db
    changes = {"paid_out": body.paid_out, "paid_out_by": admin, "paid_out_at": utcnow() if body.paid_out else None}
    job = await _transition(db, job_id, "CLEARED_FOR_PAYOUT", {"$set": changes}, "mark paid")
    await jobs.audit(db, "paid_out", job_id, admin, paid_out=body.paid_out)
    return admin_view(job, await _partners(db))


def _card_view(card: dict) -> dict:
    return {k: v for k, v in card.items() if k != "_id"}


async def _publish(db, base_version: str, body: rate_card.CardBody, admin: str) -> dict:
    card = await rate_card.publish(db, base_version, body.model_dump(include=set(rate_card.CardBody.model_fields)), admin)
    if not card:
        raise HTTPException(409, "The rate card changed. Reload and try again.")
    await jobs.audit(db, "publish_rate_card", None, admin, version=card["version"], replaces=base_version)
    return _card_view(card)


@router.get("/rate-card")
async def read_card(request: Request):
    card = await rate_card.get_active(request.app.state.db)
    return {**_card_view(card), "peak_active": rate_card.is_claim_before_return_active(card, utcnow())}


@router.put("/rate-card")
async def write_card(body: PublishCard, request: Request, admin: str = Depends(current_admin)):
    return await _publish(request.app.state.db, body.base_version, body, admin)


@router.post("/rate-card/toggles")
async def toggles(body: Toggles, request: Request, admin: str = Depends(current_admin)):
    db = request.app.state.db
    card = await rate_card.get_active(db)
    updated = rate_card.CardBody(**card)
    if body.rain_mode_on is not None:
        updated.surges.rain_mode_on = body.rain_mode_on
    if body.peak_mode_minutes is not None:
        on = body.peak_mode_minutes > 0
        updated.global_rules.allow_claim_before_return = on
        updated.global_rules.allow_claim_before_return_expires_at = (
            (utcnow() + timedelta(minutes=body.peak_mode_minutes)).astimezone(IST).isoformat() if on else None
        )
    return await _publish(db, card["version"], updated, admin)
