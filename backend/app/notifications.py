"""Optional wake-up alerts (e.g. AiSensy/WhatsApp later). No-op unless ALERT_WEBHOOK_URL is set.

Delivery is fire-and-forget: a slow or failing hook never delays or fails a request.
Payloads carry no customer data.
"""
import asyncio
import logging

import httpx

log = logging.getLogger("delite.alerts")


class Notifier:
    def __init__(self, url: str = ""):
        self.url = url
        self._tasks: set[asyncio.Task] = set()

    def emit(self, event: str, job: dict) -> None:
        if not self.url:
            return
        snapshot = job.get("payout_snapshot") or {}
        body = {
            "event": event, "job_id": job["_id"], "station": job.get("station"), "area": job.get("area"),
            "job_type": job.get("job_type"), "max_potential_inr": snapshot.get("max_potential_inr"),
        }
        task = asyncio.create_task(self._post(body))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _post(self, body: dict) -> None:
        try:
            async with httpx.AsyncClient(timeout=5) as client:
                (await client.post(self.url, json=body)).raise_for_status()
        except Exception as error:
            # Type only: exception text can contain the webhook URL.
            log.warning("alert webhook failed: %s", type(error).__name__)
