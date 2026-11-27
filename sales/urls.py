from rest_framework.routers import DefaultRouter

from .views import BeatView, OrderView, SchemeView, VisitView


router = DefaultRouter()
for prefix, view in [
    ("schemes", SchemeView),
    ("beats", BeatView),
    ("visits", VisitView),
    ("orders", OrderView),
]:
    router.register(prefix, view, basename=prefix)

urlpatterns = router.urls
