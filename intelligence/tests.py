from datetime import timedelta,datetime,time
from decimal import Decimal
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest import skipUnless
from unittest.mock import patch
from uuid import uuid4
from django.contrib.auth import get_user_model
from django.db import connection,close_old_connections,transaction,DatabaseError
from django.test import TestCase,TransactionTestCase
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework.exceptions import PermissionDenied,NotFound
from identity.models import Tenant,Role,RolePermission,Membership,LegalEntity
from identity.security import mint_token
from .registry import DEFINITIONS
from .models import Snapshot,Publication,ScopeGrant,AgentRun,MetricDefinition
from . import engine,agents
from .math import result,PKT
from .provider import RuleProvider

class Fixtures:
    def user(self,tenant,name,actions,scope=("tenant",0)):
        u=get_user_model().objects.create_user(username=name)
        role=Role.objects.create(tenant=tenant,code=name,name=name)
        Membership.objects.create(tenant=tenant,user=u,role=role)
        for a in actions:
            RolePermission.objects.create(tenant=tenant,role=role,resource="intelligence",action=a)
        if scope:
            ScopeGrant.objects.create(tenant=tenant,user=u,kind=scope[0],scope_id=scope[1])
        return u
    def setup(self):
        engine.seed_registry()
        self.t=Tenant.objects.create(slug="a",name="A")
        self.b=Tenant.objects.create(slug="b",name="B")
        actions=["read_reviewed_order_value","read_reviewed_orders","read_tickets_opened","refresh","agent_ceo","registry","lineage","reconcile","publish","export"]
        self.maker=self.user(self.t,"maker",actions)
        self.checker=self.user(self.t,"checker",actions)
        self.foreign=self.user(self.b,"foreign",actions)
        self.unscoped=self.user(self.t,"unscoped",actions,None)
        self.start=timezone.localdate()-timedelta(days=2)
        self.end=timezone.localdate()-timedelta(days=1)
    def snap(self,key=None,code="reviewed_order_value"):
        return engine.refresh(self.maker,self.t,code,"tenant",0,self.start,self.end,key or uuid4())
    def fake(self,*a,**k):
        return result([[1,"270.00"]],Decimal("270.00"))
    def client_for(self,user,tenant):
        c=APIClient()
        c.credentials(HTTP_AUTHORIZATION="Bearer "+mint_token(user,tenant))
        return c

class EngineTests(Fixtures,TestCase):
    def setUp(self):
        self.setup()

    @patch("intelligence.engine.evaluate")
    def test_retry_and_revision(self,e):
        e.side_effect=self.fake
        key=uuid4()
        a=self.snap(key)
        self.assertEqual(self.snap(key).pk,a.pk)
        self.assertEqual(e.call_count,1)
        b=self.snap()
        self.assertEqual(b.revision,2)
        with self.assertRaises(engine.Conflict):
            self.snap(key,"reviewed_orders")

    @patch("intelligence.engine.evaluate")
    def test_exact_scope_and_foreign_denial(self,e):
        e.side_effect=self.fake
        snap=self.snap()
        with self.assertRaises(NotFound):
            engine.get_snapshot(self.foreign,self.b,snap.pk)
        with self.assertRaises(PermissionDenied):
            engine.get_snapshot(self.unscoped,self.t,snap.pk)
        ScopeGrant.objects.filter(user=self.maker).update(active=False)
        with self.assertRaises(PermissionDenied):
            engine.get_snapshot(self.maker,self.t,snap.pk)

    @patch("intelligence.engine.evaluate")
    def test_publish_and_restatement(self,e):
        e.side_effect=self.fake
        a=self.snap()
        with self.assertRaises(PermissionDenied):
            engine.publish(self.maker,self.t,a.pk,"self")
        first=engine.publish(self.checker,self.t,a.pk,"Reviewed")
        e.side_effect=lambda *x,**y: result([[1,"300.00"]],300)
        self.assertFalse(engine.reconcile(self.checker,self.t,a.pk)["matches"])
        b=self.snap()
        second=engine.publish(self.checker,self.t,b.pk,"Late data")
        self.assertEqual(second.supersedes_id,first.pk)
        self.assertEqual(engine.card(a)["publication"],"superseded")
        self.assertEqual(engine.card(b)["value"],"300.00")
        self.assertEqual(engine.card(a)["value"],"270.00")

    @patch("intelligence.engine.evaluate")
    def test_missing_cannot_publish(self,e):
        e.return_value=result([],0)
        snap=self.snap()
        self.assertIsNone(snap.payload["value"])
        with self.assertRaises(engine.Conflict):
            engine.publish(self.checker,self.t,snap.pk,"missing")

    @patch("intelligence.engine.evaluate")
    def test_agent_same_snapshot_and_retry(self,e):
        e.side_effect=self.fake
        snap=self.snap()
        key=uuid4()
        args=(self.maker,self.t,"ceo",["reviewed_order_value"],"tenant",0,self.start,self.end,key,"ur")
        answer=agents.run_agent(*args,provider=RuleProvider())
        again=agents.run_agent(*args,provider=RuleProvider())
        self.assertEqual(answer["verified_erp_data"][0]["snapshot_id"],snap.pk)
        self.assertEqual(answer["verified_erp_data"][0]["value"],"270.00")
        self.assertEqual(answer["run_id"],again["run_id"])
        self.assertEqual(answer["actions_taken"],[])
        self.assertEqual(AgentRun.objects.count(),1)
        ScopeGrant.objects.filter(user=self.maker).update(active=False)
        with self.assertRaises(PermissionDenied):
            agents.run_agent(*args,provider=RuleProvider())

    def test_agent_not_allowed(self):
        with self.assertRaises(PermissionDenied):
            agents.run_agent(self.maker,self.t,"ceo",["gl_income_net"],"tenant",0,
                self.start,self.end,uuid4(),"en",provider=RuleProvider())

    def test_missing_card(self):
        answer=agents.run_agent(self.maker,self.t,"ceo",["reviewed_order_value"],"tenant",0,
          self.start,self.end,uuid4(),"ur",provider=RuleProvider())
        self.assertIsNone(answer["verified_erp_data"][0]["value"])
        self.assertIn("Data nahi mila",answer["interpretation"])

    @patch("intelligence.engine.evaluate")
    def test_api_dashboard_export_and_lineage(self,e):
        e.side_effect=self.fake
        s=self.snap()
        url="/api/v1/intelligence/"
        c=self.client_for(self.maker,self.t)
        params={"kind":"tenant","scope_id":0,"start":self.start.isoformat(),"end":self.end.isoformat()}
        r=c.get(url+"dashboard/",params)
        self.assertEqual(r.status_code,200,r.data)
        self.assertEqual(next(x for x in r.data["metrics"] if x["code"]=="reviewed_order_value")["value"],"270.00")
        lineage=c.get(url+f"snapshots/{s.pk}/lineage/")
        self.assertEqual(lineage.status_code,200)
        self.assertNotIn("source_ids",lineage.data)
        self.assertEqual(c.get(url+"export/",params).status_code,200)
        self.assertEqual(self.client_for(self.foreign,self.b).get(url+f"snapshots/{s.pk}/").status_code,404)
        self.assertIn(APIClient().get(url+"dashboard/",params).status_code,(401,403))

    def test_real_support_source(self):
        from supportdesk.models import Policy,Ticket
        p=Policy.objects.create(tenant=self.t,priority="P2",version=1,created_by=self.maker,
            response_minutes=30,resolution_minutes=60,warning_percent=75,escalation_minutes=60,
            weekdays=list(range(7)),open_minute=0,close_minute=1440,holidays=[])
        when=datetime.combine(self.start,time(9),PKT)
        Ticket.objects.create(tenant=self.t,key=uuid4(),fingerprint="a"*64,policy=p,requester=self.maker,
           category="application",priority="P2",title="Synthetic",description="Synthetic",
           opened_at=when,response_due=when+timedelta(minutes=30),resolution_due=when+timedelta(minutes=60))
        snap=self.snap(code="tickets_opened")
        self.assertEqual(snap.payload["value"],"1.00")
        self.assertEqual(snap.payload["source_count"],1)

    def test_real_sales_source(self):
        from masterdata.models import Category,Brand,Unit,Product,Distributor,PriceList
        from sales.models import Order,Line
        def m(model,code,**kwargs):
            return model.objects.create(tenant=self.t,code=code,name=code,**kwargs)
        product=m(Product,"p",category=m(Category,"c"),brand=m(Brand,"b"),unit=m(Unit,"u"))
        dist=m(Distributor,"d")
        price=m(PriceList,"pl",version=1,valid_from=self.start,valid_to=self.end)
        ent=LegalEntity.objects.create(tenant=self.t,name="Company",code="co")
        with patch("django.utils.timezone.now",return_value=datetime.combine(self.start,time(9),PKT)):
            order=Order.objects.create(tenant=self.t,reference=uuid4(),kind="primary",entity=ent,
                distributor=dist,price_list=price,maker=self.maker,status="draft",total="270.00")
        Line.objects.create(tenant=self.t,order=order,product=product,quantity=3,
                            unit_price="100.00",discount="30.00",total="270.00")
        order.reviewer=self.checker
        order.status="reviewed"
        order.save(update_fields=["reviewer","status"])
        s=self.snap()
        self.assertEqual(s.payload["value"],"270.00")
        self.assertEqual(s.payload["source_count"],1)

@skipUnless(connection.vendor=="postgresql","PostgreSQL required")
class ConcurrencyTests(Fixtures,TransactionTestCase):
    def setUp(self):
        self.setup()
    def race(self,fn):
        barrier=Barrier(2)
        def worker():
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                return fn()
            finally:
                close_old_connections()
        with ThreadPoolExecutor(max_workers=2) as pool:
            a,b=[pool.submit(worker) for _ in range(2)]
            return a.result(timeout=30),b.result(timeout=30)
    @patch("intelligence.engine.evaluate")
    def test_snapshot_retry_race(self,e):
        e.side_effect=self.fake
        key=uuid4()
        a,b=self.race(lambda:self.snap(key).pk)
        self.assertEqual(a,b)
        self.assertEqual(Snapshot.objects.count(),1)
    @patch("intelligence.engine.evaluate")
    def test_distinct_revision_race(self,e):
        e.side_effect=self.fake
        a,b=self.race(lambda:self.snap().revision)
        self.assertEqual({a,b},{1,2})
    @patch("intelligence.engine.evaluate")
    def test_immutable_history(self,e):
        e.side_effect=self.fake
        snap=self.snap()
        pub=engine.publish(self.checker,self.t,snap.pk,"checked")
        for qs,change in [(Snapshot.objects.filter(pk=snap.pk),{"digest":"x"*64}),
            (MetricDefinition.objects.filter(pk=snap.definition_id),{"digest":"x"*64}),
            (Publication.objects.filter(pk=pub.pk),{"reason":"rewrite"})]:
            with self.assertRaises(DatabaseError),transaction.atomic():
                qs.update(**change)
