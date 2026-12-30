from django import forms
from django.contrib import admin
from django.contrib.auth.admin import GroupAdmin, UserAdmin
from django.contrib.auth.models import Group, Permission, User
from django.db import models
from django.utils.html import format_html_join

from config.admin import local_admin_preview

from .models import MedicalServiceProvider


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


@admin.register(MedicalServiceProvider)
class MedicalServiceProviderAdmin(LocalPreviewMixin, admin.ModelAdmin):
    list_display = ("name", "address", "contact", "masked_tax_id", "created_at")
    search_fields = ("name", "address", "contact_name", "phone", "email")
    search_help_text = "Search by provider, address, contact name, phone or email."
    readonly_fields = ("masked_tax_id", "created_at", "updated_at")
    formfield_overrides = {
        models.TextField: {"widget": forms.Textarea(attrs={"rows": 3, "cols": 40})},
    }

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

    def has_add_permission(self, request):
        return local_admin_preview(request) or super().has_add_permission(request)

    def has_change_permission(self, request, obj=None):
        return local_admin_preview(request) or super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return local_admin_preview(request) or super().has_delete_permission(request, obj)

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
