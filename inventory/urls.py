from rest_framework.routers import DefaultRouter

from .views import BatchView, LocationBalanceView, LocationView, MovementView, WarehouseBalanceView, WarehouseView


router = DefaultRouter()
router.register("warehouses", WarehouseView, basename="inventory-warehouse")
router.register("locations", LocationView, basename="inventory-location")
router.register("batches", BatchView, basename="inventory-batch")
router.register("movements", MovementView, basename="inventory-movement")
router.register("balances", WarehouseBalanceView, basename="inventory-balance")
router.register("location-balances", LocationBalanceView, basename="inventory-location-balance")
urlpatterns = router.urls
