from django.urls import path

from . import claims, serializers as inputs, services, views


urlpatterns = [
    path("entity-access/", views.EntityGrants.as_view(), name="marketing-entity-access"),
    path("campaigns/", views.Campaigns.as_view(), name="marketing-campaigns"),
    path("campaigns/<int:pk>/access/", views.ProjectGrants.as_view(), name="marketing-project-access"),
    path("campaigns/<int:pk>/approve/", views.Write.as_view(action=services.approve_campaign),
         name="marketing-campaign-approve"),
    path("campaigns/<int:pk>/records/", views.Records.as_view(), name="marketing-records"),
    path("records/<int:pk>/approve/", views.Write.as_view(action=services.approve_record),
         name="marketing-record-approve"),
    path("campaigns/<int:pk>/uploads/", views.Uploads.as_view(), name="marketing-uploads"),
    path("uploads/<int:pk>/download/", views.Download.as_view(), name="marketing-download"),
    path("mappings/", views.Mappings.as_view(), name="marketing-mappings"),
    path("mappings/<int:pk>/approve/", views.Write.as_view(action=claims.approve_mapping),
         name="marketing-mapping-approve"),
    path("campaigns/<int:pk>/claims/", views.Claims.as_view(), name="marketing-claims"),
    path("claims/<int:pk>/cancel/", views.Write.as_view(action=claims.cancel_claim, input_class=inputs.ReasonInput),
         name="marketing-claim-cancel"),
    path("claims/<int:pk>/post/", views.PostClaim.as_view(), name="marketing-claim-post"),
    path("campaigns/<int:pk>/ageing/", views.Ageing.as_view(), name="marketing-ageing"),
    path("campaigns/<int:pk>/metrics/", views.Metrics.as_view(), name="marketing-metrics"),
    path("campaigns/<int:pk>/assets/", views.Assets.as_view(), name="marketing-assets"),
    path("assets/<int:pk>/custody/", views.Custody.as_view(), name="marketing-custody"),
]
