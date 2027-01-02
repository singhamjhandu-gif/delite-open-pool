"""Versioned rate cards and the only payout arithmetic in the app.

Exactly one document in `rate_cards` has is_active: true. Publishing never edits
an old version, and every job keeps its own frozen `payout_snapshot`.
"""
import copy
import math
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator
from pymongo.errors import DuplicateKeyError

from .timeutil import IST, aware, utcnow

HHMM = r"^([01]\d|2[0-3]):[0-5]\d$"

DEFAULT_CARD = {
    "version": "v1.0-jan2027",
    "is_active": True,
    "updated_by": "admin",
    "global_rules": {
        "max_active_jobs_per_tech": 1,
        "pickup_timeout_mins": 12,
        "distance_rounding": "ceil_km",
        "distance_basis": "hub_to_site",
        "sla_clock_start": "claimed_at",
        "allow_claim_before_return": False,
        "allow_claim_before_return_expires_at": None,
        "max_unreturned_submitted_jobs": 1,
    },
    "job_types": {
        "2W_SWAP": {"base_inr": 130, "included_km": 4, "extra_per_km_inr": 10, "sla_bonus_inr": 0, "sla_mins": 30},
        "4W_SWAP": {"base_inr": 150, "included_km": 4, "extra_per_km_inr": 12, "sla_bonus_inr": 50, "sla_mins": 30},
        "RP_INVERTER": {"base_inr": 150, "included_km": 4, "extra_per_km_inr": 12, "sla_bonus_inr": 50, "sla_mins": 30},
        "JUMPSTART": {"base_inr": 120, "included_km": 5, "extra_per_km_inr": 10, "sla_bonus_inr": 0, "sla_mins": 30},
    },
    "surges": {
        "night_active": True,
        "night_start": "20:00",
        "night_end": "07:00",
        "night_multiplier_pct": 25,
        "rain_mode_on": False,
        "rain_multiplier_pct": 25,
    },
    "bonuses": {"google_review_5star_inr": 50, "self_lead_2w_inr": 50, "self_lead_4w_inr": 100},
}


class GlobalRules(BaseModel):
    max_active_jobs_per_tech: int = Field(ge=1, le=10)
    pickup_timeout_mins: int = Field(ge=1, le=240)
    distance_rounding: Literal["ceil_km"]
    distance_basis: Literal["hub_to_site"]
    sla_clock_start: Literal["claimed_at", "picked_up_at"]
    allow_claim_before_return: bool
    allow_claim_before_return_expires_at: str | None
    max_unreturned_submitted_jobs: int = Field(ge=1, le=5)

    @field_validator("allow_claim_before_return_expires_at")
    @classmethod
    def has_timezone(cls, value):
        if value is not None and datetime.fromisoformat(value).tzinfo is None:
            raise ValueError("expiry needs a timezone, e.g. +05:30")
        return value


class JobType(BaseModel):
    base_inr: int = Field(ge=0, le=100000)
    included_km: int = Field(ge=0, le=500)
    extra_per_km_inr: int = Field(ge=0, le=10000)
    sla_bonus_inr: int = Field(ge=0, le=100000)
    sla_mins: int = Field(ge=1, le=600)


class Surges(BaseModel):
    night_active: bool
    night_start: str = Field(pattern=HHMM)
    night_end: str = Field(pattern=HHMM)
    night_multiplier_pct: int = Field(ge=0, le=300)
    rain_mode_on: bool
    rain_multiplier_pct: int = Field(ge=0, le=300)


class Bonuses(BaseModel):
    google_review_5star_inr: int = Field(ge=0, le=100000)
    self_lead_2w_inr: int = Field(ge=0, le=100000)
    self_lead_4w_inr: int = Field(ge=0, le=100000)


class CardBody(BaseModel):
    global_rules: GlobalRules
    job_types: dict[str, JobType] = Field(min_length=1)
    surges: Surges
    bonuses: Bonuses


def default_card() -> dict:
    return {**copy.deepcopy(DEFAULT_CARD), "updated_at": utcnow().isoformat()}


async def ensure_default(db) -> None:
    if not await db.rate_cards.find_one({}):
        try:
            await db.rate_cards.insert_one({"_id": DEFAULT_CARD["version"], **default_card()})
        except DuplicateKeyError:
            pass


async def get_active(db) -> dict:
    card = await db.rate_cards.find_one({"is_active": True})
    if not card:
        # Only reachable mid-publish or before bootstrap: use the newest, never write here.
        latest = await db.rate_cards.find({}).sort("updated_at", -1).limit(1).to_list(1)
        card = latest[0] if latest else default_card()
    return card


async def publish(db, base_version: str, body: dict, admin: str) -> dict | None:
    """Replace the active card with a new version. None if base_version is no longer active."""
    # Atomically retiring the base version means two editors cannot both win.
    old = await db.rate_cards.find_one_and_update(
        {"version": base_version, "is_active": True}, {"$set": {"is_active": False}}
    )
    if not old:
        return None
    now = utcnow()
    version = f"v-{now.astimezone(IST):%Y%m%d-%H%M%S-%f}"
    card = {"_id": version, "version": version, "is_active": True, "updated_at": now.isoformat(), "updated_by": admin, **body}
    try:
        await db.rate_cards.insert_one(card)
    except Exception:
        await db.rate_cards.update_one({"_id": old["_id"]}, {"$set": {"is_active": True}})
        raise
    return card


def is_claim_before_return_active(rate_card: dict, now: datetime) -> bool:
    rules = rate_card["global_rules"]
    expires = rules.get("allow_claim_before_return_expires_at")
    if rules.get("allow_claim_before_return") is not True or not expires:
        return False
    return now < aware(datetime.fromisoformat(expires))


def is_night(surges: dict, now: datetime) -> bool:
    if not surges["night_active"]:
        return False
    clock = aware(now).astimezone(IST).strftime("%H:%M")
    start, end = surges["night_start"], surges["night_end"]
    return start <= clock < end if start <= end else clock >= start or clock < end


def with_boost(snapshot: dict, boost: int) -> dict:
    guaranteed = snapshot["base_inr"] + snapshot["extra_km_inr"] + snapshot["surge_inr"] + boost
    return {**snapshot, "manual_boost_inr": boost, "guaranteed_inr": guaranteed,
            "max_potential_inr": guaranteed + snapshot["sla_bonus_inr"]}


def calculate_payout(rate_card: dict, job_type: str, distance_km: float, now: datetime, manual_boost_inr: int = 0) -> dict | None:
    """The payout snapshot for a job, or None if the card has no such job type."""
    rule = rate_card["job_types"].get(job_type)
    if not rule:
        return None
    surges = rate_card["surges"]
    billable_km = math.ceil(round(distance_km, 3))
    extra_km_inr = max(0, billable_km - rule["included_km"]) * rule["extra_per_km_inr"]
    night_pct = surges["night_multiplier_pct"] if is_night(surges, now) else 0
    rain_pct = surges["rain_multiplier_pct"] if surges["rain_mode_on"] else 0
    # Surges add together and apply to base + distance only. Half rupees round up.
    surge_inr = ((rule["base_inr"] + extra_km_inr) * (night_pct + rain_pct) + 50) // 100
    snapshot = {
        "rate_card_version": rate_card["version"], "job_type": job_type, "distance_km": distance_km,
        "billable_km": billable_km, "base_inr": rule["base_inr"], "included_km": rule["included_km"],
        "extra_per_km_inr": rule["extra_per_km_inr"], "extra_km_inr": extra_km_inr,
        "night_pct": night_pct, "rain_pct": rain_pct, "surge_inr": surge_inr,
        "sla_bonus_inr": rule["sla_bonus_inr"], "sla_mins": rule["sla_mins"],
        "sla_clock_start": rate_card["global_rules"]["sla_clock_start"], "calculated_at": aware(now).isoformat(),
    }
    return with_boost(snapshot, manual_boost_inr)


def final_payable(snapshot: dict, sla_hit: bool, adjustment_inr: int = 0) -> dict:
    items = {
        "base_inr": snapshot["base_inr"],
        "extra_km_inr": snapshot["extra_km_inr"],
        "surge_inr": snapshot["surge_inr"],
        "manual_boost_inr": snapshot["manual_boost_inr"],
        "sla_bonus_inr": snapshot["sla_bonus_inr"] if sla_hit is True else 0,
        "admin_adjustment_inr": adjustment_inr,
    }
    return {**items, "final_payable_inr": sum(items.values())}
