from django.conf import settings
from django.shortcuts import render
from django.views.decorators.http import require_safe


@require_safe
def home(request):
    environment = "Development" if settings.DEBUG else "Production"
    return render(request, "main/home.html", {"environment": environment})
