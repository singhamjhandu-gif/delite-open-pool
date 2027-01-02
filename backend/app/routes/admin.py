import logging
import statistics
import uuid

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, field_validator
from pymongo.errors import DuplicateKeyError

from ..jobs import AFTER_CLAIM, audit
from ..security import check_login, current_admin, hash_secret, make_token
from ..timeutil import utcnow

log = logging.getLogger("delite.admin")
router = APIRouter(prefix="/api/admin", tags=["admin"])
protected = [Depends(current_admin)]


class Login(BaseModel):
    username: str = Field(max_length=64)
    password: str = Field(max_length=128)


class PartnerPatch(BaseModel):
    active: bool | None = None
    stations: dict[str, str] | None = None
    pin: str | None = Field(default=None, pattern=r"^\d{4,6}$")
    upi_id: str | None = Field(default=None, max_length=80)

    @field_validator("stations")
    @classmethod
    def clean(cls, value):
        if value is None:
            return None
        cleaned = {k.strip().upper(): v.strip() for k, v in value.items()}
        if not all(cleaned) or not all(cleaned.values()):
            raise ValueError("station code and dropdown name are both required")
        return cleaned


class NewPartner(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    mobile: str = Field(pattern=r"^\d{10}$")


def partner_view(p: dict) -> dict:
    return {
        "id": p["_id"], "name": p["name"], "mobile_last4": p["mobile"][-4:], "active": p.get("active", False),
        "online": p.get("online", False), "stations": p.get("stations", {}), "has_pin": bool(p.get("pin_hash")), "upi_id": p.get("upi_id", ""),
    }


@router.post("/login")
async def login(body: Login, request: Request):
    db = request.app.state.db
    admin = await db.admins.find_one({"_id": body.username})
    await check_login(db, f"admin:{body.username}", body.password, admin and admin["password_hash"])
    return {"token": make_token(request.app.state.settings.jwt_secret, body.username, "admin")}


@router.get("/partners", dependencies=protected)
async def list_partners(request: Request):
    partners = await request.app.state.db.partners.find({}).sort("name", 1).to_list(None)
    return {"partners": [partner_view(p) for p in partners]}


@router.post("/partners", status_code=201)
async def create_partner(body: NewPartner, request: Request, admin: str = Depends(current_admin)):
    """New riders start inactive until approved after their trial swap."""
    db = request.app.state.db
    partner = {"_id": uuid.uuid4().hex, "name": body.name, "mobile": body.mobile, "stations": {}, "active": False, "online": False}
    try:
        await db.partners.insert_one(partner)
    except DuplicateKeyError:
        raise HTTPException(409, "This mobile number is already registered")
    await audit(db, "create_partner", None, admin, partner_id=partner["_id"])
    return partner_view(partner)


@router.patch("/partners/{partner_id}")
async def patch_partner(partner_id: str, body: PartnerPatch, request: Request, admin: str = Depends(current_admin)):
    db = request.app.state.db
    changes = body.model_dump(exclude_none=True)
    if "pin" in changes:
        changes["pin_hash"] = hash_secret(changes.pop("pin"))
    if changes.get("active") is False:
        changes["online"] = False
    if changes:
        changes |= {"updated_by": admin, "updated_at": utcnow()}
        await db.partners.update_one({"_id": partner_id}, {"$set": changes})
        fields = sorted(k for k in changes if k not in ("pin_hash", "updated_by", "updated_at"))
        await audit(db, "update_partner", None, admin, partner_id=partner_id, fields=fields, active=changes.get("active"))
    partner = await db.partners.find_one({"_id": partner_id})
    if not partner:
        raise HTTPException(404, "Partner not found")
    return partner_view(partner)


@router.post("/fleet/sync")
async def sync_fleet(request: Request, admin: str = Depends(current_admin)):
    db, bridge = request.app.state.db, request.app.state.bridge
    try:
        rows = await bridge.fetch_fleet()
    except (httpx.HTTPError, ValueError, KeyError) as error:
        log.error("fleet sync failed: %s", type(error).__name__)
        raise HTTPException(502, "Sheet bridge did not return a fleet list")
    if rows is None:
        return {"mode": "mock", "added": 0, "updated": 0, "skipped": 0, "total": await db.partners.count_documents({})}
    await audit(db, "fleet_sync", None, admin)
    added = updated = skipped = 0
    for row in rows:
        mobile = "".join(c for c in str(row.get("mobile", "")) if c.isdigit())[-10:]
        stations = row.get("stations")
        if len(mobile) != 10 or not row.get("name") or not isinstance(stations, dict):
            skipped += 1
            continue
        # PINs and the active flag are owned by the app; new partners start inactive.
        result = await db.partners.update_one(
            {"mobile": mobile},
            {"$set": {"name": str(row["name"]), "stations": PartnerPatch(stations=stations).stations},
             "$setOnInsert": {"_id": uuid.uuid4().hex, "mobile": mobile, "active": False, "online": False}},
            upsert=True,
        )
        if result.upserted_id:
            added += 1
        else:
            updated += 1
    return {"mode": "bridge", "added": added, "updated": updated, "skipped": skipped, "total": await db.partners.count_documents({})}


def _rate(part: int, whole: int) -> float | None:
    return round(100 * part / whole, 1) if whole else None


@router.get("/metrics", dependencies=protected)
async def metrics(request: Request):
    db = request.app.state.db
    jobs = await db.jobs.find({}).to_list(None)
    events = await db.events.find({}).to_list(None)
    claims = [e for e in events if e["type"] == "claim"]
    fallback_refs = {e["job_ref"] for e in events if e["type"] == "fallback"}
    waits = [(j["claimed_at"] - j["opened_at"]).total_seconds() for j in jobs if j.get("claimed_at")]
    per_partner: dict[str, int] = {}
    for event in claims:
        per_partner[event["partner_id"]] = per_partner.get(event["partner_id"], 0) + 1
    # Mock write-backs never reached a sheet, so they do not count either way.
    synced = [e for e in claims if e["sync"] not in ("mock", "none")]
    unsynced = [j for j in jobs if j.get("sync_status") in ("failed", "pending") and j["status"] in (*AFTER_CLAIM, "DONE")]
    return {
        "time_to_claim_median_s": round(statistics.median(waits)) if waits else None,
        "manual_fallback_rate_pct": _rate(len(fallback_refs), len(jobs)),
        "repeat_claim_rate_pct": _rate(sum(n > 1 for n in per_partner.values()), len(per_partner)),
        "clean_sync_rate_pct": _rate(sum(e["sync"] == "ok" for e in synced), len(synced)),
        "jobs_total": len(jobs),
        "claims_total": len(claims),
        "unsynced": [{"job_ref": j["_id"], "ticket_id": j.get("ticket_id"), "sheet_name": j.get("sheet_name")} for j in unsynced],
    }
