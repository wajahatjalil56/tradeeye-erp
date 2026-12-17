"""Deterministic business-time arithmetic for the Pakistan pilot."""
from datetime import datetime, timedelta, timezone

PKT = timezone(timedelta(hours=5), "PKT")

def business_due(start, minutes, weekdays, open_minute, close_minute, holidays):
    """Return UTC due time; minutes are actual working minutes, not wall hours."""
    if start.tzinfo is None or minutes < 0:
        raise ValueError("Aware timestamp and non-negative duration required")
    if not weekdays or not set(weekdays) <= set(range(7)):
        raise ValueError("Invalid working days")
    if not 0 <= open_minute < close_minute <= 1440:
        raise ValueError("Invalid working hours")
    holidays = set(holidays)
    cursor = start.astimezone(PKT)
    remaining = timedelta(minutes=minutes)
    if not remaining:
        return start.astimezone(timezone.utc)
    # A bound prevents malformed calendars from hanging a worker.
    for _ in range(3660):
        midnight = datetime.combine(cursor.date(), datetime.min.time(), PKT)
        opening = midnight + timedelta(minutes=open_minute)
        closing = midnight + timedelta(minutes=close_minute)
        if cursor.weekday() in weekdays and cursor.date().isoformat() not in holidays:
            cursor = max(cursor, opening)
            if cursor < closing:
                available = closing - cursor
                if remaining <= available:
                    return (cursor + remaining).astimezone(timezone.utc)
                remaining -= available
        cursor = midnight + timedelta(days=1)
    raise ValueError("SLA exceeds calendar horizon")


def outcome(due, completed, as_of):
    if completed is not None:
        return "met" if completed <= due else "breached"
    return "breached" if as_of > due else "pending"


def sla_percent(met, breached):
    from decimal import Decimal
    return (Decimal(met) * 100 / (met + breached)).quantize(Decimal("0.01")) if met + breached else None
