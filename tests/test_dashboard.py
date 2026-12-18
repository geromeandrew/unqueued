import unittest
from unittest.mock import patch
from uuid import UUID

import httpx
from fastapi.testclient import TestClient

from app.dashboard import settings
from app.main import app


class DashboardAccessTests(unittest.TestCase):
    def test_support_records_require_a_session(self):
        with TestClient(app) as client:
            for path in ("tickets", "tickets/1", "events", "events?page=1"):
                response = client.get(f"/api/dashboard/{path}")
                self.assertEqual(response.status_code, 401)
                self.assertEqual(response.headers["cache-control"], "no-store")

    def test_signed_in_users_have_operator_access(self):
        user = {"id": str(UUID(int=1)), "is_anonymous": False}
        with (
            patch.object(settings, "supabase_url", "https://auth.example.com"),
            patch.object(settings, "supabase_publishable_key", "publishable"),
            patch("app.dashboard.httpx.get") as auth_service,
            patch("app.db.list_dashboard_tickets", return_value=([], False)),
            TestClient(app) as client,
        ):
            headers = {"Authorization": "Bearer test-token"}
            auth_service.return_value = httpx.Response(200, json=user)
            self.assertEqual(client.get("/api/dashboard/tickets", headers=headers).status_code, 200)
            auth_service.return_value = httpx.Response(200, json={**user, "is_anonymous": True})
            self.assertEqual(client.get("/api/dashboard/tickets", headers=headers).status_code, 403)
            auth_service.return_value = httpx.Response(401)
            self.assertEqual(client.get("/api/dashboard/tickets", headers=headers).status_code, 401)
