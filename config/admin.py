from django.conf import settings
from django.contrib.admin import AdminSite
from django.contrib.admin.apps import AdminConfig
from django.http.request import split_domain_port


class DMSAdminConfig(AdminConfig):
    default_site = "config.admin.DMSAdminSite"


def local_preview(request):
    """Allow the account-free admin preview only on the development machine."""
    return (
        settings.DEBUG
        and request.META.get("REMOTE_ADDR") in {"127.0.0.1", "::1"}
        and split_domain_port(request.get_host())[0] in {"localhost", "127.0.0.1", "[::1]"}
    )


def local_admin_preview(request):
    return local_preview(request) and request.user.is_anonymous


class DMSAdminSite(AdminSite):
    site_header = "DMS administration"
    site_title = "DMS admin"
    index_title = "Administration"
    enable_nav_sidebar = False

    def has_permission(self, request):
        if not local_admin_preview(request):
            return super().has_permission(request)
        view = request.resolver_match.url_name or ""
        return view in {"index", "app_list", "jsi18n"} or view.startswith(
            (
                "main_medicalserviceprovider_", "main_medicalserviceprovidercontact_",
                "main_insurancecompany_", "main_insurancecompanyname_", "main_insurancecompanypersonalcontact_",
                "main_case_", "main_casedocument_", "main_casehistory_", "main_closurereason_", "main_correspondence_",
                "main_demandtemplate_", "main_demandletter_", "auth_",
                "main_lawyer_", "main_certifiedmail_", "main_paymentrevision_", "main_paymentallocation_", "main_mailingrecord_",
            )
        )
