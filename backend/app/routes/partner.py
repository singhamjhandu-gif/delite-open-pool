from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from pydantic import BaseModel, Field
from pymongo import ReturnDocument

from .. import fees
from ..security import check_login, current_partner, make_token
from ..storage import MAX_BYTES, image_extension
from ..timeutil import ist_stamp, utcnow

router = APIRouter(prefix="/api/partner", tags=["partner"])


class Login(BaseModel):
    mobile: str = Field(pattern=r"^\d{10}$")
    pin: str = Field(pattern=r"^\d{4,6}$")


class Availability(BaseModel):
    online: bool


def profile(partner: dict) -> dict:
    return {"name": partner["name"], "online": partner.get("online", False), "stations": list(partner.get("stations", {}))}


def open_view(job: dict, rules: dict) -> dict:
    """Allow-list of what a partner sees before claiming. Never add customer fields here."""
    return {
        "id": job["_id"],
        "payout": fees.payout(rules, job["vehicle_class"], job["distance_km"]),
        "area": job["area"],
        "distance_km": job["distance_km"],
        "battery_class": job["battery_class"],
        "battery_weight_kg": job.get("battery_weight_kg"),
        "battery_model": job["battery_model"],
    }


def active_view(job: dict) -> dict:
    return {
        **open_view(job, {}),
        "payout": job["payout"],
        "ticket_id": job.get("ticket_id"),
        "customer_name": job["customer_name"],
        "customer_phone": job["customer_phone"],
        "maps_url": job["maps_url"],
    }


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
    if not partner.get("online"):
        return {"online": False, "jobs": []}
    db = request.app.state.db
    query = {"status": "OPEN", "station": {"$in": list(partner.get("stations", {}))}}
    jobs = await db.jobs.find(query).sort("opened_at", 1).to_list(None)
    rules = await fees.get_rules(db)
    views = [open_view(job, rules) for job in jobs]
    return {"online": True, "jobs": [v for v in views if v["payout"] is not None]}


@router.get("/jobs/active")
async def active_jobs(request: Request, partner=Depends(current_partner)):
    query = {"status": "CLAIMED", "claimed_by": partner["_id"]}
    jobs = await request.app.state.db.jobs.find(query).sort("claimed_at", 1).to_list(None)
    return {"jobs": [active_view(job) for job in jobs]}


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
    if not partner.get("online"):
        raise HTTPException(403, "Go online to claim jobs")
    stations = partner.get("stations", {})
    job = await db.jobs.find_one({"_id": job_id, "station": {"$in": list(stations)}})
    if not job:
        raise HTTPException(404, "Job not found")
    amount = fees.payout(await fees.get_rules(db), job["vehicle_class"], job["distance_km"])
    if amount is None:
        raise HTTPException(409, "No fee rule for this job")

    # The atomic step: only one request can match status OPEN.
    now = utcnow()
    job = await db.jobs.find_one_and_update(
        {"_id": job_id, "status": "OPEN", "station": {"$in": list(stations)}},
        {"$set": {"status": "CLAIMED", "claimed_by": partner["_id"], "claimed_at": now, "payout": amount, "sync_status": "pending"}},
        return_document=ReturnDocument.AFTER,
    )
    if not job:
        raise HTTPException(409, "Job already taken")

    ticket = await _next_ticket(db, state.settings.ticket_start)
    sheet_name = stations[job["station"]]
    await db.jobs.update_one({"_id": job_id}, {"$set": {"ticket_id": ticket, "sheet_name": sheet_name}})
    result = await state.bridge.write_claim(
        job_ref=job_id, station=job["station"], col_q=sheet_name, col_t=ticket, col_u=ist_stamp(now)
    )
    changes = {"sync_status": result}
    if result == "conflict":
        changes["status"] = "FALLBACK"
    # Matches nothing if a manual override landed while we were writing.
    job = await db.jobs.find_one_and_update(
        {"_id": job_id, "status": "CLAIMED", "claimed_by": partner["_id"]},
        {"$set": changes},
        return_document=ReturnDocument.AFTER,
    )
    await db.events.insert_one({"type": "claim", "job_ref": job_id, "partner_id": partner["_id"], "sync": result, "at": now})
    if result == "conflict":
        await db.events.insert_one({"type": "fallback", "job_ref": job_id, "reason": "sheet_conflict", "at": utcnow()})
    if not job or job["status"] != "CLAIMED":
        raise HTTPException(409, "Job was assigned by operations")
    return active_view(job)


@router.post("/jobs/{job_id}/complete")
async def complete(job_id: str, request: Request, photo: UploadFile = File(...), partner=Depends(current_partner)):
    state = request.app.state
    mine = {"_id": job_id, "status": "CLAIMED", "claimed_by": partner["_id"]}
    if not await state.db.jobs.find_one(mine):
        raise HTTPException(404, "No active job with this id")
    data = await photo.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise HTTPException(413, "Photo is larger than 8 MB")
    extension = image_extension(data)
    if not extension:
        raise HTTPException(415, "Upload a JPG, PNG, WEBP or HEIC photo")
    key = await state.storage.save(job_id, data, extension)
    done = await state.db.jobs.find_one_and_update(mine, {"$set": {"status": "DONE", "done_at": utcnow(), "photo_key": key}})
    if not done:
        await state.storage.delete(key)
        raise HTTPException(409, "Job is no longer active")
    return {"status": "DONE"}
