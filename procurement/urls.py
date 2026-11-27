from rest_framework.routers import DefaultRouter

from .views import GoodsReceiptView, PurchaseOrderView


router = DefaultRouter()
router.register("orders", PurchaseOrderView, basename="procurement-order")
router.register("receipts", GoodsReceiptView, basename="procurement-receipt")
urlpatterns = router.urls
