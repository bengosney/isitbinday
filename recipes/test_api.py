# Standard Library
import importlib
import json

# Django
from django.apps import apps
from django.contrib.auth.models import User
from django.urls import reverse

# Third Party
import pytest
from rest_framework.test import APIClient

# Locals
from .extrators import SchemaOrg
from .models import Ingredient, Recipe, Step, Unit


@pytest.fixture
def user(db):
    return User.objects.create_user("cook", password="pw")


@pytest.fixture
def client(user):
    client = APIClient()
    client.force_authenticate(user)
    return client


@pytest.mark.django_db
def test_create_without_time(client):
    response = client.post(reverse("recipe-list"), {"name": "Quick"}, format="json")
    assert response.status_code == 201, response.content
    assert response.json()["time"] == "00:00:00"


def _detail(slug):
    return reverse("recipe-detail", kwargs={"slug": slug})


@pytest.mark.django_db
def test_step_added_through_step_endpoint_goes_last(client, user):
    recipe = Recipe.objects.create(owner=user, name="Toast")
    for text in ["Toast it.", "Butter it.", "Eat it."]:
        response = client.post(reverse("step-list"), {"recipe": recipe.pk, "description": text}, format="json")
        assert response.status_code == 201, response.content
    response = client.post(reverse("step-list"), {"recipe": recipe.pk, "description": "Wash up."}, format="json")
    steps = client.get(_detail(recipe.slug)).json()["steps"]
    assert [s["description"] for s in steps] == ["Toast it.", "Butter it.", "Eat it.", "Wash up."]
    assert [s["position"] for s in steps] == [1, 2, 3, 4]


@pytest.mark.django_db
def test_same_step_text_twice(client, user):
    recipe = Recipe.objects.create(owner=user, name="Risotto")
    for text in ["Stir.", "Add stock.", "Stir."]:
        assert (
            client.post(reverse("step-list"), {"recipe": recipe.pk, "description": text}, format="json").status_code
            == 201
        )
    assert [s.description for s in recipe.steps.all()] == ["Stir.", "Add stock.", "Stir."]


@pytest.mark.django_db
def test_migration_numbers_existing_rows_by_id(user):
    recipe = Recipe.objects.create(owner=user, name="Old")
    other = Recipe.objects.create(owner=user, name="Other")
    unit = Unit.objects.create(owner=user, name="g")
    rows = [
        Step.objects.create(owner=user, recipe=recipe, description="a"),
        Step.objects.create(owner=user, recipe=other, description="x"),
        Step.objects.create(owner=user, recipe=recipe, description="b"),
    ]
    Ingredient.objects.create(owner=user, recipe=recipe, unit=unit, name="flour", quantity=1)
    Step.objects.filter(pk__in=[r.pk for r in rows]).update(position=0)
    Ingredient.objects.update(position=0)

    migration = importlib.import_module("recipes.migrations.0012_ordered_ingredients_and_steps")
    migration.number_existing_rows(apps, None)

    assert [(s.description, s.position) for s in Step.objects.filter(recipe=recipe)] == [("a", 1), ("b", 2)]
    assert Step.objects.get(recipe=other).position == 1
    assert Ingredient.objects.get().position == 1


def _page(ingredients, steps):
    data = {
        "@type": "Recipe",
        "name": "Soup",
        "description": "",
        "recipeIngredient": ingredients,
        "recipeInstructions": [{"text": s} for s in steps],
    }
    return f'<script type="application/ld+json">{json.dumps(data)}</script>'


@pytest.mark.django_db
def test_reimport_replaces_ingredients_and_steps(user):
    SchemaOrg(user).parse(_page(["1 l water", "2 kg carrots"], ["Chop.", "Boil."]), "https://example.com/soup")
    SchemaOrg(user).parse(_page(["1 l water", "1 kg onions"], ["Boil."]), "https://example.com/soup")
    recipe = Recipe.objects.get(owner=user, name="Soup")
    assert [i.name for i in recipe.ingredients.all()] == ["water", "onions"]
    assert [s.description for s in recipe.steps.all()] == ["Boil."]
    assert Recipe.objects.count() == 1


@pytest.mark.django_db
def test_import_keeps_page_order_and_units(user):
    SchemaOrg(user).parse(_page(["200 g flour", "salt to taste", "1/2 tsp salt"], ["Mix.", "Bake."]), "https://e.com/x")
    ingredients = list(Recipe.objects.get(name="Soup").ingredients.select_related("unit"))
    assert [(i.name, float(i.quantity), i.unit.name) for i in ingredients] == [
        ("flour", 200.0, "g"),
        ("salt to taste", 1.0, "of"),
        ("salt", 0.5, "tsp"),
    ]
    assert [i.position for i in ingredients] == [1, 2, 3]


@pytest.mark.django_db
def test_import_plain_counts(user):
    SchemaOrg(user).parse(_page(["2 eggs", "1 onion", "2 large eggs"], ["Mix."]), "https://e.com/x")
    ingredients = Recipe.objects.get(name="Soup").ingredients.select_related("unit")
    assert [(i.name, float(i.quantity), i.unit.name) for i in ingredients] == [
        ("eggs", 2.0, "of"),
        ("onion", 1.0, "of"),
        ("large eggs", 2.0, "of"),
    ]
