from django.contrib import admin
from django.urls import include, path

from routing.views import healthz_view, index_view

urlpatterns = [
    path("", index_view, name="index"),
    path("healthz/", healthz_view, name="healthz"),
    path("admin/", admin.site.urls),
    path("api/", include("routing.urls")),
]
