import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import HTTPException
from starlette.testclient import TestClient

from app.api.v1.endpoints.admin_portal import _get_admin
from app.core.config import settings
from app.core.database import get_db
from app.core.security import (
    create_access_token, create_media_token, get_password_hash, password_fingerprint
)
from app.main import app
from app.services.media import ADMIN, resolve_media_identity


class TestSessionsEndOnPasswordReset(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.user = SimpleNamespace(
            id="user-1", email="reader@example.com", is_active=True, is_admin=True,
            hashed_password=get_password_hash("old-password-1"),
        )
        result = MagicMock()
        result.scalar_one_or_none.return_value = self.user
        self.db = AsyncMock()
        self.db.add = MagicMock()
        self.db.execute.return_value = result
        app.dependency_overrides[get_db] = lambda: self.db
        self.addCleanup(app.dependency_overrides.clear)
        self.client = TestClient(app)

    def claims(self, **extra):
        return {
            "sub": "user-1", "pwd": password_fingerprint(self.user.hashed_password), **extra
        }

    def reset_password(self):
        token = create_access_token(self.claims(type="password_reset"))
        response = self.client.post(
            "/api/v1/auth/reset-password",
            json={"token": token, "new_password": "new-password-1"},
        )
        self.assertEqual(response.status_code, 200)

    def logout_status(self, access_token):
        return self.client.post(
            "/api/v1/auth/logout", headers={"Authorization": f"Bearer {access_token}"}
        ).status_code

    def refresh(self, refresh_token):
        return self.client.post("/api/v1/auth/refresh", json={"refresh_token": refresh_token})

    def login(self, password):
        response = self.client.post(
            "/api/v1/auth/login", json={"username": self.user.email, "password": password}
        )
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_reset_signs_out_existing_sessions_but_not_new_ones(self):
        old = self.login("old-password-1")
        renewed = self.refresh(old["refresh_token"])
        self.assertEqual(renewed.status_code, 200)
        self.assertEqual(self.logout_status(renewed.json()["access_token"]), 200)

        self.reset_password()
        for tokens in (old, renewed.json()):
            self.assertEqual(self.logout_status(tokens["access_token"]), 401)
            self.assertEqual(self.refresh(tokens["refresh_token"]).status_code, 401)

        new = self.login("new-password-1")
        self.assertEqual(self.logout_status(new["access_token"]), 200)
        self.assertEqual(self.refresh(new["refresh_token"]).status_code, 200)

    async def test_admin_cookie_and_audio_links_stop_working_after_reset(self):
        cookie = create_access_token(self.claims(type="admin"))
        request = SimpleNamespace(cookies={"admin_token": cookie}, headers={}, query_params={})
        with patch.object(settings, "MEDIA_AUTH_ENABLED", True), patch(
            "app.services.media.is_open_access", return_value=False
        ):
            self.assertIs(await resolve_media_identity(request, self.db), ADMIN)
            link = SimpleNamespace(cookies={}, headers={}, query_params={
                "token": create_media_token("book-1", "user-1", self.user.hashed_password)
            })
            self.assertIs(await resolve_media_identity(link, self.db), self.user)
            self.reset_password()
            for old in (request, link):
                with self.assertRaises(HTTPException) as caught:
                    await resolve_media_identity(old, self.db)
                self.assertEqual(caught.exception.status_code, 401)

    async def test_deactivated_admin_loses_the_portal(self):
        request = SimpleNamespace(
            cookies={"admin_token": create_access_token(self.claims(type="admin"))}
        )
        self.assertIs(await _get_admin(request, self.db), self.user)
        self.user.is_active = False
        self.assertIsNone(await _get_admin(request, self.db))


if __name__ == "__main__":
    unittest.main()
