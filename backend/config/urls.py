from django.urls import include, path
from drf_spectacular.views import SpectacularAPIView
from rest_framework.routers import SimpleRouter

from monitor import api, serializers

router = SimpleRouter(trailing_slash=False)
router.register("clients", api.ClientView, basename="client")
router.register("releases", api.TopicsView, basename="release")
router.register("bindings", api.BindingsView, basename="binding")
router.register("trackers", api.TrackersView, basename="tracker")
router.register("jobs", api.JobsView, basename="job")
router.register("updates", api.JobsView, basename="update")

urls = [
    path("auth/me", api.session),
    path("auth/login", api.sign_in),
    path("auth/logout", api.sign_out),
    path("dashboard", api.dashboard),
    path("health/live", api.live),
    path("health/ready", api.ready),
    path("clients/<uuid:client_id>/test", api.test_client),
    path("releases/<uuid:topic_id>/bindings", api.topic_bindings),
    path("bindings/<uuid:binding_id>/<str:action>", api.binding_action),
    path("jobs/<uuid:job_id>/<str:action>", api.job_action),
    path("updates/<uuid:job_id>/<str:action>", api.job_action),
    path("checks", api.check_all),
    path("tracker-kinds", api.tracker_kinds),
    path("trackers/<str:key>/test", api.test_tracker),
    path("trackers/<str:key>/icon", api.tracker_icon),
    path("imports/preview", api.import_preview),
    path("imports/commit", api.import_commit),
    path("sources/prowlarr/indexers", api.indexers),
    path("sources/prowlarr/test", api.test_prowlarr),
    path("sources/prowlarr", api.SetupView.as_view(serializer_class=serializers.ProwlarrSerializer)),
    path("settings", api.SetupView.as_view(serializer_class=serializers.SettingsSerializer)),
    path("notifications/telegram", api.SetupView.as_view(serializer_class=serializers.TelegramSerializer)),
    path("notifications/telegram/test", api.test_telegram),
    path("logs", api.EventList.as_view()),
    path("logs/export", api.export_logs),
    path("schema", SpectacularAPIView.as_view()),
    path("", include(router.urls)),
]

urlpatterns = [path("api/v1/", include(urls))]
