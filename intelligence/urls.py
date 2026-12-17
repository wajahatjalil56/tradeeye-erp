from django.urls import path
from . import views as v

urlpatterns=[
    path("registry/",v.Registry.as_view()),
    path("scopes/",v.Scopes.as_view()),
    path("dashboard/",v.Dashboard.as_view()),
    path("snapshots/refresh/",v.SnapshotRefresh.as_view()),
    path("snapshots/<int:pk>/",v.SnapshotDetail.as_view()),
    path("snapshots/<int:pk>/lineage/",v.Lineage.as_view()),
    path("snapshots/<int:pk>/reconcile/",v.Reconcile.as_view()),
    path("snapshots/<int:pk>/publish/",v.Publish.as_view()),
    path("agents/",v.AgentCatalog.as_view()),
    path("agents/run/",v.AgentRun.as_view()),
    path("export/",v.Export.as_view()),
]
