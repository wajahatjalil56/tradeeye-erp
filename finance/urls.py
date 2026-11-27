from rest_framework.routers import DefaultRouter

from .views import Accounts, Periods, Intents, Journals


router = DefaultRouter()
router.register("accounts", Accounts, basename="finance-account")
router.register("periods", Periods, basename="finance-period")
router.register("intents", Intents, basename="finance-intent")
router.register("journals", Journals, basename="finance-journal")
urlpatterns = router.urls
