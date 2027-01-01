"""Payout = base fee for the vehicle class + extra of the first distance band that covers the job."""

# Synthetic starting values; set real ones in the admin view.
DEFAULT_RULES = {
    "2W": {"base_fee": 60, "bands": [{"up_to_km": 3, "extra": 0}, {"up_to_km": 7, "extra": 30}, {"up_to_km": 15, "extra": 70}]},
    "4W": {"base_fee": 120, "bands": [{"up_to_km": 3, "extra": 0}, {"up_to_km": 7, "extra": 50}, {"up_to_km": 15, "extra": 120}]},
}


async def get_rules(db) -> dict:
    doc = await db.settings.find_one({"_id": "fee_rules"})
    return doc["rules"] if doc else DEFAULT_RULES


def payout(rules: dict, vehicle_class: str, distance_km: float) -> int | None:
    rule = rules.get(vehicle_class)
    if not rule:
        return None
    bands = sorted(rule["bands"], key=lambda b: b["up_to_km"])
    extra = next((b["extra"] for b in bands if distance_km <= b["up_to_km"]), bands[-1]["extra"] if bands else 0)
    return round(rule["base_fee"] + extra)
