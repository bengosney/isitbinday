# Standard Library
import json
import re
from fractions import Fraction

# Django
from django.contrib.auth.models import User
from django.db import transaction

# Third Party
from minestrone import HTML

# Locals
from ..models import Ingredient, Recipe, Step, Unit
from .utils import get_raw_html, parse_isoduration, un_unicode


class YoastSchemaGraph:
    def __init__(self, owner: User) -> None:
        self.owner = owner

    @transaction.atomic
    def parse(self, raw_html: str, url: str | None = None) -> int:
        """Save every recipe on the page, or nothing if any part fails."""
        ingredient_regex = re.compile(r"^(([\d\.\/]+)\s*([\w,\.]+))\s+(.+)$")
        default_unit, _ = Unit.objects.get_or_create(owner=self.owner, name="of")

        html = HTML(raw_html)
        found = 0
        for e in html.query('script[type="application/ld+json"]'):
            data = json.loads(e.text or "")

            graph = data.get("@graph", [])
            if not graph:
                continue

            for node in graph:
                if not isinstance(node, dict) or f"{node.get('@type', '')}".lower() != "recipe":
                    continue

                found += 1
                cook_time = parse_isoduration(node.get("cookTime", 0))
                prep_time = parse_isoduration(node.get("prepTime", 0))

                recipe, _ = Recipe.objects.update_or_create(
                    owner=self.owner,
                    name=node["name"],
                    defaults={
                        "description": node.get("description", ""),
                        "time": cook_time + prep_time,
                        "link": url,
                    },
                )

                for ingredient in node.get("recipeIngredient", []):
                    norm = un_unicode(ingredient)
                    matches = ingredient_regex.match(norm)
                    name = norm
                    defaults = {"unit": default_unit, "quantity": 1}
                    if matches:
                        name = matches[4]
                        if Unit.is_unit(matches[3]):
                            unit, _ = Unit.objects.get_or_create(owner=self.owner, name=matches[3])
                            defaults["unit"] = unit
                        else:
                            name = f"{matches[3]} {name}"

                        defaults["quantity"] = float(Fraction(matches[2]))

                    Ingredient.objects.update_or_create(
                        owner=self.owner,
                        recipe=recipe,
                        name=name,
                        defaults=defaults,
                    )

                for instruction in node.get("recipeInstructions", []):
                    text = instruction["text"] if isinstance(instruction, dict) else instruction
                    Step.objects.get_or_create(
                        owner=self.owner,
                        recipe=recipe,
                        description=text,
                    )

        return found

    def extract(self, url: str) -> int:
        raw_html = get_raw_html(url)
        return self.parse("".join(raw_html), url)
