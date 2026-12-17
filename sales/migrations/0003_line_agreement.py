from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("sales", "0002_alter_order_status"),
        ("marketing", "0002_workflow_guards"),
    ]

    operations = [
        migrations.AddField(
            model_name="line",
            name="agreement",
            field=models.ForeignKey(null=True, on_delete=django.db.models.deletion.PROTECT, to="marketing.record"),
        ),
    ]
