# Standard Library
from unittest import mock

# Django
from django.contrib.auth import get_user_model
from django.urls import reverse

# Third Party
import pytest
from rest_framework.test import APIClient


@pytest.mark.django_db
def test_google_login_missing_token():
    url = reverse("accounts:google-login")
    client = APIClient()
    response = client.post(url, {})
    assert response.status_code == 400
    assert "token" in response.data


@pytest.mark.django_db
def test_google_login_invalid_token():
    url = reverse("accounts:google-login")
    client = APIClient()
    with mock.patch("accounts.views.id_token.verify_oauth2_token", side_effect=Exception("bad token")):
        response = client.post(url, {"token": "invalid"})
    assert response.status_code == 400
    assert "error" in response.data


@pytest.mark.django_db
def test_google_login_valid_token_creates_user(settings):
    url = reverse("accounts:google-login")
    client = APIClient()
    user_model = get_user_model()
    fake_idinfo = {
        "email": "testuser@gmail.com",
        "given_name": "Test",
        "family_name": "User",
    }
    settings.GOOGLE_OAUTH_CLIENT_ID = "fake-client-id"
    with mock.patch("accounts.views.id_token.verify_oauth2_token", return_value=fake_idinfo):
        with mock.patch("accounts.views.google_requests.Request"):
            response = client.post(url, {"token": "valid"})
    assert response.status_code == 200
    data = response.json()
    assert "access" in data
    assert "refresh" in data
    assert user_model.objects.filter(email="testuser@gmail.com").exists()


@pytest.mark.django_db
def test_google_login_existing_user(settings):
    url = reverse("accounts:google-login")
    client = APIClient()
    user_model = get_user_model()
    user_model.objects.create_user(
        email="testuser@gmail.com",
        username="testuser@gmail.com",
        first_name="Test",
        last_name="User",
        password="pass",
        is_active=True,
    )
    fake_idinfo = {
        "email": "testuser@gmail.com",
        "given_name": "Test",
        "family_name": "User",
    }
    settings.GOOGLE_OAUTH_CLIENT_ID = "fake-client-id"
    with mock.patch("accounts.views.id_token.verify_oauth2_token", return_value=fake_idinfo):
        with mock.patch("accounts.views.google_requests.Request"):
            response = client.post(url, {"token": "valid"})
    assert response.status_code == 200
    data = response.json()
    assert "access" in data
    assert "refresh" in data


@pytest.mark.django_db
def test_google_login_existing_user_alias(settings):
    url = reverse("accounts:google-login")
    client = APIClient()
    user_model = get_user_model()
    user_model.objects.create_user(
        email="testuser@googlemail.com",
        username="testuser@googlemail.com",
        first_name="Test",
        last_name="User",
        password="pass",
        is_active=True,
    )
    fake_idinfo = {
        "email": "testuser@gmail.com",
        "given_name": "Test",
        "family_name": "User",
    }
    settings.GOOGLE_OAUTH_CLIENT_ID = "fake-client-id"
    with mock.patch("accounts.views.id_token.verify_oauth2_token", return_value=fake_idinfo):
        with mock.patch("accounts.views.google_requests.Request"):
            response = client.post(url, {"token": "valid"})
    assert response.status_code == 200
    data = response.json()
    assert "access" in data
    assert "refresh" in data


@pytest.mark.django_db
def test_google_login_googlemail_token_finds_gmail_account(settings):
    user_model = get_user_model()
    user_model.objects.create_user(username="testuser@gmail.com", email="testuser@gmail.com", password="pass")
    settings.GOOGLE_OAUTH_CLIENT_ID = "fake-client-id"
    with mock.patch("accounts.views.id_token.verify_oauth2_token", return_value={"email": "testuser@googlemail.com"}):
        with mock.patch("accounts.views.google_requests.Request"):
            response = APIClient().post(reverse("accounts:google-login"), {"token": "valid"})
    assert response.status_code == 200
    assert user_model.objects.count() == 1


@pytest.mark.django_db
def test_google_login_signup_race_uses_existing_account(settings):
    # Another request creates the user between our lookup and our insert
    user_model = get_user_model()
    existing = user_model.objects.create_user(username="new@example.com", email="new@example.com", password="pass")
    settings.GOOGLE_OAUTH_CLIENT_ID = "fake-client-id"
    with (
        mock.patch("accounts.views.find_user_for_google_email", side_effect=[None, existing]),
        mock.patch("accounts.views.id_token.verify_oauth2_token", return_value={"email": "new@example.com"}),
        mock.patch("accounts.views.google_requests.Request"),
    ):
        response = APIClient().post(reverse("accounts:google-login"), {"token": "valid"})
    assert response.status_code == 200
    assert user_model.objects.count() == 1


@pytest.mark.django_db
def test_google_login_does_not_take_over_a_username(settings):
    # Someone else picked this address as their username; Google sign-up mustn't log into their account
    user_model = get_user_model()
    user_model.objects.create_user(username="new@example.com", email="other@example.com", password="pass")
    settings.GOOGLE_OAUTH_CLIENT_ID = "fake-client-id"
    with (
        mock.patch("accounts.views.id_token.verify_oauth2_token", return_value={"email": "new@example.com"}),
        mock.patch("accounts.views.google_requests.Request"),
    ):
        response = APIClient().post(reverse("accounts:google-login"), {"token": "valid"})
    assert response.status_code == 400
    assert "access" not in response.json()
