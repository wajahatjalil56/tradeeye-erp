from django.db import connection, transaction
from rest_framework.exceptions import PermissionDenied, ValidationError

from identity.models import AuditEvent
from identity.security import authorize

from .models import Journal, Intent, Line, Period
from .serializers import EntrySerializer, validate_entries


def require(user, tenant, action):
    if not authorize(user, tenant, "finance", action):
        raise PermissionDenied("Finance permission required")


def audit(user, tenant, action, obj):
    AuditEvent.objects.create(
        actor=user, tenant=tenant, action=action, target=f"{obj._meta.label}:{obj.pk}"
    )


def require_ledger_guards():
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT count(*) FROM pg_trigger
            WHERE tgenabled IN ('O', 'A')
              AND (
                (tgrelid = 'finance_journal'::regclass AND tgname IN ('fin_balance_j', 'fin_immutable_j'))
                OR
                (tgrelid = 'finance_line'::regclass AND tgname IN ('fin_balance_l', 'fin_immutable_l', 'fin_scope_l'))
              )
            """
        )
        if cursor.fetchone()[0] != 5:
            raise ValidationError("Ledger guards not installed")


def require_reversible(intent_id):
    from hr.models import BankBatch, Payroll

    if Payroll.objects.filter(intent_id=intent_id).exists() or BankBatch.objects.filter(intent_id=intent_id).exists():
        raise ValidationError("Payroll reversal requires a coordinated workflow")
    from manufacturing.models import CostCharge
    from marketing.models import Claim
    from warehouse.models import ValuedMovement

    if Claim.objects.filter(open_item__intent_id=intent_id).exists():
        raise ValidationError("Marketing claim reversal requires a coordinated AP correction.")

    if CostCharge.objects.filter(journal__intent_id=intent_id).exists() or ValuedMovement.objects.filter(
        journal__intent_id=intent_id, operation__kind__in=["manufacturing-issue", "manufacturing-receipt"],
    ).exists():
        raise ValidationError("Manufacturing reversal requires a coordinated stock and WIP workflow.")


@transaction.atomic
def post(user, tenant, intent_id, *, payroll_run_id=None, bank_batch_id=None, marketing_claim_id=None):
    require(user, tenant, "post")
    require_ledger_guards()
    intent = Intent.objects.select_for_update().filter(tenant=tenant, pk=intent_id).first()
    if intent is None:
        raise ValidationError("Unknown intent")
    from hr.models import BankBatch, Payroll
    from hr.scope import require_demo, require_payroll_release_scope

    payroll = Payroll.objects.filter(intent=intent).first()
    if payroll and (
        payroll.pk != payroll_run_id or payroll.tenant_id != tenant.pk or payroll.entity_id != intent.entity_id
        or not authorize(user, tenant, "hr", "payroll_release")
        or (payroll.journal_id is None and payroll.controller_id is None)
        or user.pk == payroll.controller_id
    ):
        raise PermissionDenied("Payroll must be posted through payroll release")
    bank = BankBatch.objects.select_related("run").filter(intent=intent).first()
    if bank and (
        bank.pk != bank_batch_id or bank.run.tenant_id != tenant.pk or bank.run.entity_id != intent.entity_id
        or not authorize(user, tenant, "hr", "bank_settle") or bank.controller_id is None
        or (bank.journal_id is None and not hasattr(bank, "evidence_claim"))
        or user.pk in {bank.controller_id, intent.maker_id}
    ):
        raise PermissionDenied("Reviewed bank settlement requires an independent signatory")
    if bank:
        require_demo("Simulated bank settlement")

    from marketing.claims import claim_post_allowed
    from marketing.models import Claim

    claim = Claim.objects.filter(open_item__intent=intent).first()
    if claim:
        claim_post_allowed(user, tenant, claim, marketing_claim_id)
    if intent.reversal_of_id:
        require_reversible(intent.reversal_of.intent_id)
    if intent.maker_id == user.pk:
        raise PermissionDenied("Independent checker required")

    existing = Journal.objects.filter(intent=intent).first()
    if existing is not None:
        return existing
    if payroll:
        require_payroll_release_scope()

    period = Period.objects.select_for_update().filter(
        pk=intent.period_id, tenant=tenant, entity_id=intent.entity_id
    ).first()
    if period is None or period.closed or not period.start <= intent.date <= period.end:
        raise ValidationError("Period unavailable")

    entries = EntrySerializer(data=intent.lines, many=True, min_length=2, max_length=200)
    entries.is_valid(raise_exception=True)
    rows = entries.validated_data
    validate_entries(tenant, intent.entity_id, rows)

    from .subledger import validate_post

    validate_post(intent, rows)
    journal = Journal.objects.create(
        tenant=tenant, entity_id=intent.entity_id, intent=intent, checker=user
    )
    Line.objects.bulk_create(
        [
            Line(journal=journal, account_id=row["account"], debit=row["debit"], credit=row["credit"])
            for row in rows
        ]
    )
    audit(user, tenant, "finance.post", journal)
    return journal
