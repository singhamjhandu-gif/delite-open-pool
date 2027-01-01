# Loop 1 logic

## Job state machine

```
            JOB_OPEN                 claim (atomic)              photo + Job Done
  (none) ───────────────▶ OPEN ─────────────────────▶ CLAIMED ─────────────────▶ DONE
                           │                            │
                           │ manual Col Q               │ manual Col Q (different name),
                           ▼                            ▼ or sheet says ALREADY_ASSIGNED
                        FALLBACK ◀──────────────────────┘
                           │
                           └── JOB_OPEN with empty Col Q ──▶ OPEN
```

* `JOB_OPEN` on an `OPEN` job refreshes its fields. On `CLAIMED` or `DONE` it is ignored.
* `JOB_OPEN` carrying a non-empty `col_q` is treated as a manual override.
* An override whose value equals the name the app wrote is ignored (it is our own value).
* `DONE` is final.

## Atomic claim

1. Partner must be active and online, and have a mapping for the job's station.
2. One conditional update: `{_id, status: "OPEN", station ∈ partner stations}` → `CLAIMED`.
   Exactly one concurrent request matches; the others get **409**.
3. Only the winner gets a ticket (`DEL-0001`, from an atomic counter) and writes to the sheet.
4. Write-back result:

| Result | Meaning | Claim |
|---|---|---|
| `ok` | Sheet updated | stands |
| `mock` | No bridge URL | stands |
| `failed` | Timeout or error; sheet state unknown | stands, listed in Admin as not written |
| `conflict` | Sheet row already assigned | released to `FALLBACK`, partner gets 409 and no customer data |

A partner may hold several active jobs. Loop 1 sets no limit.

## Station filtering

A partner sees a job when all hold: partner online, job `OPEN`, job `station` (Col AQ) is a key in the
partner's station map, and a fee rule exists for the job's vehicle class. Station codes are uppercased
when saved by Admin or fleet sync; the sheet must send them uppercase (`HUB-BZA`, `STN-MAG`, `STN-BZA`).

## Customer data

Before claim the API returns only: `id`, `payout`, `area`, `distance_km`, `battery_class`,
`battery_weight_kg`, `battery_model`. `customer_name`, `customer_phone` and `maps_url` are returned
only to the partner holding the claim, and stop being returned once the job is `DONE` or `FALLBACK`.
`area` must be a coarse locality, never a street address.

## Payout

`base_fee + extra` of the first band with `up_to_km ≥ distance`; beyond the last band, the last extra.
Open cards use the current rules; the amount is frozen at claim.

## Metrics

| Metric | Definition |
|---|---|
| Time-to-Claim | Median seconds from `opened_at` to `claimed_at` |
| Manual Fallback Rate | Jobs that ever fell back ÷ all jobs |
| Repeat Claim Rate | Partners with 2+ claims ÷ partners with any claim |
| Clean Sync Rate | Successful write-backs ÷ attempted write-backs (mock ones excluded) |

"Repeat Claim Rate" is an interpretation; change `routes/admin.py` if you meant something else.

## Sessions and login

JWT, 12 hours. Five wrong PINs or passwords lock that login for 15 minutes. PINs and passwords are
stored as salted scrypt hashes. Deactivating a partner blocks their existing session immediately.

## EN / TE copy keys

Strings live in `frontend/src/i18n.js`. The admin view is English only.

`brand login logout mobile pin online offline openJobs activeJob km kg claim claiming noJobs goOnline
noActive customer call maps addPhoto photoReady jobDone sending doneOk taken badLogin locked inactive
network error`

Have a Telugu speaker from the field check the wording before rollout.

## Extension points (Loop 2+)

* `app/notifications.py` — `Notifier.job_opened()`, currently a no-op (micro-waves, FCM).
* `app/storage.py` — `PhotoStorage`; Loop 1 writes to `backend/uploads/` and never serves the files.
