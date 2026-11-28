from django.urls import path
from rest_framework.routers import DefaultRouter

from . import advanced_views
from .views import Attendances, Employees, Leaves, Payrolls, Salaries


router = DefaultRouter()
router.register("employees", Employees, basename="hr-employee")
router.register("attendance", Attendances, basename="hr-attendance")
router.register("leaves", Leaves, basename="hr-leave")
router.register("salaries", Salaries, basename="hr-salary")
router.register("payroll", Payrolls, basename="hr-payroll")
urlpatterns = [
    path("advanced/records/", advanced_views.Records.as_view(), name="hr-advanced-records"),
    path("advanced/records/<int:pk>/approve/", advanced_views.Approve.as_view(), name="hr-advanced-approve"),
    path("advanced/kpis/", advanced_views.KPIs.as_view(), name="hr-advanced-kpis"),
    path("advanced/statutory/estimate/", advanced_views.Estimate.as_view(), name="hr-statutory-estimate"),
    path("employees/<int:pk>/leave-balance/", advanced_views.LeaveBalance.as_view(), name="hr-leave-balance"),
    path("bank/", advanced_views.Batches.as_view(), name="hr-bank-prepare"),
    path("bank/<int:pk>/review/", advanced_views.Review.as_view(), name="hr-bank-review"),
    path("bank/<int:pk>/export/", advanced_views.BankExport.as_view(), name="hr-bank-export"),
    path("bank/<int:pk>/evidence/", advanced_views.BankEvidence.as_view(), name="hr-bank-evidence"),
    path("payroll/control-reconcile/", advanced_views.ControlReconcile.as_view(), name="hr-control-reconcile"),
    path("bank/<int:pk>/settle/", advanced_views.Settle.as_view(), name="hr-bank-settle"),
    path("payroll/<int:pk>/reconcile/", advanced_views.Reconcile.as_view(), name="hr-payroll-reconcile"),
] + router.urls
