from pymongo import AsyncMongoClient

from .config import DB_NAME


def connect(uri: str):
    """Return (client, database). "mongomock://" gives an isolated in-memory double."""
    if uri.startswith("mongomock://"):
        from mongomock_motor import AsyncMongoMockClient

        client = AsyncMongoMockClient()
    else:
        client = AsyncMongoClient(uri, serverSelectionTimeoutMS=5000, tz_aware=True)
    return client, client[DB_NAME]


async def ensure_indexes(db) -> None:
    await db.partners.create_index("mobile", unique=True)
    await db.jobs.create_index([("status", 1), ("station", 1)])
    await db.jobs.create_index([("tech_id", 1), ("status", 1)])
    await db.rate_cards.create_index("version", unique=True)
    await db.events.create_index([("type", 1), ("job_ref", 1)])
