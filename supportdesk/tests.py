import uuid
from datetime import timedelta
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest import skipUnless
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import connection, close_old_connections, transaction, DatabaseError
from django.test import TestCase, TransactionTestCase
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework.exceptions import PermissionDenied, NotFound
from identity.models import Tenant, Role, Membership, RolePermission
from identity.security import mint_token
from . import services as s
from .models import Ticket, Timer, Event, AccessGrant, OpsEvidence, Failure, Policy

class Fixtures:
    def user(self,name,actions,tenant=None):
        tenant=tenant or self.tenant
        user=get_user_model().objects.create_user(username=name,password=None)
        role=Role.objects.create(tenant=tenant,code=name,name=name)
        Membership.objects.create(tenant=tenant,user=user,role=role)
        for action in actions:
            RolePermission.objects.create(tenant=tenant,role=role,resource=s.RESOURCE,action=action)
        return user

    def setup_data(self):
        self.tenant=Tenant.objects.create(name="Tenant A",slug="a")
        self.other=Tenant.objects.create(name="Tenant B",slug="b")
        self.requester=self.user("requester",["create"])
        self.engineer=self.user("engineer",["operate","read_all","failure_report"])
        self.manager=self.user("manager",["policy","grant_request","grant_approve","validate","metrics","ops_review","ops_read"])
        self.observer=self.user("observer",[])
        self.outsider=self.user("outsider",["create","operate","read_all","policy"],self.other)
        self.grant_requester=self.user("grantmaker",["grant_request"])
        self.ops=self.user("ops",["ops_submit"])
        self.policy=s.create_policy(self.manager,self.tenant,priority="P2",response_minutes=30,
            resolution_minutes=120,warning_percent=75,escalation_minutes=60,
            weekdays=list(range(7)),open_minute=0,close_minute=1440,holidays=[])
    def payload(self, key=None):
        return dict(key=key or uuid.uuid4(), category="application", priority="P2",
                    title="Sample issue",description="Synthetic test evidence")
    def ticket(self):
        return s.create_ticket(self.requester,self.tenant,**self.payload())
    def advance_to_resolved(self,t):
        s.advance(self.engineer,self.tenant,t.pk,"triage","assigned",self.engineer.pk)
        s.advance(self.engineer,self.tenant,t.pk,"start","working")
        s.advance(self.engineer,self.tenant,t.pk,"resolve","fixed")
    def api(self,user,tenant=None):
        client=APIClient()
        client.credentials(HTTP_AUTHORIZATION="Bearer "+mint_token(user,tenant or self.tenant))
        return client

class SupportTests(Fixtures,TestCase):
    def setUp(self):
        self.setup_data()

    def test_ticket_policy_pinned_and_retry(self):
        body=self.payload()
        t=s.create_ticket(self.requester,self.tenant,**body)
        self.assertEqual(t.timers.count(),6)
        self.assertEqual(s.create_ticket(self.requester,self.tenant,**body).pk,t.pk)
        with self.assertRaises(s.Conflict):
            s.create_ticket(self.requester,self.tenant,**{**body,"title":"different"})
        p=s.create_policy(self.manager,self.tenant,priority="P2",response_minutes=5,
            resolution_minutes=20,warning_percent=50,escalation_minutes=10,
            weekdays=list(range(7)),open_minute=0,close_minute=1440,holidays=[])
        self.assertEqual(p.version,2)
        t.refresh_from_db()
        self.assertEqual(t.policy_id,self.policy.pk)
        self.assertEqual(self.ticket().policy_id,p.pk)

    def test_transitions_and_independent_validation(self):
        t=self.ticket()
        with self.assertRaises(PermissionDenied):
            s.advance(self.engineer,self.tenant,t.pk,"start","not assigned")
        self.advance_to_resolved(t)
        with self.assertRaises(PermissionDenied):
            s.advance(self.engineer,self.tenant,t.pk,"validate","self")
        s.advance(self.requester,self.tenant,t.pk,"validate","confirmed")
        s.advance(self.engineer,self.tenant,t.pk,"close","closed")
        t.refresh_from_db()
        self.assertEqual(t.state,"closed")
        self.assertIsNotNone(t.closed_at)
        self.assertEqual(t.events.count(),6)

    def test_scope_and_permission(self):
        t=self.ticket()
        with self.assertRaises(NotFound):
            s.ticket_detail(self.outsider,self.other,t.pk)
        with self.assertRaises(NotFound):
            s.ticket_detail(self.observer,self.tenant,t.pk)
        with self.assertRaises(PermissionDenied):
            s.create_ticket(self.observer,self.tenant,**self.payload())
        self.assertEqual(s.ticket_detail(self.requester,self.tenant,t.pk).pk,t.pk)

    def test_grant_expiry_revoke_and_no_self_approval(self):
        t=self.ticket()
        another=self.ticket()
        g=s.request_grant(self.manager,self.tenant,t.pk,self.observer.pk,"review",10)
        with self.assertRaises(PermissionDenied):
            s.decide_grant(self.manager,self.tenant,g.pk,"approve")
        s.decide_grant(self.manager,self.tenant,g.pk,"revoke")
        g=s.request_grant(self.grant_requester,self.tenant,t.pk,self.observer.pk,"review",10)
        s.decide_grant(self.manager,self.tenant,g.pk,"approve")
        self.assertEqual(s.ticket_detail(self.observer,self.tenant,t.pk).pk,t.pk)
        with self.assertRaises(NotFound):
            s.ticket_detail(self.observer,self.tenant,another.pk)
        AccessGrant.objects.filter(pk=g.pk).update(expires_at=timezone.now()-timedelta(seconds=1))
        with self.assertRaises(NotFound):
            s.ticket_detail(self.observer,self.tenant,t.pk)
        s.decide_grant(self.manager,self.tenant,g.pk,"revoke")
        g.refresh_from_db()
        self.assertIsNotNone(g.revoked_at)

    def test_close_revokes_grant(self):
        t=self.ticket()
        g=s.request_grant(self.grant_requester,self.tenant,t.pk,self.observer.pk,"review",10)
        s.decide_grant(self.manager,self.tenant,g.pk,"approve")
        self.advance_to_resolved(t)
        s.advance(self.requester,self.tenant,t.pk,"validate","ok")
        s.advance(self.engineer,self.tenant,t.pk,"close","ok")
        g.refresh_from_db()
        self.assertIsNotNone(g.revoked_at)

    def test_sweep_idempotent(self):
        t=self.ticket()
        future=t.resolution_due+timedelta(hours=4)
        self.assertEqual(s.sweep_ticket(t.pk,future),6)
        self.assertEqual(s.sweep_ticket(t.pk,future),0)
        self.assertEqual(t.events.filter(kind__startswith="sla_").count(),6)

    def test_completed_before_deadline_no_false_breach(self):
        t=self.ticket()
        self.advance_to_resolved(t)
        self.assertEqual(s.sweep_ticket(t.pk,t.resolution_due+timedelta(hours=4)),0)

    def test_sync_escalation_and_retry(self):
        params=dict(source="sync",component="device-demo",error_code="SYNC-01")
        for _ in range(2):
            self.assertIsNone(s.report_failure(self.engineer,self.tenant,uuid.uuid4(),**params).ticket_id)
        key=uuid.uuid4()
        f=s.report_failure(self.engineer,self.tenant,key,**params)
        self.assertIsNotNone(f.ticket_id)
        self.assertEqual(s.report_failure(self.engineer,self.tenant,key,**params).pk,f.pk)
        self.assertEqual(s.report_failure(self.engineer,self.tenant,uuid.uuid4(),**params).ticket_id,f.ticket_id)
        with self.assertRaises(s.Conflict):
            s.report_failure(self.engineer,self.tenant,key,**{**params,"error_code":"DIFFERENT"})
        self.assertEqual(Ticket.objects.count(),1)

    def test_cross_tenant_grant(self):
        t=self.ticket()
        from rest_framework.exceptions import ValidationError
        with self.assertRaises(ValidationError):
            s.request_grant(self.grant_requester,self.tenant,t.pk,self.outsider.pk,"review",10)

    def test_evidence_review(self):
        body=dict(kind="restore_drill",component="db-demo",result="pass",
                  evidence_ref="test:restore-1",observed_at=timezone.now(),
                  recovery_minutes=30,data_loss_minutes=5)
        key=uuid.uuid4()
        e=s.submit_evidence(self.ops,self.tenant,key,**body)
        self.assertEqual(s.submit_evidence(self.ops,self.tenant,key,**body).pk,e.pk)
        s.review_evidence(self.manager,self.tenant,e.pk,True,"test verified")
        e.refresh_from_db()
        self.assertTrue(e.accepted)
        with self.assertRaises(s.Conflict):
            s.review_evidence(self.manager,self.tenant,e.pk,False,"rewrite")

    def test_api_auth_validation_and_tenant(self):
        path="/api/v1/supportdesk/tickets/"
        body={**self.payload(),"key":str(uuid.uuid4())}
        client=self.api(self.requester)
        self.assertIn(APIClient().get(path).status_code,(401,403))
        result=client.post(path,body,format="json")
        self.assertEqual(result.status_code,201,result.data)
        pk=result.data["id"]
        self.assertEqual(client.get(path+str(pk)+"/").status_code,200)
        self.assertEqual(self.api(self.outsider,self.other).get(path+str(pk)+"/").status_code,404)
        self.assertEqual(client.post(path,{**body,"priority":"P5"},format="json").status_code,400)

    def test_metrics(self):
        t=self.ticket()
        self.advance_to_resolved(t)
        result=s.metrics(self.manager,self.tenant,t.opened_at-timedelta(seconds=1),
                         timezone.now()+timedelta(seconds=1))
        self.assertEqual(result["tickets"],1)
        self.assertEqual(result["sla"]["resolution"]["met"],1)
        self.assertEqual(result["sla"]["resolution"]["attainment_percent"],100)

@skipUnless(connection.vendor=="postgresql","PostgreSQL concurrency test")
class ConcurrentTests(Fixtures,TransactionTestCase):
    def setUp(self):
        self.setup_data()

    def race(self,func):
        barrier=Barrier(2)
        def worker():
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                return func()
            finally:
                close_old_connections()
        with ThreadPoolExecutor(max_workers=2) as pool:
            a,b=[pool.submit(worker) for _ in range(2)]
            return a.result(timeout=30),b.result(timeout=30)

    def test_duplicate_ticket_race(self):
        body=self.payload()
        a,b=self.race(lambda:s.create_ticket(self.requester,self.tenant,**body).pk)
        self.assertEqual(a,b)
        self.assertEqual(Ticket.objects.count(),1)
        self.assertEqual(Timer.objects.count(),6)

    def test_sweeper_race(self):
        t=self.ticket()
        a,b=self.race(lambda:s.sweep_ticket(t.pk,t.resolution_due+timedelta(hours=4)))
        self.assertEqual(a+b,6)
        self.assertEqual(Event.objects.filter(ticket=t,kind__startswith="sla_").count(),6)

    def test_failure_race(self):
        params=dict(source="sync",component="device-demo",error_code="SYNC-RACE")
        for _ in range(2):
            s.report_failure(self.engineer,self.tenant,uuid.uuid4(),**params)
        a,b=self.race(lambda:s.report_failure(self.engineer,self.tenant,uuid.uuid4(),**params).ticket_id)
        self.assertIsNotNone(a)
        self.assertEqual(a,b)
        self.assertEqual(Ticket.objects.count(),1)
        self.assertEqual(Failure.objects.count(),4)

    def test_immutable_guards(self):
        t=self.ticket()
        call_command("install_support_guards",verbosity=0)
        with self.assertRaises(DatabaseError),transaction.atomic():
            Event.objects.filter(ticket=t).update(note="changed")
        with self.assertRaises(DatabaseError),transaction.atomic():
            Policy.objects.filter(pk=self.policy.pk).update(response_minutes=10)
        with self.assertRaises(DatabaseError),transaction.atomic():
            Ticket.objects.filter(pk=t.pk).update(title="changed")
