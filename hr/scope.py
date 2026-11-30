from django.conf import settings
from rest_framework.exceptions import PermissionDenied


def require_demo(feature):
    if not settings.HR_DEMO_MODE:
        raise PermissionDenied(f"{feature} is available only in HR demo mode.")


def require_payroll_release_scope():
    if not settings.HR_DEMO_MODE:
        raise PermissionDenied("Statutory payroll rules are unconfigured. Real payroll release is disabled.")
