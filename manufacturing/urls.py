from django.urls import path

from . import services, views


urlpatterns = [
    path("bom/", views.Manufacturing.as_view(action=services.create_bom, serializer_class=views.BillOfMaterials)),
    path("approve-bom/<int:pk>/", views.Manufacturing.as_view(action=services.approve_bom)),
    path("mrp/", views.Manufacturing.as_view(action=services.plan, serializer_class=views.MaterialPlan)),
    path("run/", views.Manufacturing.as_view(action=services.create_run, serializer_class=views.ProductionRun)),
    path("issue/<int:pk>/", views.Manufacturing.as_view(action=services.issue, serializer_class=views.Issue)),
    path("finish/<int:pk>/", views.Manufacturing.as_view(action=services.finish, serializer_class=views.Finish)),
    path("release/<int:pk>/", views.Manufacturing.as_view(action=services.release, serializer_class=views.QualityRelease)),
    path("trace/<int:pk>/", views.Trace.as_view()),
]
