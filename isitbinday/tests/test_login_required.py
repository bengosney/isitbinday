"""With LoginRequiredMiddleware on, check which URLs are open without a session and which redirect to login."""

# Standard Library
from unittest import mock

# Django
from django.test import Client, override_settings
from django.urls import reverse

# Third Party
import pytest

PLAIN_STATIC = override_settings(
    STORAGES={
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }
)


@pytest.fixture(autouse=True)
def no_google():
    # Don't reach Google from tests; a token it rejects is enough here
    with mock.patch("accounts.views.id_token.verify_oauth2_token", side_effect=ValueError("bad token")):
        yield


def _is_login_redirect(response):
    # Any redirect status counts, not just 302
    return 300 <= response.status_code < 400 and response["Location"].startswith(reverse("accounts:login"))


@pytest.mark.django_db
@pytest.mark.parametrize(
    "method, path",
    [
        ("get", "/"),
        ("get", "/health"),
        ("get", "/.well-known/oauth-authorization-server"),
        ("get", "/.well-known/oauth-protected-resource/api/mcp"),
        ("post", "/o/token/"),
        ("post", "/o/register/"),
        ("post", "/api/mcp"),
        ("get", "/api/tasks/tasks/"),
        ("get", "/api/recipes/recipe/"),
        ("post", "/api/token/"),
        ("post", "/api/accounts/google-login/"),
        ("post", "/api/accounts/google-session-login/"),
        ("post", "/api/accounts/create/"),
        ("get", "/api/accounts/login/"),
        ("get", "/api/auth/login/"),
    ],
)
@PLAIN_STATIC
def test_public_and_api_urls_are_not_sent_to_login(method, path):
    response = getattr(Client(), method)(path)
    assert not _is_login_redirect(response), f"{method.upper()} {path} redirected to login"
    assert response.status_code < 500, response.content


@pytest.mark.django_db
def test_api_still_requires_auth():
    assert Client().get("/api/tasks/tasks/").status_code in (401, 403)
    assert Client().post("/api/mcp").status_code == 401


@pytest.mark.django_db
@pytest.mark.parametrize("path", ["/swagger/", "/redoc/", "/o/authorize/?client_id=x"])
def test_browser_pages_need_login(path):
    assert _is_login_redirect(Client().get(path))


@pytest.mark.django_db
@PLAIN_STATIC
def test_admin_uses_its_own_login():
    response = Client().get("/admin/")
    assert response.status_code == 302
    assert response["Location"].startswith("/admin/login/")
