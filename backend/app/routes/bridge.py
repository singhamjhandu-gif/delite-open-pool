"""Inbound webhook from the sheet. Contract: docs/SHEET_CONTRACT.md."""
import hmac
from typing import Literal

from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel, Field, ValidationError
from pymongo.errors import DuplicateKeyError

from ..timeutil import utcnow

router = APIRouter(prefix="/api/bridge", tags=["bridge"])


class OpenJob(BaseModel):
    job_ref: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    station: str = Field(min_length=1, max_length=32)
    area: str = Field(min_length=1, max_length=80)
    distance_km: float = Field(ge=0, le=500)
    vehicle_class: str = Field(min_length=1, max_length=16)
    battery_class: str = Field(min_length=1, max_length=32)
    battery_weight_kg: float | None = Field(default=None, ge=0, le=200)
    battery_model: str = Field(min_length=1, max_length=80)
    customer_name: str = Field(min_length=1, max_length=80)
    customer_phone: str = Field(pattern=r"^\+?\d{10,13}$")
    maps_url: str = Field(pattern=r"^https://", max_length=500)
    col_q: str = ""


class Override(BaseModel):
    job_ref: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    col_q: str = Field(min_length=1, max_length=80)


class Webhook(BaseModel):
    event: Literal["JOB_OPEN", "MANUAL_OVERRIDE"]
    secret: str | None = None
    data: dict


async def apply_override(db, job_ref: str, col_q: str) -> str:
    job = await db.jobs.find_one({"_id": job_ref})
    # An edit matching the name we wrote ourselves is not an override.
    if not job or (job.get("sheet_name") == col_q and job["status"] in ("CLAIMED", "DONE")):
        return "ignored"
    result = await db.jobs.update_one(
        {"_id": job_ref, "status": {"$in": ["OPEN", "CLAIMED"]}},
        {"$set": {"status": "FALLBACK", "fallback_at": utcnow()}},
    )
    if not result.modified_count:
        return "ignored"
    await db.events.insert_one({"type": "fallback", "job_ref": job_ref, "reason": "manual_col_q", "at": utcnow()})
    return "removed"


async def apply_open(request: Request, job: OpenJob) -> str:
    db = request.app.state.db
    if job.col_q.strip():
        return await apply_override(db, job.job_ref, job.col_q.strip())
    fields = job.model_dump(exclude={"job_ref", "col_q"})
    # OPEN can refresh an open job or reopen a fallback, never a claimed or done one.
    result = await db.jobs.update_one(
        {"_id": job.job_ref, "status": "OPEN"}, {"$set": fields}
    )
    if result.matched_count:
        return "updated"
    reopened = {**fields, "status": "OPEN", "opened_at": utcnow()}
    result = await db.jobs.update_one(
        {"_id": job.job_ref, "status": "FALLBACK"},
        {"$set": reopened, "$unset": {"claimed_by": "", "claimed_at": "", "ticket_id": "", "sheet_name": "", "sync_status": "", "payout": ""}},
    )
    if not result.matched_count:
        try:
            await db.jobs.insert_one({"_id": job.job_ref, **reopened})
        except DuplicateKeyError:
            return "ignored"
    await request.app.state.notifier.job_opened(job.job_ref, job.station)
    return "opened"


@router.post("/webhook")
async def webhook(body: Webhook, request: Request, x_bridge_secret: str | None = Header(default=None)):
    expected = request.app.state.settings.bridge_secret
    if not expected:
        raise HTTPException(503, "Webhook disabled: BRIDGE_SECRET is not set")
    supplied = x_bridge_secret or body.secret or ""
    if not hmac.compare_digest(supplied.encode(), expected.encode()):
        raise HTTPException(401, "Bad bridge secret")
    try:
        if body.event == "JOB_OPEN":
            result = await apply_open(request, OpenJob(**body.data))
        else:
            override = Override(**body.data)
            result = await apply_override(request.app.state.db, override.job_ref, override.col_q.strip())
    except ValidationError as error:
        # Field names only, so customer data is not echoed back.
        raise HTTPException(422, {"invalid_fields": [".".join(map(str, e["loc"])) for e in error.errors()]})
    return {"ok": True, "result": result}
