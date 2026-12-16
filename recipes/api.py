# Django
from django.core.exceptions import PermissionDenied

# Third Party
from rest_framework import permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

# First Party
from tasks.permissions import IsOwner

# Locals
from . import models, serializers
from .extrators import SchemaOrg, YoastSchemaGraph


class BaseViewSet(viewsets.ModelViewSet):
    def get_queryset(self):
        return super().get_queryset().filter(owner=self.request.user)

    def perform_create(self, serializer):
        serializer.save(owner=self.request.user)


class IngredientViewSet(BaseViewSet):
    """ViewSet for the ingredient class."""

    queryset = models.Ingredient.objects.all()
    serializer_class = serializers.IngredientSerializer
    permission_classes = [permissions.IsAuthenticated, IsOwner]


class RecipeViewSet(BaseViewSet):
    """ViewSet for the recipe class."""

    queryset = models.Recipe.objects.all()
    serializer_class = serializers.RecipeSerializer
    permission_classes = [permissions.IsAuthenticated, IsOwner]
    lookup_field = "slug"

    def get_serializer_class(self):
        # The list is for browsing; fetch a recipe by slug for its ingredients and steps
        if self.action == "list":
            return serializers.RecipeListSerializer
        return serializers.RecipeSerializer

    def get_queryset(self):
        queryset = super().get_queryset()
        if self.action != "list":
            # A single recipe is returned with its ingredients and steps
            queryset = queryset.prefetch_related("ingredients__unit", "steps")
        return queryset

    @action(detail=False, methods=["put", "post"])
    def from_url(self, request):
        user = request.user
        if user is None:
            raise PermissionDenied

        serializer = serializers.RecipeURLSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)
        url = serializer.validated_data["url"]
        found = 0
        for extractor_class in [SchemaOrg, YoastSchemaGraph]:
            found = extractor_class(user).extract(url)
            if found:
                break

        return Response({"found": found})


class UnitViewSet(BaseViewSet):
    """ViewSet for the unit class."""

    queryset = models.Unit.objects.all()
    serializer_class = serializers.UnitSerializer
    permission_classes = [permissions.IsAuthenticated, IsOwner]


class StepViewSet(BaseViewSet):
    """ViewSet for the step class."""

    queryset = models.Step.objects.all()
    serializer_class = serializers.StepSerializer
    permission_classes = [permissions.IsAuthenticated, IsOwner]
