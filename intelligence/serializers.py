from rest_framework import serializers as s
from .registry import DEFINITIONS, AGENT_CONFIG
from .models import SCOPE_CHOICES

class ScopeInput(s.Serializer):
    kind=s.ChoiceField(choices=SCOPE_CHOICES)
    scope_id=s.IntegerField(min_value=0,max_value=9223372036854775807)

class WindowInput(ScopeInput):
    start=s.DateField()
    end=s.DateField()
    published=s.BooleanField(default=False)

class RefreshInput(ScopeInput):
    code=s.ChoiceField(choices=sorted(DEFINITIONS))
    start=s.DateField()
    end=s.DateField()
    key=s.UUIDField()

class PublishInput(s.Serializer):
    reason=s.CharField(max_length=500)

class RunInput(WindowInput):
    agent=s.ChoiceField(choices=sorted(AGENT_CONFIG))
    metrics=s.ListField(child=s.ChoiceField(choices=sorted(DEFINITIONS)),min_length=1,max_length=8)
    key=s.UUIDField()
    language=s.ChoiceField(choices=["en","ur"],default="en")
