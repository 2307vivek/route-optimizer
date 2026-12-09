from __future__ import annotations

from django.urls import path

from routing import views

app_name = "routing"

urlpatterns = [
    path("", views.demo, name="demo"),
    path("health", views.HealthView.as_view(), name="health-alias"),
    path("api/v1/plan/", views.PlanView.as_view(), name="plan"),
    path("api/v1/routes/<uuid:route_id>/", views.RouteDetailView.as_view(), name="route-detail"),
    path("api/v1/routes/<uuid:route_id>/map", views.route_map, name="route-map"),
    path("api/v1/health/", views.HealthView.as_view(), name="health"),
]
