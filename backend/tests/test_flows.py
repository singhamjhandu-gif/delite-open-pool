import json

from app.sheet_bridge import SheetBridge
from conftest import PNG, job, to_pickup, to_submitted, upload
PII = ("Secret Customer", "0000000099", "maps.example.test")


def test_health(api):
    response = api.request("GET", "/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "db": {"connected": True, "name": "delite_d2c", "mode": "memory"}, "sheet_bridge": "mock"}


def test_health_reports_unreachable_db_without_secrets(tmp_path):
    from conftest import make_harness

    harness = make_harness(tmp_path, mongo_uri="mongodb://user:hunter2@127.0.0.1:1/?serverSelectionTimeoutMS=200&connectTimeoutMS=200")
    response = harness.request("GET", "/health")
    assert response.status_code == 503 and response.json()["db"]["connected"] is False
    assert "hunter2" not in response.text
    harness.run(harness.app.state.client.close())
    harness.loop.close()


def test_pii_hidden_until_claim_and_only_for_claimer(api):
    mine = api.partner("p1", "0000000001", {"HUB-BZA": "ONE"})
    other = api.partner("p2", "0000000002", {"HUB-BZA": "TWO"})
    api.webhook("JOB_OPEN", job())

    listing = api.request("GET", "/api/partner/jobs/open", headers=mine)
    assert set(listing.json()["jobs"][0]) == {
        "id", "job_type", "payout", "sla_bonus_inr", "sla_mins", "surge_inr", "manual_boost_inr",
        "area", "distance_km", "battery_class", "battery_weight_kg", "battery_model"}
    assert not any(value in listing.text for value in PII)

    claimed = api.request("POST", "/api/partner/jobs/JOB-1/claim", headers=mine)
    # Customer data stays locked until the store confirms pickup.
    assert claimed.status_code == 200 and not any(value in claimed.text for value in PII)
    assert claimed.json()["ticket_id"] == "DEL-0001" and claimed.json()["store"]["name"] == "Demo Store"
    assert api.request("POST", "/api/admin/jobs/JOB-1/confirm-pickup", headers=api.admin(), json={}).status_code == 200
    assert all(v in api.request("GET", "/api/partner/jobs/active", headers=mine).text for v in PII)

    for url in ("/api/partner/jobs/open", "/api/partner/jobs/active"):
        assert not any(v in api.request("GET", url, headers=other).text for v in PII)
    loser = api.request("POST", "/api/partner/jobs/JOB-1/claim", headers=other)
    assert loser.status_code == 409 and not any(v in loser.text for v in PII)


def test_manual_override_removes_job_and_logs_fallback(api):
    auth = api.partner("p1", "0000000001", {"HUB-BZA": "ONE"})
    api.webhook("JOB_OPEN", job())
    assert api.webhook("MANUAL_OVERRIDE", {"job_ref": "JOB-1", "col_q": "OPS PICK"}).json()["result"] == "removed"
    assert api.request("GET", "/api/partner/jobs/open", headers=auth).json()["jobs"] == []
    assert api.request("POST", "/api/partner/jobs/JOB-1/claim", headers=auth).status_code == 409
    events = api.run(api.db.events.find({"type": "fallback"}).to_list(None))
    assert [(e["job_ref"], e["reason"]) for e in events] == [("JOB-1", "manual_col_q")]
    metrics = api.request("GET", "/api/admin/metrics", headers=api.admin()).json()
    assert metrics["manual_fallback_rate_pct"] == 100.0


def test_override_after_claim_wins_but_own_echo_is_ignored(api):
    auth = api.partner("p1", "0000000001", {"HUB-BZA": "ONE"})
    api.webhook("JOB_OPEN", job())
    api.request("POST", "/api/partner/jobs/JOB-1/claim", headers=auth)
    assert api.webhook("MANUAL_OVERRIDE", {"job_ref": "JOB-1", "col_q": "ONE"}).json()["result"] == "ignored"
    assert api.webhook("JOB_OPEN", job()).json()["result"] == "ignored"
    assert api.webhook("MANUAL_OVERRIDE", {"job_ref": "JOB-1", "col_q": "OPS PICK"}).json()["result"] == "removed"
    assert api.request("GET", "/api/partner/jobs/active", headers=auth).json()["jobs"] == []


def test_station_specific_dropdown_name_is_written_back(api):
    auth = api.partner("p1", "0000000001", {"HUB-BZA": "NASEEM", "STN-MAG": "NASEEM BS"})
    for ref, station in (("HUB", "HUB-BZA"), ("MAG", "STN-MAG"), ("BZA", "STN-BZA")):
        api.webhook("JOB_OPEN", job(ref, station))
    visible = {j["id"] for j in api.request("GET", "/api/partner/jobs/open", headers=auth).json()["jobs"]}
    assert visible == {"HUB", "MAG"}
    assert api.request("POST", "/api/partner/jobs/BZA/claim", headers=auth).status_code == 404
    assert api.request("POST", "/api/partner/jobs/HUB/claim", headers=auth).status_code == 200
    # One active job at a time; releasing the first frees the technician.
    assert api.request("POST", "/api/partner/jobs/MAG/claim", headers=auth).status_code == 409
    assert api.request("POST", "/api/admin/jobs/HUB/release", headers=api.admin()).status_code == 200
    assert api.request("POST", "/api/partner/jobs/MAG/claim", headers=auth).status_code == 200
    calls = api.app.state.bridge.mock_calls
    assert [(c["job_ref"], c["values"]["Q"]) for c in calls] == [("HUB", "NASEEM"), ("MAG", "NASEEM BS")]
    assert all(set(c["values"]) == {"Q", "S", "T", "U"} and c["values"]["S"] == "DISPATCHED" for c in calls)


def test_offline_partner_sees_nothing_and_cannot_claim(api):
    auth = api.partner("p1", "0000000001", {"HUB-BZA": "ONE"})
    api.webhook("JOB_OPEN", job())
    api.request("PUT", "/api/partner/availability", headers=auth, json={"online": False})
    assert api.request("GET", "/api/partner/jobs/open", headers=auth).json() == {"online": False, "jobs": []}
    assert api.request("POST", "/api/partner/jobs/JOB-1/claim", headers=auth).status_code == 403


def test_sheet_conflict_withholds_customer_and_failure_is_reported(api, monkeypatch):
    auth = api.partner("p1", "0000000001", {"HUB-BZA": "ONE"})
    bridge = api.app.state.bridge = SheetBridge("https://bridge.example.test", "s")
    outcomes = iter([{"ok": False, "code": "ALREADY_ASSIGNED"}, {"ok": False}])

    async def fake_post(body):
        return next(outcomes)

    monkeypatch.setattr(bridge, "_post", fake_post)
    api.webhook("JOB_OPEN", job("A"))
    api.webhook("JOB_OPEN", job("B"))
    conflict = api.request("POST", "/api/partner/jobs/A/claim", headers=auth)
    assert conflict.status_code == 409 and not any(v in conflict.text for v in PII)
    assert api.request("POST", "/api/partner/jobs/B/claim", headers=auth).status_code == 200
    metrics = api.request("GET", "/api/admin/metrics", headers=api.admin()).json()
    assert metrics["clean_sync_rate_pct"] == 0.0
    assert [u["job_ref"] for u in metrics["unsynced"]] == ["B"]


def test_submit_needs_all_four_proofs_and_ownership(api):
    mine = api.partner("p1", "0000000001", {"HUB-BZA": "ONE"})
    other = api.partner("p2", "0000000002", {"HUB-BZA": "TWO"})
    admin = api.admin()
    api.webhook("JOB_OPEN", job())
    submit = "/api/partner/jobs/JOB-1/submit"
    otp = to_pickup(api, "JOB-1", mine, admin)["start_job_otp"]
    assert upload(api, "JOB-1", "new_battery_sn", mine).status_code == 409  # before the OTP
    api.request("POST", "/api/partner/jobs/JOB-1/verify-otp", headers=mine, json={"otp": otp})
    assert upload(api, "JOB-1", "new_battery_sn", other).status_code == 404
    assert upload(api, "JOB-1", "new_battery_sn", mine, b"not an image").status_code == 415
    for slot in ("new_battery_sn", "vehicle_plate", "payment_proof"):
        assert upload(api, "JOB-1", slot, mine, payment_ref_utr="UTR1").status_code == 200
    refused = api.request("POST", submit, headers=mine, json={})
    assert refused.status_code == 400 and refused.json()["detail"]["missing"] == ["old_battery_sn"]
    url = "/api/partner/jobs/JOB-1/no-old-battery"
    assert api.request("PUT", url, headers=mine, json={"no_old_battery": True}).status_code == 400
    assert api.request("PUT", url, headers=mine, json={"no_old_battery": True, "reason": "customer_kept"}).status_code == 200
    # Re-taking a photo replaces the file instead of piling up.
    assert upload(api, "JOB-1", "vehicle_plate", mine).status_code == 200
    assert len(list(api.app.state.settings.upload_dir.iterdir())) == 3
    assert api.request("POST", submit, headers=mine, json={}).status_code == 200
    assert api.request("POST", submit, headers=mine, json={}).status_code == 409

    photo = "/api/admin/jobs/JOB-1/proofs/vehicle_plate"
    assert api.request("GET", photo).status_code == 401
    assert api.request("GET", photo, headers=mine).status_code == 403
    served = api.request("GET", photo, headers=admin)
    assert served.status_code == 200 and served.content == PNG and served.headers["cache-control"] == "no-store"
    assert api.request("GET", "/api/admin/jobs/JOB-1/proofs/old_battery_sn", headers=admin).status_code == 404


def test_auth_boundaries(api):
    partner = api.partner("p1", "0000000001", {"HUB-BZA": "ONE"})
    assert api.webhook("JOB_OPEN", job(), secret="wrong").status_code == 401
    assert api.request("GET", "/api/admin/partners", headers=partner).status_code == 403
    assert api.request("GET", "/api/admin/partners").status_code == 401
    bad = {"mobile": "0000000001", "pin": "9999"}
    codes = [api.request("POST", "/api/partner/login", json=bad).status_code for _ in range(6)]
    assert codes == [401] * 5 + [429]
    invalid = api.webhook("JOB_OPEN", job(customer_phone="Secret Customer"))
    assert invalid.status_code == 422 and "Secret" not in invalid.text


def test_admin_edits_rate_card_and_partners(api):
    auth = api.partner("p1", "0000000001", {"HUB-BZA": "ONE"})
    admin = api.admin()
    api.webhook("JOB_OPEN", job())
    card = api.request("GET", "/api/admin/rate-card", headers=admin).json()
    card["job_types"]["4W_SWAP"]["base_inr"] = 200
    body = {"base_version": card["version"], **{k: card[k] for k in ("global_rules", "job_types", "surges", "bonuses")}}
    assert api.request("PUT", "/api/admin/rate-card", headers=admin, json=body).status_code == 200
    assert api.request("PUT", "/api/admin/rate-card", headers=admin, json=body).status_code == 409  # stale base
    assert api.run(api.db.rate_cards.count_documents({"is_active": True})) == 1
    # The open job keeps its frozen snapshot; only new jobs use the new card.
    api.webhook("JOB_OPEN", job("JOB-2"))
    listed_jobs = api.request("GET", "/api/partner/jobs/open", headers=auth).json()["jobs"]
    assert {j["id"]: j["payout"] for j in listed_jobs} == {"JOB-1": 212, "JOB-2": 262}
    listed = api.request("GET", "/api/admin/partners", headers=admin)
    assert "0000000001" not in json.dumps(listed.json()) and "pin_hash" not in listed.text
    api.request("PATCH", "/api/admin/partners/p1", headers=admin, json={"active": False})
    assert api.request("GET", "/api/partner/jobs/open", headers=auth).status_code == 403
    assert api.request("POST", "/api/admin/fleet/sync", headers=admin).json()["mode"] == "mock"
