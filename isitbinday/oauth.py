"""OAuth 2.0 server for MCP clients such as Claude.

Discovery works like this:

1. An unauthenticated request to the MCP endpoint gets a 401 whose
   ``WWW-Authenticate`` header points at the protected-resource metadata (RFC 9728)
   for that endpoint.
2. That document names this site as the authorization server, whose own
   metadata (RFC 8414) lists the authorize, token and registration endpoints.
3. The client registers itself (RFC 7591 dynamic client registration), sends
   the user to sign in and approve, and then calls the MCP endpoint with the
   access token it gets back.
"""

# Django
from django.conf import settings
from django.urls import include, path, reverse

# Third Party
from oauth2_provider import urls as oauth2_urls
from oauth2_provider.contrib.rest_framework import OAuth2ProtectedResourceAuthentication


class MCPOAuth2Authentication(OAuth2ProtectedResourceAuthentication):
    """Accept OAuth access tokens on the MCP endpoint, and say where to get one."""

    def get_resource_metadata_url(self, request):
        # The path-component form, so the metadata's ``resource`` is exactly the
        # MCP endpoint's URL, which is what clients check it against.
        return request.build_absolute_uri(
            reverse(
                "oauth2_provider:oauth-resource-metadata-path",
                kwargs={"resource_path": settings.DJANGO_MCP_ENDPOINT},
            )
        )


# Discovery documents live at the site root; the OAuth endpoints live under /o/.
urlpatterns = [
    path(
        "",
        include(
            (
                oauth2_urls.metadata_urlpatterns
                + [path("o/", include(oauth2_urls.base_urlpatterns + oauth2_urls.dcr_urlpatterns))],
                "oauth2_provider",
            )
        ),
    ),
]
