from django.urls import path
from rest_framework.routers import DefaultRouter

from .subledger_views import Ageing, Credit, Drafts, Parties, Reconcile
from .views import Accounts, Periods, Intents, Journals


router = DefaultRouter()
router.register("accounts", Accounts, basename="finance-account")
router.register("periods", Periods, basename="finance-period")
router.register("intents", Intents, basename="finance-intent")
router.register("journals", Journals, basename="finance-journal")
urlpatterns = router.urls + [
    path("parties/", Parties.as_view(), name="finance-parties"),
    path("subledger/drafts/", Drafts.as_view(), name="finance-subledger-drafts"),
    path("parties/<int:pk>/credit/", Credit.as_view(), name="finance-credit"),
    path("ageing/", Ageing.as_view(), name="finance-ageing"),
    path("reconcile/", Reconcile.as_view(), name="finance-reconcile"),
]
