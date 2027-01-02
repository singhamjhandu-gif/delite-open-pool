import secrets
from datetime import timedelta

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from pydantic import BaseModel, Field
from pymongo import ReturnDocument

from .. import jobs, rate_card
from ..security import check_login, current_partner, make_token
from ..storage import MAX_BYTES, image_extension
from ..timeutil import ist_hhmm, ist_stamp, utcnow

router = APIRouter(prefix="/api/partner", tags=["partner"])

MAX_OTP_ATTEMPTS = 5

# Claim refusals, shown to the technician in their language.
CLAIM_ERRORS = {
    "TAKEN": ("This job is no longer available.", "ఈ పని ఇక అందుబాటులో లేదు."),
    "BUSY": ("Your last claim is still processing. Try again.", "మీ చివరి క్లెయిమ్ ఇంకా ప్రాసెస్ అవుతోంది. మళ్లీ ప్రయత్నించండి."),
    "ACTIVE_CAP": ("Finish your current job before claiming another.", "మరో పని తీసుకునే ముందు ప్రస్తుత పని పూర్తి చేయండి."),
    "RETURN_REQUIRED": (
        "Return old scrap and tool kit at store for your previous job before claiming a new one.",
        "కొత్త పని తీసుకునే ముందు, మీ మునుపటి పని యొక్క పాత స్క్రాప్ మరియు టూల్ కిట్‌ను స్టోర్‌లో తిరిగి ఇవ్వండి.",
    ),
    "PEAK_LIMIT": (
        "Maximum {n} unreturned job allowed during peak hours.",
        "రద్దీ సమయంలో గరిష్టంగా {n} తిరిగి ఇవ్వని పని మాత్రమే అనుమతి.",
    ),
}


class Login(BaseModel):
    mobile: str = Field(pattern=r"^\d{10}$")
    pin: str = Field(pattern=r"^\d{4,6}$")


class Availability(BaseModel):
    online: bool


class Otp(BaseModel):
    otp: str = Field(pattern=r"^\d{4}$")


class NoOldBattery(BaseModel):
    no_old_battery: bool
    reason: str | None = None


class Submit(BaseModel):
    payment_ref_utr: str | None = Field(default=None, max_length=40)


def refusal(code: str, n: int = 1) -> HTTPException:
    en, te = CLAIM_ERRORS[code]
    return HTTPException(409, {"code": code, "en": en.format(n=n), "te": te.format(n=n)})


def profile(partner: dict) -> dict:
    return {"name": partner["name"], "online": partner.get("online", False), "stations": list(partner.get("stations", {}))}


def open_view(job: dict) -> dict:
    """Allow-list of what a partner sees before claiming. Never add customer fields or codes here."""
    snapshot = job["payout_snapshot"]
    return {
        "id": job["_id"],
        "job_type": job["job_type"],
        "payout": snapshot["max_potential_inr"],
        "sla_bonus_inr": snapshot["sla_bonus_inr"],
        "sla_mins": snapshot["sla_mins"],
        "surge_inr": snapshot["surge_inr"],
        "manual_boost_inr": snapshot["manual_boost_inr"],
        "area": job["area"],
        "distance_km": job["distance_km"],
        "battery_class": job.get("battery_class"),
        "battery_weight_kg": job.get("battery_weight_kg"),
        "battery_model": job.get("battery_model"),
    }


def active_view(job: dict, settings) -> dict:
    """Customer details and the OTP screen stay locked until the store confirms pickup."""
    status = job["status"]
    view = {**open_view(job), "status": status, "ticket_id": job.get("ticket_id")}
    if status == "CLAIMED":
        view["store"] = {"name": settings.store_name, "address": settings.store_address, "maps_url": settings.store_maps_url}
        view["reach_by"] = ist_hhmm(job["pickup_deadline"])
        return view
    view |= {key: job[key] for key in ("customer_name", "customer_phone", "maps_url")}
    if status == "PICKED_UP":
        view["otp_attempts_left"] = max(0, MAX_OTP_ATTEMPTS - job.get("otp_attempts", 0))
    if status == "IN_PROGRESS":
        proofs = job.get("proofs", {})
        view["proofs"] = {slot: slot in proofs for slot in jobs.PROOF_SLOTS}
        view["no_old_battery"] = job.get("no_old_battery", False)
        view["no_old_battery_reason"] = job.get("no_old_battery_reason")
        view["payment_ref_utr"] = job.get("payment_ref_utr")
    return view


def return_view(job: dict) -> dict:
    return {
        "id": job["_id"], "ticket_id": job.get("ticket_id"),
        "needs_scrap": not jobs.scrap_settled(job), "needs_kit": not jobs.kit_settled(job),
    }


async def claim_block(db, card: dict, tech_id: str) -> tuple[str | None, list[dict]]:
    """(refusal code or None, unreturned jobs) under the peak-hour rules."""
    rules = card["global_rules"]
    unreturned = await jobs.unreturned_jobs(db, tech_id)
    active = await db.jobs.count_documents({"tech_id": tech_id, "status": {"$in": jobs.ACTIVE}})
    peak = rate_card.is_claim_before_return_active(card, utcnow())
    limit = rules["max_unreturned_submitted_jobs"]
    if unreturned and not peak:
        return "RETURN_REQUIRED", unreturned
    if unreturned and len(unreturned) + active > limit:
        return "PEAK_LIMIT", unreturned
    if active >= rules["max_active_jobs_per_tech"]:
        return "ACTIVE_CAP", unreturned
    return None, unreturned


@router.post("/login")
async def login(body: Login, request: Request):
    db = request.app.state.db
    partner = await db.partners.find_one({"mobile": body.mobile})
    await check_login(db, f"partner:{body.mobile}", body.pin, partner and partner.get("pin_hash"))
    if not partner.get("active"):
        raise HTTPException(403, "Account is inactive")
    token = make_token(request.app.state.settings.jwt_secret, partner["_id"], "partner")
    return {"token": token, "partner": profile(partner)}


@router.get("/me")
async def me(partner=Depends(current_partner)):
    return profile(partner)


@router.put("/availability")
async def availability(body: Availability, request: Request, partner=Depends(current_partner)):
    await request.app.state.db.partners.update_one({"_id": partner["_id"]}, {"$set": {"online": body.online}})
    return profile({**partner, "online": body.online})


@router.get("/jobs/open")
async def open_jobs(request: Request, partner=Depends(current_partner)):
    state = request.app.state
    await jobs.release_overdue(state)
    if not partner.get("online"):
        return {"online": False, "jobs": []}
    db = state.db
    query = {"status": "OPEN", "station": {"$in": list(partner.get("stations", {}))}, "payout_snapshot": {"$ne": None}}
    found = await db.jobs.find(query).sort("opened_at", 1).to_list(None)
    card = await rate_card.get_active(db)
    code, unreturned = await claim_block(db, card, partner["_id"])
    gate = {
        "blocked": code,
        "peak": rate_card.is_claim_before_return_active(card, utcnow()),
        "unreturned": [return_view(job) for job in unreturned],
    }
    return {"online": True, "jobs": [open_view(job) for job in found], "claim_gate": gate}


@router.get("/jobs/active")
async def active_jobs(request: Request, partner=Depends(current_partner)):
    state = request.app.state
    await jobs.release_overdue(state)
    query = {"status": {"$in": jobs.ACTIVE}, "tech_id": partner["_id"]}
    found = await state.db.jobs.find(query).sort("claimed_at", 1).to_list(None)
    return {
        "jobs": [active_view(job, state.settings) for job in found],
        "awaiting_return": [return_view(job) for job in await jobs.unreturned_jobs(state.db, partner["_id"])],
    }


async def _next_ticket(db, start: int) -> str:
    # $setOnInsert and $inc cannot share a field, so seed the counter separately.
    await db.counters.update_one({"_id": "ticket"}, {"$setOnInsert": {"value": start - 1}}, upsert=True)
    counter = await db.counters.find_one_and_update(
        {"_id": "ticket"}, {"$inc": {"value": 1}}, return_document=ReturnDocument.AFTER
    )
    return f"DEL-{counter['value']:04d}"


@router.post("/jobs/{job_id}/claim")
async def claim(job_id: str, request: Request, partner=Depends(current_partner)):
    state = request.app.state
    db = state.db
    await jobs.release_overdue(state)
    if not partner.get("online"):
        raise HTTPException(403, "Go online to claim jobs")

    # One claim at a time per technician, so two taps on two jobs cannot both pass the cap.
    now = utcnow()
    locked = await db.partners.find_one_and_update(
        {"_id": partner["_id"], "$or": [{"claim_lock": None}, {"claim_lock": {"$lt": now}}]},
        {"$set": {"claim_lock": now + timedelta(seconds=30)}},
    )
    if not locked:
        raise refusal("BUSY")
    try:
        return await _claim(state, job_id, partner)
    finally:
        await db.partners.update_one({"_id": partner["_id"]}, {"$unset": {"claim_lock": ""}})


async def _claim(state, job_id: str, partner: dict) -> dict:
    db = state.db
    stations = partner.get("stations", {})
    job = await db.jobs.find_one({"_id": job_id, "station": {"$in": list(stations)}})
    if not job:
        raise HTTPException(404, "Job not found")
    if job["status"] != "OPEN":
        raise refusal("TAKEN")
    if not job.get("payout_snapshot"):
        raise HTTPException(409, "No rate card entry for this job")
    card = await rate_card.get_active(db)
    code, _ = await claim_block(db, card, partner["_id"])
    if code:
        raise refusal(code, card["global_rules"]["max_unreturned_submitted_jobs"])

    # The atomic step: only one request can match status OPEN.
    now = utcnow()
    deadline = now + timedelta(minutes=card["global_rules"]["pickup_timeout_mins"])
    job = await db.jobs.find_one_and_update(
        {"_id": job_id, "status": "OPEN", "station": {"$in": list(stations)}},
        {"$set": {"status": "CLAIMED", "tech_id": partner["_id"], "claimed_at": now,
                  "pickup_deadline": deadline, "sync_status": "pending"}},
        return_document=ReturnDocument.AFTER,
    )
    if not job:
        raise refusal("TAKEN")

    ticket = job.get("ticket_id") or await _next_ticket(db, state.settings.ticket_start)
    sheet_name = stations[job["station"]]
    await db.jobs.update_one({"_id": job_id}, {"$set": {"ticket_id": ticket, "sheet_name": sheet_name}})
    if job.get("source", "sheet") != "sheet":
        result = "none"  # created in the app: there is no sheet row
    elif job.get("stale_sheet_name"):
        result = "failed"  # released earlier: the sheet row is taken, ops must correct it by hand
    else:
        result = await state.bridge.write_claim(
            job_ref=job_id, station=job["station"], col_q=sheet_name, col_t=ticket, col_u=ist_stamp(now)
        )
    changes = {"sync_status": result}
    if result == "conflict":
        changes["status"] = "FALLBACK"
    # Matches nothing if a manual override landed while we were writing.
    job = await db.jobs.find_one_and_update(
        {"_id": job_id, "status": "CLAIMED", "tech_id": partner["_id"]},
        {"$set": changes},
        return_document=ReturnDocument.AFTER,
    )
    await db.events.insert_one({"type": "claim", "job_ref": job_id, "partner_id": partner["_id"], "sync": result, "at": now})
    if result == "conflict":
        await db.events.insert_one({"type": "fallback", "job_ref": job_id, "reason": "sheet_conflict", "at": utcnow()})
    if not job or job["status"] != "CLAIMED":
        raise HTTPException(409, "Job was assigned by operations")
    return active_view(job, state.settings)


async def _own_job(db, job_id: str, partner: dict, status: str) -> dict:
    """This partner's job in the required state: 404 if not theirs, 409 if the step is not allowed now."""
    job = await db.jobs.find_one({"_id": job_id, "tech_id": partner["_id"]})
    if not job:
        raise HTTPException(404, "No active job with this id")
    if job["status"] != status:
        raise HTTPException(409, f"Not allowed while the job is {job['status']}")
    return job


@router.post("/jobs/{job_id}/verify-otp")
async def verify_otp(job_id: str, body: Otp, request: Request, partner=Depends(current_partner)):
    state = request.app.state
    db = state.db
    await _own_job(db, job_id, partner, "PICKED_UP")
    mine = {"_id": job_id, "status": "PICKED_UP", "tech_id": partner["_id"]}
    # Count the attempt before comparing, so parallel guesses cannot exceed the limit.
    job = await db.jobs.find_one_and_update(
        {**mine, "otp_attempts": {"$lt": MAX_OTP_ATTEMPTS}}, {"$inc": {"otp_attempts": 1}},
        return_document=ReturnDocument.AFTER,
    )
    if not job:
        raise HTTPException(429, "OTP locked. Call the office.")
    if not secrets.compare_digest(body.otp, job["start_job_otp"]):
        raise HTTPException(400, {"code": "WRONG_OTP", "attempts_left": MAX_OTP_ATTEMPTS - job["otp_attempts"]})
    now = utcnow()
    job = await db.jobs.find_one_and_update(
        mine, {"$set": {"status": "IN_PROGRESS", "arrived_at": now, "sla_hit": jobs.sla_hit(job, now)}},
        return_document=ReturnDocument.AFTER,
    )
    if not job:
        raise HTTPException(409, "Job is no longer waiting for the OTP")
    return active_view(job, state.settings)


@router.post("/jobs/{job_id}/proofs/{slot}")
async def upload_proof(
    job_id: str, slot: str, request: Request, photo: UploadFile = File(...),
    payment_ref_utr: str | None = Form(default=None, max_length=40), partner=Depends(current_partner),
):
    state = request.app.state
    if slot not in jobs.PROOF_SLOTS:
        raise HTTPException(404, "Unknown photo slot")
    job = await _own_job(state.db, job_id, partner, "IN_PROGRESS")
    data = await photo.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise HTTPException(413, "Photo is larger than 8 MB")
    extension = image_extension(data)
    if not extension:
        raise HTTPException(415, "Upload a JPG, PNG, WEBP or HEIC photo")
    key = await state.storage.save(job_id, data, extension)
    changes = {f"proofs.{slot}": {"key": key, "status": "uploaded", "uploaded_at": utcnow()}}
    if slot == "old_battery_sn":
        changes |= {"no_old_battery": False, "no_old_battery_reason": None}
    if slot == "payment_proof" and payment_ref_utr is not None:
        changes["payment_ref_utr"] = payment_ref_utr.strip()
    saved = await state.db.jobs.find_one_and_update(
        {"_id": job_id, "status": "IN_PROGRESS", "tech_id": partner["_id"]}, {"$set": changes}
    )
    if not saved:
        await state.storage.delete(key)
        raise HTTPException(409, "Job is no longer in progress")
    replaced = saved.get("proofs", {}).get(slot)
    if replaced:
        await state.storage.delete(replaced["key"])
    return {"slot": slot, "status": "uploaded"}


@router.put("/jobs/{job_id}/no-old-battery")
async def no_old_battery(job_id: str, body: NoOldBattery, request: Request, partner=Depends(current_partner)):
    state = request.app.state
    if body.no_old_battery and body.reason not in jobs.NO_OLD_BATTERY_REASONS:
        raise HTTPException(400, "A reason is required")
    await _own_job(state.db, job_id, partner, "IN_PROGRESS")
    update = {"$set": {"no_old_battery": body.no_old_battery,
                       "no_old_battery_reason": body.reason if body.no_old_battery else None}}
    if body.no_old_battery:
        update["$unset"] = {"proofs.old_battery_sn": ""}
    saved = await state.db.jobs.find_one_and_update(
        {"_id": job_id, "status": "IN_PROGRESS", "tech_id": partner["_id"]}, update
    )
    if not saved:
        raise HTTPException(409, "Job is no longer in progress")
    replaced = saved.get("proofs", {}).get("old_battery_sn")
    if body.no_old_battery and replaced:
        await state.storage.delete(replaced["key"])
    return {"no_old_battery": body.no_old_battery}


@router.post("/jobs/{job_id}/submit")
async def submit(job_id: str, body: Submit, request: Request, partner=Depends(current_partner)):
    db = request.app.state.db
    await _own_job(db, job_id, partner, "IN_PROGRESS")
    changes = {"status": "SUBMITTED", "submitted_at": utcnow()}
    if body.payment_ref_utr is not None:
        changes["payment_ref_utr"] = body.payment_ref_utr.strip()
    # The proof gate is part of the update filter, so it cannot be raced.
    done = await db.jobs.find_one_and_update(
        {
            "_id": job_id, "status": "IN_PROGRESS", "tech_id": partner["_id"],
            **{f"proofs.{slot}.key": {"$exists": True} for slot in jobs.PROOF_SLOTS if slot != "old_battery_sn"},
            "$or": [
                {"proofs.old_battery_sn.key": {"$exists": True}},
                {"no_old_battery": True, "no_old_battery_reason": {"$in": list(jobs.NO_OLD_BATTERY_REASONS)}},
            ],
        },
        {"$set": changes},
    )
    if not done:
        job = await _own_job(db, job_id, partner, "IN_PROGRESS")
        have = set(job.get("proofs", {}))
        if job.get("no_old_battery"):
            have.add("old_battery_sn")
        raise HTTPException(400, {"code": "PROOFS_MISSING", "missing": [s for s in jobs.PROOF_SLOTS if s not in have]})
    return {"status": "SUBMITTED"}
