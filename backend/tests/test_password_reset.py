import asyncio
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import parse_qs, urlsplit

from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from starlette.testclient import TestClient

from app.api.v1.endpoints.auth import _verification_user
from app.core.config import settings
from app.core.database import get_db
from app.core.security import create_access_token, verify_password
from app.main import app
from app.models.user import User


class TestPasswordReset(unittest.TestCase):
    def setUp(self):
        self.user = SimpleNamespace(id="user-1", email="reader@example.com", hashed_password="old")
        result = MagicMock()
        result.scalar_one_or_none.return_value = self.user
        self.db = AsyncMock()
        self.db.execute.return_value = result
        app.dependency_overrides[get_db] = lambda: self.db
        self.addCleanup(app.dependency_overrides.clear)
        # Not entered as a context manager, so no database or redis startup.
        self.client = TestClient(app)

    def test_page_is_served_and_not_cached(self):
        response = self.client.get("/reset-password")
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/html", response.headers["content-type"])
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertIn("/api/v1/auth/reset-password", response.text)

    def test_emailed_link_opens_the_page_and_its_token_changes_the_password(self):
        with patch.object(settings, "VERIFICATION_MODE", "live"), patch(
            "app.services.email.send_password_reset_email", new_callable=AsyncMock
        ) as send:
            response = self.client.post(
                "/api/v1/auth/forgot-password", json={"email": self.user.email}
            )
        self.assertEqual(response.status_code, 200)
        link = urlsplit(send.await_args.args[1])
        self.assertEqual(link.query, "")
        self.assertEqual(self.client.get(link.path).status_code, 200)

        token = parse_qs(link.fragment)["token"][0]
        response = self.client.post(
            "/api/v1/auth/reset-password",
            json={"token": token, "new_password": "new-password-1"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(verify_password("new-password-1", self.user.hashed_password))
        self.db.commit.assert_awaited()

        # The same link must not work a second time.
        response = self.client.post(
            "/api/v1/auth/reset-password",
            json={"token": token, "new_password": "attacker-pass"},
        )
        self.assertEqual(response.status_code, 400)
        self.assertTrue(verify_password("new-password-1", self.user.hashed_password))

    def test_verification_request_does_not_reveal_accounts(self):
        body = {"channel": "email", "target": self.user.email}
        with patch.object(settings, "VERIFICATION_MODE", "live"), patch(
            "app.services.verification.get_redis", new=AsyncMock(return_value=None)
        ), patch("app.services.email.send_otp_email", new_callable=AsyncMock) as send:
            known = self.client.post("/api/v1/auth/verify/request", json=body)
            send.assert_awaited_once()
            self.db.execute.return_value.scalar_one_or_none.return_value = None
            unknown = self.client.post("/api/v1/auth/verify/request", json=body)
            send.assert_awaited_once()
        self.assertEqual(known.status_code, 200)
        self.assertEqual(
            (known.status_code, known.json()), (unknown.status_code, unknown.json())
        )

    def test_wrong_verification_code_attempt_is_saved(self):
        row = SimpleNamespace(
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
            code_hash="0" * 64,
            attempts=0,
        )
        self.db.execute.return_value.scalar_one_or_none.return_value = row
        response = self.client.post(
            "/api/v1/auth/verify/confirm",
            json={"channel": "email", "target": self.user.email, "code": "123456"},
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(row.attempts, 1)
        self.db.commit.assert_awaited()

    def test_verification_finds_emails_registered_with_capitals(self):
        engine = create_engine("sqlite://")
        User.__table__.create(engine)
        with Session(engine) as session:
            for email in ("John@Example.com", "john@example.com", "Ann@Example.com"):
                session.add(User(id=email, email=email, hashed_password="x"))
            session.commit()

            async def execute(query):
                return session.execute(query)

            db = SimpleNamespace(execute=execute)
            for typed, found in (
                ("ann@example.com", "Ann@Example.com"),
                ("John@Example.com", "John@Example.com"),
                ("john@example.com", "john@example.com"),
            ):
                user = asyncio.run(_verification_user("email", typed, db))
                self.assertEqual(user.email, found)

    def test_login_token_cannot_reset_a_password(self):
        response = self.client.post(
            "/api/v1/auth/reset-password",
            json={"token": create_access_token({"sub": "user-1"}), "new_password": "new-password-1"},
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.user.hashed_password, "old")


if __name__ == "__main__":
    unittest.main()
