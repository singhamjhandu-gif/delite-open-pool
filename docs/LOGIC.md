# v1 dispatch logic

## Job state machine

```
OPEN ──claim──▶ CLAIMED ──store confirms──▶ PICKED_UP ──Arrival OTP──▶ IN_PROGRESS
  ▲               │                                                        │ 4 proofs
  └─timeout/release┘                                                       ▼
OPEN ──cancel──▶ CANCELLED          CLEARED_FOR_PAYOUT ◀──scrap + kit + bank── SUBMITTED
```

`FALLBACK` is reachable only from `OPEN`/`CLAIMED`, and only through the sheet bridge (Col Q override or
write-back conflict). Every transition is a conditional update on the current status; anything else gets 409.
Loop 1 `DONE` records are left as history. Loop 1 `OPEN`/`CLAIMED` records are upgraded at startup.

## Claim rules

1. Partner active, online and mapped to the job's station. One claim request per partner at a time.
2. Jobs in `CLAIMED`, `PICKED_UP`, `IN_PROGRESS` are capped at `max_active_jobs_per_tech`.
3. A `SUBMITTED` job is **unreturned** while the store is still owed its scrap or tool kit. Bank verification
   does not count here: a rider is not blocked while Accounts has yet to check a payment.
4. Peak mode off (default or expired): any unreturned job blocks claiming.
5. Peak mode on: unreturned + active must not exceed `max_unreturned_submitted_jobs` before the claim.
6. The claim itself is one `find_one_and_update` on `status: "OPEN"`; exactly one concurrent request wins.

`CLAIMED` jobs past `pickup_deadline` return to `OPEN`: checked on job lists, claim and pickup confirm, and by
a 30-second background sweep. The ticket number stays with the job.

## What the partner sees

| Status | Shown |
|---|---|
| `OPEN` | payout, job type, area, distance, battery. No customer data |
| `CLAIMED` | plus store address/map and "Reach Store by" (IST). No customer data |
| `PICKED_UP` | plus customer name, phone, map, OTP entry |
| `IN_PROGRESS` | plus the 4 proof slots |
| `SUBMITTED` onwards | only what is still owed to the store |

The Arrival OTP is returned by admin endpoints only. Five wrong entries lock it; admin can override with a
reason. Store pickup is confirmed by an admin (there is no separate pickup code).

## Proofs

`new_battery_sn`, `old_battery_sn` (or `no_old_battery` with a reason), `vehicle_plate`, `payment_proof`.
Photos are compressed on the phone, uploaded one at a time and served only from
`GET /api/admin/jobs/{id}/proofs/{slot}` with an admin token.

## Payout

`rate_cards` holds versioned documents; one is active. A job freezes `payout_snapshot` when created.

```
extra_km_inr = max(0, ceil(distance_km) - included_km) * extra_per_km_inr
surge_inr    = (base_inr + extra_km_inr) * (night_pct + rain_pct), half rupees round up
final        = base + extra_km + surge + manual_boost + (sla_bonus if sla_hit) + admin_adjustment
```

Night surge is judged in IST at the time the job is created. `sla_hit` compares arrival (OTP or override) with
`sla_clock_start`. `distance_km` is hub to site, as entered by CS or sent by the sheet. If the sheet corrects the
distance or job type of an `OPEN` job, its snapshot is recalculated. `bonuses` are reference amounts: pay them as
an adjustment.

## Store return and clearance

`verify-return` accepts any subset of the checks, so Hub and Accounts can work separately. The job clears once
scrap (or no old battery), kit (returned or carried to another job) and `payment_verified_in_bank` all hold.
Drop-and-Swap at a second pickup records scrap and kit on the previous job and never touches payment.

## Audit

Admin actions are written to `events` (`type: "audit"`) with the admin username and time. All admins share one role.

## Metrics

| Metric | Definition |
|---|---|
| Time-to-Claim | Median seconds from `opened_at` to `claimed_at` |
| Manual Fallback Rate | Jobs that ever fell back ÷ all jobs |
| Repeat Claim Rate | Partners with 2+ claims ÷ partners with any claim |
| Clean Sync Rate | Successful write-backs ÷ attempted write-backs (mock and app-created excluded) |

## Sessions and login

JWT, 12 hours. Five wrong PINs or passwords lock that login for 15 minutes. PINs and passwords are stored as
salted scrypt hashes. Deactivating a partner blocks their session immediately. New riders start inactive.

## EN / TE copy

Partner strings live in `frontend/src/i18n.js`; claim refusals in `backend/app/routes/partner.py`. The admin view
is English only. Have a Telugu speaker from the field check the wording before rollout.

## Extension points

* `app/notifications.py` — posts `job_opened` / `job_boosted` to `ALERT_WEBHOOK_URL` if set. No customer data.
* `app/storage.py` — `PhotoStorage`; v1 writes to `backend/uploads/`.
