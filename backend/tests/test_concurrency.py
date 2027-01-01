"""Claim race. Uses the in-memory double unless TEST_MONGO_URI points at a real server.

Against a real server it writes only records with a random prefix and station
code, and deletes exactly those. It never drops a collection. It does advance
the shared ticket counter by one per run.
"""
import asyncio
import os
import uuid

import pytest

from app.db import ensure_indexes
from conftest import job, make_harness


@pytest.fixture
def race(tmp_path):
    uri = os.getenv("TEST_MONGO_URI", "mongomock://")
    harness = make_harness(tmp_path, mongo_uri=uri)
    tag = "racetest-" + uuid.uuid4().hex[:8]
    harness.run(ensure_indexes(harness.db))
    yield harness, tag
    db = harness.db
    mobiles = [_mobile(tag, i) for i in range(2)]
    harness.run(db.partners.delete_many({"_id": {"$in": [f"{tag}-a", f"{tag}-b"]}}))
    harness.run(db.jobs.delete_many({"_id": tag}))
    harness.run(db.events.delete_many({"job_ref": tag}))
    harness.run(db.login_failures.delete_many({"_id": {"$in": [f"partner:{m}" for m in mobiles]}}))
    harness.run(harness.client.aclose())
    if uri.startswith("mongodb"):
        harness.run(harness.app.state.client.close())
    harness.loop.close()


def _mobile(tag, index):
    return f"000{int(tag[-8:], 16) % 10**6:06d}{index}"


def test_concurrent_claim_gives_one_200_and_one_409(race, monkeypatch):
    api, tag = race
    station = tag.upper()
    first = api.partner(f"{tag}-a", _mobile(tag, 0), {station: "A"})
    second = api.partner(f"{tag}-b", _mobile(tag, 1), {station: "B"})
    assert api.webhook("JOB_OPEN", job(tag, station)).json()["result"] == "opened"

    # Hold both requests just before the atomic update, so both have already
    # seen the job as OPEN. Only the conditional filter can separate them.
    jobs_type = type(api.db.jobs)
    original = jobs_type.find_one_and_update
    waiting, release = [], asyncio.Event()

    async def gated(self, query, update, *args, **kwargs):
        if query.get("status") == "OPEN":
            waiting.append(1)
            if len(waiting) == 2:
                release.set()
            await asyncio.wait_for(release.wait(), 10)
        return await original(self, query, update, *args, **kwargs)

    monkeypatch.setattr(jobs_type, "find_one_and_update", gated)

    async def both():
        url = f"/api/partner/jobs/{tag}/claim"
        return await asyncio.gather(api.client.post(url, headers=first), api.client.post(url, headers=second))

    responses = api.run(both())
    assert len(waiting) == 2
    assert sorted(r.status_code for r in responses) == [200, 409]
    assert len(api.app.state.bridge.mock_calls) == 1
