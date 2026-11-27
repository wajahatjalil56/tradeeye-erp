from rest_framework.routers import DefaultRouter

from .views import (
    BatchView, HoldView, LocationAvailabilityView, LocationBalanceView, LocationView,
    MovementView, WarehouseAvailabilityView, WarehouseBalanceView, WarehouseView,
)


router = DefaultRouter()
router.register("warehouses", WarehouseView, basename="inventory-warehouse")
router.register("locations", LocationView, basename="inventory-location")
router.register("batches", BatchView, basename="inventory-batch")
router.register("movements", MovementView, basename="inventory-movement")
router.register("balances", WarehouseBalanceView, basename="inventory-balance")
router.register("location-balances", LocationBalanceView, basename="inventory-location-balance")
router.register("holds", HoldView, basename="inventory-hold")
router.register("availability", WarehouseAvailabilityView, basename="inventory-availability")
router.register("location-availability", LocationAvailabilityView, basename="inventory-location-availability")
urlpatterns = router.urls
