import asyncio
import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import Settings  # noqa: E402
from app.main import bootstrap, create_app  # noqa: E402
from app.security import hash_secret  # noqa: E402

SECRET = "test-only-bridge-secret-not-for-deployment"
ADMIN = {"username": "test-admin", "password": "test-only-password"}


class Harness:
    """Synchronous wrapper over the ASGI app; .loop also drives concurrent requests."""

    def __init__(self, app):
        self.app, self.db = app, app.state.db
        self.loop = asyncio.new_event_loop()
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")

    def run(self, coroutine):
        return self.loop.run_until_complete(coroutine)

    def request(self, method, url, **kwargs):
        return self.run(self.client.request(method, url, **kwargs))

    def partner(self, pid, mobile, stations, pin="1234"):
        self.run(self.db.partners.insert_one({
            "_id": pid, "mobile": mobile, "name": pid, "stations": stations,
            "active": True, "online": True, "pin_hash": hash_secret(pin),
        }))
        response = self.request("POST", "/api/partner/login", json={"mobile": mobile, "pin": pin})
        assert response.status_code == 200, response.text
        return {"Authorization": f"Bearer {response.json()['token']}"}

    def admin(self):
        token = self.request("POST", "/api/admin/login", json=ADMIN).json()["token"]
        return {"Authorization": f"Bearer {token}"}

    def webhook(self, event, data, secret=SECRET):
        return self.request("POST", "/api/bridge/webhook", json={"event": event, "data": data}, headers={"X-Bridge-Secret": secret})


def job(ref="JOB-1", station="HUB-BZA", **extra):
    return {
        "job_ref": ref, "station": station, "area": "Test Area", "distance_km": 5, "vehicle_class": "4W",
        "battery_class": "35Ah", "battery_weight_kg": 11, "battery_model": "SAMPLE DIN35",
        "customer_name": "Secret Customer", "customer_phone": "0000000099",
        "maps_url": "https://maps.example.test/?q=1.2345,6.7890", **extra,
    }


def make_harness(tmp_path, mongo_uri="mongomock://", **extra):
    settings = Settings(
        mongo_uri=mongo_uri, bridge_secret=SECRET, upload_dir=tmp_path / "uploads",
        admin_username=ADMIN["username"], admin_password=ADMIN["password"], **extra,
    )
    return Harness(create_app(settings))


@pytest.fixture
def api(tmp_path):
    harness = make_harness(tmp_path)
    harness.run(bootstrap(harness.app))
    yield harness
    harness.run(harness.client.aclose())
    harness.loop.close()
