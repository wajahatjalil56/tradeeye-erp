from decimal import Decimal, ROUND_HALF_UP
from datetime import datetime, time, timedelta, timezone
from .registry import sha

PKT = timezone(timedelta(hours=5), "PKT")
D = Decimal
MAX_SOURCE_ROWS = 20000

class SourceUnavailable(Exception):
    pass

def decimal_string(value, rounding=ROUND_HALF_UP):
    if value is None:
        return None
    value = D(str(value))
    if not value.is_finite():
        raise SourceUnavailable("Non-finite source value")
    return format(value.quantize(D("0.01"), rounding=rounding), "f")

def ratio(num, den, scale=100):
    if den < 0:
        raise SourceUnavailable("Negative denominator")
    return None if den == 0 else D(num)*D(scale)/D(den)

def dates(start,end):
    if end <= start or (end-start).days > 366:
        raise ValueError("Use a positive date window of at most 366 days")
    if end > datetime.now(PKT).date()+timedelta(days=1):
        raise ValueError("End cannot exceed tomorrow in Pakistan time")
    return datetime.combine(start,time.min,PKT),datetime.combine(end,time.min,PKT)

def result(rows, num, den=None, *, scale=100, suppressed=False, extra=None, rounding=ROUND_HALF_UP):
    """Canonical snapshot, source IDs and checksum from the same collected rows."""
    if len(rows)>MAX_SOURCE_ROWS:
        raise SourceUnavailable("Source exceeds pilot row limit; use a narrower period/scope")
    value = (ratio(num,den,scale) if den is not None else D(num)) if rows and not suppressed else None
    status = "suppressed" if suppressed else ("no_data" if value is None else "ready")
    # Suppression must hide all numerators, denominators, source IDs and counts.
    body = {"status":status,"value":decimal_string(value,rounding),
            "numerator":None if suppressed or not rows else decimal_string(num),
            "denominator":None if suppressed or not rows else decimal_string(den),
            "source_count":None if suppressed else len(rows),
            "source_digest":sha(rows),
            "source_ids":[] if suppressed else [str(row[0]) for row in rows],
            "details":{} if suppressed else (extra or {})}
    return body
