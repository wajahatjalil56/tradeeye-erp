# Initial Phase 9 schema.
from django.conf import settings
from django.db import migrations, models
from django.db.models import Q, F

USER = settings.AUTH_USER_MODEL
PRIORITIES = [(x, x) for x in ('P1', 'P2', 'P3', 'P4')]
CATEGORIES = [(x, x) for x in ('application', 'access', 'device', 'sync', 'integration', 'incident', 'backup', 'cloud', 'security', 'other')]
STATES = [(x, x) for x in ('new', 'triaged', 'in_progress', 'resolved', 'validated', 'closed')]

class Migration(migrations.Migration):
    initial = True
    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("identity", "__first__"),
    ]
    operations = [
        migrations.CreateModel(
            name='Policy',
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ('tenant', models.ForeignKey('identity.tenant', on_delete=models.PROTECT)),
                ('priority', models.CharField(max_length=2, choices=PRIORITIES)),
                ('version', models.PositiveIntegerField()),
                ('response_minutes', models.PositiveIntegerField()),
                ('resolution_minutes', models.PositiveIntegerField()),
                ('warning_percent', models.PositiveSmallIntegerField(default=75)),
                ('escalation_minutes', models.PositiveIntegerField(default=60)),
                ('weekdays', models.JSONField()),
                ('open_minute', models.PositiveSmallIntegerField()),
                ('close_minute', models.PositiveSmallIntegerField()),
                ('holidays', models.JSONField(default=list, blank=True)),
                ('created_by', models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
            ],
            options={
                'constraints': [models.UniqueConstraint(fields=['tenant', 'priority', 'version'], name='sd_policy_version'), models.CheckConstraint(condition=Q(version__gte=1, response_minutes__gte=1, resolution_minutes__gte=F('response_minutes'), warning_percent__gte=1, warning_percent__lte=99, escalation_minutes__gte=1, close_minute__lte=1440, open_minute__lt=F('close_minute')), name='sd_policy_values')],
            },
        ),
        migrations.CreateModel(
            name='Ticket',
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ('tenant', models.ForeignKey('identity.tenant', on_delete=models.PROTECT)),
                ('key', models.UUIDField()),
                ('fingerprint', models.CharField(max_length=64)),
                ('policy', models.ForeignKey("supportdesk.policy", on_delete=models.PROTECT)),
                ('requester', models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='+')),
                ('assignee', models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT, related_name='+')),
                ('category', models.CharField(max_length=16, choices=CATEGORIES)),
                ('priority', models.CharField(max_length=2, choices=PRIORITIES)),
                ('title', models.CharField(max_length=160)),
                ('description', models.TextField(max_length=2000)),
                ('state', models.CharField(max_length=16, choices=STATES, default='new')),
                ('opened_at', models.DateTimeField()),
                ('responded_at', models.DateTimeField(null=True)),
                ('resolved_at', models.DateTimeField(null=True)),
                ('resolved_by', models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT, related_name='+')),
                ('validated_at', models.DateTimeField(null=True)),
                ('closed_at', models.DateTimeField(null=True)),
                ('response_due', models.DateTimeField()),
                ('resolution_due', models.DateTimeField()),
            ],
            options={
                'constraints': [models.UniqueConstraint(fields=['tenant', 'key'], name='sd_ticket_key'), models.CheckConstraint(condition=Q(response_due__gte=F('opened_at'), resolution_due__gte=F('response_due')), name='sd_ticket_due')],
                'indexes': [models.Index(fields=['tenant', 'state', 'opened_at'], name='sd_ticket_state_idx')],
            },
        ),
        migrations.CreateModel(
            name='Event',
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ('ticket', models.ForeignKey("supportdesk.ticket", on_delete=models.PROTECT, related_name='events')),
                ('actor', models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT)),
                ('kind', models.CharField(max_length=40)),
                ('note', models.CharField(max_length=500, blank=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
            ],
            options={
                'ordering': ['id'],
            },
        ),
        migrations.CreateModel(
            name='Timer',
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ('ticket', models.ForeignKey("supportdesk.ticket", on_delete=models.PROTECT, related_name='timers')),
                ('metric', models.CharField(max_length=12, choices=[('response', 'response'), ('resolution', 'resolution')])),
                ('rung', models.CharField(max_length=12, choices=[('warning', 'warning'), ('breach', 'breach'), ('escalation', 'escalation')])),
                ('due', models.DateTimeField()),
                ('handled_at', models.DateTimeField(null=True)),
                ('emitted', models.BooleanField(default=False)),
            ],
            options={
                'constraints': [models.UniqueConstraint(fields=['ticket', 'metric', 'rung'], name='sd_timer_unique')],
                'indexes': [models.Index(fields=['handled_at', 'due'], name='sd_timer_due_idx')],
            },
        ),
        migrations.CreateModel(
            name='AccessGrant',
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ('ticket', models.ForeignKey("supportdesk.ticket", on_delete=models.PROTECT, related_name='grants')),
                ('grantee', models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='+')),
                ('requester', models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='+')),
                ('approver', models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT, related_name='+')),
                ('reason', models.CharField(max_length=500)),
                ('minutes', models.PositiveSmallIntegerField()),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('approved_at', models.DateTimeField(null=True)),
                ('expires_at', models.DateTimeField(null=True)),
                ('revoked_at', models.DateTimeField(null=True)),
            ],
            options={
                'constraints': [models.CheckConstraint(condition=Q(minutes__gte=1, minutes__lte=480), name='sd_grant_duration')],
            },
        ),
        migrations.CreateModel(
            name='Failure',
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ('tenant', models.ForeignKey('identity.tenant', on_delete=models.PROTECT)),
                ('key', models.UUIDField()),
                ('fingerprint', models.CharField(max_length=64)),
                ('source', models.CharField(max_length=16, choices=[('sync', 'sync'), ('integration', 'integration')])),
                ('component', models.CharField(max_length=100)),
                ('error_code', models.CharField(max_length=64)),
                ('reported_at', models.DateTimeField()),
                ('reporter', models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)),
                ('ticket', models.ForeignKey("supportdesk.ticket", null=True, on_delete=models.PROTECT)),
            ],
            options={
                'constraints': [models.UniqueConstraint(fields=['tenant', 'key'], name='sd_failure_key')],
                'indexes': [models.Index(fields=['tenant', 'source', 'component', 'reported_at'], name='sd_failure_recent_idx')],
            },
        ),
        migrations.CreateModel(
            name='OpsEvidence',
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ('tenant', models.ForeignKey('identity.tenant', on_delete=models.PROTECT)),
                ('key', models.UUIDField()),
                ('fingerprint', models.CharField(max_length=64)),
                ('kind', models.CharField(max_length=24, choices=[(x, x) for x in ('backup', 'restore_drill', 'availability', 'patch_review', 'access_review')])),
                ('component', models.CharField(max_length=100)),
                ('result', models.CharField(max_length=8, choices=[('pass', 'pass'), ('fail', 'fail')])),
                ('evidence_ref', models.CharField(max_length=160)),
                ('observed_at', models.DateTimeField()),
                ('data_loss_minutes', models.PositiveIntegerField(null=True)),
                ('recovery_minutes', models.PositiveIntegerField(null=True)),
                ('maker', models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='+')),
                ('reviewer', models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT, related_name='+')),
                ('reviewed_at', models.DateTimeField(null=True)),
                ('accepted', models.BooleanField(null=True)),
                ('review_note', models.CharField(max_length=500, blank=True)),
            ],
            options={
                'constraints': [models.UniqueConstraint(fields=['tenant', 'key'], name='sd_ops_key')],
            },
        ),
    ]
