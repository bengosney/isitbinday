"""End-to-end check of the OAuth flow an MCP client like Claude goes through."""

# Standard Library
import base64
import hashlib
import json
import re
import secrets
from unittest import mock
from urllib.parse import parse_qs, urlparse

# Django
from django.contrib.auth import get_user_model
from django.test import Client
from django.urls import reverse

# Third Party
import pytest
from oauth2_provider.models import Grant

CALLBACK = "https://claude.ai/api/mcp/auth_callback"
MCP_URL = "http://testserver/api/mcp"
MCP_HEADERS = {"HTTP_ACCEPT": "application/json, text/event-stream"}


def _rpc(method, params=None, id=1):
    return json.dumps({"jsonrpc": "2.0", "id": id, "method": method, "params": params or {}})


def _json_from_mcp(response):
    body = response.content.decode()
    if response["Content-Type"].startswith("text/event-stream"):
        body = next(line[len("data: ") :] for line in body.splitlines() if line.startswith("data: "))
    return json.loads(body)


def _discover(client):
    response = client.post("/api/mcp", _rpc("initialize"), content_type="application/json", **MCP_HEADERS)
    assert response.status_code == 401
    challenge = response["WWW-Authenticate"]
    assert challenge.startswith("Bearer ")
    metadata_url = challenge.split('resource_metadata="')[1].split('"')[0]
    assert metadata_url == "http://testserver/.well-known/oauth-protected-resource/api/mcp"

    resource = client.get(urlparse(metadata_url).path).json()
    assert resource["resource"] == MCP_URL
    (issuer,) = resource["authorization_servers"]

    server = client.get("/.well-known/oauth-authorization-server").json()
    assert server["issuer"] == issuer
    assert "S256" in server["code_challenge_methods_supported"]
    assert "none" in server["token_endpoint_auth_methods_supported"]
    return server


def _register(client, server):
    response = client.post(
        urlparse(server["registration_endpoint"]).path,
        json.dumps(
            {
                "client_name": "Claude",
                "redirect_uris": [CALLBACK],
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
                "token_endpoint_auth_method": "none",
            }
        ),
        content_type="application/json",
    )
    assert response.status_code == 201, response.content
    return response.json()["client_id"]


@pytest.mark.django_db
def test_claude_style_oauth_flow_reaches_mcp_tools():
    user = get_user_model().objects.create_user("cook", password="pw")
    client = Client()

    server = _discover(client)
    client_id = _register(client, server)

    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    authorize_params = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": CALLBACK,
        "scope": "mcp",
        "state": "xyz",
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "resource": MCP_URL,
    }
    authorize_path = urlparse(server["authorization_endpoint"]).path

    # Not signed in: sent to the login page
    response = client.get(authorize_path, authorize_params)
    assert response.status_code == 302
    login_redirect = urlparse(response["Location"])
    assert login_redirect.path == reverse("accounts:login")
    # The authorize request, with all its parameters, survives the trip through login
    (next_url,) = parse_qs(login_redirect.query)["next"]
    next_parsed = urlparse(next_url)
    assert next_parsed.path == authorize_path
    assert {k: v[0] for k, v in parse_qs(next_parsed.query).items()} == authorize_params

    # Signed in: consent page, then approve
    client.force_login(user)
    response = client.get(authorize_path, authorize_params)
    assert response.status_code == 200
    response = client.post(authorize_path, {**authorize_params, "allow": "Authorize"})
    assert response.status_code == 302
    redirect = urlparse(response["Location"])
    assert f"{redirect.scheme}://{redirect.netloc}{redirect.path}" == CALLBACK
    query = parse_qs(redirect.query)
    assert query["state"] == ["xyz"]

    # Swap the code for tokens, without the session, like Claude's servers would
    token_client = Client()
    token_path = urlparse(server["token_endpoint"]).path
    response = token_client.post(
        token_path,
        {
            "grant_type": "authorization_code",
            "code": query["code"][0],
            "redirect_uri": CALLBACK,
            "client_id": client_id,
            "code_verifier": verifier,
            "resource": MCP_URL,
        },
    )
    assert response.status_code == 200, response.content
    tokens = response.json()
    assert tokens["refresh_token"]

    # Use the access token on the MCP endpoint
    auth = {"HTTP_AUTHORIZATION": f"Bearer {tokens['access_token']}", **MCP_HEADERS}
    response = token_client.post(
        "/api/mcp",
        _rpc(
            "initialize",
            {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}},
        ),
        content_type="application/json",
        **auth,
    )
    assert response.status_code == 200, response.content
    session = {"HTTP_MCP_SESSION_ID": response["Mcp-Session-Id"]} if response.has_header("Mcp-Session-Id") else {}
    token_client.post(
        "/api/mcp",
        json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
        content_type="application/json",
        **auth,
        **session,
    )
    response = token_client.post(
        "/api/mcp", _rpc("tools/list", id=2), content_type="application/json", **auth, **session
    )
    assert response.status_code == 200, response.content
    tools = {tool["name"] for tool in _json_from_mcp(response)["result"]["tools"]}
    assert {"list_recipes", "get_recipe", "create_recipe", "import_recipe_from_url"} <= tools

    # Refresh works, so the connection survives the access token expiring
    response = token_client.post(
        token_path,
        {"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"], "client_id": client_id},
    )
    assert response.status_code == 200, response.content
    refreshed = response.json()
    assert refreshed["access_token"] != tokens["access_token"]
    assert refreshed["refresh_token"] != tokens["refresh_token"]

    # The old refresh token is spent once it's been rotated
    response = token_client.post(
        token_path,
        {"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"], "client_id": client_id},
    )
    assert response.status_code == 400


@pytest.mark.django_db
def test_mcp_rejects_bad_bearer_token():
    response = Client().post(
        "/api/mcp",
        _rpc("initialize"),
        content_type="application/json",
        HTTP_AUTHORIZATION="Bearer not-a-real-token",
        **MCP_HEADERS,
    )
    assert response.status_code == 401
    assert "resource_metadata=" in response["WWW-Authenticate"]


@pytest.mark.django_db
def test_mcp_still_accepts_simplejwt_bearer_token():
    # OAuth auth runs first on /api/mcp; a JWT it doesn't recognise must fall through to JWTAuthentication
    # Third Party
    from rest_framework_simplejwt.tokens import AccessToken

    user = get_user_model().objects.create_user("cook", password="pw")
    response = Client().post(
        "/api/mcp",
        _rpc(
            "initialize",
            {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}},
        ),
        content_type="application/json",
        HTTP_AUTHORIZATION=f"Bearer {AccessToken.for_user(user)}",
        **MCP_HEADERS,
    )
    assert response.status_code == 200, response.content


@pytest.mark.django_db
def test_login_page_renders(settings):
    settings.GOOGLE_OAUTH_CLIENT_ID = "fake-client-id"
    response = Client().get(reverse("accounts:login"), {"next": "/o/authorize/?client_id=x"})
    assert response.status_code == 200
    assert b"fake-client-id" in response.content
    assert b"accounts.google.com/gsi/client" in response.content
    # Google's popup can't hand the sign-in back under Django's default same-origin policy
    assert response["Cross-Origin-Opener-Policy"] == "same-origin-allow-popups"


@pytest.mark.django_db
def test_google_session_login(settings):
    settings.GOOGLE_OAUTH_CLIENT_ID = "fake-client-id"
    user = get_user_model().objects.create_user("cook", email="cook@example.com", password="pw")
    client = Client()
    idinfo = {"email": "cook@example.com", "email_verified": True, "given_name": "C", "family_name": "Ook"}
    with (
        mock.patch("accounts.views.id_token.verify_oauth2_token", return_value=idinfo) as verify,
        mock.patch("accounts.views.google_requests.Request"),
    ):
        response = client.post(
            reverse("accounts:google-session-login"),
            {"credential": "token", "next": "/o/authorize/?client_id=x"},
        )
    assert verify.call_args.args[0] == "token"
    assert verify.call_args.kwargs["audience"] == "fake-client-id"
    assert response.status_code == 200
    assert response.json()["next"] == "/o/authorize/?client_id=x"
    assert client.session["_auth_user_id"] == str(user.pk)


@pytest.mark.django_db
def test_google_session_login_ignores_offsite_next(settings):
    settings.GOOGLE_OAUTH_CLIENT_ID = "fake-client-id"
    get_user_model().objects.create_user("cook", email="cook@example.com", password="pw")
    with (
        mock.patch(
            "accounts.views.id_token.verify_oauth2_token",
            return_value={"email": "cook@example.com", "email_verified": True},
        ),
        mock.patch("accounts.views.google_requests.Request"),
    ):
        response = Client().post(
            reverse("accounts:google-session-login"), {"credential": "token", "next": "https://evil.example/"}
        )
    assert response.json()["next"] == "/"


@pytest.mark.django_db
def test_google_session_login_bad_token(settings):
    client = Client()
    with mock.patch("accounts.views.id_token.verify_oauth2_token", side_effect=ValueError("bad")):
        response = client.post(reverse("accounts:google-session-login"), {"credential": "nope"})
    assert response.status_code == 400
    assert "_auth_user_id" not in client.session


@pytest.mark.django_db
@pytest.mark.parametrize(
    "idinfo",
    [
        {"email": "cook@example.com"},
        {"email": "cook@example.com", "email_verified": False},
        {"email_verified": True},
    ],
    ids=["no-email_verified", "unverified", "no-email"],
)
def test_google_session_login_needs_verified_email(settings, idinfo):
    settings.GOOGLE_OAUTH_CLIENT_ID = "fake-client-id"
    client = Client()
    with (
        mock.patch("accounts.views.id_token.verify_oauth2_token", return_value=idinfo),
        mock.patch("accounts.views.google_requests.Request"),
    ):
        response = client.post(reverse("accounts:google-session-login"), {"credential": "token"})
    assert response.status_code == 400
    assert "_auth_user_id" not in client.session
    assert not get_user_model().objects.exists()


@pytest.mark.django_db
def test_google_session_login_google_unreachable(settings):
    # Third Party
    from google.auth.exceptions import TransportError

    client = Client()
    with mock.patch("accounts.views.id_token.verify_oauth2_token", side_effect=TransportError("down")):
        response = client.post(reverse("accounts:google-session-login"), {"credential": "token"})
    assert response.status_code == 503


def _google_session_login(settings, email, client=None):
    settings.GOOGLE_OAUTH_CLIENT_ID = "fake-client-id"
    client = client or Client()
    with (
        mock.patch(
            "accounts.views.id_token.verify_oauth2_token", return_value={"email": email, "email_verified": True}
        ),
        mock.patch("accounts.views.google_requests.Request"),
    ):
        response = client.post(reverse("accounts:google-session-login"), {"credential": "token"})
    return client, response


@pytest.mark.django_db
def test_google_session_login_never_creates_accounts(settings):
    get_user_model().objects.create_user("ben", email="ben@example.com", password="pw")
    client, response = _google_session_login(settings, "someone-else@gmail.com")
    assert response.status_code == 403
    assert "_auth_user_id" not in client.session
    assert get_user_model().objects.count() == 1


@pytest.mark.django_db
@pytest.mark.parametrize(
    "stored, google",
    [
        ({"email": "ben@googlemail.com"}, "ben@gmail.com"),
        ({"email": "ben@gmail.com"}, "ben@googlemail.com"),
        ({"email": "Ben@Example.com"}, "ben@example.com"),
    ],
    ids=["gmail-to-googlemail", "googlemail-to-gmail", "case"],
)
def test_google_session_login_finds_existing_account(settings, stored, google):
    user = get_user_model().objects.create_user("ben", email=stored["email"], password="pw")
    client, response = _google_session_login(settings, google)
    assert response.status_code == 200, response.content
    assert client.session["_auth_user_id"] == str(user.pk)
    assert get_user_model().objects.count() == 1


@pytest.mark.django_db
def test_google_session_login_rejects_inactive_account(settings):
    user = get_user_model().objects.create_user("ben", email="ben@example.com", password="pw", is_active=False)
    client, response = _google_session_login(settings, "ben@example.com")
    assert response.status_code == 403
    assert "_auth_user_id" not in client.session
    user.refresh_from_db()
    assert not user.is_active


@pytest.mark.django_db
def test_google_session_login_prefers_active_account_when_several_match(settings):
    get_user_model().objects.create_user("old", email="ben@gmail.com", password="pw", is_active=False)
    active = get_user_model().objects.create_user("ben", email="ben@googlemail.com", password="pw")
    client, response = _google_session_login(settings, "ben@gmail.com")
    assert response.status_code == 200
    assert client.session["_auth_user_id"] == str(active.pk)


@pytest.mark.django_db
def test_google_session_login_ignores_usernames(settings):
    # Anyone can pick a username that looks like an email; only the email field counts
    get_user_model().objects.create_user("ben@gmail.com", email="", password="pw")
    client, response = _google_session_login(settings, "ben@gmail.com")
    assert response.status_code == 403
    assert "_auth_user_id" not in client.session


@pytest.mark.django_db
def test_authorize_page_shows_who_you_are_signed_in_as():
    user = get_user_model().objects.create_user("cook", email="cook@example.com", password="pw")
    client = Client()
    client_id = _register(client, _discover(client))
    client.force_login(user)

    params = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": CALLBACK,
        "scope": "mcp",
        "code_challenge": "x" * 43,
        "code_challenge_method": "S256",
    }
    response = client.get(reverse("oauth2_provider:authorize"), params)

    assert response.status_code == 200
    page = response.content.decode()
    assert "Signed in as <strong>cook</strong>" in page
    assert "cook@example.com" in page
    # Switching account goes via the login page and comes back to this same request
    switch = urlparse(re.search(r'href="([^"]*)">Use a different account', page).group(1).replace("&amp;", "&"))
    assert switch.path == reverse("accounts:login")
    (next_url,) = parse_qs(switch.query)["next"]
    next_parsed = urlparse(next_url)
    assert next_parsed.path == reverse("oauth2_provider:authorize")
    assert {k: v[0] for k, v in parse_qs(next_parsed.query).items()} == params


def _csrf_token(page):
    return re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', page).group(1)


@pytest.mark.django_db
def test_an_old_authorise_page_cant_approve_for_an_account_signed_in_since():
    """Allow on a page showing one account must not grant access to another signed in from a different tab."""
    users = get_user_model().objects
    users.create_user("cook", password="pw")
    users.create_user("other", password="pw")
    client = Client(enforce_csrf_checks=True)
    client_id = _register(client, _discover(client))
    login_url = reverse("accounts:login")

    def sign_in(username):
        token = _csrf_token(client.get(login_url).content.decode())
        response = client.post(login_url, {"username": username, "password": "pw", "csrfmiddlewaretoken": token})
        assert response.status_code == 302

    params = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": CALLBACK,
        "scope": "mcp",
        "code_challenge": "x" * 43,
        "code_challenge_method": "S256",
    }
    authorize_url = reverse("oauth2_provider:authorize")

    sign_in("cook")
    page = client.get(authorize_url, params).content.decode()
    assert "Signed in as <strong>cook</strong>" in page
    old_token = _csrf_token(page)

    # Another tab signs in as someone else, then the first tab's Allow is clicked
    sign_in("other")
    response = client.post(authorize_url, {**params, "allow": "Authorize", "csrfmiddlewaretoken": old_token})

    # Signing in issues a new CSRF token, so the old page's form is refused and nothing is granted
    assert response.status_code == 403
    assert not Grant.objects.exists()
