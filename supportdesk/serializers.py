from datetime import date
from rest_framework import serializers as s
from django.utils import timezone
from .models import PRIORITIES, CATEGORIES, OpsEvidence

class PolicyInput(s.Serializer):
    priority = s.ChoiceField(choices=PRIORITIES)
    response_minutes = s.IntegerField(min_value=1,max_value=43200)
    resolution_minutes = s.IntegerField(min_value=1,max_value=43200)
    warning_percent = s.IntegerField(min_value=1,max_value=99,default=75)
    escalation_minutes = s.IntegerField(min_value=1,max_value=10080,default=60)
    weekdays = s.ListField(child=s.IntegerField(min_value=0,max_value=6),allow_empty=False,max_length=7)
    open_minute = s.IntegerField(min_value=0,max_value=1439)
    close_minute = s.IntegerField(min_value=1,max_value=1440)
    holidays = s.ListField(child=s.DateField(),max_length=366,default=list)
    def validate(self, data):
        if data["response_minutes"] > data["resolution_minutes"]:
            raise s.ValidationError("Response target must not exceed resolution target")
        if data["open_minute"] >= data["close_minute"]:
            raise s.ValidationError("Closing time must be after opening time")
        data["weekdays"] = sorted(set(data["weekdays"]))
        data["holidays"] = sorted({d.isoformat() for d in data["holidays"]})
        return data

class TicketInput(s.Serializer):
    key = s.UUIDField()
    category = s.ChoiceField(choices=CATEGORIES)
    priority = s.ChoiceField(choices=PRIORITIES)
    title = s.CharField(max_length=160)
    description = s.CharField(max_length=2000)

class TransitionInput(s.Serializer):
    action = s.ChoiceField(choices=["triage","start","resolve","validate","close"])
    note = s.CharField(max_length=500)
    assignee = s.IntegerField(min_value=1,required=False)

class GrantInput(s.Serializer):
    grantee = s.IntegerField(min_value=1)
    reason = s.CharField(max_length=500)
    minutes = s.IntegerField(min_value=1,max_value=480)

class DecisionInput(s.Serializer):
    action = s.ChoiceField(choices=["approve","revoke"])

class FailureInput(s.Serializer):
    key = s.UUIDField()
    source = s.ChoiceField(choices=["sync","integration"])
    component = s.RegexField(regex=r"^[a-zA-Z0-9_.:-]+$",max_length=100)
    error_code = s.RegexField(regex=r"^[a-zA-Z0-9_.:-]+$",max_length=64)

class EvidenceInput(s.Serializer):
    key = s.UUIDField()
    kind = s.ChoiceField(choices=OpsEvidence._meta.get_field("kind").choices)
    component = s.RegexField(regex=r"^[a-zA-Z0-9_.:-]+$",max_length=100)
    result = s.ChoiceField(choices=["pass","fail"])
    evidence_ref = s.RegexField(regex=r"^[a-zA-Z0-9_.:/-]+$",max_length=160)
    observed_at = s.DateTimeField()
    data_loss_minutes = s.IntegerField(min_value=0,max_value=525600,required=False)
    recovery_minutes = s.IntegerField(min_value=0,max_value=525600,required=False)
    def validate(self,data):
        if data["observed_at"] > timezone.now():
            raise s.ValidationError("Future evidence time")
        durations = ("data_loss_minutes","recovery_minutes")
        if data["kind"] == "restore_drill" and data["result"] == "pass":
            if not all(k in data for k in durations):
                raise s.ValidationError("Successful restore drill requires measured RPO and RTO")
        elif data["kind"] != "restore_drill" and any(k in data for k in durations):
            raise s.ValidationError("Recovery metrics only apply to restore drills")
        return data

class ReviewInput(s.Serializer):
    accepted = s.BooleanField()
    note = s.CharField(max_length=500)

class MetricsInput(s.Serializer):
    start = s.DateTimeField()
    end = s.DateTimeField()
    def validate(self,data):
        delta = data["end"]-data["start"]
        if delta.total_seconds() <= 0 or delta.days > 366:
            raise s.ValidationError("Use a positive reporting range of at most 366 days")
        return data

class PageInput(s.Serializer):
    after = s.IntegerField(min_value=0,default=0)
    limit = s.IntegerField(min_value=1,max_value=200,default=50)
