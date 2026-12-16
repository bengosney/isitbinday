# Standard Library
import logging

# Django
from django.conf import settings
from django.contrib.auth import login
from django.contrib.auth.decorators import login_not_required
from django.contrib.auth import views as auth_views
from django.http import JsonResponse
from django.utils.decorators import method_decorator
from django.utils.http import url_has_allowed_host_and_scheme
from django.views import View
from django.contrib.auth import get_user_model
from django.contrib.auth.models import User
from django.db import IntegrityError, transaction
from django.db.models import Q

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


GMAIL_DOMAINS = ("gmail.com", "googlemail.com")


class UsernameTakenError(Exception):
    """A Google sign-up's username is already used by an account with a different email."""


def google_email_aliases(email: str) -> list[str]:
    """Every address that means the same Google account (gmail.com and googlemail.com are interchangeable)."""
    local, _, domain = email.strip().rpartition("@")
    if domain.lower() in GMAIL_DOMAINS:
        return [f"{local}@{d}" for d in GMAIL_DOMAINS]
    return [email.strip()]


def find_user_for_google_email(email: str) -> User | None:
    """The existing user whose email is this Google address, ignoring case and gmail aliases.

    Only the email field counts: a username is just a name someone picked, not proof they own the address.
    If more than one matches, prefer an active account, then the oldest.
    """
    query = Q()
    for alias in google_email_aliases(email):
        query |= Q(email__iexact=alias)
    matches = list(get_user_model().objects.filter(query).order_by("-is_active", "pk")[:2])
    if len(matches) > 1:
        logger.warning("Several users share a Google address; using user %s", matches[0].pk)
    return matches[0] if matches else None


def user_for_google_email(email: str, first_name: str = "", last_name: str = "") -> User:
    """Find or create the user for a verified Google email address, and make sure they're active.

    Used by the app's own Google login, where signing in with Google also signs you up.
    """
    user = find_user_for_google_email(email)
    if user is None:
        try:
            with transaction.atomic():
                user = get_user_model().objects.create(
                    email=email,
                    username=email,
                    first_name=first_name,
                    last_name=last_name,
                    is_active=True,
                )
        except IntegrityError:
            # Another request signed the same person up first; use that account. If nothing matches the
            # email, the username is taken by someone else, and that account isn't ours to sign in to.
            user = find_user_for_google_email(email)
            if user is None:
                raise UsernameTakenError(email) from None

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

        try:
            user = user_for_google_email(email, first_name, last_name)
        except UsernameTakenError:
            return Response(
                {"error": "That username is already taken by another account"}, status=status.HTTP_400_BAD_REQUEST
            )

        refresh = RefreshToken.for_user(user)
        return Response(
            {
                "refresh": str(refresh),
                "access": str(refresh.access_token),
            }
        )


# Our dispatch() override hides the login_not_required mark Django puts on LoginView's own
@method_decorator(login_not_required, name="dispatch")
class LoginView(auth_views.LoginView):
    """Browser sign-in page, used by the OAuth authorize flow (e.g. when connecting Claude)."""

    template_name = "accounts/login.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["google_client_id"] = settings.GOOGLE_OAUTH_CLIENT_ID
        return context

    def dispatch(self, request, *args, **kwargs):
        response = super().dispatch(request, *args, **kwargs)
        # Google's sign-in popup has to report back to this page. Django's default
        # Cross-Origin-Opener-Policy (same-origin) cuts that link, so the popup ends on a
        # blank page. SecurityMiddleware only sets the header when it isn't already there.
        response.headers["Cross-Origin-Opener-Policy"] = "same-origin-allow-popups"
        return response


@method_decorator(login_not_required, name="dispatch")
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

        # Only ever sign in to an account that already exists. Creating one here would quietly
        # attach whatever the user then authorises (e.g. Claude) to a new, empty account.
        user = find_user_for_google_email(email)
        if user is None or not user.is_active:
            logger.info("Google sign-in matched no active account")
            return JsonResponse(
                {"error": f"There's no active Is it bin day account for {email}. Sign in with your username instead."},
                status=403,
            )
        login(request, user, backend="django.contrib.auth.backends.ModelBackend")

        next_url = request.POST.get("next", "")
        if not url_has_allowed_host_and_scheme(
            next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
        ):
            next_url = "/"
        return JsonResponse({"next": next_url})
