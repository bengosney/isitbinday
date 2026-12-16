# Django
from django.contrib.auth.models import User
from django.urls import reverse

# Third Party
import pytest
from rest_framework.test import APIClient


@pytest.fixture
def user(db):
    return User.objects.create_user("cook", password="pw")


@pytest.fixture
def client(user):
    client = APIClient()
    client.force_authenticate(user)
    return client


@pytest.mark.django_db
def test_create_without_time(client):
    response = client.post(reverse("recipe-list"), {"name": "Quick"}, format="json")
    assert response.status_code == 201, response.content
    assert response.json()["time"] == "00:00:00"
