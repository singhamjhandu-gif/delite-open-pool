from datetime import datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def aware(value: datetime) -> datetime:
    """The in-memory double returns naive UTC datetimes; a real client returns aware ones."""
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def ist_stamp(moment: datetime) -> str:
    return aware(moment).astimezone(IST).strftime("%Y-%m-%d %H:%M:%S")


def ist_hhmm(moment: datetime) -> str:
    return aware(moment).astimezone(IST).strftime("%H:%M")
