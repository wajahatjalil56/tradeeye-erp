from rest_framework.routers import DefaultRouter

from .views import Attendances, Employees, Leaves, Payrolls, Salaries


router = DefaultRouter()
router.register("employees", Employees, basename="hr-employee")
router.register("attendance", Attendances, basename="hr-attendance")
router.register("leaves", Leaves, basename="hr-leave")
router.register("salaries", Salaries, basename="hr-salary")
router.register("payroll", Payrolls, basename="hr-payroll")
urlpatterns = router.urls
