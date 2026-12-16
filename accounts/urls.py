# Django
from django.urls import path

# Locals
from . import views

urlpatterns = [
    path("create/", views.UserCreate.as_view(), name="create"),
    path("activate/", views.UserActivate.as_view(), name="activate"),
    path("google-login/", views.GoogleJWTLogin.as_view(), name="google-login"),
    path("login/", views.LoginView.as_view(), name="login"),
    path("google-session-login/", views.GoogleSessionLogin.as_view(), name="google-session-login"),
]

app_name = "accounts"
