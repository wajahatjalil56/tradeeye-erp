from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework import mixins, serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from identity.models import LegalEntity

from . import services
from .models import Attendance, Employee, Leave, Payroll, Payslip, Salary


class TenantInput(serializers.ModelSerializer):
    def get_fields(self):
        fields = super().get_fields()
        tenant = getattr(self.context.get("request"), "tenant", None)
        for field in fields.values():
            if isinstance(field, serializers.PrimaryKeyRelatedField) and field.queryset is not None:
                field.queryset = field.queryset.filter(tenant=tenant)
        return fields


class EmployeeData(TenantInput):
    class Meta:
        model = Employee
        fields = ["id", "entity", "org_unit", "code", "name", "position", "active"]
        read_only_fields = ["active"]


class AttendanceData(TenantInput):
    class Meta:
        model = Attendance
        fields = ["id", "employee", "day", "present"]

    def validate_day(self, value):
        if value != timezone.localdate():
            raise ValidationError("Only current-day attendance is allowed")
        return value


class LeaveData(TenantInput):
    class Meta:
        model = Leave
        fields = ["id", "employee", "start", "end", "approved"]
        read_only_fields = ["approved"]

    def validate(self, data):
        if data["end"] < data["start"] or data["start"] < timezone.localdate():
            raise ValidationError("Invalid leave dates")
        return data


class SalaryData(TenantInput):
    class Meta:
        model = Salary
        fields = ["id", "employee", "effective", "basic", "allowance", "deduction"]

    def validate(self, data):
        if data["basic"] <= 0 or min(data["allowance"], data["deduction"]) < 0 or (
            data["deduction"] > data["basic"] + data["allowance"]
        ):
            raise ValidationError("Invalid salary amounts")
        return data


class EmployeeRecordView(
    mixins.ListModelMixin, mixins.RetrieveModelMixin, mixins.CreateModelMixin, viewsets.GenericViewSet,
):
    def get_queryset(self):
        tenant = getattr(self.request, "tenant", None)
        if tenant is None:
            return self.queryset.none()
        services.require(self.request.user, tenant, f"{self.resource}_read")
        if self.resource == "employee":
            return self.queryset.filter(tenant=tenant, entity__tenant=tenant, org_unit__tenant=tenant).order_by("pk")
        return self.queryset.filter(employee__tenant=tenant, employee__entity__tenant=tenant).order_by("pk")

    def create(self, request, *args, **kwargs):
        services.require(request.user, request.tenant, f"{self.resource}_write")
        try:
            with transaction.atomic():
                return super().create(request, *args, **kwargs)
        except IntegrityError as exc:
            raise ValidationError("Duplicate or invalid HR record") from exc

    def perform_create(self, serializer):
        user, tenant = self.request.user, self.request.tenant
        extras = {}
        if self.resource == "employee":
            LegalEntity.objects.select_for_update(no_key=True).get(pk=serializer.validated_data["entity"].pk, tenant=tenant)
            extras["tenant"] = tenant
        else:
            employee = Employee.objects.select_for_update(no_key=True).filter(
                pk=serializer.validated_data["employee"].pk, tenant=tenant, entity__tenant=tenant, active=True,
            ).first()
            if employee is None:
                raise ValidationError("Invalid employee")
            extras["employee"] = employee
            if self.resource == "attendance":
                extras["actor"] = user
            if self.resource == "leave":
                extras["maker"] = user
        record = serializer.save(**extras)
        services.audit(user, tenant, f"{self.resource}_create", record)


class Employees(EmployeeRecordView):
    queryset = Employee.objects.all()
    serializer_class = EmployeeData
    resource = "employee"


class Attendances(EmployeeRecordView):
    queryset = Attendance.objects.all()
    serializer_class = AttendanceData
    resource = "attendance"


class Leaves(EmployeeRecordView):
    queryset = Leave.objects.all()
    serializer_class = LeaveData
    resource = "leave"

    @action(detail=True, methods=["post"])
    def approve(self, request, pk=None):
        leave = services.approve_leave(request.user, request.tenant, pk)
        return Response(self.get_serializer(leave).data)


class Salaries(EmployeeRecordView):
    queryset = Salary.objects.all()
    serializer_class = SalaryData
    resource = "salary"


def identifier():
    return serializers.IntegerField(min_value=1, max_value=2**63 - 1)


class PayrollInput(serializers.Serializer):
    entity = identifier()
    month = serializers.DateField()
    period = identifier()
    expense = identifier()
    payable = identifier()
    withholding = identifier()


class SlipData(serializers.ModelSerializer):
    class Meta:
        model = Payslip
        fields = ["employee", "basic", "allowance", "deduction"]


class PayrollData(serializers.ModelSerializer):
    slips = SlipData(many=True, read_only=True)
    statutory_status = serializers.SerializerMethodField()

    class Meta:
        model = Payroll
        fields = ["id", "entity", "month", "journal", "slips", "statutory_status"]

    def get_statutory_status(self, obj):
        return "synthetic_only" if settings.HR_DEMO_MODE else "unconfigured"


class Payrolls(viewsets.ReadOnlyModelViewSet):
    serializer_class = PayrollData

    def get_queryset(self):
        tenant = getattr(self.request, "tenant", None)
        if tenant is None:
            return Payroll.objects.none()
        services.require(self.request.user, tenant, "payroll_read")
        return Payroll.objects.filter(tenant=tenant, entity__tenant=tenant).prefetch_related("slips").order_by("pk")

    def create(self, request):
        services.require(request.user, request.tenant, "payroll_read")
        data = PayrollInput(data=request.data)
        data.is_valid(raise_exception=True)
        try:
            run = services.prepare(request.user, request.tenant, **data.validated_data)
        except IntegrityError as exc:
            raise ValidationError("Duplicate or invalid payroll") from exc
        return Response(self.get_serializer(run).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"])
    def review(self, request, pk=None):
        services.require(request.user, request.tenant, "payroll_read")
        return Response(self.get_serializer(services.review_payroll(request.user, request.tenant, pk)).data)

    @action(detail=True, methods=["post"])
    def release(self, request, pk=None):
        services.require(request.user, request.tenant, "payroll_read")
        return Response(self.get_serializer(services.release(request.user, request.tenant, pk)).data)
