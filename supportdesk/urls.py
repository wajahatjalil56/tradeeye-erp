from django.urls import path
from . import views as v

urlpatterns = [
    path("policies/",v.Policies.as_view()),
    path("tickets/",v.Tickets.as_view()),
    path("tickets/<int:pk>/",v.TicketDetail.as_view()),
    path("tickets/<int:pk>/events/",v.Timeline.as_view()),
    path("tickets/<int:pk>/grants/",v.Grants.as_view()),
    path("grants/<int:pk>/decision/",v.GrantDecision.as_view()),
    path("failures/",v.Failures.as_view()),
    path("ops-evidence/",v.Evidence.as_view()),
    path("ops-evidence/<int:pk>/review/",v.EvidenceReview.as_view()),
    path("metrics/",v.Metrics.as_view()),
]
