import csv
import io
from django.http import HttpResponse
from rest_framework.views import APIView
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.exceptions import PermissionDenied
from . import serializers as ser, engine, agents
from .registry import DEFINITIONS
from .models import ScopeGrant
from .security import require, allowed, member

def data(cls,payload):
    obj=cls(data=payload)
    obj.is_valid(raise_exception=True)
    return obj.validated_data

class TenantView(APIView):
    permission_classes=[IsAuthenticated]
    def initial(self,request,*args,**kwargs):
        super().initial(request,*args,**kwargs)
        if not getattr(request,"tenant",None) or not member(request.user,request.tenant):
            raise PermissionDenied("Authenticated active tenant membership required")

class Registry(TenantView):
    def get(self,r):
        # Public metadata of authorized metrics; pending source definitions
        # require explicit catalog access, not an operational read grant.
        require(r.user,r.tenant,"registry")
        return Response([item.data() for item in DEFINITIONS.values()
            if item.status=="pending" or allowed(r.user,r.tenant,"read_"+item.code)])

class Scopes(TenantView):
    def get(self,r):
        return Response(list(ScopeGrant.objects.filter(tenant=r.tenant,user=r.user,active=True)
              .order_by("kind","scope_id").values("kind","scope_id")[:500]))

class Dashboard(TenantView):
    def get(self,r):
        return Response({"metrics":engine.dashboard(r.user,r.tenant,**data(ser.WindowInput,r.query_params))})

class SnapshotRefresh(TenantView):
    def post(self,r):
        snap=engine.refresh(r.user,r.tenant,**data(ser.RefreshInput,r.data))
        return Response(engine.card(snap),status=201)

class SnapshotDetail(TenantView):
    def get(self,r,pk):
        snap=engine.get_snapshot(r.user,r.tenant,pk)
        engine.audit(r.user,r.tenant,"snapshot.read",pk)
        return Response(engine.card(snap))

class Lineage(TenantView):
    def get(self,r,pk):
        return Response(engine.lineage(r.user,r.tenant,pk))

class Reconcile(TenantView):
    def get(self,r,pk):
        return Response(engine.reconcile(r.user,r.tenant,pk))

class Publish(TenantView):
    def post(self,r,pk):
        pub=engine.publish(r.user,r.tenant,pk,**data(ser.PublishInput,r.data))
        return Response({"publication":pub.pk,"snapshot":pub.snapshot_id,"supersedes":pub.supersedes_id},status=201)

class AgentCatalog(TenantView):
    def get(self,r):
        return Response(agents.catalog(r.user,r.tenant,**data(ser.ScopeInput,r.query_params)))

class AgentRun(TenantView):
    def post(self,r):
        return Response(agents.run_agent(r.user,r.tenant,**data(ser.RunInput,r.data)))

class Export(TenantView):
    def get(self,r):
        require(r.user,r.tenant,"export")
        cards=engine.dashboard(r.user,r.tenant,**data(ser.WindowInput,r.query_params))
        buf=io.StringIO(newline="")
        w=csv.writer(buf)
        w.writerow(["metric","value","unit","status","stale","scope_kind","scope_id","start",
                    "end_exclusive","computed_at","version","revision","snapshot_id","publication"])
        # All text fields come from repository registry or controlled enums.
        # Numeric-looking negative strings are legitimate values, not formula
        # expressions; free-text source values and user labels are never exported.
        for c in cards:
            w.writerow([c["code"],c["value"],c["unit"],c["status"],c["stale"],
                        c["scope"]["kind"],c["scope"]["id"],c["period"]["start"],
                        c["period"]["end_exclusive"],c["computed_at"],c["version"],c["revision"],
                        c["snapshot_id"],c["publication"]])
        result=HttpResponse(buf.getvalue(),content_type="text/csv; charset=utf-8")
        result["Content-Disposition"]='attachment; filename="tradeeye-kpi.csv"'
        result["Cache-Control"]="no-store"
        return result
