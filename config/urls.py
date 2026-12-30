from django.contrib import admin
from django.urls import path
from django.views.generic import RedirectView

from main import case_views, views

provider_redirect = RedirectView.as_view(
    pattern_name="provider_list", query_string=True, http_method_names=["get", "head"],
)
company_redirect = RedirectView.as_view(
    pattern_name="insurance_company_list", query_string=True, http_method_names=["get", "head"],
)

urlpatterns = [
    path("", views.dashboard, name="home"),
    path("cases", case_views.case_list, name="case_list"),
    path("cases/", RedirectView.as_view(pattern_name="case_list", http_method_names=["get", "head"])),
    path("cases/add/", case_views.case_form, name="case_add"),
    path("cases/<int:pk>/", case_views.case_detail, name="case_detail"),
    path("cases/<int:pk>/edit/", case_views.case_form, name="case_edit"),
    path("cases/<int:pk>/documents/<int:document_id>/", case_views.case_document, name="case_document"),
    path("medical-service-providers", views.provider_list, name="provider_list"),
    path("medical-service-providers/", provider_redirect),
    path("providers/add/", views.provider_form, name="provider_add"),
    path("providers/<int:pk>/edit/", views.provider_form, name="provider_edit"),
    path("providers/<int:pk>/delete/", views.provider_delete, name="provider_delete"),
    path("insurance-companies", views.insurance_company_list, name="insurance_company_list"),
    path("insurance-companies/", company_redirect),
    path("insurance-companies/add/", views.insurance_company_form, name="insurance_company_add"),
    path("insurance-companies/<int:pk>/edit/", views.insurance_company_form, name="insurance_company_edit"),
    path("insurance-companies/<int:pk>/delete/", views.insurance_company_delete, name="insurance_company_delete"),
    path("admin/", admin.site.urls),
]
