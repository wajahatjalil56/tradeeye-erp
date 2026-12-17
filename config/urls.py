from django.contrib import admin
from django.urls import include, path
from django.views.generic import TemplateView
from drf_spectacular.views import SpectacularAPIView
from rest_framework.permissions import IsAuthenticated

from core.views import HealthView
from identity.views import LoginView, LogoutView, MembersView, MeView, RoleView


urlpatterns = [
    path(
        "dashboard/orders/<int:order_id>/",
        TemplateView.as_view(template_name="core/order_dashboard.html"),
        name="order-dashboard",
    ),
    path("api/v1/marketing/", include("marketing.urls")),
    path("api/v1/supportdesk/", include("supportdesk.urls")),
    path("api/v1/intelligence/", include("intelligence.urls")),
    path("api/v1/manufacturing/", include("manufacturing.urls")),
    path("api/v1/hr/", include("hr.urls")),
    path("api/v1/warehouse/", include("warehouse.api")),
    path("api/v1/dispatch/", include("fulfillment.urls")),
    path("api/v1/procurement/", include("procurement.urls")),
    path("api/v1/inventory/", include("inventory.urls")),
    path("api/v1/finance/", include("finance.urls")),
    path("api/v1/sales/", include("sales.urls")),
    path("api/v1/master/", include("masterdata.urls")),
    path("admin/", admin.site.urls),
    path("api/v1/health/", HealthView.as_view(), name="health"),
    path(
        "api/v1/schema/",
        SpectacularAPIView.as_view(permission_classes=[IsAuthenticated]),
        name="schema",
    ),
    path("api/v1/auth/login/", LoginView.as_view(), name="login"),
    path("api/v1/auth/logout/", LogoutView.as_view(), name="logout"),
    path("api/v1/auth/me/", MeView.as_view(), name="me"),
    path("api/v1/members/", MembersView.as_view(), name="members"),
    path("api/v1/roles/", RoleView.as_view(), name="roles"),
]
