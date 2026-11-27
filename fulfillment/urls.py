from django.urls import path
from rest_framework.routers import DefaultRouter

from .views import DispatchView, OrderFulfillmentView, PickView


router = DefaultRouter()
router.register("picks", PickView, basename="fulfillment-pick")
router.register("dispatches", DispatchView, basename="fulfillment-dispatch")
urlpatterns = [
    path("orders/<int:order_id>/fulfillment/", OrderFulfillmentView.as_view(), name="fulfillment-order"),
    *router.urls,
]
