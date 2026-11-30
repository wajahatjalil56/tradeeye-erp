from django.conf import settings
from rest_framework.exceptions import ValidationError

from .models import BankBatch, BankEvidenceClaim


def configured_scope(bank_id):
    accounts = settings.HR_BANK_EVIDENCE_ACCOUNTS
    entry = accounts.get(str(bank_id)) if isinstance(accounts, dict) else None
    if not isinstance(entry, dict):
        return None
    provider, debit_account = (entry.get(field, "") for field in ("provider", "debit_account"))
    if not all(isinstance(value, str) and 0 < len(value.strip()) <= 100 for value in (provider, debit_account)):
        return None
    return provider.strip(), debit_account.strip()


def evidence_key(bank_id, payment_id):
    scope = configured_scope(bank_id)
    if scope is None:
        raise ValidationError("Configure the evidence provider and stable debit account for this bank account")
    return dict(provider=scope[0], debit_account=scope[1], payment_id=payment_id)


def check_legacy_claims(batch, key):
    legacy_banks = BankBatch.objects.filter(
        journal__isnull=False, evidence_claim__isnull=True, evidence__evidence_id=key["payment_id"],
    ).exclude(pk=batch.pk).values_list("bank_id", flat=True).distinct()
    for bank_id in legacy_banks:
        scope = configured_scope(bank_id)
        if scope is None or scope == (key["provider"], key["debit_account"]) or bank_id == batch.bank_id:
            raise ValidationError("Payment evidence is already in use or requires legacy review")


def claim_evidence(batch, key):
    check_legacy_claims(batch, key)
    claim, _ = BankEvidenceClaim.objects.get_or_create(**key, defaults={"batch": batch})
    if claim.batch_id != batch.pk:
        raise ValidationError("Payment evidence is already claimed by another batch")
