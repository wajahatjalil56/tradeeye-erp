import hashlib
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from threading import Barrier
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.db import DatabaseError, connections, transaction
from django.db.models import Sum
from django.test import SimpleTestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.test import APIClient

from finance import services as finance, subledger
from finance.models import Account, Intent, Journal, Line, OpenItem, Period
from identity.models import LegalEntity, Membership, Role, RolePermission, Tenant
from identity.security import mint_token
from masterdata.models import Brand, Category, Customer, Distributor, Outlet, PriceLine, PriceList, Product, Supplier, Territory, Unit
from sales.models import Scheme

from .metrics import promotion_roi, ratio, store_metrics
from .models import Campaign, Claim, ClaimMapping, EntityAccess, POSAsset, ProjectAccess, Record, Upload


class MetricTests(SimpleTestCase):
    def test_ratios(self):
        self.assertIsNone(ratio(0, 0))
        self.assertEqual(promotion_roi(150, 100, 25), 200)
        self.assertEqual(store_metrics(8, 10, 2, 10, 3, 4), {"osa": 80, "oos": 20, "sos": 20, "perfect_store": 75})


class MarketingTests(TransactionTestCase):
    def setUp(self):
        call_command("install_ledger_guards", verbosity=0)
        self.today = timezone.localdate()
        self.end = self.today + timedelta(days=30)
        self.tenant = Tenant.objects.create(slug="demo-mkt", name="Demo")
        self.entity = LegalEntity.objects.create(tenant=self.tenant, code="E1", name="Entity")
        self.other_entity = LegalEntity.objects.create(tenant=self.tenant, code="E2", name="Other entity")
        self.maker = self.member(self.tenant, "maker")
        self.checker = self.member(self.tenant, "checker")
        self.period = Period.objects.create(tenant=self.tenant, entity=self.entity, start=self.today, end=self.end)
        self.expense = self.account("expense", "expense")
        self.payable = self.account("marketing-ap", "liability")
        self.bank = self.account("bank", "asset")
        self.distributor = Distributor.objects.create(tenant=self.tenant, code="distributor", name="Distributor")
        self.payee = Supplier.objects.create(tenant=self.tenant, code="distributor-payee", name="Distributor payee")
        self.ap = subledger.configure(
            self.checker.user, self.tenant, self.entity.pk, "AP", self.payee.pk, self.payable.pk, Decimal(0),
        )

    def member(self, tenant, name):
        user = get_user_model().objects.create_user(username=name)
        role = Role.objects.create(tenant=tenant, code=name, name=name)
        member = Membership.objects.create(tenant=tenant, user=user, role=role)
        RolePermission.objects.bulk_create([
            RolePermission(tenant=tenant, role=role, resource=resource, action=action)
            for resource, actions in {
                "marketing": [
                    "read", "create", "approve", "upload", "manage_entity_access", "manage_project_access",
                    "mapping_create", "mapping_approve", "claim_create", "claim_cancel", "claim_post", "custody",
                    *(f"approve_{kind}" for kind in Record.Kind.values),
                ],
                "finance": ["configure", "read", "draft", "post", "close"],
                "sales.order": ["create", "read"],
            }.items() for action in actions
        ])
        return member

    def account(self, code, kind):
        return Account.objects.create(tenant=self.tenant, entity=self.entity, code=code, name=code, kind=kind)

    def api(self, member):
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {mint_token(member.user, member.tenant)}")
        return client

    def send(self, member, route, data=None, *, args=(), form=False):
        api = self.api(member)
        url = reverse(route, args=args)
        return api.get(url) if data is None else api.post(url, data, format="multipart" if form else "json")

    def okay(self, response, code=200):
        self.assertEqual(response.status_code, code, getattr(response, "data", response.content))
        return response.data

    def grant_entity(self, entity, member, enabled=True):
        return self.okay(self.send(self.maker, "marketing-entity-access", {
            "entity": entity.pk, "member": member.pk, "enabled": enabled,
        }))

    def grant_project(self, campaign, member, enabled=True):
        return self.okay(self.send(self.maker, "marketing-project-access", {
            "member": member.pk, "enabled": enabled,
        }, args=[campaign]))

    def campaign(self, code="winter", budget="100.00", approve=True):
        self.grant_entity(self.entity, self.maker)
        self.grant_entity(self.entity, self.checker)
        result = self.okay(self.send(self.maker, "marketing-campaigns", {
            "entity": self.entity.pk, "code": code, "title": "Winter campaign",
            "start": self.today, "end": self.end, "budget": budget,
        }), 201)
        self.grant_project(result["id"], self.checker)
        if approve:
            self.okay(self.send(self.checker, "marketing-campaign-approve", {}, args=[result["id"]]))
        return result["id"]

    def mapping(self):
        mapping = self.okay(self.send(self.maker, "marketing-mappings", {
            "entity": self.entity.pk, "distributor": self.distributor.pk, "revision": 1,
            "expense": self.expense.pk, "party": self.ap.pk,
        }), 201)["id"]
        self.okay(self.send(self.checker, "marketing-mapping-approve", {}, args=[mapping]))
        return mapping

    def upload(self, campaign, purpose, *, content=b"%PDF-1.4\nSynthetic fixture\n%%EOF", checksum=None, status=201):
        response = self.send(self.maker, "marketing-uploads", {
            "reference": uuid4(), "purpose": purpose, "sha256": checksum if checksum is not None else hashlib.sha256(content).hexdigest(),
            "file": SimpleUploadedFile("fixture.pdf", content, content_type="application/pdf"),
        }, args=[campaign], form=True)
        return self.okay(response, status)

    def claim_payload(self, evidence, **overrides):
        return {
            "reference": uuid4(), "distributor": self.distributor.pk, "document": "CLAIM-001",
            "amount": "60.00", "period": self.period.pk, "day": self.today, "due": self.today,
            "evidence": evidence, **overrides,
        }

    def draft(self, campaign, evidence, **values):
        return self.okay(self.send(self.maker, "marketing-claims", self.claim_payload(evidence, **values),
                                   args=[campaign]), 201)["id"]

    def record(self, campaign, kind, payload, approve=True):
        response = self.send(self.maker, "marketing-records", {
            "key": uuid4(), "kind": kind, "payload": payload,
        }, args=[campaign])
        pk = self.okay(response, 201)["id"]
        if approve:
            self.okay(self.send(self.checker, "marketing-record-approve", {}, args=[pk]))
        return pk

    def test_cross_tenant_cross_entity_and_project_permissions(self):
        campaign = self.campaign(approve=False)
        self.assertEqual(self.send(self.maker, "marketing-campaign-approve", {}, args=[campaign]).status_code, 403)
        self.okay(self.send(self.checker, "marketing-campaign-approve", {}, args=[campaign]))
        upload = self.upload(campaign, "claim")["id"]
        restricted = self.member(self.tenant, "restricted")
        self.grant_entity(self.other_entity, restricted)
        other = self.member(Tenant.objects.create(slug="outside", name="Outside"), "outside")
        for member in (restricted, other):
            self.assertEqual(self.send(member, "marketing-campaigns").data, [])
            self.assertEqual(self.send(member, "marketing-claims", args=[campaign]).status_code, 404)
            self.assertEqual(self.send(member, "marketing-download", args=[upload]).status_code, 404)
            self.assertEqual(self.send(member, "marketing-campaign-approve", {}, args=[campaign]).status_code, 404)
        self.grant_entity(self.entity, restricted)
        self.assertEqual(self.send(restricted, "marketing-download", args=[upload]).status_code, 404)
        self.grant_project(campaign, restricted)
        download = self.send(restricted, "marketing-download", args=[upload])
        self.assertEqual(download.status_code, 200)
        self.assertTrue(download.content.startswith(b"%PDF"))
        self.assertIn("attachment", download["Content-Disposition"])
        self.grant_entity(self.entity, restricted, enabled=False)
        self.assertEqual(self.send(restricted, "marketing-download", args=[upload]).status_code, 404)
        with self.assertRaises(DatabaseError), transaction.atomic():
            ProjectAccess.objects.create(campaign_id=campaign, grant=EntityAccess.objects.get(
                entity=self.other_entity, member=restricted,
            ))

    def test_entity_access_admin_can_recover_an_orphan_project_without_read_bypass(self):
        campaign = self.campaign()
        administrator = self.member(self.tenant, "entity-admin")
        recipient = self.member(self.tenant, "new-project-member")
        self.grant_entity(self.entity, administrator)
        self.grant_entity(self.entity, recipient)
        self.grant_entity(self.entity, self.maker, enabled=False)
        self.grant_entity(self.entity, self.checker, enabled=False)
        self.assertFalse(ProjectAccess.objects.filter(campaign_id=campaign).exists())
        self.assertEqual(self.send(administrator, "marketing-records", args=[campaign]).status_code, 404)
        self.okay(self.send(administrator, "marketing-project-access", {
            "member": recipient.pk, "enabled": True,
        }, args=[campaign]))
        self.assertEqual(self.send(recipient, "marketing-records", args=[campaign]).status_code, 200)
        self.assertEqual(self.send(administrator, "marketing-records", args=[campaign]).status_code, 404)

    def test_concurrent_budget_checks_use_one_campaign_reservation(self):
        campaign = self.campaign()
        self.mapping()
        evidence = self.upload(campaign, "claim")["id"]
        barrier = Barrier(2)

        def reserve(document):
            try:
                barrier.wait(timeout=10)
                return self.send(self.maker, "marketing-claims", self.claim_payload(evidence, document=document),
                                 args=[campaign]).status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            attempts = [pool.submit(reserve, document) for document in ("A", "B")]
            self.assertEqual(sorted(task.result(timeout=20) for task in attempts), [201, 400])
        self.assertEqual(Claim.objects.get(campaign_id=campaign).amount, Decimal("60.00"))
        metrics = self.okay(self.send(self.maker, "marketing-metrics", args=[campaign]))
        self.assertEqual(metrics["remaining"], Decimal("40.00"))
        self.assertFalse(OpenItem.objects.exists())

    def test_claim_retries_duplicates_and_cancellation_release(self):
        campaign = self.campaign()
        self.mapping()
        wrong_evidence = self.upload(campaign, "proof")["id"]
        self.assertEqual(self.send(self.maker, "marketing-claims", self.claim_payload(wrong_evidence),
                                   args=[campaign]).status_code, 404)
        evidence = self.upload(campaign, "claim")["id"]
        payload = self.claim_payload(evidence)
        response = self.okay(self.send(self.maker, "marketing-claims", payload, args=[campaign]), 201)
        self.assertEqual(self.send(self.maker, "marketing-claims", payload, args=[campaign]).data, response)
        self.assertEqual(self.send(self.maker, "marketing-claims", {**payload, "amount": "10.00"},
                                   args=[campaign]).status_code, 409)
        second = self.campaign(code="regional")
        evidence_second = self.upload(second, "claim")["id"]
        attempt = self.send(self.maker, "marketing-claims", self.claim_payload(evidence_second, document="claim-001"),
                            args=[second])
        self.assertEqual(attempt.status_code, 409, attempt.data)
        pk = response["id"]
        self.okay(self.send(self.checker, "marketing-claim-cancel", {"reason": "Duplicate paperwork"}, args=[pk]))
        self.okay(self.send(self.checker, "marketing-claim-cancel", {"reason": "Duplicate paperwork"}, args=[pk]))
        self.assertEqual(self.send(self.checker, "marketing-claim-post", {}, args=[pk]).status_code, 400)
        self.assertEqual(self.send(self.maker, "marketing-metrics", args=[campaign]).data["remaining"], Decimal("100.00"))
        self.draft(campaign, evidence, document="claim-001", amount="100.00")
        self.assertFalse(Journal.objects.exists())

    def test_post_and_cancel_race_never_releases_posted_budget(self):
        campaign = self.campaign()
        self.mapping()
        evidence = self.upload(campaign, "claim")["id"]
        pk = self.draft(campaign, evidence)
        barrier = Barrier(2)

        def execute(route, data):
            try:
                barrier.wait(timeout=10)
                return self.send(self.checker, route, data, args=[pk]).status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            accrue = pool.submit(execute, "marketing-claim-post", {})
            cancel = pool.submit(execute, "marketing-claim-cancel", {"reason": "Synthetic cancellation"})
            self.assertEqual(sorted([accrue.result(timeout=25), cancel.result(timeout=25)]), [200, 400])
        claim = Claim.objects.get(pk=pk)
        self.assertNotEqual(claim.open_item_id is None, claim.cancelled_at is None)
        self.assertEqual(Journal.objects.count(), int(claim.open_item_id is not None))

    def test_closed_period_rolls_back_and_does_not_consume_ledger(self):
        campaign = self.campaign()
        self.mapping()
        pk = self.draft(campaign, self.upload(campaign, "claim")["id"])
        self.period.closed = True
        self.period.save(update_fields=["closed"])
        response = self.send(self.checker, "marketing-claim-post", {}, args=[pk])
        self.assertEqual(response.status_code, 400, response.data)
        self.assertFalse(Journal.objects.exists())
        self.assertFalse(OpenItem.objects.exists())
        self.assertFalse(Intent.objects.exists())
        self.assertIsNone(Claim.objects.get(pk=pk).open_item_id)
        self.assertEqual(self.send(self.maker, "marketing-metrics", args=[campaign]).data["pending"], Decimal("60.00"))

    def test_claim_to_ledger_reconciliation_and_native_ap_settlement(self):
        campaign = self.campaign()
        mapping = self.mapping()
        pk = self.draft(campaign, self.upload(campaign, "claim")["id"])
        self.assertEqual(self.send(self.maker, "marketing-claim-post", {}, args=[pk]).status_code, 403)
        result = self.okay(self.send(self.checker, "marketing-claim-post", {}, args=[pk]))
        self.assertEqual(self.send(self.checker, "marketing-claim-post", {}, args=[pk]).data, result)
        claim = Claim.objects.select_related("open_item__intent").get(pk=pk)
        item = claim.open_item
        self.assertEqual(item.party_id, self.ap.pk)
        self.assertEqual(Journal.objects.count(), 1)
        self.assertEqual(dict(Line.objects.filter(journal_id=result["journal"]).values_list("account_id", "debit")),
                         {self.expense.pk: Decimal(60), self.payable.pk: Decimal(0)})
        self.assertEqual(self.send(self.checker, "marketing-ageing", args=[campaign]).data[0]["balance"], "60.00")
        self.assertEqual(self.send(
            self.checker, "marketing-claim-cancel", {"reason": "Posted already"}, args=[pk],
        ).status_code, 400)
        self.assertEqual(self.send(self.checker, "finance-intent-post", {}, args=[item.intent_id]).status_code, 404)
        with self.assertRaisesMessage(PermissionDenied, "marketing claim posting"):
            finance.post(self.checker.user, self.tenant, item.intent_id)
        self.assertEqual(self.send(self.checker, "finance-journal-reverse", {
            "reference": uuid4(), "date": self.today, "period": self.period.pk, "reason": "Direct reversal",
        }, args=[result["journal"]]).status_code, 400)
        # Construct an already-drafted reversal to exercise the shared guard at posting time too.
        reversal = Intent.objects.create(
            tenant=self.tenant, entity=self.entity, period=self.period, date=self.today, reference=uuid4(),
            reversal_of_id=result["journal"], memo="Guard test", maker=self.maker.user,
            lines=[{"account": self.expense.pk, "debit": "0", "credit": "60"},
                   {"account": self.payable.pk, "debit": "60", "credit": "0"}],
        )
        with self.assertRaisesMessage(ValidationError, "Marketing claim reversal"):
            finance.post(self.checker.user, self.tenant, reversal.pk)
        for queryset, changes in (
            (ClaimMapping.objects.filter(pk=mapping), {"revision": 2}),
            (Intent.objects.filter(pk=item.intent_id), {"memo": "Changed"}),
            (OpenItem.objects.filter(pk=item.pk), {"amount": Decimal(1)}),
        ):
            with self.assertRaises(DatabaseError), transaction.atomic():
                queryset.update(**changes)
        for amount, balance in (("20.00", "40.00"), ("40.00", None)):
            settlement = self.okay(self.send(self.maker, "finance-subledger-drafts", {
                "party_id": self.ap.pk, "period_id": self.period.pk, "day": self.today, "reference": uuid4(),
                "offset_id": self.bank.pk, "amount": amount, "allocations": [{"item": item.pk, "amount": amount}],
            }), 201)
            self.okay(self.send(self.checker, "finance-intent-post", {}, args=[settlement["intent"]]))
            rows = self.okay(self.send(self.checker, "marketing-ageing", args=[campaign]))
            self.assertEqual(rows[0]["balance"] if rows else None, balance)
            self.assertTrue(subledger.reconcile(self.checker.user, self.tenant, self.entity.pk)[0]["matched"])
        totals = Line.objects.filter(account=self.payable).aggregate(d=Sum("debit"), c=Sum("credit"))
        self.assertEqual(totals, {"d": Decimal(60), "c": Decimal(60)})

    def test_verified_artwork_revisions_dependency_chain_and_pos_custody(self):
        campaign = self.campaign()
        self.upload(campaign, "artwork", checksum="0" * 64, status=400)
        rejected = self.upload(campaign, "artwork", content=b"fake-pdf", status=400)
        self.assertIn("uploads accept", str(rejected))
        artwork_file = self.upload(campaign, "artwork")["id"]
        proof_file = self.upload(campaign, "proof")["id"]
        custody_file = self.upload(campaign, "custody")["id"]
        artwork = self.record(campaign, "artwork", {"code": "label", "revision": 1, "upload": artwork_file}, approve=False)
        self.assertEqual(self.send(self.maker, "marketing-record-approve", {}, args=[artwork]).status_code, 403)
        self.assertEqual(self.send(self.maker, "marketing-records", {
            "kind": "proof", "key": uuid4(), "payload": {"parent": artwork, "upload": proof_file},
        }, args=[campaign]).status_code, 404)
        self.okay(self.send(self.checker, "marketing-record-approve", {}, args=[artwork]))
        self.record(campaign, "artwork", {"code": "label", "revision": 2, "upload": artwork_file})
        with self.assertRaises(DatabaseError), transaction.atomic():
            Record.objects.filter(pk=artwork).update(payload={})
        with self.assertRaises(DatabaseError), transaction.atomic():
            Upload.objects.filter(pk=artwork_file).update(content=b"changed")
        proof = self.record(campaign, "proof", {"parent": artwork, "upload": proof_file})
        job = self.record(campaign, "print_job", {"parent": proof, "quantity": 1})
        completed = self.record(campaign, "print_milestone", {
            "parent": job, "stage": "completed", "upload": proof_file,
        }, approve=False)
        self.assertEqual(self.send(self.checker, "marketing-record-approve", {}, args=[completed]).status_code, 400)
        self.record(campaign, "print_milestone", {"parent": job, "stage": "started", "upload": proof_file})
        self.okay(self.send(self.checker, "marketing-record-approve", {}, args=[completed]))
        customer = Customer.objects.create(tenant=self.tenant, code="customer", name="Customer")
        territory = Territory.objects.create(tenant=self.tenant, code="area", name="Area")
        outlet = Outlet.objects.create(tenant=self.tenant, code="store", name="Store",
                                       customer=customer, distributor=self.distributor, territory=territory)
        registration = self.record(campaign, "posm", {"parent": job, "quantity": 1, "outlet": outlet.pk})
        asset = self.okay(self.send(self.maker, "marketing-assets", {"registration": registration, "tag": "POS-01"},
                                    args=[campaign]), 201)["id"]
        self.assertEqual(self.send(self.maker, "marketing-assets", {"registration": registration, "tag": "POS-02"},
                                   args=[campaign]).status_code, 400)
        payload = {"reference": uuid4(), "kind": "deploy", "outlet": outlet.pk, "evidence": custody_file, "condition": "Good"}
        deployed = self.okay(self.send(self.maker, "marketing-custody", payload, args=[asset]), 201)
        self.assertEqual(self.send(self.maker, "marketing-custody", payload, args=[asset]).data, deployed)
        self.assertEqual(self.send(self.maker, "marketing-custody", {**payload, "reference": uuid4()},
                                   args=[asset]).status_code, 400)
        self.okay(self.send(self.maker, "marketing-custody", {**payload, "reference": uuid4(), "kind": "return"},
                            args=[asset]), 201)
        self.assertEqual(self.send(self.maker, "marketing-custody", {**payload, "reference": uuid4(), "kind": "return"},
                                   args=[asset]).status_code, 400)
        self.assertEqual(list(POSAsset.objects.get(pk=asset).history.order_by("pk").values_list("kind", flat=True)),
                         ["deploy", "return"])

    def test_sales_prices_only_approved_entity_and_distributor_eligible_schemes(self):
        campaign = self.campaign()
        product = Product.objects.create(
            tenant=self.tenant, code="sku", name="Product",
            category=Category.objects.create(tenant=self.tenant, code="category", name="Category"),
            brand=Brand.objects.create(tenant=self.tenant, code="brand", name="Brand"),
            unit=Unit.objects.create(tenant=self.tenant, code="ea", name="Each"),
        )
        prices = PriceList.objects.create(
            tenant=self.tenant, code="standard", name="Standard", version=1, valid_from=self.today, valid_to=self.end,
        )
        PriceLine.objects.create(tenant=self.tenant, price_list=prices, product=product, amount=10)
        discount = {
            "code": "winter", "revision": 1, "product": product.pk, "discount_percent": "10.00",
            "start": self.today, "end": self.end, "minimum_quantity": 3, "distributor": self.distributor.pk,
        }
        record = self.record(campaign, "scheme", discount, approve=False)
        self.assertEqual(Scheme.objects.count(), 0)
        self.okay(self.send(self.checker, "marketing-record-approve", {}, args=[record]))
        scheme = Record.objects.get(pk=record).offer.scheme_id
        order = {
            "kind": "primary", "entity": self.entity.pk, "distributor": self.distributor.pk, "price_list": prices.pk,
        }

        def submit(quantity, selected=scheme, **overrides):
            return self.send(self.maker, "orders-list", {
                **order, "reference": uuid4(), "lines": [{"product": product.pk, "quantity": quantity, "scheme": selected}],
                **overrides,
            })

        self.assertEqual(submit(2).status_code, 400)
        self.assertEqual(submit(3, entity=self.other_entity.pk).status_code, 400)
        other = Distributor.objects.create(tenant=self.tenant, code="other", name="Other distributor")
        self.assertEqual(submit(3, distributor=other.pk).status_code, 400)
        self.assertEqual(self.okay(submit(3), 201)["total"], "27.00")
        self.record(campaign, "scheme", {**discount, "revision": 2, "discount_percent": "20.00"})
        self.assertEqual(submit(3).status_code, 400)
        latest = Campaign.objects.get(pk=campaign).records.get(kind="scheme", revision=2)
        self.assertEqual(self.okay(submit(3, selected=latest.offer.scheme_id), 201)["total"], "24.00")
