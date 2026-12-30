from django import forms
from django.contrib import admin
from django.contrib.auth.admin import GroupAdmin, UserAdmin
from django.contrib.auth.models import Group, Permission, User
from django.db import models
from django.urls import reverse
from django.utils.html import format_html, format_html_join

from config.admin import local_admin_preview

from .forms import BaseCompanyNameFormSet, CaseForm
from .models import (
    Case, CaseDocument, DemandLetter, DemandTemplate, InsuranceCompany,
    InsuranceCompanyName, MedicalServiceProvider,
)


class LocalPreviewMixin:
    def has_module_permission(self, request):
        return local_admin_preview(request) or super().has_module_permission(request)

    def has_view_permission(self, request, obj=None):
        return local_admin_preview(request) or super().has_view_permission(request, obj)


# Reuse Django's auth screens. Viewing settings does not require a local user.
admin.site.unregister([User, Group])


@admin.register(User)
class DMSUserAdmin(LocalPreviewMixin, UserAdmin):
    def get_fieldsets(self, request, obj=None):
        if local_admin_preview(request):
            return [
                (None, {"fields": ("username", "first_name", "last_name", "email")}),
                ("Permissions", {"fields": (
                    "is_active", "is_staff", "is_superuser", "groups", "user_permissions",
                )}),
            ]
        return super().get_fieldsets(request, obj)


@admin.register(Group)
class DMSGroupAdmin(LocalPreviewMixin, GroupAdmin):
    pass


@admin.register(Permission)
class PermissionAdmin(LocalPreviewMixin, admin.ModelAdmin):
    list_display = ("name", "content_type", "codename")
    list_filter = ("content_type",)
    search_fields = ("name", "codename")
    list_select_related = ("content_type",)


class LocalEditMixin(LocalPreviewMixin):
    def has_add_permission(self, request, *args, **kwargs):
        return local_admin_preview(request) or super().has_add_permission(request, *args, **kwargs)

    def has_change_permission(self, request, obj=None):
        return local_admin_preview(request) or super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return local_admin_preview(request) or super().has_delete_permission(request, obj)


class DirectoryAdmin(LocalEditMixin, admin.ModelAdmin):
    formfield_overrides = {
        models.TextField: {"widget": forms.Textarea(attrs={"rows": 3, "cols": 40})},
    }

    # Django's LogEntry requires an actual user. Keep normal staff history intact.
    def log_addition(self, request, obj, message):
        if request.user.is_authenticated:
            return super().log_addition(request, obj, message)

    def log_change(self, request, obj, message):
        if request.user.is_authenticated:
            return super().log_change(request, obj, message)

    def log_deletions(self, request, queryset):
        if request.user.is_authenticated:
            return super().log_deletions(request, queryset)
        return []


@admin.register(Case)
class CaseAdmin(DirectoryAdmin):
    form = CaseForm
    list_display = ("case_number", "patient_name", "provider", "insurance_company", "balance", "created_at")
    list_select_related = ("provider", "insurance_company")
    search_fields = ("case_number",)
    search_help_text = "Search by case number."
    readonly_fields = ("case_number", "created_at", "updated_at", "balance", "psd_generated_date")
    fieldsets = (
        (None, {"fields": ("case_number", "created_at", "updated_at", "provider", "insurance_company",
                           "claim_number", "date_of_loss")}),
        ("Patient", {"fields": ("patient_first_name", "patient_last_name", "patient_middle_name")}),
        ("Policyholder", {"fields": ("policyholder_is_patient", "policyholder_first_name",
                                     "policyholder_last_name", "policyholder_middle_name")}),
        ("Service and payment", {"fields": ("service_start", "service_end", "provider_charge",
                                            "amount_paid", "balance")}),
        ("Pre-suit demand", {"fields": ("tracking_number", "psd_generated_date", "psd_sent_date")}),
    )

    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related(
            models.Prefetch("insurance_company__names", queryset=InsuranceCompanyName.objects.filter(is_primary=True))
        )

    @admin.display(description="Balance")
    def balance(self, obj):
        if obj.provider_charge is None or obj.amount_paid is None:
            return None
        return f"${obj.balance:,.2f}"


@admin.register(CaseDocument)
class CaseDocumentAdmin(admin.ModelAdmin):
    """Read-only index. Use the case form for validated uploads and replacements."""

    list_display = ("case", "kind", "filename", "size", "uploaded_at", "download")
    readonly_fields = (*list_display, "content_type")
    fields = readonly_fields
    ordering = ("-uploaded_at",)

    def get_queryset(self, request):
        return super().get_queryset(request).select_related("case")

    @admin.display(description="File")
    def download(self, obj):
        url = reverse("case_document", args=[obj.case_id, obj.pk])
        return format_html('<a href="{}">Download</a>', url)

    def has_module_permission(self, request):
        return self.has_view_permission(request)

    def has_view_permission(self, request, obj=None):
        return local_admin_preview(request) or (
            super().has_view_permission(request, obj)
            and (request.user.has_perm("main.view_case") or request.user.has_perm("main.change_case"))
        )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        # The admin checks child permissions while confirming a parent case deletion.
        return request.resolver_match.url_name in {"main_case_delete", "main_case_changelist"} and (
            local_admin_preview(request) or request.user.has_perm("main.delete_case")
        )

    def lookup_allowed(self, lookup, value, request=None):
        if lookup.split("__", 1)[0] == "file":
            return False
        return super().lookup_allowed(lookup, value, request)


@admin.register(MedicalServiceProvider)
class MedicalServiceProviderAdmin(DirectoryAdmin):
    list_display = ("name", "address", "contact", "masked_tax_id", "created_at")
    search_fields = ("name", "address", "contact_name", "phone", "email")
    search_help_text = "Search by provider, address, contact name, phone or email."
    readonly_fields = ("masked_tax_id", "created_at", "updated_at")

    @admin.display(description="Contact", ordering="contact_name", empty_value="—")
    def contact(self, provider):
        details = (provider.contact_name, provider.phone, provider.email)
        return format_html_join("", "<div>{}</div>", ((value,) for value in details if value)) or None

    @admin.display(description="Tax ID")
    def masked_tax_id(self, provider):
        return provider.masked_tax_id

    def get_fields(self, request, obj=None):
        can_edit = obj is None or self.has_change_permission(request, obj)
        fields = [
            "name", "address", "tax_id" if can_edit else "masked_tax_id",
            "contact_name", "phone", "email",
        ]
        if obj is not None:
            fields.extend(["created_at", "updated_at"])
        return fields

    def lookup_allowed(self, lookup, value, request=None):
        # Arbitrary URL filters could let a viewer guess a masked ID digit by digit.
        if lookup.split("__", 1)[0] == "tax_id":
            return False
        return super().lookup_allowed(lookup, value, request)


class CompanyNameInline(LocalEditMixin, admin.TabularInline):
    model = InsuranceCompanyName
    formset = BaseCompanyNameFormSet
    fields = ("name", "is_primary")
    min_num = 1
    extra = 0

    class Media:
        js = ("main/admin_company_names.js",)

    def has_add_permission(self, request, obj):
        # On edit, validate new names against the existing names in this inline.
        return super().has_add_permission(request, obj) and (
            obj is None or self.has_view_or_change_permission(request, obj)
        )

    def get_formset(self, request, obj=None, **kwargs):
        return super().get_formset(request, obj, validate_min=True, **kwargs)


@admin.register(InsuranceCompany)
class InsuranceCompanyAdmin(DirectoryAdmin):
    list_display = ("primary_name", "address", "contact", "created_at")
    search_fields = ("names__name", "address", "contact_name", "phone")
    search_help_text = "Search by any company name, address, contact name or phone."
    inlines = (CompanyNameInline,)

    def get_readonly_fields(self, request, obj=None):
        return ("created_at", "updated_at") if obj else ()

    def has_add_permission(self, request):
        # Creating a company also requires creating its first name.
        return super().has_add_permission(request) and (
            local_admin_preview(request) or request.user.has_perm("main.add_insurancecompanyname")
        )

    def get_queryset(self, request):
        companies = super().get_queryset(request)
        # Avoid caching old labels when saving changes to the names.
        return companies.prefetch_related("names") if request.method == "GET" else companies

    @admin.display(description="Primary name")
    def primary_name(self, company):
        return str(company)

    @admin.display(description="Contact", ordering="contact_name", empty_value="—")
    def contact(self, company):
        details = (company.contact_name, company.phone)
        return format_html_join("", "<div>{}</div>", ((value,) for value in details if value)) or None


@admin.register(InsuranceCompanyName)
class InsuranceCompanyNameAdmin(LocalPreviewMixin, admin.ModelAdmin):
    """Manage names through their company so the last name cannot be removed."""

    list_display = ("name", "company", "is_primary")
    search_fields = ("name",)
    ordering = ("name",)

    def get_queryset(self, request):
        return super().get_queryset(request).select_related("company").prefetch_related("company__names")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        # Django checks this permission for each name in a company deletion.
        view = getattr(request.resolver_match, "url_name", None)
        if view not in {"main_insurancecompany_delete", "main_insurancecompany_changelist"}:
            return False
        return local_admin_preview(request) or super().has_delete_permission(request, obj)


class DemandArchiveAdmin(LocalPreviewMixin, admin.ModelAdmin):
    # Master changes and letter creation go through the validated dashboard workflow.
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(DemandTemplate)
class DemandTemplateAdmin(DemandArchiveAdmin):
    list_display = ("id", "filename", "active", "uploaded_at", "activated_at", "download")
    readonly_fields = (*list_display, "size", "sha256")
    fields = readonly_fields

    @admin.display(description="Master")
    def download(self, obj):
        return format_html('<a href="{}">Download</a>', reverse("template_download", args=[obj.pk]))


@admin.register(DemandLetter)
class DemandLetterAdmin(DemandArchiveAdmin):
    list_display = ("case", "template", "generated_at", "download")
    list_select_related = ("case", "template")
    readonly_fields = (*list_display, "size", "sha256")
    fields = readonly_fields

    @admin.display(description="Letter")
    def download(self, obj):
        url = reverse("demand_download", args=[obj.case_id, obj.pk])
        return format_html('<a href="{}">Download</a>', url)
