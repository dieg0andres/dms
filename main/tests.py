from django.test import SimpleTestCase, override_settings
from django.urls import reverse


class HomeTests(SimpleTestCase):
    def test_production_home(self):
        response = self.client.get(reverse("home"))
        self.assertTemplateUsed(response, "main/home.html")
        self.assertContains(response, "<h1>Hello World</h1>")
        self.assertContains(response, "Production")
        self.assertContains(response, "/static/main/home.css")
        self.assertNotContains(response, "Development")

    @override_settings(DEBUG=True)
    def test_development_home(self):
        self.assertContains(self.client.get("/"), "Development")

    def test_read_only(self):
        self.assertEqual(self.client.head("/").status_code, 200)
        self.assertEqual(self.client.post("/").status_code, 405)
