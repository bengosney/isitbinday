"""Writing a whole recipe in one go, shared by the API, the MCP tools and the URL importers."""

# Standard Library
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal

# Django
from django.db import IntegrityError, transaction

# Locals
from .models import Ingredient, Recipe, Step, Unit

DEFAULT_UNIT = "of"  # for countable things: "2 of eggs"


@dataclass
class IngredientData:
    name: str
    quantity: Decimal | float | int | str = 1
    unit: str = DEFAULT_UNIT


_UNSET = object()


def save_recipe(
    owner,
    *,
    recipe: Recipe | None = None,
    name=_UNSET,
    description=_UNSET,
    time=_UNSET,
    link=_UNSET,
    ingredients: list[IngredientData] | None = None,
    steps: list[str] | None = None,
) -> Recipe:
    """Create a recipe, or update ``recipe``, and replace its ingredients and/or steps.

    Fields left out are unchanged on an update. Passing ``ingredients`` or ``steps`` replaces that
    whole list, in the order given; leaving one out (``None``) keeps what's there. Units are looked up,
    or created, by name for ``owner``.

    The recipe row is locked while its lists are replaced, so two saves of the same recipe at once
    can't interleave their rows.
    """
    fields = {
        key: value
        for key, value in {"name": name, "description": description, "time": time, "link": link}.items()
        if value is not _UNSET
    }
    if "time" in fields and not isinstance(fields["time"], timedelta):
        fields["time"] = timedelta(minutes=int(fields["time"] or 0))

    with transaction.atomic():
        if recipe is None:
            recipe = Recipe.objects.create(owner=owner, **fields)
        else:
            recipe = Recipe.objects.select_for_update().get(pk=recipe.pk)
            for key, value in fields.items():
                setattr(recipe, key, value)
            if fields:
                recipe.save()

        if ingredients is not None:
            recipe.ingredients.all().delete()
            units: dict[str, Unit] = {}
            for position, item in enumerate(ingredients, 1):
                unit_name = (item.unit or DEFAULT_UNIT).strip()
                if unit_name not in units:
                    units[unit_name], _ = Unit.objects.get_or_create(owner=owner, name=unit_name)
                Ingredient.objects.create(
                    owner=owner,
                    recipe=recipe,
                    name=item.name,
                    quantity=Decimal(str(item.quantity)),
                    unit=units[unit_name],
                    position=position,
                )

        if steps is not None:
            recipe.steps.all().delete()
            Step.objects.bulk_create(
                Step(owner=owner, recipe=recipe, description=text, position=position)
                for position, text in enumerate(steps, 1)
            )

    return recipe


def save_imported_recipe(owner, *, name, description, time, link, ingredients, steps) -> Recipe:
    """Save a recipe read from a web page. Importing the same name again replaces it, lists and all."""
    fields = {"name": name, "description": description, "time": time, "link": link}
    existing = Recipe.objects.filter(owner=owner, name=name).first()
    if existing is None:
        try:
            with transaction.atomic():
                return save_recipe(owner, ingredients=ingredients, steps=steps, **fields)
        except IntegrityError:
            # Another import of the same recipe got there first; update that one instead
            existing = Recipe.objects.get(owner=owner, name=name)
    return save_recipe(owner, recipe=existing, ingredients=ingredients, steps=steps, **fields)
