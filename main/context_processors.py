from django.conf import settings


def environment(request):
    return {"environment": "Development" if settings.DEBUG else "Production"}
