from datetime import date
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import DatabaseError, connection, transaction
from django.test import TransactionTestCase
from django.urls import reverse
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.test import APIClient

from identity.models import AuditEvent, LegalEntity, Membership, Role, RolePermission, Tenant
from identity.security import mint_token

from .models import Account, Intent, Journal, Line, Period
from .services import audit, post


class LedgerTests(TransactionTestCase):
    client_class = APIClient

    def setUp(self):
        call_command("install_ledger_guards", verbosity=0)
        self.tenant = Tenant.objects.create(name="Demo", slug="demo")
        self.entity = LegalEntity.objects.create(tenant=self.tenant, name="Demo", code="D")
        self.maker = get_user_model().objects.create_user(username="maker")
        self.checker = get_user_model().objects.create_user(username="checker")
        for user, grants in (
            (self.maker, ("read", "draft", "post")),
            (self.checker, ("read", "configure", "post", "close")),
        ):
            role = Role.objects.create(tenant=self.tenant, code=user.username, name=user.username)
            Membership.objects.create(tenant=self.tenant, user=user, role=role)
            for grant in grants:
                RolePermission.objects.create(
                    tenant=self.tenant, role=role, resource="finance", action=grant
                )
        self.period = Period.objects.create(
            tenant=self.tenant, entity=self.entity, start=date(2026, 1, 1), end=date(2026, 12, 31)
        )
        self.cash = Account.objects.create(
            tenant=self.tenant, entity=self.entity, code="cash", name="Cash", kind="asset"
        )
        self.capital = Account.objects.create(
            tenant=self.tenant, entity=self.entity, code="capital", name="Capital", kind="equity"
        )
        self.intent = Intent.objects.create(
            tenant=self.tenant, entity=self.entity, maker=self.maker, reference=uuid4(),
            period=self.period, date=date(2026, 2, 1), memo="Synthetic capital contribution",
            lines=[
                {"account": self.cash.pk, "debit": "100.00", "credit": "0.00"},
                {"account": self.capital.pk, "debit": "0.00", "credit": "100.00"},
            ],
        )

    def authenticate(self, user):
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {mint_token(user, self.tenant)}")

    def test_balanced_post_and_retry(self):
        self.authenticate(self.checker)
        url = reverse("finance-intent-post", args=[self.intent.pk])
        response = self.client.post(url, {}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["checker"], self.checker.pk)
        self.assertCountEqual(response.data["entries"], self.intent.lines)
        retry = self.client.post(url, {}, format="json")
        self.assertEqual(retry.status_code, 200, retry.data)
        self.assertEqual(retry.data["id"], response.data["id"])
        self.assertEqual(Journal.objects.count(), 1)
        self.assertEqual(Line.objects.count(), 2)
        self.assertEqual(AuditEvent.objects.filter(action="finance.post").count(), 1)

    def test_unbalanced_draft_rejected(self):
        self.authenticate(self.maker)
        lines = [self.intent.lines[0], {**self.intent.lines[1], "credit": "99.00"}]
        response = self.client.post(
            reverse("finance-intent-list"),
            {
                "entity": self.entity.pk, "period": self.period.pk, "reference": str(uuid4()),
                "date": self.intent.date.isoformat(), "memo": "Unbalanced", "lines": lines,
            },
            format="json",
        )
        self.assertEqual(response.status_code, 400, response.data)
        self.assertIn("Unbalanced journal", response.data["non_field_errors"])
        self.assertEqual(Intent.objects.count(), 1)

    def test_unbalanced_saved_intent_cannot_post(self):
        self.intent.lines[1]["credit"] = "99.00"
        self.intent.save(update_fields=["lines"])
        self.authenticate(self.checker)
        response = self.client.post(reverse("finance-intent-post", args=[self.intent.pk]), {}, format="json")
        self.assertEqual(response.status_code, 400, response.data)
        self.assertIn("Unbalanced journal", response.data)
        self.assertFalse(Journal.objects.exists())
        self.assertFalse(Line.objects.exists())

    def test_failed_post_rolls_back_journal_lines_and_audit(self):
        def fail_after_audit(user, tenant, action, journal):
            audit(user, tenant, action, journal)
            self.assertTrue(Journal.objects.filter(pk=journal.pk).exists())
            self.assertEqual(Line.objects.filter(journal=journal).count(), 2)
            self.assertTrue(AuditEvent.objects.filter(action="finance.post").exists())
            raise RuntimeError("Injected posting failure")

        with patch("finance.services.audit", side_effect=fail_after_audit):
            with self.assertRaisesMessage(RuntimeError, "Injected posting failure"):
                post(self.checker, self.tenant, self.intent.pk)
        self.assertFalse(Journal.objects.exists())
        self.assertFalse(Line.objects.exists())
        self.assertFalse(AuditEvent.objects.filter(action="finance.post").exists())
        self.assertTrue(Intent.objects.filter(pk=self.intent.pk).exists())
        self.assertEqual(post(self.checker, self.tenant, self.intent.pk).entries.count(), 2)

    def test_post_inside_existing_transaction(self):
        with transaction.atomic():
            journal = post(self.checker, self.tenant, self.intent.pk)
        self.assertEqual(journal.entries.count(), 2)

    def test_maker_denied(self):
        with self.assertRaisesMessage(PermissionDenied, "Independent checker required"):
            post(self.maker, self.tenant, self.intent.pk)

    def test_closed_period_rejects_post(self):
        self.authenticate(self.checker)
        response = self.client.post(reverse("finance-period-close", args=[self.period.pk]))
        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(response.data["closed"])
        with self.assertRaisesMessage(ValidationError, "Period unavailable"):
            post(self.checker, self.tenant, self.intent.pk)

    def test_post_requires_database_guards(self):
        with connection.cursor() as cursor:
            cursor.execute("DROP TRIGGER fin_balance_j ON finance_journal")
        with self.assertRaisesMessage(ValidationError, "Ledger guards not installed"):
            post(self.checker, self.tenant, self.intent.pk)

    def test_database_rejects_empty_journal(self):
        with self.assertRaisesMessage(DatabaseError, "Unbalanced journal"):
            with transaction.atomic():
                Journal.objects.create(
                    tenant=self.tenant, entity=self.entity, intent=self.intent, checker=self.checker
                )
        self.assertFalse(Journal.objects.exists())

    def test_posted_ledger_is_immutable(self):
        journal = post(self.checker, self.tenant, self.intent.pk)
        with self.assertRaisesMessage(DatabaseError, "Posted ledger is immutable"):
            with transaction.atomic():
                Line.objects.filter(journal=journal).update(debit=1)
        with self.assertRaisesMessage(DatabaseError, "journal already committed"):
            with transaction.atomic():
                Line.objects.create(journal=journal, account=self.cash, debit=1, credit=0)
        self.assertEqual(journal.entries.count(), 2)

    def test_reversal_and_trial_balance(self):
        journal = post(self.checker, self.tenant, self.intent.pk)
        self.authenticate(self.maker)
        url = reverse("finance-journal-reverse", args=[journal.pk])
        body = {
            "reference": str(uuid4()), "date": self.intent.date.isoformat(),
            "period": self.period.pk, "reason": "Reverse synthetic contribution",
        }
        response = self.client.post(url, body, format="json")
        self.assertEqual(response.status_code, 201, response.data)
        reversal = Intent.objects.get(pk=response.data["id"], reversal_of=journal)
        self.assertCountEqual(
            reversal.lines,
            [
                {"account": self.cash.pk, "debit": "0.00", "credit": "100.00"},
                {"account": self.capital.pk, "debit": "100.00", "credit": "0.00"},
            ],
        )
        body["reference"] = str(uuid4())
        duplicate = self.client.post(url, body, format="json")
        self.assertEqual(duplicate.status_code, 400, duplicate.data)
        post(self.checker, self.tenant, reversal.pk)
        balance = self.client.get(reverse("finance-journal-trial-balance"), {"entity": self.entity.pk})
        self.assertEqual(balance.status_code, 200, balance.data)
        self.assertEqual(
            {row["account"]: Decimal(row["balance"]) for row in balance.data},
            {self.cash.pk: Decimal("0.00"), self.capital.pk: Decimal("0.00")},
        )
