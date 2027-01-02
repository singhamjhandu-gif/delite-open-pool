import logging
import os
import secrets
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

BACKEND_DIR = Path(__file__).resolve().parent.parent
DB_NAME = "delite_d2c"
log = logging.getLogger("delite")


def _real(value: str | None) -> str:
    """Treat unset values and untouched <placeholders> as empty."""
    value = (value or "").strip()
    return "" if value.startswith("<") else value


@dataclass
class Settings:
    mongo_uri: str = "mongomock://"
    jwt_secret: str = field(default_factory=lambda: secrets.token_urlsafe(48))
    bridge_secret: str = ""
    sheet_bridge_url: str = ""
    admin_username: str = ""
    admin_password: str = ""
    ticket_start: int = 1
    upload_dir: Path = BACKEND_DIR / "uploads"
    # Synthetic defaults; set the real store in the environment.
    store_name: str = "Demo Store"
    store_address: str = "Demo Street, Vijayawada"
    store_maps_url: str = "https://www.google.com/maps?q=0,0"
    alert_webhook_url: str = ""

    @classmethod
    def from_env(cls) -> "Settings":
        load_dotenv(BACKEND_DIR / ".env")
        env = lambda name: _real(os.getenv(name))
        jwt_secret = env("JWT_SECRET")
        if not jwt_secret:
            log.warning("JWT_SECRET unset: using a random one; logins reset on restart.")
            jwt_secret = secrets.token_urlsafe(48)
        uri = env("MONGO_URI")
        if not uri:
            log.warning("MONGO_URI unset: using an in-memory database; data is lost on restart.")
        return cls(
            mongo_uri=uri or "mongomock://",
            jwt_secret=jwt_secret,
            bridge_secret=env("BRIDGE_SECRET"),
            sheet_bridge_url=env("SHEET_BRIDGE_WEBAPP_URL"),
            admin_username=env("ADMIN_USERNAME"),
            admin_password=env("ADMIN_PASSWORD"),
            ticket_start=int(env("TICKET_START") or 1),
            store_name=env("STORE_NAME") or cls.store_name,
            store_address=env("STORE_ADDRESS") or cls.store_address,
            store_maps_url=env("STORE_MAPS_URL") or cls.store_maps_url,
            alert_webhook_url=env("ALERT_WEBHOOK_URL"),
        )
