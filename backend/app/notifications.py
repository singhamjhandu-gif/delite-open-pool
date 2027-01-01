"""Placeholder for micro-wave notifications (Loop 2, Capacitor/FCM). Makes no external calls."""
from typing import Protocol


class Notifier(Protocol):
    async def job_opened(self, job_ref: str, station: str) -> None: ...


class NoopNotifier:
    async def job_opened(self, job_ref: str, station: str) -> None:
        return None
