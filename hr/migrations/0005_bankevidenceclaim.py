import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("hr", "0004_freeze_posted_payroll")]

    operations = [
        migrations.CreateModel(
            name="BankEvidenceClaim",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("provider", models.CharField(max_length=100)),
                ("debit_account", models.CharField(max_length=100)),
                ("payment_id", models.CharField(max_length=100)),
                ("batch", models.OneToOneField(on_delete=django.db.models.deletion.PROTECT,
                                              related_name="evidence_claim", to="hr.bankbatch")),
            ],
            options={
                "constraints": [
                    models.UniqueConstraint(fields=("provider", "debit_account", "payment_id"),
                                            name="hr_evidence_payment_key"),
                ],
            },
        ),
    ]
