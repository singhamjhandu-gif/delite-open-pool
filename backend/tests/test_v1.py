import asyncio
from datetime import datetime, timedelta

from app import jobs, rate_card
from app.timeutil import IST, utcnow
from conftest import job, to_pickup, to_submitted, upload

NOON = datetime(2027, 1, 1, 12, 0, tzinfo=IST)


def post(api, url, auth, body=None):
    return api.request("POST", url, headers=auth, json=body)


def open_jobs(api, *refs, **extra):
    for ref in refs:
        assert api.webhook("JOB_OPEN", job(ref, **extra)).json()["result"] == "opened"


def stored(api, ref):
    return api.run(api.db.jobs.find_one({"_id": ref}))


def claim(api, ref, auth):
    return post(api, f"/api/partner/jobs/{ref}/claim", auth)


def set_peak(api, admin, minutes):
    assert post(api, "/api/admin/rate-card/toggles", admin, {"peak_mode_minutes": minutes}).status_code == 200


def test_payout_formula():
    card = rate_card.default_card()
    day = rate_card.calculate_payout(card, "4W_SWAP", 5.8, NOON)
    assert (day["billable_km"], day["extra_km_inr"], day["surge_inr"], day["guaranteed_inr"], day["max_potential_inr"]) == (6, 24, 0, 174, 224)
    night = NOON.replace(hour=23)
    card["surges"]["rain_mode_on"] = True
    both = rate_card.calculate_payout(card, "4W_SWAP", 5.8, night, manual_boost_inr=100)
    # 50% of 174 only: neither the SLA bonus nor the boost is surged.
    assert (both["surge_inr"], both["guaranteed_inr"], both["max_potential_inr"]) == (87, 361, 411)
    card["surges"]["rain_mode_on"] = False
    assert rate_card.calculate_payout(card, "2W_SWAP", 1, night)["surge_inr"] == 33  # 32.5 rounds up
    assert rate_card.calculate_payout(card, "NOPE", 1, night) is None


def test_night_window_is_ist():
    surges = rate_card.default_card()["surges"]
    for clock, expected in (("19:59", False), ("20:00", True), ("06:59", True), ("07:00", False)):
        moment = datetime.fromisoformat(f"2027-01-01T{clock}:00+05:30")
        assert rate_card.is_night(surges, moment.astimezone(utcnow().tzinfo)) is expected, clock


def test_peak_helper_needs_flag_and_unexpired_time():
    card = rate_card.default_card()
    rules, now = card["global_rules"], utcnow()
    assert rate_card.is_claim_before_return_active(card, now) is False
    rules["allow_claim_before_return"] = True
    assert rate_card.is_claim_before_return_active(card, now) is False
    rules["allow_claim_before_return_expires_at"] = (now + timedelta(minutes=5)).isoformat()
    assert rate_card.is_claim_before_return_active(card, now) is True
    assert rate_card.is_claim_before_return_active(card, now + timedelta(minutes=5)) is False


def test_pickup_timeout_releases_and_codes_never_reach_partners(api):
    """Also proves mongomock supports the pickup_deadline filter used by auto-release."""
    one = api.partner("p1", "0000000001", {"HUB-BZA": "ONE"})
    two = api.partner("p2", "0000000002", {"HUB-BZA": "TWO"})
    admin = api.admin()
    open_jobs(api, "A")
    claimed = claim(api, "A", one).json()
    assert len(claimed["reach_by"]) == 5 and "customer_name" not in claimed
    doc = stored(api, "A")
    assert api.run(jobs.release_overdue(api.app.state)) == 0
    assert api.run(jobs.release_overdue(api.app.state, utcnow() + timedelta(minutes=13))) == 1
    assert stored(api, "A")["status"] == "OPEN" and "tech_id" not in stored(api, "A")

    # Lazy path: an overdue claim is freed by the next rider's request.
    assert claim(api, "A", one).status_code == 200 and doc["ticket_id"] == stored(api, "A")["ticket_id"]
    api.run(api.db.jobs.update_one({"_id": "A"}, {"$set": {"pickup_deadline": utcnow() - timedelta(seconds=1)}}))
    assert post(api, "/api/admin/jobs/A/confirm-pickup", admin, {}).status_code == 409
    assert claim(api, "A", two).status_code == 200

    otp = post(api, "/api/admin/jobs/A/confirm-pickup", admin, {"battery_serial_out": "SN1", "kit_id_out": "KIT-1"}).json()["start_job_otp"]
    for response in (api.request("GET", "/api/partner/jobs/active", headers=two), api.request("GET", "/api/partner/jobs/open", headers=two)):
        assert "otp" not in response.text.replace("otp_attempts_left", "") and "hub_pickup" not in response.text
        assert otp not in [str(v) for j in response.json()["jobs"] for v in j.values()]
    assert post(api, "/api/admin/jobs/A/release", admin).status_code == 409


def test_otp_locks_after_five_and_admin_override_needs_reason(api):
    one = api.partner("p1", "0000000001", {"HUB-BZA": "ONE"})
    admin = api.admin()
    open_jobs(api, "A")
    assert post(api, "/api/partner/jobs/A/verify-otp", one, {"otp": "1234"}).status_code == 404
    otp = to_pickup(api, "A", one, admin)["start_job_otp"]
    wrong = f"{(int(otp) + 1) % 10000:04d}"
    url = "/api/partner/jobs/A/verify-otp"
    assert [post(api, url, one, {"otp": wrong}).status_code for _ in range(5)] == [400] * 5
    assert post(api, url, one, {"otp": otp}).status_code == 429
    assert post(api, "/api/admin/jobs/A/override-otp", admin, {}).status_code == 422
    assert post(api, "/api/admin/jobs/A/override-otp", admin, {"reason": "   "}).status_code == 400
    done = post(api, "/api/admin/jobs/A/override-otp", admin, {"reason": "customer phone dead"}).json()
    assert done["status"] == "IN_PROGRESS" and done["sla_hit"] is True and done["otp_override_by"] == "test-admin"


def test_return_block_and_peak_mode_limit(api):
    one = api.partner("p1", "0000000001", {"HUB-BZA": "ONE"})
    admin = api.admin()
    open_jobs(api, "A", "B", "C")
    to_submitted(api, "A", one, admin, kit_id_out="KIT-1")
    blocked = claim(api, "B", one)
    assert blocked.status_code == 409 and blocked.json()["detail"]["code"] == "RETURN_REQUIRED"
    assert "scrap" in blocked.json()["detail"]["en"] and blocked.json()["detail"]["te"]
    gate = api.request("GET", "/api/partner/jobs/open", headers=one).json()["claim_gate"]
    assert gate["blocked"] == "RETURN_REQUIRED" and gate["unreturned"][0]["ticket_id"] == "DEL-0001"

    set_peak(api, admin, 60)
    assert claim(api, "B", one).status_code == 200
    third = claim(api, "C", one)
    assert third.status_code == 409 and third.json()["detail"]["en"] == "Maximum 1 unreturned job allowed during peak hours."

    # Returning scrap and kit unlocks claims even before Accounts verifies payment.
    set_peak(api, admin, 0)
    post(api, "/api/admin/jobs/B/release", admin)
    returned = post(api, "/api/admin/jobs/A/verify-return", admin, {"scrap_received": True, "kit_returned": True}).json()
    assert returned["status"] == "SUBMITTED"
    assert claim(api, "B", one).status_code == 200


def test_drop_and_swap_carries_the_kit_without_touching_payment(api):
    one = api.partner("p1", "0000000001", {"HUB-BZA": "ONE"})
    admin = api.admin()
    open_jobs(api, "A", "B")
    to_submitted(api, "A", one, admin, kit_id_out="KIT-1")
    set_peak(api, admin, 60)
    assert claim(api, "B", one).status_code == 200
    listed = api.request("GET", "/api/admin/jobs", headers=admin).json()["jobs"]
    card = next(j for j in listed if j["id"] == "B")["drop_and_swap"]
    assert card["previous_job_id"] == "A" and card["kit_id_out"] == "KIT-1"

    url = "/api/admin/jobs/B/confirm-pickup"
    assert post(api, url, admin, {}).json()["detail"]["code"] == "DROP_AND_SWAP"
    assert post(api, url, admin, {"drop_and_swap": {"previous_job_id": "A"}}).status_code == 409
    swap = {"previous_job_id": "A", "scrap_received": True, "kit_action": "carry_over"}
    picked = post(api, url, admin, {"kit_id_out": "KIT-9", "drop_and_swap": swap})
    assert picked.json()["kit_id_out"] == "KIT-1"
    first = stored(api, "A")
    assert first["scrap_received"] is True and first["kit_transferred_to_job_id"] == "B"
    assert "payment_verified_in_bank" not in first and first["status"] == "SUBMITTED"

    cleared = post(api, "/api/admin/jobs/A/verify-return", admin, {"payment_verified_in_bank": True}).json()
    assert cleared["status"] == "CLEARED_FOR_PAYOUT"


def test_clearance_needs_all_three_and_uses_the_frozen_snapshot(api):
    one = api.partner("p1", "0000000001", {"HUB-BZA": "ONE"})
    admin = api.admin()
    api.request("PATCH", "/api/admin/partners/p1", headers=admin, json={"upi_id": "rider@example"})
    open_jobs(api, "A")
    assert post(api, "/api/admin/jobs/A/boost", admin, {"manual_boost_inr": 25}).status_code == 200
    assert api.request("GET", "/api/partner/jobs/open", headers=one).json()["jobs"][0]["payout"] == 237
    to_submitted(api, "A", one, admin)
    assert post(api, "/api/admin/jobs/A/boost", admin, {"manual_boost_inr": 50}).status_code == 409
    api.run(api.db.rate_cards.update_one({}, {"$set": {"job_types.4W_SWAP.base_inr": 999}}))

    url = "/api/admin/jobs/A/verify-return"
    assert post(api, url, admin, {"scrap_received": True, "kit_returned": True}).json()["status"] == "SUBMITTED"
    assert post(api, url, admin, {"admin_adjustment_inr": -20}).status_code == 400
    assert post(api, url, admin, {"admin_adjustment_inr": -999, "adjustment_reason": "x"}).status_code == 400
    body = {"payment_verified_in_bank": True, "bank_utr_note": "U1", "admin_adjustment_inr": -20, "adjustment_reason": "late kit"}
    cleared = post(api, url, admin, body).json()
    assert cleared["status"] == "CLEARED_FOR_PAYOUT" and cleared["final_payable_inr"] == 150 + 12 + 25 + 50 - 20
    assert post(api, url, admin, body).status_code == 409

    queue = api.request("GET", "/api/admin/payouts", headers=admin).json()
    assert queue["total_inr"] == 217 and queue["payouts"][0]["upi_id"] == "rider@example"
    assert queue["payouts"][0]["settlement_due"].endswith("T11:00:00+05:30")
    assert post(api, "/api/admin/jobs/A/paid-out", admin, {"paid_out": True}).status_code == 200
    assert api.request("GET", "/api/admin/payouts", headers=admin).json()["payouts"] == []


def test_late_arrival_forfeits_sla_bonus(api):
    one = api.partner("p1", "0000000001", {"HUB-BZA": "ONE"})
    admin = api.admin()
    open_jobs(api, "A")
    otp = to_pickup(api, "A", one, admin)["start_job_otp"]
    api.run(api.db.jobs.update_one({"_id": "A"}, {"$set": {"claimed_at": utcnow() - timedelta(minutes=31)}}))
    post(api, "/api/partner/jobs/A/verify-otp", one, {"otp": otp})
    assert stored(api, "A")["sla_hit"] is False
    assert rate_card.final_payable(stored(api, "A")["payout_snapshot"], False)["sla_bonus_inr"] == 0


def test_admin_create_cancel_and_illegal_transitions(api):
    one = api.partner("p1", "0000000001", {"HUB-BZA": "ONE"})
    admin = api.admin()
    new = {"station": "hub-bza", "area": "A", "distance_km": 2, "job_type": "JUMPSTART", "customer_name": "C",
           "customer_phone": "0000000000", "maps_url": "https://maps.example.test"}
    created = post(api, "/api/admin/jobs", admin, new)
    assert created.status_code == 201 and created.json()["payout_snapshot"]["max_potential_inr"] == 120
    ref = created.json()["id"]
    assert post(api, "/api/admin/jobs", admin, {**new, "job_type": "NOPE"}).status_code == 400
    for action in ("release", "confirm-pickup", "override-otp", "verify-return", "paid-out"):
        body = {"reason": "test", "paid_out": True}
        assert post(api, f"/api/admin/jobs/{ref}/{action}", admin, body).status_code == 409, action
    assert post(api, f"/api/admin/jobs/{ref}/cancel", admin).json()["cancelled_by"] == "test-admin"
    assert claim(api, ref, one).status_code == 409
    assert api.app.state.bridge.mock_calls == []


def test_partner_token_is_forbidden_on_every_admin_route(api):
    one = api.partner("p1", "0000000001", {"HUB-BZA": "ONE"})
    checked = 0
    for path, methods in api.app.openapi()["paths"].items():
        if not path.startswith("/api/admin/") or path == "/api/admin/login":
            continue
        for method in methods:
            url = path.replace("{job_id}", "x").replace("{slot}", "y").replace("{partner_id}", "p1")
            assert api.request(method.upper(), url, headers=one, json={}).status_code == 403, (method, path)
            checked += 1
    assert checked >= 18


def test_same_rider_cannot_claim_two_jobs_at_once(api):
    one = api.partner("p1", "0000000001", {"HUB-BZA": "ONE"})
    open_jobs(api, "A", "B")

    async def both():
        return await asyncio.gather(*(api.client.post(f"/api/partner/jobs/{r}/claim", headers=one) for r in "AB"))

    assert sorted(r.status_code for r in api.run(both())) == [200, 409]
    assert api.run(api.db.jobs.count_documents({"status": "CLAIMED"})) == 1
    # The lock is released afterwards.
    assert "claim_lock" not in api.run(api.db.partners.find_one({"_id": "p1"}))


def test_released_sheet_job_is_not_dropped_by_its_own_echo(api):
    one = api.partner("p1", "0000000001", {"HUB-BZA": "ONE"})
    admin = api.admin()
    open_jobs(api, "A")
    # Give the claim a real write-back result so the sheet counts as written.
    async def ok(**_):
        return "ok"
    api.app.state.bridge.write_claim = ok
    claim(api, "A", one)
    post(api, "/api/admin/jobs/A/release", admin)
    assert api.webhook("MANUAL_OVERRIDE", {"job_ref": "A", "col_q": "ONE"}).json()["result"] == "ignored"
    claim(api, "A", one)
    assert stored(api, "A")["sync_status"] == "failed"  # listed for ops to correct by hand


def test_loop1_records_are_migrated(api):
    base = {"station": "HUB-BZA", "area": "A", "distance_km": 5, "vehicle_class": "4W", "opened_at": utcnow()}
    api.run(api.db.jobs.insert_many([
        {"_id": "OLD-OPEN", "status": "OPEN", **base},
        {"_id": "OLD-CLAIMED", "status": "CLAIMED", "claimed_by": "p1", "claimed_at": utcnow(), "payout": 170, **base},
    ]))
    api.run(jobs.migrate_legacy(api.db))
    assert stored(api, "OLD-OPEN")["payout_snapshot"]["job_type"] == "4W_SWAP"
    claimed = stored(api, "OLD-CLAIMED")
    assert claimed["tech_id"] == "p1" and claimed["pickup_deadline"] and "claimed_by" not in claimed
