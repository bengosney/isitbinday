# Standard Library
from datetime import timedelta
from decimal import Decimal, InvalidOperation

# Django
from django.core.exceptions import ValidationError
from django.core.validators import URLValidator
from django.db import IntegrityError, transaction
from django.db.models import Q

# Third Party
from mcp_server import MCPToolset

# Locals
from . import models, serializers
from .extrators import SchemaOrg, YoastSchemaGraph

MAX_INGREDIENTS = 100
MAX_STEPS = 100
MAX_TEXT = 512  # matches max_length on Recipe.description and Step.description


def _recipe_data(recipe: models.Recipe) -> dict:
    data = dict(serializers.RecipeSerializer(recipe).data)
    # Steps have no position field, so keep them in the order they were saved.
    data["steps"] = sorted(data["steps"], key=lambda s: s["id"])
    data["ingredients"] = sorted(data["ingredients"], key=lambda i: i["id"])
    return data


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
        (e.g. "g", "tbsp", "ml"; use "of" for countable things like "2 of eggs").
        Each ingredient name may appear once.
        steps is the method, one string per step, in order. Each step must be different.
        description and each step can be at most 512 characters.
        """
        user = self._user()
        self._validate(ingredients, steps, description, link)

        try:
            with transaction.atomic():
                recipe = models.Recipe.objects.create(
                    owner=user,
                    name=name,
                    description=description,
                    time=timedelta(minutes=time_minutes),
                    link=link,
                )
                for item in ingredients:
                    unit, _ = models.Unit.objects.get_or_create(owner=user, name=(item.get("unit") or "of").strip())
                    models.Ingredient.objects.create(
                        owner=user,
                        recipe=recipe,
                        unit=unit,
                        name=item["name"],
                        quantity=Decimal(str(item.get("quantity", 0))),
                    )
                for step in steps:
                    models.Step.objects.create(owner=user, recipe=recipe, description=step)
        except IntegrityError as e:
            if models.Recipe.objects.filter(owner=user, name=name).exists():
                raise ValueError(f"A recipe called {name!r} already exists") from e
            raise

        return _recipe_data(recipe)

    def _validate(self, ingredients: list[dict], steps: list[str], description: str, link: str) -> None:
        if len(ingredients) > MAX_INGREDIENTS:
            raise ValueError(f"At most {MAX_INGREDIENTS} ingredients")
        if len(steps) > MAX_STEPS:
            raise ValueError(f"At most {MAX_STEPS} steps")
        if len(description) > MAX_TEXT:
            raise ValueError(f"Description is longer than {MAX_TEXT} characters")
        if link:
            try:
                URLValidator(schemes=["http", "https"])(link)
            except ValidationError as e:
                raise ValueError(f"Not a valid link: {link!r}") from e
        self._validate_ingredients(ingredients)
        self._validate_steps(steps)

    def _validate_ingredients(self, ingredients: list[dict]) -> None:
        names = set()
        for item in ingredients:
            name = item.get("name")
            if not name:
                raise ValueError("Every ingredient needs a name")
            if name in names:
                raise ValueError(f"Ingredient {name!r} is listed twice; combine them into one")
            names.add(name)
            try:
                Decimal(str(item.get("quantity", 0)))
            except InvalidOperation as e:
                raise ValueError(f"Bad quantity for {name!r}") from e

    def _validate_steps(self, steps: list[str]) -> None:
        if len(set(steps)) != len(steps):
            raise ValueError("Two steps have exactly the same text")
        for i, step in enumerate(steps, 1):
            if len(step) > MAX_TEXT:
                raise ValueError(f"Step {i} is longer than {MAX_TEXT} characters")
