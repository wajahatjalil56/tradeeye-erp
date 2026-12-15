from collections import defaultdict
from datetime import timedelta
from decimal import Decimal
from json import dumps

from django.db.models import Case, F, Min, Sum, Value, When
from django.shortcuts import render
from django.utils import timezone
from rest_framework.exceptions import NotFound
from rest_framework.generics import get_object_or_404
from rest_framework.views import APIView

from fulfillment.models import Dispatch, DispatchAllocation, Pick
from fulfillment.serializers import DispatchSerializer, PickSerializer
from inventory.models import StockBalance, StockMovement
from procurement.models import GoodsReceipt, GoodsReceiptLine, PurchaseOrderLine
from procurement.serializers import GoodsReceiptSerializer
from sales.models import Line, Order

from .models import CountSession, DeliveryLine, DeliveryShipment, Operation, Packing
from .scope import restrict, restrict_movements
from .services import require


def ratio(numerator, denominator):
    return str((Decimal(numerator) / denominator * 100).quantize(Decimal("0.01"))) if denominator else None


def operational_report(tenant, entity, report, operations, start, through, days, threshold, *, user):
    stock = restrict(StockBalance.objects.for_tenant(tenant).filter(batch__entity_id=entity),
                     user, tenant, "location__warehouse_id")
    movements = restrict_movements(StockMovement.objects.filter(tenant=tenant, entity_id=entity), user, tenant)
    if report == "expiry":
        end = (through or timezone.localdate()) + timedelta(days=days)
        balances = stock.filter(batch__expiry_date__lte=end, quantity__gt=0).select_related("batch")
        received = dict(movements.filter(kind="receipt").values("batch_id")
                        .annotate(first=Min("posted_at")).values_list("batch_id", "first"))
        return [{
            "batch": row.batch_id, "location": row.location_id, "expiry": row.batch.expiry_date,
            "first_receipt_at": received.get(row.batch_id), "on_hand": str(row.quantity),
        } for row in balances.order_by("batch__expiry_date", "location_id")]
    if report == "low-stock":
        totals = defaultdict(Decimal)
        rows = stock.with_recall_status().filter(location__warehouse_control__isnull=True).annotate(
            free=Case(
                When(recalled=True, then=Value(0)),
                default=F("quantity") - F("held_quantity"),
                output_field=StockBalance._meta.get_field("quantity"),
            ),
        )
        for product, warehouse, free in rows.values_list("batch__product_id", "location__warehouse_id", "free"):
            totals[product, warehouse] += free
        return [{"product": p, "warehouse": w, "available": str(q)} for (p, w), q in totals.items() if q <= threshold]
    if report == "open-pos":
        lines = PurchaseOrderLine.objects.filter(
            order__tenant=tenant, order__entity_id=entity, order__status="approved"
        ).select_related("order")
        lines = restrict(lines, user, tenant, "order__warehouse_id")
        returned = defaultdict(Decimal)
        for result in operations.filter(
            kind="quarantine-disposition", result__disposition="supplier-return"
        ).values_list("payload", flat=True):
            returned[result["case"]] += Decimal(result["quantity"])
        from .models import QuarantineCase
        returned_by_line = defaultdict(Decimal)
        for case in QuarantineCase.objects.filter(pk__in=returned, operation__tenant=tenant, operation__entity_id=entity).select_related("grn_line"):
            returned_by_line[case.grn_line.order_line_id] += returned[case.pk]
        rows = []
        for line in lines:
            if line.outstanding_quantity <= 0:
                continue
            totals = GoodsReceiptLine.objects.filter(order_line=line, receipt__status="posted").aggregate(
                accepted=Sum("accepted_quantity", default=0), rejected=Sum("rejected_quantity", default=0)
            )
            rows.append({"order": line.order_id, "line": line.pk, "product": line.product_id,
                         "ordered": str(line.ordered_quantity), "received": str(line.received_quantity),
                         "accepted": str(totals["accepted"]), "rejected": str(totals["rejected"]),
                         "reserved": str(line.reserved_quantity), "outstanding": str(line.outstanding_quantity),
                         "supplier_returned": str(returned_by_line[line.pk])})
        return rows
    if report == "grn-exceptions":
        rows = GoodsReceipt.objects.filter(tenant=tenant, order__entity_id=entity).exclude(status="posted")
        return list(restrict(rows, user, tenant, "order__warehouse_id").values("id", "order_id", "status", "created_at"))
    if report == "losses":
        return list(operations.filter(kind__in=("adjust-post", "quarantine-disposition", "transit-discrepancy"))
                    .exclude(result__disposition="release").values("kind", "actor_id", "payload", "result", "created_at"))
    if report == "trace":
        rows = movements.filter(
            posted_at__date__range=(start, through)
        ).values("id", "batch_id", "kind", "source_id", "destination_id", "quantity", "posted_at")
        return list(rows.order_by("pk"))
    if report == "kpis":
        counts = CountSession.objects.filter(operation__in=operations, state="posted")
        exact = sum(expected == counted for expected, counted in counts.values_list("expected", "counted"))
        order_scope = Order.objects.filter(tenant=tenant, entity_id=entity, status="confirmed",
                                           created_at__date__range=(start, through))
        ordered = Line.objects.filter(order__in=order_scope).aggregate(q=Sum("quantity", default=0))["q"]
        dispatched = DispatchAllocation.objects.filter(
            order_line__order__in=order_scope, dispatch__posted_at__date__lte=through
        ).aggregate(q=Sum("movement__quantity", default=0))["q"]
        shipments = DeliveryShipment.objects.filter(operation__tenant=tenant, operation__entity_id=entity)
        outcomes = DeliveryLine.objects.filter(
            shipment__in=shipments, proof__created_at__date__range=(start, through),
            shipment__packing__promised_date__isnull=False,
        ).select_related("proof", "shipment__packing")
        grouped = defaultdict(list)
        for row in outcomes:
            grouped[row.shipment_id].append(row)
        on_time_full = sum(
            all(row.refused == 0 and timezone.localdate(row.proof.created_at) <= row.shipment.packing.promised_date for row in rows)
            for rows in grouped.values()
        )
        return {"inventory_accuracy_pct": ratio(exact, counts.count()), "posted_counts": counts.count(),
                "fill_rate_pct": ratio(dispatched, ordered), "ordered_units": str(ordered),
                "dispatched_units": str(dispatched), "otif_pct": ratio(on_time_full, len(grouped)),
                "shipments_with_promise_and_pod": len(grouped)}
    raise NotFound()


class PrintView(APIView):
    def get(self, request, document, pk):
        require(request.user, request.tenant, "read")
        tenant = request.tenant
        if document == "receiving":
            rows = restrict(GoodsReceipt.objects.filter(tenant=tenant, order__entity__tenant=tenant), request.user, tenant, "order__warehouse_id")
            body = GoodsReceiptSerializer(get_object_or_404(rows, pk=pk)).data
        elif document == "picking":
            rows = restrict(Pick.objects.filter(tenant=tenant, order__entity__tenant=tenant), request.user, tenant, "warehouse_id")
            body = PickSerializer(get_object_or_404(rows, pk=pk)).data
        elif document == "dispatch":
            rows = restrict(Dispatch.objects.filter(tenant=tenant, pick__order__entity__tenant=tenant), request.user, tenant, "pick__warehouse_id")
            body = DispatchSerializer(get_object_or_404(rows, pk=pk)).data
        elif document in {"packing", "delivery"}:
            records = Operation.objects.filter(tenant=tenant, entity__tenant=tenant)
            if document == "packing":
                details = get_object_or_404(
                    restrict(Packing.objects.select_related("operation"), request.user, tenant, "pick__warehouse_id"),
                    operation_id=pk, operation__tenant=tenant, operation__entity__tenant=tenant,
                )
                operation = details.operation
            else:
                deliveries = restrict(DeliveryLine.objects.filter(proof__tenant=tenant), request.user, tenant,
                                      "shipment__packing__pick__warehouse_id")
                operation = get_object_or_404(records.filter(pk__in=deliveries.values("proof_id")),
                                              pk=pk, kind="delivery")
            body = {"reference": operation.reference, "actor": operation.actor_id, "captured_at": operation.created_at,
                    "details": operation.payload, "result": operation.result}
            if document == "packing":
                body.update(driver=details.driver_reference, vehicle=details.vehicle_reference)
        else:
            raise NotFound()
        return render(request, "warehouse/document.html", {
            "title": document.replace("-", " ").title(), "record": pk,
            "fields": [(key.replace("_", " ").title(), dumps(value, default=str, indent=2))
                       for key, value in body.items()],
        })
