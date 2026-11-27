from collections.abc import Mapping

from django.db import IntegrityError, transaction
from django.db.models import Prefetch
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.generics import get_object_or_404
from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response

from identity.models import AuditEvent
from identity.security import authorize

from .models import Beat, Line, Order, Scheme, Visit
from .serializers import BeatSerializer, OrderInput, OrderOutput, SchemeSerializer, VisitSerializer


class Pagination(PageNumberPagination):
    page_size = 50


class Base(
    mixins.CreateModelMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    viewsets.GenericViewSet,
):
    pagination_class = Pagination

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        grant = {"create": "create", "review": "review"}.get(self.action, "read")
        if not authorize(request.user, request.tenant, self.resource, grant):
            raise PermissionDenied()

    def get_queryset(self):
        tenant = getattr(self.request, "tenant", None)
        if tenant is None:
            return self.model.objects.none()
        return self.model.objects.filter(tenant=tenant).order_by("-pk")

    def audit(self, obj, verb, details=None):
        AuditEvent.objects.create(
            tenant=self.request.tenant,
            actor=self.request.user,
            action=f"{self.resource}.{verb}",
            target=str(obj.pk),
            details=details or {},
        )

    def perform_create(self, serializer):
        try:
            with transaction.atomic():
                obj = serializer.save(tenant=self.request.tenant)
                self.audit(obj, "create")
        except IntegrityError as exc:
            raise ValidationError("Duplicate or invalid record") from exc


class SchemeView(Base):
    model = Scheme
    serializer_class = SchemeSerializer
    resource = "sales.scheme"


class BeatView(Base):
    model = Beat
    serializer_class = BeatSerializer
    resource = "sales.beat"

    def get_queryset(self):
        queryset = super().get_queryset()
        tenant = getattr(self.request, "tenant", None)
        if tenant is not None and not authorize(self.request.user, tenant, self.resource, "read_all"):
            queryset = queryset.filter(member__user=self.request.user, member__active=True)
        return queryset


class VisitView(Base):
    model = Visit
    serializer_class = VisitSerializer
    resource = "sales.visit"

    def get_queryset(self):
        queryset = super().get_queryset()
        tenant = getattr(self.request, "tenant", None)
        if tenant is not None and not authorize(self.request.user, tenant, self.resource, "read_all"):
            queryset = queryset.filter(beat__member__user=self.request.user)
        return queryset


class OrderView(Base):
    model = Order
    resource = "sales.order"
    serializer_class = OrderOutput

    def get_serializer_class(self):
        if self.action == "create":
            return OrderInput
        return super().get_serializer_class()

    def get_queryset(self):
        queryset = super().get_queryset()
        tenant = getattr(self.request, "tenant", None)
        if tenant is not None and not authorize(self.request.user, tenant, self.resource, "read_all"):
            queryset = queryset.filter(maker=self.request.user)
        if self.action in {"list", "retrieve"}:
            queryset = queryset.select_related("maker", "reviewer").prefetch_related(
                Prefetch("lines", queryset=Line.objects.select_related("product"))
            )
        return queryset

    def create(self, request, *args, **kwargs):
        try:
            with transaction.atomic():
                serializer = self.get_serializer(data=request.data)
                serializer.is_valid(raise_exception=True)
                obj = serializer.save(tenant=request.tenant, maker=request.user)
                self.audit(obj, "create")
                return Response(OrderOutput(obj).data, status=status.HTTP_201_CREATED)
        except IntegrityError as exc:
            raise ValidationError("Duplicate reference or invalid order") from exc

    @action(detail=True, methods=["post"])
    def review(self, request, pk=None):
        with transaction.atomic():
            obj = get_object_or_404(self.get_queryset().select_for_update(), pk=pk)
            if obj.maker_id == request.user.pk:
                raise PermissionDenied("Maker cannot review own order")

            data = request.data
            if not isinstance(data, Mapping):
                raise ValidationError("Valid decision and reason required")
            decision = data.get("decision")
            reason = data.get("reason")
            if (
                decision not in ("reviewed", "rejected", "confirmed")
                or not isinstance(reason, str)
                or not reason.strip()
                or len(reason) > 500
            ):
                raise ValidationError("Valid decision and reason required")
            if decision == "confirmed" and not authorize(
                request.user, request.tenant, self.resource, "confirm"
            ):
                raise PermissionDenied("Order confirmation permission is required")
            if obj.status != "draft":
                raise ValidationError("Already reviewed")

            obj.status = decision
            obj.reviewer = request.user
            obj.save(update_fields=["status", "reviewer"])
            self.audit(obj, "review", {"decision": decision, "reason": reason})
            return Response(OrderOutput(obj).data)
