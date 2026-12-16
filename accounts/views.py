# Standard Library
import logging

# Django
from django.conf import settings
from django.contrib.auth import login
from django.contrib.auth import views as auth_views
from django.http import JsonResponse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views import View
from django.contrib.auth import get_user_model
from django.contrib.auth.models import User

# Third Party
from google.auth import exceptions as google_exceptions
from google.auth.transport import requests as google_requests
from google.oauth2 import id_token
from rest_framework import generics, status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.tokens import RefreshToken

# Locals
from .serializers import AcctivateSerializer, GoogleJWTLoginSerializer, UserSerializer

logger = logging.getLogger(__name__)


def user_for_google_email(email: str, first_name: str = "", last_name: str = "") -> User:
    """Find or create the user for a verified Google email address, and make sure they're active."""
    user_model = get_user_model()
    try:
        if not email.endswith("@gmail.com"):
            raise user_model.DoesNotExist
        user = user_model.objects.get(email=email.replace("@gmail.com", "@googlemail.com"))
    except user_model.DoesNotExist:
        user, _ = user_model.objects.get_or_create(
            email=email,
            defaults={
                "username": email,
                "first_name": first_name,
                "last_name": last_name,
                "is_active": True,
            },
        )

    if not user.is_active:
        user.is_active = True
        user.save()

    return user


class UserCreate(generics.CreateAPIView):
    queryset = User.objects.all()
    serializer_class = UserSerializer
    permission_classes = (AllowAny,)


class UserActivate(generics.CreateAPIView):
    queryset = User.objects.all()
    serializer_class = AcctivateSerializer
    permission_classes = (AllowAny,)


class GoogleJWTLogin(APIView):
    permission_classes = (AllowAny,)
    serializer_class = GoogleJWTLoginSerializer

    def get_serializer(self, *args, **kwargs):
        return self.serializer_class(*args, **kwargs)

    def post(self, request):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        token = serializer.validated_data["token"]

        try:
            idinfo = id_token.verify_oauth2_token(
                token,
                google_requests.Request(),
                audience=settings.GOOGLE_OAUTH_CLIENT_ID,
            )
            email = idinfo["email"]
            first_name = idinfo.get("given_name", "")
            last_name = idinfo.get("family_name", "")
        except Exception as e:
            return Response({"error": f"Invalid token: {e}"}, status=status.HTTP_400_BAD_REQUEST)

        user = user_for_google_email(email, first_name, last_name)

        refresh = RefreshToken.for_user(user)
        return Response(
            {
                "refresh": str(refresh),
                "access": str(refresh.access_token),
            }
        )


class LoginView(auth_views.LoginView):
    """Browser sign-in page, used by the OAuth authorize flow (e.g. when connecting Claude)."""

    template_name = "accounts/login.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["google_client_id"] = settings.GOOGLE_OAUTH_CLIENT_ID
        return context


class GoogleSessionLogin(View):
    """Exchange a Google ID token from the sign-in page for a Django session."""

    def post(self, request):
        token = request.POST.get("credential", "")
        try:
            idinfo = id_token.verify_oauth2_token(
                token,
                google_requests.Request(),
                audience=settings.GOOGLE_OAUTH_CLIENT_ID,
            )
        except google_exceptions.TransportError:
            logger.exception("Couldn't reach Google to verify a sign-in")
            return JsonResponse({"error": "Couldn't reach Google, try again in a moment"}, status=503)
        except Exception:
            logger.info("Rejected Google sign-in token", exc_info=True)
            return JsonResponse({"error": "Invalid Google sign-in"}, status=400)

        email = idinfo.get("email")
        if not email or idinfo.get("email_verified") is not True:
            return JsonResponse({"error": "Google didn't confirm a verified email address"}, status=400)

        user = user_for_google_email(email, idinfo.get("given_name", ""), idinfo.get("family_name", ""))
        login(request, user, backend="django.contrib.auth.backends.ModelBackend")

        next_url = request.POST.get("next", "")
        if not url_has_allowed_host_and_scheme(
            next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
        ):
            next_url = "/"
        return JsonResponse({"next": next_url})
