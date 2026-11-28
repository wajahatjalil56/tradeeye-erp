from django.utils.dateparse import parse_datetime
from rest_framework.exceptions import ValidationError

from .models import HRRecord


FIELDS = {
    "requisition": {"title"}, "candidate": {"name", "requisition"},
    "shift": {"start", "end"}, "overtime": {"shift", "units"},
    "appraisal": {"score", "summary"}, "course": {"title"}, "training": {"course", "outcome"},
    "attendance_correction": {"present", "reason"}, "overtime_rule": {"hourly_rate"},
}
LINKS = {"candidate": ("requisition", "requisition"), "training": ("course", "course"),
         "overtime": ("shift", "shift")}


def shift_times(payload):
    from django.utils import timezone

    try:
        start, end = (parse_datetime(payload[key]) for key in ("start", "end"))
        if not start or not end or timezone.is_naive(start) or timezone.is_naive(end) or end <= start:
            raise ValueError()
    except (KeyError, TypeError, ValueError) as exc:
        raise ValidationError("Shift requires ordered timezone-aware start and end timestamps") from exc
    return start, end


def validate_payload(kind, payload, day):
    from django.utils import timezone

    from .advanced import money

    if kind not in FIELDS:
        return
    if payload.keys() != FIELDS[kind]:
        raise ValidationError({"payload": f"Expected fields: {', '.join(sorted(FIELDS[kind]))}"})
    for field in ("title", "name", "summary", "outcome", "reason"):
        if field in payload and (not isinstance(payload[field], str) or not payload[field].strip()):
            raise ValidationError({field: "Provide text"})
    if kind in LINKS:
        field, _ = LINKS[kind]
        if type(payload[field]) is not int or not 0 < payload[field] <= 2**63 - 1:
            raise ValidationError({field: "Provide a valid record ID"})
    if kind == "shift":
        start, _ = shift_times(payload)
        if timezone.localdate(start) != day:
            raise ValidationError("Shift day must match the local start date")
    if kind == "appraisal" and not 1 <= money(payload["score"]) <= 5:
        raise ValidationError("Appraisal score must be between 1 and 5")
    if kind == "attendance_correction" and type(payload["present"]) is not bool:
        raise ValidationError("Provide a present flag")
    if kind == "overtime_rule" and money(payload["hourly_rate"]) <= 0:
        raise ValidationError("Hourly rate must be positive")


def verify_approval(obj):
    from .advanced import money
    from .models import Attendance

    scope = HRRecord.objects.filter(
        tenant_id=obj.tenant_id, entity_id=obj.entity_id, checker__isnull=False,
    )
    validate_payload(obj.kind, obj.payload, obj.day)
    if obj.kind in LINKS:
        field, linked_kind = LINKS[obj.kind]
        linked = scope.filter(pk=obj.payload[field], kind=linked_kind).first()
        if linked is None or linked.day > obj.day:
            raise ValidationError("An approved linked record in this legal entity is required")
        if obj.kind == "overtime":
            if linked.employee_id != obj.employee_id or linked.day != obj.day or money(obj.payload["units"]) > 24:
                raise ValidationError("Overtime must belong to the employee's scheduled shift")
            if scope.filter(kind="overtime", payload__shift=linked.pk).exists():
                raise ValidationError("This shift already has approved overtime")
    if obj.kind == "shift":
        start, end = shift_times(obj.payload)
        for shift in scope.filter(kind="shift", employee_id=obj.employee_id):
            existing_start, existing_end = shift_times(shift.payload)
            if start < existing_end and existing_start < end:
                raise ValidationError("Shift overlaps the employee's roster")
    if obj.kind == "attendance_correction":
        # Preserve the original attendance row. The approved correction is its audit history.
        if not Attendance.objects.filter(employee_id=obj.employee_id, day=obj.day).exists():
            raise ValidationError("An attendance record is required before correction")
