from rest_framework.views import APIView
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.exceptions import PermissionDenied
from . import services as svc
from . import serializers as ser
from .models import Policy, Ticket, Event, AccessGrant, OpsEvidence

def validated(cls, payload):
    obj = cls(data=payload)
    obj.is_valid(raise_exception=True)
    return obj.validated_data

def page(qs, request, fields):
    opts = validated(ser.PageInput, request.query_params)
    rows = list(qs.filter(pk__gt=opts["after"]).order_by("pk").values(*fields)[:opts["limit"]+1])
    more = len(rows) > opts["limit"]
    rows = rows[:opts["limit"]]
    return Response({"results":rows,"next_after":rows[-1]["id"] if more else None})

TICKET_FIELDS = ("id","key","category","priority","title","state","requester_id",
                 "assignee_id","policy_id","opened_at","responded_at","resolved_at",
                 "validated_at","closed_at","response_due","resolution_due")
OPS_FIELDS = ("id","key","kind","component","result","evidence_ref","observed_at",
              "data_loss_minutes","recovery_minutes","maker_id","reviewer_id","reviewed_at",
              "accepted","review_note")
GRANT_FIELDS = ("id","ticket_id","grantee_id","requester_id","approver_id",
                "reason","minutes","created_at","approved_at","expires_at","revoked_at")

class TenantView(APIView):
    permission_classes = [IsAuthenticated]
    def initial(self, request, *args, **kwargs):
        super().initial(request,*args,**kwargs)
        if not getattr(request,"tenant",None):
            raise PermissionDenied("Authenticated tenant context required")

class Policies(TenantView):
    def post(self,r):
        obj = svc.create_policy(r.user,r.tenant,**validated(ser.PolicyInput,r.data))
        return Response({"id":obj.pk,"version":obj.version},status=201)
    def get(self,r):
        svc.require(r.user,r.tenant,"policy")
        return page(Policy.objects.filter(tenant=r.tenant),r,(
            "id","priority","version","response_minutes","resolution_minutes",
            "warning_percent","escalation_minutes","weekdays","open_minute","close_minute","holidays"))

class Tickets(TenantView):
    def get(self,r):
        return page(svc.visible(r.user,r.tenant),r,TICKET_FIELDS)
    def post(self,r):
        obj=svc.create_ticket(r.user,r.tenant,**validated(ser.TicketInput,r.data))
        return Response({"id":obj.pk,"state":obj.state},status=201)

class TicketDetail(TenantView):
    def get(self,r,pk):
        obj=svc.ticket_detail(r.user,r.tenant,pk)
        return Response({**{field:getattr(obj,field) for field in TICKET_FIELDS},
                         "description":obj.description})
    def post(self,r,pk):
        obj=svc.advance(r.user,r.tenant,pk,**validated(ser.TransitionInput,r.data))
        return Response({"id":obj.pk,"state":obj.state})

class Timeline(TenantView):
    def get(self,r,pk):
        obj=svc.ticket_detail(r.user,r.tenant,pk)
        return page(obj.events.all(),r,("id","kind","note","actor_id","created_at"))

class Grants(TenantView):
    def post(self,r,pk):
        obj=svc.request_grant(r.user,r.tenant,pk,**validated(ser.GrantInput,r.data))
        return Response({"id":obj.pk},status=201)
    def get(self,r,pk):
        if not (svc.allowed(r.user,r.tenant,"grant_request") or
                svc.allowed(r.user,r.tenant,"grant_approve")):
            raise PermissionDenied("Grant management permission required")
        ticket=svc.lookup(Ticket.objects.filter(tenant=r.tenant,pk=pk))
        return page(ticket.grants.all(),r,GRANT_FIELDS)

class GrantDecision(TenantView):
    def post(self,r,pk):
        obj=svc.decide_grant(r.user,r.tenant,pk,**validated(ser.DecisionInput,r.data))
        return Response({"id":obj.pk,"expires_at":obj.expires_at,"revoked_at":obj.revoked_at})

class Failures(TenantView):
    def post(self,r):
        obj=svc.report_failure(r.user,r.tenant,**validated(ser.FailureInput,r.data))
        return Response({"id":obj.pk,"ticket_id":obj.ticket_id},status=201)

class Evidence(TenantView):
    def post(self,r):
        obj=svc.submit_evidence(r.user,r.tenant,**validated(ser.EvidenceInput,r.data))
        return Response({"id":obj.pk},status=201)
    def get(self,r):
        svc.require(r.user,r.tenant,"ops_read")
        return page(OpsEvidence.objects.filter(tenant=r.tenant),r,OPS_FIELDS)

class EvidenceReview(TenantView):
    def post(self,r,pk):
        obj=svc.review_evidence(r.user,r.tenant,pk,**validated(ser.ReviewInput,r.data))
        return Response({"id":obj.pk,"accepted":obj.accepted})

class Metrics(TenantView):
    def get(self,r):
        return Response(svc.metrics(r.user,r.tenant,**validated(ser.MetricsInput,r.query_params)))
