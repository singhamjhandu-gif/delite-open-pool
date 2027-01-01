"""Client for the Apps Script Web App. Contract: docs/SHEET_CONTRACT.md.

With no URL configured this is a mock: it records calls and touches nothing.
Apps Script cannot read request headers, so the secret travels in the JSON body.
"""
import logging

import httpx

log = logging.getLogger("delite.sheet")


class SheetBridge:
    def __init__(self, url: str, secret: str):
        self.url, self.secret = url, secret
        self.mock_calls: list[dict] = []

    @property
    def mock(self) -> bool:
        return not self.url

    async def _post(self, body: dict) -> dict:
        async with httpx.AsyncClient(timeout=15, follow_redirects=True) as client:
            response = await client.post(self.url, json={**body, "secret": self.secret})
            response.raise_for_status()
            return response.json()

    async def write_claim(self, *, job_ref: str, station: str, col_q: str, col_t: str, col_u: str) -> str:
        """Return "ok", "mock", "conflict" (ops already assigned the row) or "failed"."""
        body = {
            "action": "claim",
            "job_ref": job_ref,
            "station": station,
            "values": {"Q": col_q, "S": "DISPATCHED", "T": col_t, "U": col_u},
        }
        if self.mock:
            self.mock_calls.append(body)
            return "mock"
        try:
            result = await self._post(body)
        except (httpx.HTTPError, ValueError) as error:
            # Log the type only: exception text can contain the bridge URL.
            log.error("claim write-back failed for %s: %s", job_ref, type(error).__name__)
            return "failed"
        if result.get("ok") is True:
            return "ok"
        return "conflict" if result.get("code") == "ALREADY_ASSIGNED" else "failed"

    async def fetch_fleet(self) -> list[dict] | None:
        """Partner directory from the sheet, or None in mock mode."""
        if self.mock:
            return None
        result = await self._post({"action": "fleet"})
        if result.get("ok") is not True:
            raise ValueError("bridge refused fleet request")
        return result["partners"]
