# Sheet contract — sandbox `Copy of 4W`

> **Status: proposed.** The real `OpenPoolBridge.gs` was not available when this was written, so
> nothing here has been checked against it or against any sheet. Reconcile before connecting.
> `bridge/OpenPoolBridge.reference.gs` is a matching sketch. `Code.gs` is not changed.

Flags, both off: `SEND_WA_DISPATCH_ON_CLAIM: false`, `SEND_OPS_SCRAP_WA_ON_COMPLETE: false`.

## Columns

| Column | Content | App access |
|---|---|---|
| Q | Partner dropdown name | read (override), **write on claim** |
| R | Formula lookup | never written |
| S | Status | read `OPEN`, **write `DISPATCHED`** |
| T | Ticket `DEL-XXXX` | **write** |
| U | IST `YYYY-MM-DD HH:MM:SS` | **write** |
| V–Z, AN | Hub scrap scan | not used in Loop 1 |
| AA–AM, AO–AP | — | never written |
| AQ | Station filter | read |

Col Q values must match the dropdown's allowed strings exactly, including spaces and case.

### Still to confirm

Columns for job reference, area, distance, battery class, weight, model, customer name, phone and Maps
link. The job reference must stay the same when rows are sorted or inserted.

## Sheet → app

`POST {API}/api/bridge/webhook`, header `X-Bridge-Secret` (a `secret` body field also works).

```json
{"event": "JOB_OPEN", "data": {
  "job_ref": "SAMPLE-1", "station": "HUB-BZA", "area": "Sample Area", "distance_km": 4.2,
  "vehicle_class": "4W", "battery_class": "35Ah", "battery_weight_kg": 11.5,
  "battery_model": "SAMPLE DIN35", "customer_name": "Sample Customer",
  "customer_phone": "0000000000", "maps_url": "https://www.google.com/maps?q=0,0", "col_q": ""}}
```

```json
{"event": "MANUAL_OVERRIDE", "data": {"job_ref": "SAMPLE-1", "col_q": "NASEEM"}}
```

Replies: `{"ok": true, "result": "opened|updated|removed|ignored"}`; `401` bad secret; `422` invalid
fields (names only); `503` secret not configured.

## App → sheet

`POST SHEET_BRIDGE_WEBAPP_URL`. The secret is in the body because Apps Script cannot read headers.

```json
{"action": "claim", "secret": "…", "job_ref": "SAMPLE-1", "station": "HUB-BZA",
 "values": {"Q": "NASEEM", "S": "DISPATCHED", "T": "DEL-0001", "U": "2027-01-01 10:30:00"}}
```

The script must, under `LockService`, write only if Q is empty and S is `OPEN`:
`{"ok": true}`, otherwise `{"ok": false, "code": "ALREADY_ASSIGNED"}`.

```json
{"action": "fleet", "secret": "…"}
→ {"ok": true, "partners": [{"name": "Sample", "mobile": "0000000001",
     "stations": {"HUB-BZA": "NASEEM", "STN-MAG": "NASEEM BS"}}]}
```

Sync matches on mobile. It overwrites name and stations (including Admin edits), never PIN or active
flag. New partners arrive **inactive** with no PIN; set both in Admin. Nobody is removed by sync.

## Not written back

Pickup, OTP, photos and payout stay in the app. Col S remains `DISPATCHED`.

`JOB_OPEN` may carry an optional `job_type`; without it `2W`/`4W` map to `2W_SWAP`/`4W_SWAP`.

**Released claims:** the app has no "release" write, so the sheet keeps the old name. The next claim is listed
under Metrics → "Not written to the sheet" for ops to correct by hand. Jobs created in the app are never written.

## Manual fallback stays active

Ops can type a name in Col Q at any time. With the trigger installed, the job leaves the app. If the
trigger or API is down, the sheet still works by hand, and a late app claim is refused by the
Col Q check above.

Only Col Q removes a job. Cancelling by changing Col S alone does **not** remove it from Open Jobs.

## Ticket numbers

Set `TICKET_START` above the highest `DEL-` number already in the sheet.
