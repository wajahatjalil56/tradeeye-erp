from django.urls import path

from . import advanced, services, views


urlpatterns = [
    path("bom/", views.Manufacturing.as_view(action=services.create_bom, serializer_class=views.BillOfMaterials)),
    path("approve-bom/<int:pk>/", views.Manufacturing.as_view(action=services.approve_bom)),
    path("mrp/", views.Manufacturing.as_view(action=advanced.mrp, serializer_class=views.MaterialPlan)),
    path("run/", views.Manufacturing.as_view(action=services.create_run, serializer_class=views.ProductionRun)),
    path("issue/<int:pk>/", views.Manufacturing.as_view(action=services.issue, serializer_class=views.Issue)),
    path("finish/<int:pk>/", views.Manufacturing.as_view(action=services.finish, serializer_class=views.Finish)),
    path("release/<int:pk>/", views.Manufacturing.as_view(action=services.release, serializer_class=views.QualityRelease)),
    path("trace/<int:pk>/", views.Trace.as_view()),
    path("charge/<int:pk>/", views.Manufacturing.as_view(action=advanced.charge, serializer_class=views.Charge)),
    path("recall/", views.Manufacturing.as_view(action=advanced.recall, serializer_class=views.RecallInput)),
    path("recall/<int:pk>/", views.RecallReport.as_view()),
]
