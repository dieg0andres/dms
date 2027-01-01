from django import forms
from django.contrib import admin
from django.contrib.auth.admin import GroupAdmin, UserAdmin
from django.contrib.auth.models import Group, Permission, User
from django.db import models
from django.urls import reverse
from django.utils.html import format_html, format_html_join

from config.admin import local_admin_preview

from .forms import BaseCompanyNameFormSet, BaseContactFormSet, CaseForm
from .models import (
    Case, CaseDocument, CaseHistory, CertifiedMail, ClosureReason, Correspondence, DemandLetter, DemandTemplate,
    InsuranceCompany, InsuranceCompanyName, InsuranceCompanyPersonalContact, Lawyer,
    MailingRecord, MedicalServiceProvider, MedicalServiceProviderContact, PaymentAllocation, PaymentRevision,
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


@admin.register(Lawyer)
class LawyerAdmin(DirectoryAdmin):
    list_display = ("name", "firm", "phone", "email", "is_active")
    list_filter = ("is_active",)
    search_fields = ("name", "firm", "phone", "email")
    search_help_text = "Search by name, firm, phone or email."

    def get_readonly_fields(self, request, obj=None):
        return ("is_active", "created_at", "updated_at") if obj else ()


@admin.display(description="Case", ordering="case_number")
def case_reference(obj):
    if not obj.pk:
        return None
    return format_html("{}<br><small>{}</small>", obj.case_name, obj.case_number)


@admin.display(description="Case", ordering="case__case_number")
def parent_case(obj):
    return case_reference(obj.case)


@admin.display(description="Case")
def parent_case_link(obj):
    return format_html('<a href="{}">{}</a>', reverse("admin:main_case_change", args=[obj.case_id]), parent_case(obj))


class CaseDirectoryFilter(admin.BooleanFieldListFilter):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.title = f"{self.field.model._meta.verbose_name} active"


@admin.register(Case)
class CaseAdmin(DirectoryAdmin):
    form = CaseForm
    list_display = (case_reference, "status", "patient_name", "provider", "insurance_company", "balance", "created_at")
    list_filter = (
        "status", ("provider__is_active", CaseDirectoryFilter), ("insurance_company__is_active", CaseDirectoryFilter),
    )
    list_select_related = ("provider", "insurance_company")
    search_fields = ("case_number",)
    search_help_text = "Search by case number."
    readonly_fields = (case_reference, "status", "created_at", "updated_at", "balance", "original_balance", "psd_generated_date",
                       "tracking_number", "previous_tracking_number")
    fieldsets = (
        (None, {"fields": (case_reference, "status", "created_at", "updated_at", "provider", "insurance_company",
                           "claim_number", "date_of_loss")}),
        ("Patient", {"fields": ("patient_first_name", "patient_last_name", "patient_middle_name")}),
        ("Policyholder", {"fields": ("policyholder_is_patient", "policyholder_first_name",
                                     "policyholder_last_name", "policyholder_middle_name")}),
        ("Service and payment", {"fields": ("service_start", "service_end", "provider_charge",
                                            "amount_paid", "original_balance", "balance")}),
        (None, {"fields": ("comments",)}),
        ("Pre-suit demand", {"fields": ("tracking_number", "previous_tracking_number",
                                        "psd_generated_date", "psd_sent_date")}),
    )

    def has_change_permission(self, request, obj=None):
        return not (obj and obj.is_closed) and super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return not (obj and (obj.is_closed or obj.mailing_id)) and super().has_delete_permission(request, obj)

    def get_readonly_fields(self, request, obj=None):
        if not obj or obj.mailing_id or not obj.psd_sent_date:
            return (*self.readonly_fields, "psd_sent_date")
        return self.readonly_fields

    def save_model(self, request, obj, form, change):
        obj.save(actor=request.user)

    def get_queryset(self, request):
        return super().get_queryset(request).with_benefits()

    @admin.display(description="Remaining balance")
    def balance(self, obj):
        if obj.provider_charge is None or obj.amount_paid is None:
            return None
        return f"${obj.balance:,.2f}"


@admin.register(CertifiedMail)
class CertifiedMailAdmin(admin.ModelAdmin):
    list_display = ("label", "status", "assigned_on", "sent_date", "lost_on")
    readonly_fields = fields = list_display
    search_fields = ("number",)

    def has_module_permission(self, request):
        return self.has_view_permission(request)

    def has_view_permission(self, request, obj=None):
        return local_admin_preview(request) or (
            super().has_view_permission(request, obj)
            and (request.user.has_perm("main.view_case") or request.user.has_perm("main.change_case"))
        )

    @admin.display(description="Tracking number")
    def label(self, obj):
        return str(obj)

    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related("cases")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(ClosureReason)
class ClosureReasonAdmin(DirectoryAdmin):
    list_display = ("name", "retired")
    list_filter = ("retired",)
    search_fields = ("name",)
    actions = None

    def has_delete_permission(self, request, obj=None):
        return super().has_delete_permission(request, obj) and (obj is None or not obj.closures.exists())


class CaseChildAdmin(admin.ModelAdmin):
    """Read-only index for records that share the parent case's access rules."""

    def get_queryset(self, request):
        return super().get_queryset(request).select_related("case__provider")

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


@admin.register(MailingRecord)
class MailingRecordAdmin(CaseChildAdmin):
    list_display = (parent_case, "tracking_number", "sent_date", "letter")
    search_fields = ("case__case_number", "tracking_number")
    readonly_fields = fields = (parent_case_link, *list_display[1:])


@admin.register(CaseHistory)
class CaseHistoryAdmin(CaseChildAdmin):
    list_display = (parent_case, "action", "occurred_at", "actor", "previous_stage", "reason_text", "balance")
    list_filter = ("action",)
    search_fields = ("case__case_number",)
    readonly_fields = (parent_case_link, *list_display[1:], "comment")
    fields = readonly_fields


@admin.register(Correspondence)
class CorrespondenceAdmin(CaseChildAdmin):
    list_display = (parent_case, "received_at", "correspondence_date", "sender_name", "channel", "psd_response", "payment_included")
    list_filter = ("sender", "channel", "psd_response", "payment_included")
    search_fields = ("case__case_number",)
    readonly_fields = fields = (parent_case_link, "sender", *list_display[1:], "notes", "document_description", "actor")


@admin.register(PaymentRevision)
class PaymentRevisionAdmin(CaseChildAdmin):
    list_display = ("entry", "recorded_at", "method", "total", "current", "actor", "void_reason")
    readonly_fields = fields = (*list_display, "reference")
    search_fields = ("entry__case__case_number", "reference")

    def get_queryset(self, request):
        return PaymentRevision.objects.select_related("entry__case")


@admin.register(PaymentAllocation)
class PaymentAllocationAdmin(CaseChildAdmin):
    list_display = (parent_case, "revision", "benefits", "interest", "penalty", "postage", "total", "psd_response", "status")
    readonly_fields = fields = (parent_case_link, *list_display[1:])
    search_fields = ("case__case_number",)
    list_select_related = ("case__provider", "revision")

    @admin.display(description="Status")
    def status(self, obj):
        if obj.revision.void_reason:
            return "Voided"
        return "Current" if obj.revision.current else "Superseded"


@admin.register(CaseDocument)
class CaseDocumentAdmin(CaseChildAdmin):
    list_display = (parent_case, "kind", "filename", "size", "uploaded_at", "download")
    readonly_fields = (parent_case_link, *list_display[1:], "content_type", "correspondence")
    fields = readonly_fields
    ordering = ("-uploaded_at",)

    @admin.display(description="File")
    def download(self, obj):
        url = reverse("case_document", args=[obj.case_id, obj.pk])
        return format_html('<a href="{}">Download</a>', url)

    def lookup_allowed(self, lookup, value, request=None):
        if lookup.split("__", 1)[0] == "file":
            return False
        return super().lookup_allowed(lookup, value, request)


class ContactInline(LocalEditMixin, admin.StackedInline):
    formset = BaseContactFormSet
    template = "admin/contact_inline.html"
    fields = ("name", "phone", "email", "position")
    extra = 0


class ContactDirectoryAdmin(DirectoryAdmin):
    def get_formset_kwargs(self, request, obj, inline, prefix):
        kwargs = super().get_formset_kwargs(request, obj, inline, prefix)
        if isinstance(inline, ContactInline):
            kwargs["page_number"] = request.GET.get("contacts")
        return kwargs


class ProviderContactInline(ContactInline):
    model = MedicalServiceProviderContact
    verbose_name = "contact"


@admin.register(MedicalServiceProvider)
class MedicalServiceProviderAdmin(ContactDirectoryAdmin):
    list_display = ("short_name", "address", "contact", "masked_tax_id", "is_active", "created_at")
    list_filter = ("is_active",)
    search_fields = ("short_name", "name", "address")
    search_help_text = "Search by provider, address or available contact details."
    readonly_fields = ("masked_tax_id", "is_active", "created_at", "updated_at")
    inlines = (ProviderContactInline,)

    class Media:
        js = ("main/provider_name.js",)

    def can_view_contacts(self, request):
        return self.admin_site.get_model_admin(MedicalServiceProviderContact).has_view_permission(request)

    def get_list_display(self, request):
        fields = super().get_list_display(request)
        return fields if self.can_view_contacts(request) else tuple(field for field in fields if field != "contact")

    def get_search_fields(self, request):
        fields = super().get_search_fields(request)
        if self.can_view_contacts(request):
            return (*fields, "contacts__name", "contacts__phone", "contacts__email", "contacts__position")
        return fields

    def get_queryset(self, request):
        providers = super().get_queryset(request)
        return providers.prefetch_related("contacts") if self.can_view_contacts(request) else providers

    @admin.display(description="Contacts", empty_value="—")
    def contact(self, provider):
        return format_html_join("", "<div>{}</div>", (
            (" · ".join(filter(None, (person.name, person.position, person.phone, person.email))),)
            for person in provider.contacts.all()
        )) or None

    @admin.display(description="Tax ID")
    def masked_tax_id(self, provider):
        return provider.masked_tax_id

    def get_fields(self, request, obj=None):
        can_edit = obj is None or self.has_change_permission(request, obj)
        fields = ["name", "short_name", "address", "tax_id" if can_edit else "masked_tax_id"]
        if obj is not None:
            fields.extend(["is_active", "created_at", "updated_at"])
        return fields

    def lookup_allowed(self, lookup, value, request=None):
        # Arbitrary URL filters could let a viewer guess a masked ID digit by digit.
        if lookup.split("__", 1)[0] == "tax_id":
            return False
        return super().lookup_allowed(lookup, value, request)


class CompanyNameInline(LocalEditMixin, admin.TabularInline):
    model = InsuranceCompanyName
    formset = BaseCompanyNameFormSet
    fields = ("name",)
    min_num = 1
    extra = 0

    def has_add_permission(self, request, obj):
        # On edit, validate new names against the existing names in this inline.
        return super().has_add_permission(request, obj) and (
            obj is None or self.has_view_or_change_permission(request, obj)
        )

    def get_formset(self, request, obj=None, **kwargs):
        return super().get_formset(request, obj, validate_min=True, **kwargs)


class PersonalContactInline(ContactInline):
    model = InsuranceCompanyPersonalContact


@admin.register(InsuranceCompany)
class InsuranceCompanyAdmin(ContactDirectoryAdmin):
    list_display = ("short_name", "address", "contact", "is_active", "created_at")
    list_filter = ("is_active",)
    search_fields = ("short_name", "names__name", "address", "contact_name", "phone")
    search_help_text = "Search by any company name, address, official contact name or phone."
    inlines = (CompanyNameInline, PersonalContactInline)

    def get_readonly_fields(self, request, obj=None):
        return ("is_active", "created_at", "updated_at") if obj else ()

    def has_add_permission(self, request):
        # Creating a company also requires creating its first name.
        return super().has_add_permission(request) and (
            local_admin_preview(request) or request.user.has_perm("main.add_insurancecompanyname")
        )

    @admin.display(description="Official contact", ordering="contact_name", empty_value="—")
    def contact(self, company):
        details = (company.contact_name, company.phone)
        return format_html_join("", "<div>{}</div>", ((value,) for value in details if value)) or None


class DirectoryChildAdmin(LocalPreviewMixin, admin.ModelAdmin):
    """Read-only indexes. Manage related records on their parent's form."""
    list_select_related = True

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        # Django checks this permission for each related record in a parent deletion.
        view = getattr(request.resolver_match, "url_name", None)
        parent = self.parent_model._meta.model_name
        if view not in {f"main_{parent}_delete", f"main_{parent}_changelist"}:
            return False
        return local_admin_preview(request) or super().has_delete_permission(request, obj)


@admin.register(MedicalServiceProviderContact)
class ProviderContactAdmin(DirectoryChildAdmin):
    parent_model = MedicalServiceProvider
    list_display = ("name", "provider", "phone", "email", "position")
    search_fields = ("name", "provider__short_name", "provider__name", "provider__address", "phone", "email", "position")
    ordering = ("name", "pk")


@admin.register(InsuranceCompanyName)
class InsuranceCompanyNameAdmin(DirectoryChildAdmin):
    parent_model = InsuranceCompany
    list_display = ("name", "company")
    search_fields = ("name",)
    ordering = ("name",)


@admin.register(InsuranceCompanyPersonalContact)
class PersonalContactAdmin(DirectoryChildAdmin):
    parent_model = InsuranceCompany
    list_display = ("name", "company", "phone", "email", "position")
    search_fields = ("name", "company__short_name", "phone", "email", "position")
    ordering = ("name", "pk")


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
    list_display = (parent_case, "template", "generated_at", "download", "pdf_download")
    list_select_related = ("case__provider", "template")
    metadata = ("size", "sha256", "pdf_size", "pdf_sha256")
    readonly_fields = (parent_case_link, "case", *list_display[1:], *metadata)

    def get_list_display(self, request):
        # A letter index permission alone does not grant access to patient names.
        if self.admin_site.get_model_admin(Case).has_view_permission(request):
            return self.list_display
        return ("case", *self.list_display[1:])

    def get_fields(self, request, obj=None):
        case_field = parent_case_link if self.admin_site.get_model_admin(Case).has_view_permission(request) else "case"
        return (case_field, *self.list_display[1:], *self.metadata)

    @admin.display(description="Word")
    def download(self, obj):
        url = reverse("demand_download", args=[obj.case_id, obj.pk])
        return format_html('<a href="{}">Download</a>', url)

    @admin.display(description="PDF")
    def pdf_download(self, obj):
        if obj.pdf_file:
            url = reverse("demand_pdf", args=[obj.case_id, obj.pk])
            return format_html('<a href="{}">Download</a>', url)
        return "—"
