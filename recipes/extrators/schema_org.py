# Standard Library
import json

# Django
from django.contrib.auth.models import User
from django.db import transaction

# Third Party
from minestrone import HTML

# Locals
from ..services import save_imported_recipe
from .utils import get_raw_html, parse_ingredient, parse_isoduration


class SchemaOrg:
    def __init__(self, owner: User) -> None:
        self.owner = owner

    @transaction.atomic
    def parse(self, raw_html: str, url: str | None = None) -> int:
        """Save every recipe on the page, or nothing if any part fails."""
        found = 0
        for e in HTML(raw_html).query('script[type="application/ld+json"]'):
            data = json.loads(e.text or "")

            if "@type" not in data or f"{data['@type']}".lower() != "recipe":
                continue

            found += 1
            save_imported_recipe(
                self.owner,
                name=data["name"],
                description=data["description"],
                time=parse_isoduration(data.get("cookTime", 0)) + parse_isoduration(data.get("prepTime", 0)),
                link=url,
                ingredients=[parse_ingredient(i) for i in data["recipeIngredient"]],
                steps=[instruction["text"] for instruction in data["recipeInstructions"]],
            )

        return found

    def extract(self, url: str) -> int:
        raw_html = get_raw_html(url)
        return self.parse("".join(raw_html), url)
