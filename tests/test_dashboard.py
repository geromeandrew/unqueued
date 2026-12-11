import unittest

from fastapi.testclient import TestClient

from app.main import app


class DashboardAccessTests(unittest.TestCase):
    def test_support_records_require_a_session(self):
        with TestClient(app) as client:
            for path in ("tickets", "tickets/1", "events"):
                response = client.get(f"/api/dashboard/{path}")
                self.assertEqual(response.status_code, 401)
                self.assertEqual(response.headers["cache-control"], "no-store")
