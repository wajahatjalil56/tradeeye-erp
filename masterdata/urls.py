from rest_framework.routers import SimpleRouter

from . import views


router = SimpleRouter()
router.register("categories", views.CategoryView, basename="category")
router.register("brands", views.BrandView, basename="brand")
router.register("units", views.UnitView, basename="unit")
router.register("territories", views.TerritoryView, basename="territory")
router.register("distributors", views.DistributorView, basename="distributor")
router.register("customers", views.CustomerView, basename="customer")
router.register("suppliers", views.SupplierView, basename="supplier")
router.register("warehouses", views.WarehouseView, basename="warehouse")
router.register("products", views.ProductView, basename="product")
router.register("outlets", views.OutletView, basename="outlet")
router.register("pricelists", views.PriceListView, basename="pricelist")
router.register("pricelines", views.PriceLineView, basename="priceline")
urlpatterns = router.urls
