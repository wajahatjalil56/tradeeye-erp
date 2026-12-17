from datetime import datetime, time, timedelta
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

from django.test import TestCase, TransactionTestCase
from rest_framework.test import APIClient

from finance import services as finance, subledger
from finance.models import Intent, OpenItem
from fulfillment.models import Dispatch, DispatchAllocation, Pick
from hr.models import Attendance, Employee
from identity.models import OrgUnit, RolePermission
from identity.security import mint_token
from inventory.models import Batch, StockMovement, WarehouseAssignment
from manufacturing.models import BOM, Run
from marketing import sales_roi
from marketing.models import Record
from marketing import tests as marketing_fixtures
from masterdata.models import Brand, Category, Customer, Location, Outlet, PriceList, Product, Territory, Unit, Warehouse
from sales.models import Beat, Line, Order, Visit
from supportdesk.models import Failure, Policy, Ticket
from warehouse.models import CountSession, DeliveryLine, DeliveryShipment, Operation, Packing, ValuationSettings, ValuedMovement
from warehouse.reporting import operational_report

from .engine import seed_registry
from .math import PKT, SourceUnavailable
from .models import AgentRun, ScopeGrant
from .registry import DEFINITIONS
from .sources import ADAPTERS, calculate


METRIC_CASES = {
    "reviewed_order_value":("tenant",260),"reviewed_orders":("tenant",3),"reviewed_units":("tenant",4),
    "planned_calls":("tenant",2),"visit_completion":("tenant",50),
    "journal_count":("entity",3),"gl_income_net":("entity",100),
    "gl_expense_net":("entity",80),"gl_balance_gap":("entity",0),"recorded_presence":("entity",80),
    "released_output_units":("warehouse",7),"osa":("campaign",75),"oos":("campaign",25),
    "sos":("campaign",40),"perfect_store":("campaign",75),"artwork_approvals":("campaign",1),
    "posted_claim_accrual":("campaign",20),"tickets_opened":("tenant",2),"response_sla":("tenant",50),
    "resolution_sla":("tenant",50),"mean_resolution_minutes":("tenant",40),"sync_failures":("tenant",1),
    "promo_roi":("campaign",100),"otif":("entity",50),"stock_accuracy":("entity",50),
}

class CompatibilitySourcesTests(TransactionTestCase):
    def setUp(self):
        self.erp = marketing_fixtures.MarketingTests()
        self.erp.setUp()
        self.t, self.entity = self.erp.tenant, self.erp.entity
        self.maker, self.checker = self.erp.maker.user, self.erp.checker.user
        self.day = self.erp.today
        self.end = self.day + timedelta(days=1)
        self.now = datetime.combine(self.day,time(13),PKT)
        self.campaign = self.erp.campaign()
        self.product = self.master(Product,"sku",category=self.master(Category,"category"),
                                   brand=self.master(Brand,"brand"),unit=self.master(Unit,"each"))
        self.customer = self.master(Customer,"customer")
        territory = self.master(Territory,"territory")
        self.outlet = self.master(Outlet,"outlet",customer=self.customer,territory=territory,
                                  distributor=self.erp.distributor)
        self.other_outlet = self.master(Outlet,"outlet2",customer=self.customer,territory=territory,
                                        distributor=self.erp.distributor)
        self.prices = self.master(PriceList,"prices",version=1,valid_from=self.day,valid_to=self.end)
        self.wh = self.master(Warehouse,"warehouse")
        WarehouseAssignment.objects.create(warehouse=self.wh,entity=self.entity)
        self.bin = self.master(Location,"sale",warehouse=self.wh)
        self.hold = self.master(Location,"hold",warehouse=self.wh)
        self.batch = Batch.objects.create(entity=self.entity,product=self.product,code="finished-goods")

    def master(self, model, code, **extra):
        return model.objects.create(tenant=self.t,code=code,name=code,**extra)

    def operation(self, kind):
        return Operation.objects.create(tenant=self.t,entity=self.entity,reference=uuid4(),
                                        actor=self.checker,kind=kind,payload={})

    def movement(self, kind, quantity, **locations):
        return StockMovement.objects.create(tenant=self.t,entity=self.entity,reference=uuid4(),kind=kind,
                                            batch=self.batch,quantity=quantity,posted_by=self.maker,**locations)

    def order(self, status, total, quantity, scheme=None):
        order = Order.objects.create(tenant=self.t,entity=self.entity,reference=uuid4(),kind="secondary",
                                     outlet=self.outlet,distributor=self.erp.distributor,price_list=self.prices,
                                     maker=self.maker,reviewer=self.checker,status=status,total=total)
        Line.objects.create(tenant=self.t,order=order,product=self.product,quantity=quantity,
                            unit_price=Decimal(total)/quantity,discount=0,total=total,scheme=scheme)
        return order

    def dispatch(self, order, *, promised, refused):
        line = order.lines.get()
        movement = self.movement("issue",line.quantity,source=self.bin)
        pick = Pick.objects.create(tenant=self.t,order=order,warehouse=self.wh,reference=uuid4(),created_by=self.maker)
        dispatch = Dispatch.objects.create(tenant=self.t,pick=pick,reference=uuid4(),posted_by=self.maker)
        allocation = DispatchAllocation.objects.create(dispatch=dispatch,order_line=line,movement=movement)
        packing = Packing.objects.create(operation=self.operation("pack"),pick=pick,lines=[],promised_date=promised)
        shipment = DeliveryShipment.objects.create(operation=self.operation("ship"),packing=packing,dispatch=dispatch)
        DeliveryLine.objects.create(shipment=shipment,allocation=allocation,proof=self.operation("pod"),
                                    refused=refused,delivered=line.quantity-refused)
        return movement

    def commercial_data(self):
        scheme_record = self.erp.record(self.campaign,"scheme",{
            "code":"scheme","revision":1,"product":self.product.pk,"discount_percent":"10",
            "start":self.day,"end":self.end,
        })
        scheme = Record.objects.get(pk=scheme_record).offer.scheme
        sold = self.order("confirmed",100,2,scheme)
        unverified = self.order("confirmed",90,1,scheme)
        self.order("reviewed",70,1)
        self.order("draft",40,1,scheme)
        self.order("rejected",60,1)
        shipment = self.dispatch(sold,promised=self.day,refused=0)
        self.dispatch(unverified,promised=self.day-timedelta(days=1),refused=0)

        ar = subledger.configure(self.checker,self.t,self.entity.pk,"AR",self.customer.pk,
                                 self.erp.account("ar","asset").pk,Decimal(1000))
        income = self.erp.account("sales","income")
        invoice = subledger.draft(self.maker,self.t,ar.pk,self.erp.period.pk,self.day,uuid4(),income.pk,
                                 Decimal(100),document_no="SALE-1",due=self.day)
        finance.post(self.checker,self.t,invoice.pk)
        RolePermission.objects.create(tenant=self.t,role=self.erp.checker.role,resource="finance",action="verify_sales_link")
        sales_roi.verify(self.checker,self.t,self.campaign,sold.pk,OpenItem.objects.get(intent=invoice).pk,"Matched paid order invoice")
        cost, inventory = self.erp.account("cogs","expense"),self.erp.account("inventory","asset")
        ValuationSettings.objects.create(operation=self.operation("valuation-config"),entity=self.entity,
                                         accounts={"cogs":cost.pk,"inventory":inventory.pk},price_tolerance=0)
        intent = Intent.objects.create(tenant=self.t,entity=self.entity,period=self.erp.period,date=self.day,
                                       reference=uuid4(),memo="Dispatch COGS",maker=self.maker,
                                       lines=[{"account":cost.pk,"debit":"60","credit":"0"},
                                              {"account":inventory.pk,"debit":"0","credit":"60"}])
        journal = finance.post(self.checker,self.t,intent.pk)
        ValuedMovement.objects.create(operation=self.operation("value-movement"),movement=shipment,
                                      journal=journal,value_delta=-60)
        self.erp.mapping()
        evidence = self.erp.upload(self.campaign,"claim")["id"]
        claim = self.erp.draft(self.campaign,evidence,amount="20")
        self.erp.okay(self.erp.send(self.erp.checker,"marketing-claim-review",{},args=[claim]))
        self.erp.okay(self.erp.send(self.erp.checker,"marketing-claim-post",{},args=[claim]))
        self.erp.draft(self.campaign,evidence,document="UNPOSTED",amount="10")
        self.erp.record(self.campaign,"baseline",{"profit":"20","method":"Approved comparison"})
        self.erp.record(self.campaign,"store_audit",{"outlet":self.outlet.pk,"available":6,"listed":8,
                        "brand_facings":2,"total_facings":5,"passed":3,"checks":4})
        art = self.erp.upload(self.campaign,"artwork")["id"]
        self.erp.record(self.campaign,"artwork",{"code":"art","revision":1,"upload":art})

    def field_and_production_data(self):
        beat = Beat.objects.create(tenant=self.t,member=self.erp.maker,outlet=self.outlet,day=self.day)
        Beat.objects.create(tenant=self.t,member=self.erp.maker,outlet=self.other_outlet,day=self.day)
        Visit.objects.create(tenant=self.t,beat=beat)
        org = OrgUnit.objects.create(tenant=self.t,name="Team")
        for i in range(5):
            employee = Employee.objects.create(tenant=self.t,entity=self.entity,org_unit=org,
                                                code=f"emp-{i}",name=f"Employee {i}",position="Field")
            Attendance.objects.create(employee=employee,day=self.day,present=i!=0,actor=self.maker)
        bom = BOM.objects.create(entity=self.entity,product=self.product,revision=1,materials=[],
                                 maker=self.maker,checker=self.checker)
        receipt = self.movement("receipt",7,destination=self.hold)
        release = self.movement("transfer",7,source=self.hold,destination=self.bin)
        Run.objects.create(bom=bom,warehouse=self.wh,quantity=7,output=self.batch,
                           receipt=receipt,release=release,maker=self.maker,
                           finished_on=self.day-timedelta(days=1),released_on=self.day)
        Run.objects.create(bom=bom,warehouse=self.wh,quantity=9,maker=self.maker,finished_on=self.day)
        for counted in (5,4):
            CountSession.objects.create(operation=self.operation("count-open"),batch=self.batch,location=self.bin,
                                        expected=5,counted=counted,ledger_cursor=0,state="posted")
        CountSession.objects.create(operation=self.operation("count-open"),batch=self.batch,location=self.bin,
                                    expected=5,counted=5,ledger_cursor=0,state="counted")

    def support_data(self, opened=None):
        opened = opened or datetime.combine(self.day,time(9),PKT)
        policy = Policy.objects.create(tenant=self.t,created_by=self.maker,priority="P2",version=1,
                                        response_minutes=30,resolution_minutes=60,warning_percent=80,
                                        escalation_minutes=30,weekdays=list(range(7)),open_minute=0,close_minute=1440)
        for i, responded, resolved in ((1,20,40),(2,None,None)):
            Ticket.objects.create(tenant=self.t,key=uuid4(),policy=policy,requester=self.maker,title=f"Ticket {i}",
                                  description="Synthetic case",category="application",priority="P2",opened_at=opened,
                                  response_due=opened+timedelta(minutes=30),resolution_due=opened+timedelta(minutes=60),
                                  responded_at=opened+timedelta(minutes=responded) if responded else None,
                                  resolved_at=opened+timedelta(minutes=resolved) if resolved else None,
                                  fingerprint=str(i)*64)
        for source in ("sync","integration"):
            Failure.objects.create(tenant=self.t,source=source,reporter=self.maker,component="test",
                                   error_code="broken",reported_at=opened,key=uuid4(),fingerprint="a"*64)

    def test_every_registered_adapter_against_independent_expected_values(self):
        self.commercial_data()
        self.field_and_production_data()
        self.support_data()
        self.assertEqual(set(METRIC_CASES),set(ADAPTERS))
        self.assertEqual(set(METRIC_CASES),{key for key,item in DEFINITIONS.items() if item.status=="available"})
        scopes={"tenant":0,"entity":self.entity.pk,"warehouse":self.wh.pk,"campaign":self.campaign}
        for code,(scope,value) in METRIC_CASES.items():
            with self.subTest(metric=code):
                snapshot = calculate(code,self.t,scope,scopes[scope],self.day,self.end,self.now)
                self.assertEqual(snapshot["status"],"ready")
                self.assertEqual(snapshot["value"],f"{value:.2f}")
                self.assertTrue(snapshot["source_ids"])
        roi = calculate("promo_roi",self.t,"campaign",self.campaign,self.day,self.end,self.now)
        native = sales_roi.report(self.checker,self.t,self.campaign,self.day)
        self.assertEqual(Decimal(roi["value"]),native["roi"])
        self.assertEqual(roi["details"]["excluded_sales"],{"invoice_link_unverified":1,"order_not_confirmed":1})
        warehouse = operational_report(self.t,self.entity.pk,"kpis",Operation.objects.filter(tenant=self.t),
                                       self.day,self.day,30,0,user=self.checker)
        for kpi,native_key in (("otif","otif_pct"),("stock_accuracy","inventory_accuracy_pct")):
            result = calculate(kpi,self.t,"entity",self.entity.pk,self.day,self.end,self.now)
            self.assertEqual(result["value"],warehouse[native_key])
        on_receipt_day = calculate("released_output_units",self.t,"entity",self.entity.pk,
                                   self.day-timedelta(days=1),self.day,self.now)
        self.assertEqual(on_receipt_day["status"],"no_data")

    def test_release_rejects_wrong_movement_quantity(self):
        self.field_and_production_data()
        bom = BOM.objects.get()
        batch = Batch.objects.create(entity=self.entity,product=self.product,code="mismatched")
        receipt = StockMovement.objects.create(tenant=self.t,entity=self.entity,reference=uuid4(),kind="receipt",
                                               batch=batch,quantity=7,posted_by=self.maker,destination=self.hold)
        release = StockMovement.objects.create(tenant=self.t,entity=self.entity,reference=uuid4(),kind="transfer",
                                               batch=batch,quantity=6,posted_by=self.maker,source=self.hold,destination=self.bin)
        Run.objects.create(bom=bom,warehouse=self.wh,quantity=7,output=batch,receipt=receipt,release=release,
                           maker=self.maker,released_on=self.day)
        with self.assertRaisesMessage(SourceUnavailable,"failed reconciliation"):
            calculate("released_output_units",self.t,"warehouse",self.wh.pk,self.day,self.end,self.now)



class AdapterSnapshotAPITests(TestCase):
    @classmethod
    def setUpTestData(cls):
        fixture = CompatibilitySourcesTests()
        fixture.setUp()
        fixture.commercial_data()
        fixture.field_and_production_data()
        fixture.support_data()
        seed_registry()
        cls.tenant = fixture.t
        cls.user = fixture.checker
        cls.now = fixture.now
        cls.start, cls.end = fixture.day.isoformat(), fixture.end.isoformat()
        cls.scopes = {"tenant": 0, "entity": fixture.entity.pk, "warehouse": fixture.wh.pk,
                      "campaign": fixture.campaign}
        actions = {"refresh", "sensitive_aggregate", "agent_cfo", "agent_hr_manager"}
        actions.update(f"read_{code}" for code in METRIC_CASES)
        RolePermission.objects.bulk_create([
            RolePermission(tenant=cls.tenant, role=fixture.erp.checker.role, resource="intelligence", action=action)
            for action in sorted(actions)
        ])
        ScopeGrant.objects.bulk_create([
            ScopeGrant(tenant=cls.tenant, user=cls.user, kind=kind, scope_id=pk)
            for kind, pk in cls.scopes.items()
        ])

    def post_at_fixture_time(self, route, payload):
        with patch("django.utils.timezone.now", return_value=self.now):
            client = APIClient()
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {mint_token(self.user, self.tenant)}")
            return client.post(f"/api/v1/intelligence/{route}/", payload, format="json")

    def test_sensitive_agent_calls_stay_blocked_with_dashboard_access(self):
        for agent, code in (("cfo", "gl_income_net"), ("hr_manager", "recorded_presence")):
            with self.subTest(agent=agent, metric=code):
                scope = {"kind": "entity", "scope_id": self.scopes["entity"],
                         "start": self.start, "end": self.end}
                dashboard = self.post_at_fixture_time(
                    "snapshots/refresh", {**scope, "code": code, "key": uuid4()},
                )
                self.assertEqual(dashboard.status_code, 201, dashboard.data)
                denied = self.post_at_fixture_time("agents/run", {
                    **scope, "agent": agent, "metrics": [code], "key": uuid4(),
                })
                self.assertEqual(denied.status_code, 403, denied.data)
        self.assertFalse(AgentRun.objects.exists())


def adapter_snapshot_test(code, kind, expected):
    def check(self):
        scope_id = self.scopes[kind]
        response = self.post_at_fixture_time("snapshots/refresh", {
            "code": code, "kind": kind, "scope_id": scope_id,
            "start": self.start, "end": self.end, "key": uuid4(),
        })
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data["status"], "ready")
        self.assertEqual(response.data["value"], f"{expected:.2f}")
        self.assertEqual(response.data["scope"], {"kind": kind, "id": scope_id})
        self.assertNotIn("source_ids", response.data)

    check.__name__ = f"test_snapshot_{code}"
    return check


for metric, (scope_kind, expected_value) in METRIC_CASES.items():
    test = adapter_snapshot_test(metric, scope_kind, expected_value)
    setattr(AdapterSnapshotAPITests, test.__name__, test)
