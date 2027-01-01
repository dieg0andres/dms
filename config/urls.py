from django.contrib import admin
from django.urls import include, path
from django.views.generic import RedirectView

from main import bulk_views, case_views, closure_views, demand_views, lawyer_views, mail_views, views

provider_redirect = RedirectView.as_view(
    pattern_name="provider_list", query_string=True, http_method_names=["get", "head"],
)
company_redirect = RedirectView.as_view(
    pattern_name="insurance_company_list", query_string=True, http_method_names=["get", "head"],
)
lawyer_redirect = RedirectView.as_view(
    pattern_name="lawyer_list", query_string=True, http_method_names=["get", "head"],
)

urlpatterns = [
    path("", views.dashboard, name="home"),
    path("certified-mail", mail_views.directory, name="certified_mail"),
    path("", include("main.scan_urls")),
    path("cases/<int:pk>/mailing/", mail_views.case_mailing, name="case_mailing"),
    path("document-templates/", demand_views.document_templates, name="document_templates"),
    path("document-templates/<int:pk>/download/", demand_views.template_file, name="template_download"),
    path("document-templates/<int:pk>/sample/", demand_views.template_file, {"sample": True}, name="template_sample"),
    path("document-templates/<int:pk>/activate/", demand_views.activate, name="template_activate"),
    path("cases/<int:pk>/letters/generate/", demand_views.generate, name="demand_generate"),
    path("cases/<int:pk>/letters/<int:letter_id>/", demand_views.letter_file, name="demand_download"),
    path("cases/<int:pk>/letters/<int:letter_id>/pdf/", demand_views.letter_file, {"pdf": True}, name="demand_pdf"),
    path("cases/<int:pk>/letters/<int:letter_id>/delete/", demand_views.letter_delete, name="demand_delete"),
    path("cases", case_views.case_list, name="case_list"),
    path("cases/", RedirectView.as_view(pattern_name="case_list", http_method_names=["get", "head"])),
    path("cases/add/", case_views.case_form, name="case_add"),
    path("cases/add/check-duplicates/", case_views.case_duplicate_check, name="case_duplicate_check"),
    path("cases/<int:pk>/", case_views.case_detail, name="case_detail"),
    path("cases/<int:pk>/edit/", case_views.case_form, name="case_edit"),
    path("cases/<int:pk>/reopen/", case_views.case_reopen, name="case_reopen"),
    path("cases/<int:pk>/recommend/", case_views.case_recommend, name="case_recommend"),
    path("cases/<int:pk>/correspondence/<int:entry_id>/response/", case_views.case_response, name="case_response"),
    path("cases/<int:pk>/correspondence/", case_views.case_correspondence, name="case_correspondence"),
    path("cases/recommendations/", bulk_views.bulk_recommendations, name="bulk_recommendations"),
    path("cases/payment-cases/", case_views.payment_cases, name="payment_cases"),
    path("cases/<int:pk>/correspondence/<int:entry_id>/payment/", case_views.case_correspondence,
         {"payment": True}, name="change_payment"),
    path("cases/<int:pk>/correspondence/<int:entry_id>/attachments/", case_views.case_correspondence,
         name="correspondence_attachments"),
    path("cases/<int:pk>/documents/<int:document_id>/", case_views.case_document, name="case_document"),
    path("cases/<int:pk>/documents/<int:document_id>/print/<str:revision>/", case_views.case_document,
         name="case_document_print"),
    path("cases/<int:pk>/documents/<int:document_id>/delete/", case_views.case_document_delete,
         name="case_document_delete"),
    path("case-closure-reasons", closure_views.reasons, name="closure_reasons"),
    path("case-closure-reasons/<int:pk>/edit/", closure_views.reasons, name="closure_reason_edit"),
    path("case-closure-reasons/<int:pk>/remove/", closure_views.remove_reason, name="closure_reason_remove"),
    path("case-closure-reasons/<int:pk>/restore/", closure_views.restore_reason, name="closure_reason_restore"),
    path("medical-service-providers", views.provider_list, name="provider_list"),
    path("medical-service-providers/", provider_redirect),
    path("providers/add/", views.provider_form, name="provider_add"),
    path("providers/<int:pk>/edit/", views.provider_form, name="provider_edit"),
    path("providers/<int:pk>/status/", views.directory_status, {"directory": "provider"}, name="provider_status"),
    path("providers/<int:pk>/delete/", views.provider_delete, name="provider_delete"),
    path("insurance-companies", views.insurance_company_list, name="insurance_company_list"),
    path("insurance-companies/", company_redirect),
    path("insurance-companies/add/", views.insurance_company_form, name="insurance_company_add"),
    path("insurance-companies/<int:pk>/edit/", views.insurance_company_form, name="insurance_company_edit"),
    path("insurance-companies/<int:pk>/status/", views.directory_status,
         {"directory": "insurance_company"}, name="insurance_company_status"),
    path("insurance-companies/<int:pk>/delete/", views.insurance_company_delete, name="insurance_company_delete"),
    path("lawyers", lawyer_views.lawyer_list, name="lawyer_list"),
    path("lawyers/", lawyer_redirect),
    path("lawyers/add/", lawyer_views.lawyer_form, name="lawyer_add"),
    path("lawyers/<int:pk>/edit/", lawyer_views.lawyer_form, name="lawyer_edit"),
    path("lawyers/<int:pk>/status/", views.directory_status, {"directory": "lawyer"}, name="lawyer_status"),
    path("lawyers/<int:pk>/delete/", lawyer_views.lawyer_delete, name="lawyer_delete"),
    path("admin/", admin.site.urls),
]
