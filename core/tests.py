from django.test import TestCase
from django.urls import reverse


class HealthTests(TestCase):
    def test_health_returns_success(self):
        response = self.client.get(reverse("health"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "ok")
        self.assertEqual(response.json()["database"], "connected")

    def test_schema_requires_authentication(self):
        response = self.client.get(reverse("schema"))
        self.assertIn(response.status_code, [401, 403])
