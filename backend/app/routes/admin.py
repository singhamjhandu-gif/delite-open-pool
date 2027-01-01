import logging
import statistics
import uuid

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, field_validator

from .. import fees
from ..security import check_login, current_admin, hash_secret, make_token

log = logging.getLogger("delite.admin")
router = APIRouter(prefix="/api/admin", tags=["admin"])
protected = [Depends(current_admin)]


class Login(BaseModel):
    username: str = Field(max_length=64)
    password: str = Field(max_length=128)


class Band(BaseModel):
    up_to_km: float = Field(gt=0, le=500)
    extra: float = Field(ge=0, le=100000)


class Rule(BaseModel):
    base_fee: float = Field(ge=0, le=100000)
    bands: list[Band] = Field(min_length=1, max_length=12)


class FeeRules(BaseModel):
    rules: dict[str, Rule] = Field(min_length=1)


class PartnerPatch(BaseModel):
    active: bool | None = None
    stations: dict[str, str] | None = None
    pin: str | None = Field(default=None, pattern=r"^\d{4,6}$")

    @field_validator("stations")
    @classmethod
    def clean(cls, value):
        if value is None:
            return None
        cleaned = {k.strip().upper(): v.strip() for k, v in value.items()}
        if not all(cleaned) or not all(cleaned.values()):
            raise ValueError("station code and dropdown name are both required")
        return cleaned


def partner_view(p: dict) -> dict:
    return {
        "id": p["_id"], "name": p["name"], "mobile_last4": p["mobile"][-4:], "active": p.get("active", False),
        "online": p.get("online", False), "stations": p.get("stations", {}), "has_pin": bool(p.get("pin_hash")),
    }


@router.post("/login")
async def login(body: Login, request: Request):
    db = request.app.state.db
    admin = await db.admins.find_one({"_id": body.username})
    await check_login(db, f"admin:{body.username}", body.password, admin and admin["password_hash"])
    return {"token": make_token(request.app.state.settings.jwt_secret, body.username, "admin")}


@router.get("/fees", dependencies=protected)
async def read_fees(request: Request):
    return {"rules": await fees.get_rules(request.app.state.db)}


@router.put("/fees", dependencies=protected)
async def write_fees(body: FeeRules, request: Request):
    rules = body.model_dump()["rules"]
    await request.app.state.db.settings.update_one({"_id": "fee_rules"}, {"$set": {"rules": rules}}, upsert=True)
    return {"rules": rules}


@router.get("/partners", dependencies=protected)
async def list_partners(request: Request):
    partners = await request.app.state.db.partners.find({}).sort("name", 1).to_list(None)
    return {"partners": [partner_view(p) for p in partners]}


@router.patch("/partners/{partner_id}", dependencies=protected)
async def patch_partner(partner_id: str, body: PartnerPatch, request: Request):
    db = request.app.state.db
    changes = body.model_dump(exclude_none=True)
    if "pin" in changes:
        changes["pin_hash"] = hash_secret(changes.pop("pin"))
    if changes.get("active") is False:
        changes["online"] = False
    if changes:
        await db.partners.update_one({"_id": partner_id}, {"$set": changes})
    partner = await db.partners.find_one({"_id": partner_id})
    if not partner:
        raise HTTPException(404, "Partner not found")
    return partner_view(partner)


@router.post("/fleet/sync", dependencies=protected)
async def sync_fleet(request: Request):
    db, bridge = request.app.state.db, request.app.state.bridge
    try:
        rows = await bridge.fetch_fleet()
    except (httpx.HTTPError, ValueError, KeyError) as error:
        log.error("fleet sync failed: %s", type(error).__name__)
        raise HTTPException(502, "Sheet bridge did not return a fleet list")
    if rows is None:
        return {"mode": "mock", "added": 0, "updated": 0, "skipped": 0, "total": await db.partners.count_documents({})}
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
    synced = [e for e in claims if e["sync"] != "mock"]
    unsynced = [j for j in jobs if j.get("sync_status") in ("failed", "pending") and j["status"] in ("CLAIMED", "DONE")]
    return {
        "time_to_claim_median_s": round(statistics.median(waits)) if waits else None,
        "manual_fallback_rate_pct": _rate(len(fallback_refs), len(jobs)),
        "repeat_claim_rate_pct": _rate(sum(n > 1 for n in per_partner.values()), len(per_partner)),
        "clean_sync_rate_pct": _rate(sum(e["sync"] == "ok" for e in synced), len(synced)),
        "jobs_total": len(jobs),
        "claims_total": len(claims),
        "unsynced": [{"job_ref": j["_id"], "ticket_id": j.get("ticket_id"), "sheet_name": j.get("sheet_name")} for j in unsynced],
    }
