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
            for path in ("tickets", "tickets/1", "events"):
                response = client.get(f"/api/dashboard/{path}")
                self.assertEqual(response.status_code, 401)
                self.assertEqual(response.headers["cache-control"], "no-store")

    def test_authentication_does_not_grant_operator_access_by_itself(self):
        operator = UUID(int=1)
        with (
            patch.object(settings, "supabase_url", "https://auth.example.com"),
            patch.object(settings, "supabase_publishable_key", "publishable"),
            patch.object(settings, "dashboard_operator_ids", frozenset({operator})),
            patch("app.dashboard.httpx.get") as auth_service,
            TestClient(app) as client,
        ):
            headers = {"Authorization": "Bearer test-token"}
            auth_service.return_value = httpx.Response(200, json={"id": str(UUID(int=2))})
            self.assertEqual(client.get("/api/dashboard/tickets", headers=headers).status_code, 403)
            auth_service.return_value = httpx.Response(401)
            self.assertEqual(client.get("/api/dashboard/tickets", headers=headers).status_code, 401)
