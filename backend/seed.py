"""Load synthetic partners and jobs. Usage: python seed.py [--reset]

Mobile numbers start with 000, which no real Indian mobile does.
The PIN is taken from DEMO_PIN or generated, and printed once.
"""
import asyncio
import os
import secrets
import sys

from app.config import Settings
from app.db import connect, ensure_indexes
from app.rate_card import calculate_payout, ensure_default, get_active
from app.security import hash_secret
from app.timeutil import utcnow

PARTNERS = [
    ("demo-p1", "0000000001", "Demo Partner One", {"HUB-BZA": "NASEEM", "STN-MAG": "NASEEM BS"}),
    ("demo-p2", "0000000002", "Demo Partner Two", {"HUB-BZA": "DEMO TWO", "STN-BZA": "DEMO TWO BS"}),
]
JOBS = [
    ("DEMO-1", "HUB-BZA", "Demo Area North", 2.4, "4W_SWAP", "35Ah", 11.5, "SAMPLE DIN35"),
    ("DEMO-2", "STN-MAG", "Demo Area East", 5.8, "4W_SWAP", "65Ah", 17.0, "SAMPLE 65D26"),
    ("DEMO-3", "STN-BZA", "Demo Area Market", 1.2, "2W_SWAP", "5Ah", 2.0, "SAMPLE 5LB"),
    ("DEMO-4", "HUB-BZA", "Demo Area South", 9.0, "2W_SWAP", "9Ah", 3.1, "SAMPLE 9LB"),
]


async def seed(db, pin: str) -> None:
    await ensure_indexes(db)
    await ensure_default(db)
    card = await get_active(db)
    for pid, mobile, name, stations in PARTNERS:
        await db.partners.update_one(
            {"_id": pid},
            {"$set": {"mobile": mobile, "name": name, "stations": stations, "active": True, "online": True, "pin_hash": hash_secret(pin), "upi_id": f"{pid}@example"}},
            upsert=True,
        )
        await db.login_failures.delete_one({"_id": f"partner:{mobile}"})
    for ref, station, area, km, job_type, bclass, kg, model in JOBS:
        now = utcnow()
        await db.jobs.update_one(
            {"_id": ref},
            {"$setOnInsert": {
                "station": station, "area": area, "distance_km": km, "job_type": job_type,
                "vehicle_class": job_type.split("_")[0], "battery_class": bclass, "battery_weight_kg": kg,
                "battery_model": model, "customer_name": f"Sample Customer {ref[-1]}", "customer_phone": "0000000000",
                "maps_url": "https://www.google.com/maps?q=0,0", "status": "OPEN", "source": "admin", "opened_at": now,
                "payout_snapshot": calculate_payout(card, job_type, km, now),
            }},
            upsert=True,
        )


def demo_pin() -> str:
    return os.getenv("DEMO_PIN") or f"{secrets.randbelow(10**6):06d}"


async def main() -> None:
    settings = Settings.from_env()
    if settings.mongo_uri.startswith("mongomock://"):
        sys.exit("In-memory mode cannot be seeded from a separate process. Start the API with SEED_DEMO=1 instead.")
    if settings.sheet_bridge_url:
        sys.exit("Refusing to seed demo jobs while SHEET_BRIDGE_WEBAPP_URL is set.")
    client, db = connect(settings.mongo_uri)
    if "--reset" in sys.argv:
        # Removes demo records only.
        await db.jobs.delete_many({"_id": {"$in": [j[0] for j in JOBS]}})
        await db.events.delete_many({"job_ref": {"$in": [j[0] for j in JOBS]}})
    pin = demo_pin()
    await seed(db, pin)
    await client.close()
    print(f"Seeded demo data. Partner logins 0000000001 / 0000000002, PIN {pin}")


if __name__ == "__main__":
    asyncio.run(main())
