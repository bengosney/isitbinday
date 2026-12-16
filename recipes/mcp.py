# Standard Library
from datetime import timedelta

# Django
from django.db import IntegrityError
from django.db.models import Q

# Third Party
from mcp_server import MCPToolset

# Locals
from . import models, serializers
from .extrators import SchemaOrg, YoastSchemaGraph


def _recipe_data(recipe: models.Recipe) -> dict:
    return dict(serializers.RecipeSerializer(recipe).data)


class RecipeTools(MCPToolset):
    """MCP tools for the signed-in user's recipes."""

    def _user(self):
        user = getattr(self.request, "user", None)
        if user is None or not user.is_authenticated:
            raise PermissionError("Not authenticated")
        return user

    def _recipes(self):
        return models.Recipe.objects.filter(owner=self._user())

    def list_recipes(self, search: str = "", limit: int = 25) -> list[dict]:
        """List my recipes, newest first. Optionally filter by text in the name, description or ingredients.

        Returns name, slug, description and cooking time in minutes for each one.
        """
        qs = self._recipes()
        if search:
            qs = qs.filter(
                Q(name__icontains=search) | Q(description__icontains=search) | Q(ingredients__name__icontains=search)
            ).distinct()
        qs = qs.order_by("-created")[: max(1, min(limit, 100))]
        return [
            {
                "name": r.name,
                "slug": r.slug,
                "description": r.description,
                "time_minutes": int(r.time.total_seconds() // 60) if r.time else 0,
            }
            for r in qs
        ]

    def get_recipe(self, slug: str) -> dict:
        """Get one of my recipes in full, with its ingredients and steps, by its slug."""
        recipe = self._recipes().filter(slug=slug).first()
        if recipe is None:
            raise ValueError(f"No recipe with slug {slug!r}")
        return _recipe_data(recipe)

    def import_recipe_from_url(self, url: str) -> dict:
        """Import a recipe from a web page into my recipes, using the page's schema.org recipe data."""
        user = self._user()
        found = 0
        for extractor_class in [SchemaOrg, YoastSchemaGraph]:
            found = extractor_class(user).extract(url)
            if found:
                break
        return {"found": found}

    def create_recipe(
        self,
        name: str,
        ingredients: list[dict],
        steps: list[str],
        description: str = "",
        time_minutes: int = 0,
        link: str = "",
    ) -> dict:
        """Save a new recipe to my recipes.

        ingredients is a list of objects with "name", "quantity" (a number) and "unit"
        (e.g. "g", "tbsp", "ml"; use "of" for countable things like "2 of eggs"), in order.
        steps is the method, one string per step, in order.
        description and each step can be at most 512 characters; up to 200 ingredients and steps.
        """
        serializer = serializers.RecipeSerializer(
            data={
                "name": name,
                "description": description,
                "time": timedelta(minutes=time_minutes),
                "link": link,
                "ingredients": [
                    {"name": i.get("name"), "quantity": i.get("quantity", 0), "unit_name": i.get("unit") or "of"}
                    for i in ingredients
                ],
                "steps": [{"description": step} for step in steps],
            },
            context={"request": self.request},
        )
        if not serializer.is_valid():
            raise ValueError(f"Can't save that recipe: {serializer.errors}")
        try:
            recipe = serializer.save(owner=self._user())
        except IntegrityError as e:
            # Same name saved by another request since we checked
            raise ValueError(f"A recipe called {name!r} already exists") from e
        return _recipe_data(recipe)
