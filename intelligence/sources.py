"""Read-only adapters for the supplied Phase 0–9 Markdown baseline.

Each metric reads a bounded source set. No user-defined SQL, no source data
mutation, no speculative invoice/stock history or placeholder values.
"""
from collections import defaultdict
from datetime import timedelta
from decimal import ROUND_HALF_EVEN
from django.apps import apps
from django.db.models import Count, Sum, Q, F
from django.utils import timezone
from .math import D, MAX_SOURCE_ROWS, SourceUnavailable, dates, result

def model(app,name):
    try:
        return apps.get_model(app,name)
    except LookupError as exc:
        raise SourceUnavailable("Source app/model unavailable; verify prior phase") from exc

def collect(qs):
    rows=list(qs[:MAX_SOURCE_ROWS+1])
    if len(rows)>MAX_SOURCE_ROWS:
        raise SourceUnavailable("Source exceeds pilot row limit; narrow period/scope")
    return rows

def dec(value):
    return D(str(value)) if value is not None else D(0)

def text(value):
    return str(value)

def scoped(qs,kind,pk,paths):
    if kind=="tenant":
        return qs
    if kind not in paths:
        raise SourceUnavailable("Scope unsupported by source")
    return qs.filter(**{paths[kind]:pk})

def order_rows(tenant,scope,pk,start,end):
    lower,upper=dates(start,end)
    qs=model("sales","Order").objects.filter(tenant=tenant,status__in=("reviewed","confirmed"),
                created_at__gte=lower,created_at__lt=upper)
    qs=scoped(qs,scope,pk,{"entity":"entity_id","territory":"outlet__territory_id",
        "outlet":"outlet_id","distributor":"distributor_id"})
    qs=qs.values("id","total","entity_id","entity__tenant_id","distributor_id",
        "distributor__tenant_id","outlet_id","outlet__tenant_id","outlet__territory_id",
        "outlet__distributor_id","kind").annotate(
        lines_count=Count("lines"), line_total=Sum("lines__total"),
        units=Sum("lines__quantity"),
        bad_lines=Count("lines",filter=~Q(lines__tenant_id=tenant.pk)|
                        ~Q(lines__product__tenant_id=tenant.pk))).order_by("id")
    rows=[]
    for r in collect(qs):
        if (r["entity__tenant_id"]!=tenant.pk or r["distributor__tenant_id"]!=tenant.pk or
            (r["outlet_id"] and (r["outlet__tenant_id"]!=tenant.pk or
             r["outlet__distributor_id"]!=r["distributor_id"])) or
            (r["kind"]=="secondary" and not r["outlet_id"]) or
            r["bad_lines"] or not r["lines_count"] or dec(r["line_total"])!=dec(r["total"])):
            raise SourceUnavailable("Order source failed scope/line-total reconciliation")
        rows.append([r["id"],text(r["total"]),int(r["units"]),r["entity_id"],
                     r["distributor_id"],r["outlet_id"],r["outlet__territory_id"]])
    return rows

def sales(code,t,scope,pk,start,end,now):
    rows=order_rows(t,scope,pk,start,end)
    num={"reviewed_order_value":lambda:sum(dec(r[1]) for r in rows),
         "reviewed_orders":lambda:len(rows),
         "reviewed_units":lambda:sum(r[2] for r in rows)}[code]()
    return result(rows,num)

def beats(code,t,scope,pk,start,end,now):
    qs=model("sales","Beat").objects.filter(tenant=t,day__gte=start,day__lt=end)
    qs=scoped(qs,scope,pk,{"territory":"outlet__territory_id",
        "outlet":"outlet_id","distributor":"outlet__distributor_id"})
    vals=collect(qs.order_by("id").values_list("id","visit__id","visit__tenant_id",
       "outlet__tenant_id","member__tenant_id","outlet_id","outlet__territory_id","outlet__distributor_id","day"))
    rows=[]
    for i,visit,vt,ot,mt,outlet,territory,distributor,day in vals:
        if ot!=t.pk or mt!=t.pk or (visit is not None and vt!=t.pk):
            raise SourceUnavailable("Beat or visit tenant mismatch")
        rows.append([i,visit is not None,visit,outlet,territory,distributor,day.isoformat()])
    if code=="planned_calls":
        return result(rows,len(rows))
    return result(rows,sum(r[1] for r in rows),len(rows))

def finance(code,t,scope,pk,start,end,now):
    qs=model("finance","Journal").objects.filter(tenant=t,entity_id=pk,
                       intent__date__gte=start,intent__date__lt=end)
    vals=collect(qs.values("id","intent__date","intent__tenant_id","intent__entity_id",
          "entity__tenant_id").annotate(
          lines_count=Count("entries"),
          debit=Sum("entries__debit"),credit=Sum("entries__credit"),
          inc_debit=Sum("entries__debit",filter=Q(entries__account__kind="income")),
          inc_credit=Sum("entries__credit",filter=Q(entries__account__kind="income")),
          exp_debit=Sum("entries__debit",filter=Q(entries__account__kind="expense")),
          exp_credit=Sum("entries__credit",filter=Q(entries__account__kind="expense")),
          bad=Count("entries",filter=~Q(entries__account__tenant_id=t.pk)|
                                      ~Q(entries__account__entity_id=pk))).order_by("id"))
    rows=[]
    for r in vals:
        if (r["intent__tenant_id"]!=t.pk or r["intent__entity_id"]!=pk or
            r["entity__tenant_id"]!=t.pk or r["bad"] or not r["lines_count"]):
            raise SourceUnavailable("Posted journal failed scope/line integrity check")
        rows.append([r["id"],r["intent__date"].isoformat(),r["lines_count"],
          text(dec(r["debit"])),text(dec(r["credit"])),
          text(dec(r["inc_credit"])-dec(r["inc_debit"])),
          text(dec(r["exp_debit"])-dec(r["exp_credit"]))])
    gap=sum(abs(dec(r[3])-dec(r[4])) for r in rows)
    if code!="gl_balance_gap" and gap:
        raise SourceUnavailable("GL not balanced at journal level")
    num={"journal_count":len(rows),"gl_income_net":sum(dec(r[5]) for r in rows),
         "gl_expense_net":sum(dec(r[6]) for r in rows),"gl_balance_gap":gap}[code]
    return result(rows,num,extra={"journal_balance_checked":True})

def hr(code,t,scope,pk,start,end,now):
    qs=model("hr","Attendance").objects.filter(employee__tenant=t,employee__entity_id=pk,
          employee__entity__tenant=t,day__gte=start,day__lt=end)
    vals=collect(qs.order_by("id").values_list("id","employee_id","day","present"))
    rows=[[i,employee,day.isoformat(),present] for i,employee,day,present in vals]
    return result(rows,sum(r[3] for r in rows),len(rows),
                  suppressed=bool(rows) and len({r[1] for r in rows})<5)

def manufacturing(code,t,scope,pk,start,end,now):
    qs=model("manufacturing","Run").objects.filter(
        bom__entity__tenant=t,released_on__gte=start,released_on__lt=end,
    )
    qs=scoped(qs,scope,pk,{"entity":"bom__entity_id","warehouse":"warehouse_id"})
    qs=qs.select_related("output","warehouse__inventory_assignment","bom","receipt__destination","release__source",
                         "release__destination")
    rows=[]
    for run in collect(qs.order_by("id")):
        batch, receipt, release = run.output, run.receipt, run.release
        if (
            not (batch and receipt and release)
            or batch.entity_id != run.bom.entity_id or batch.product_id != run.bom.product_id
            or run.warehouse.tenant_id != t.pk
            or getattr(run.warehouse, "inventory_assignment", None) is None
            or run.warehouse.inventory_assignment.entity_id != run.bom.entity_id
            or receipt.kind != "receipt" or release.kind != "transfer"
            or receipt.destination_id != release.source_id
            or not (receipt.destination and release.source and release.destination)
            or any(location.warehouse_id != run.warehouse_id or location.tenant_id != t.pk
                   for location in (receipt.destination, release.source, release.destination))
            or any(movement.tenant_id != t.pk or movement.entity_id != run.bom.entity_id
                   or movement.batch_id != batch.pk or movement.quantity != run.quantity
                   for movement in (receipt, release))
        ):
            raise SourceUnavailable("Released lot receipt or release failed reconciliation")
        rows.append([run.pk,batch.pk,receipt.pk,release.pk,run.quantity,
                     run.warehouse_id,run.bom.entity_id,run.released_on.isoformat()])
    return result(rows,sum(row[4] for row in rows))


def marketing(code,t,scope,pk,start,end,now):
    if code=="posted_claim_accrual":
        qs=model("marketing","Claim").objects.filter(campaign__tenant=t,
            open_item__intent__journal__isnull=False,open_item__intent__date__gte=start,
            open_item__intent__date__lt=end)
        qs=scoped(qs,scope,pk,{"entity":"campaign__entity_id","campaign":"campaign_id"})
        rows=[]
        for i,amount,campaign,entity,claim_entity,oi,oit,oie,intent,it,ie,journal,jt,je,day in collect(
            qs.order_by("id").values_list(
                "id","amount","campaign_id","campaign__entity_id","entity_id",
                "open_item_id","open_item__tenant_id","open_item__entity_id",
                "open_item__intent_id","open_item__intent__tenant_id","open_item__intent__entity_id",
                "open_item__intent__journal__id","open_item__intent__journal__tenant_id",
                "open_item__intent__journal__entity_id","open_item__intent__date",
            )
        ):
            if {oit,it,jt}!={t.pk} or {claim_entity,oie,ie,je}!={entity}:
                raise SourceUnavailable("Claim journal scope mismatch")
            rows.append([i,text(amount),campaign,entity,oi,intent,journal,day.isoformat()])
        return result(rows,sum(dec(r[1]) for r in rows))
    lower,upper=dates(start,end)
    qs=model("marketing","Record").objects.filter(campaign__tenant=t,campaign__entity__tenant=t,
        campaign__checker__isnull=False,checker__isnull=False,approved__gte=lower,approved__lt=upper)
    if scope in ("entity","campaign"):
        qs=scoped(qs,scope,pk,{"entity":"campaign__entity_id","campaign":"campaign_id"})
    if code=="artwork_approvals":
        vals=collect(qs.filter(kind="artwork").order_by("id").values_list("id","campaign_id","approved"))
        rows=[[i,c,day.isoformat()] for i,c,day in vals]
        return result(rows,len(rows))
    vals=collect(qs.filter(kind="store_audit").order_by("id").values_list(
        "id","campaign_id","campaign__entity_id","payload","approved"))
    ids=set()
    for _,_,_,p,_ in vals:
        if not isinstance(p,dict) or type(p.get("outlet")) is not int or p["outlet"]<=0:
            raise SourceUnavailable("Invalid audit outlet")
        ids.add(p["outlet"])
    outlets={i:(territory,distributor) for i,territory,distributor in
            model("masterdata","Outlet").objects.filter(tenant=t,pk__in=ids,
            territory__tenant=t,distributor__tenant=t).values_list("id","territory_id","distributor_id")}
    rows=[]
    for i,c,entity,p,approved in vals:
        outlet=p["outlet"]
        if outlet not in outlets:
            raise SourceUnavailable("Audit outlet outside tenant")
        territory,dist=outlets[outlet]
        dims={"outlet":outlet,"territory":territory,"distributor":dist}
        if scope in dims and dims[scope]!=pk:
            continue
        values=[]
        for a,b in [("available","listed"),("brand_facings","total_facings"),("passed","checks")]:
            x,y=p.get(a),p.get(b)
            if type(x) is not int or type(y) is not int or y<=0 or not 0<=x<=y:
                raise SourceUnavailable("Invalid approved audit counts")
            values.extend([x,y])
        rows.append([i,*values,outlet,c,entity,approved.isoformat(),territory,dist])
    n,d={"osa":(1,2),"oos":(1,2),"sos":(3,4),"perfect_store":(5,6)}[code]
    den=sum(r[d] for r in rows); num=sum(r[n] for r in rows)
    return result(rows,den-num if code=="oos" else num,den)

def support(code,t,scope,pk,start,end,now):
    lower,upper=dates(start,end)
    if code=="sync_failures":
        vals=collect(model("supportdesk","Failure").objects.filter(tenant=t,source="sync",
                 reported_at__gte=lower,reported_at__lt=upper).order_by("id").values_list("id","reported_at"))
        return result([[i,d.isoformat()] for i,d in vals],len(vals))
    vals=collect(model("supportdesk","Ticket").objects.filter(tenant=t,opened_at__gte=lower,
       opened_at__lt=upper).order_by("id").values_list("id","opened_at","responded_at","resolved_at","response_due","resolution_due"))
    rows=[]
    met=breached=pending=0
    elapsed=D(0);resolved_count=0
    for i,opened,responded,resolved,rd,sd in vals:
        if code in ("response_sla","resolution_sla"):
            done,deadline=(responded,rd) if code=="response_sla" else (resolved,sd)
            state="met" if done is not None and done<=deadline else ("breached" if (done is not None or now>deadline) else "pending")
            met+=state=="met";breached+=state=="breached";pending+=state=="pending"
            rows.append([i,deadline.isoformat(),done.isoformat() if done else None,state])
        elif code=="mean_resolution_minutes":
            if resolved:
                minutes=D(str((resolved-opened).total_seconds()))/D(60)
                if minutes<0:
                    raise SourceUnavailable("Resolution precedes ticket opening")
                elapsed+=minutes;resolved_count+=1
                rows.append([i,opened.isoformat(),resolved.isoformat()])
        else:
            rows.append([i,opened.isoformat()])
    if code in ("response_sla","resolution_sla"):
        return result(rows,met,met+breached,extra={"pending":pending,"breached":breached,"met":met})
    if code=="mean_resolution_minutes":
        return result(rows,elapsed,resolved_count,scale=1)
    return result(rows,len(rows))

def promotion(code,t,scope,pk,start,end,now):
    from marketing import sales_roi

    through = end - timedelta(days=1)
    campaign = model("marketing","Campaign").objects.filter(
        pk=pk,tenant=t,entity__tenant=t,checker__isnull=False,
    ).first()
    if campaign is None or campaign.start > through:
        return result([],0)
    orders = collect(sales_roi.campaign_sales_orders(campaign, through))
    claims = collect(sales_roi.posted_campaign_claims(campaign, through).select_related(
        "open_item__intent__journal",
    ).order_by("pk"))
    evidence = sales_roi.campaign_summary(campaign, through, orders=orders, claims=claims)
    rows = []
    for sale in evidence["included"]:
        rows.append([f'order:{sale["order"]}',text(sale["revenue"]),text(sale["cogs"]),
                     sale["invoice_journal"],sale["cogs_journals"]])
    for sale in evidence["excluded"]:
        rows.append([f'order:{sale["order"]}',sale["reason"]])
    rows.extend([f"claim:{claim.pk}",text(claim.amount),claim.open_item.intent.journal.pk] for claim in claims)
    if evidence["baseline"] is not None:
        rows.append([f'baseline:{evidence["baseline"]}',text(evidence["baseline_profit"])])
    reasons = defaultdict(int)
    for sale in evidence["excluded"]:
        reasons[sale["reason"]] += 1
    details = {
        "through":through.isoformat(),"campaign_start":campaign.start.isoformat(),
        "included_sales":len(evidence["included"]),"excluded_sales":dict(reasons),
    }
    if evidence["roi"] is None:
        details["unavailable"] = (
            "no_verified_sale" if evidence["actual_profit"] is None
            else "baseline_missing" if evidence["baseline_profit"] is None
            else "zero_investment"
        )
        return result(rows,0,0,extra=details)
    return result(rows,evidence["actual_profit"]-evidence["baseline_profit"],evidence["investment"],extra=details)


def warehouse(code,t,scope,pk,start,end,now):
    lower,upper=dates(start,end)
    if code == "stock_accuracy":
        vals = collect(model("warehouse","CountSession").objects.filter(
            operation__tenant=t,operation__entity_id=pk,operation__entity__tenant=t,
            operation__created_at__gte=lower,operation__created_at__lt=upper,state="posted",
        ).order_by("pk").values_list("pk","expected","counted"))
        rows = [[i,text(expected),text(counted)] for i,expected,counted in vals]
        return result(rows,sum(expected==counted for _,expected,counted in vals),len(rows),rounding=ROUND_HALF_EVEN)

    vals = collect(model("warehouse","DeliveryLine").objects.filter(
        shipment__operation__tenant=t,shipment__operation__entity_id=pk,
        shipment__operation__entity__tenant=t,proof__tenant=t,proof__entity_id=pk,
        proof__created_at__gte=lower,proof__created_at__lt=upper,shipment__packing__promised_date__isnull=False,
    ).order_by("shipment_id","pk").values_list(
        "shipment_id","pk","refused","proof__created_at","shipment__packing__promised_date",
    ))
    grouped = defaultdict(list)
    for shipment,line,refused,recorded,promised in vals:
        grouped[shipment].append([line,text(refused),recorded.isoformat(),promised.isoformat(),
                                  refused==0 and recorded.astimezone(lower.tzinfo).date()<=promised])
    rows = [[shipment,outcomes] for shipment,outcomes in grouped.items()]
    return result(rows,sum(all(line[-1] for line in outcomes) for _,outcomes in rows),len(rows),
                  rounding=ROUND_HALF_EVEN)


ADAPTERS={}
for fn,keys in [
 (sales,("reviewed_order_value","reviewed_orders","reviewed_units")),
 (beats,("planned_calls","visit_completion")),
 (finance,("journal_count","gl_income_net","gl_expense_net","gl_balance_gap")),
 (hr,("recorded_presence",)),
 (manufacturing,("released_output_units",)),
 (marketing,("osa","oos","sos","perfect_store","artwork_approvals","posted_claim_accrual")),
 (support,("tickets_opened","response_sla","resolution_sla","mean_resolution_minutes","sync_failures")),
 (promotion,("promo_roi",)), (warehouse,("otif","stock_accuracy"))]:
    ADAPTERS.update({key:fn for key in keys})

def calculate(code,tenant,scope,pk,start,end,now=None):
    if code not in ADAPTERS:
        raise SourceUnavailable("Authoritative source pending")
    return ADAPTERS[code](code,tenant,scope,pk,start,end,now or timezone.now())
