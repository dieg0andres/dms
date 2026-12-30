from django.contrib import admin
from django.urls import path

from main import views

urlpatterns = [
    path("", views.home, name="home"),
    path("providers/add/", views.provider_form, name="provider_add"),
    path("providers/<int:pk>/edit/", views.provider_form, name="provider_edit"),
    path("providers/<int:pk>/delete/", views.provider_delete, name="provider_delete"),
    path("admin/", admin.site.urls),
]
