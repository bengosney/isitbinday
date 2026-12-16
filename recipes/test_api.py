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


TOAST = {
    "name": "Toast",
    "time": "00:05:00",
    "description": "Hot bread",
    "link": "https://example.com/toast",
    "ingredients": [
        {"name": "bread", "quantity": 2},
        {"name": "butter", "quantity": 10, "unit_name": "g"},
        {"name": "salt", "quantity": "0.333", "unit_name": "tsp"},
    ],
    "steps": [{"description": "Toast it."}, {"description": "Butter it."}, {"description": "Eat it."}],
}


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


def _create(client, **changes):
    response = client.post(reverse("recipe-list"), {**TOAST, **changes}, format="json")
    assert response.status_code == 201, response.content
    return response.json()


@pytest.mark.django_db
def test_create_with_ingredients_and_steps_in_order(client, user):
    data = _create(client)
    assert [i["name"] for i in data["ingredients"]] == ["bread", "butter", "salt"]
    assert [i["position"] for i in data["ingredients"]] == [1, 2, 3]
    assert [i["unit_name"] for i in data["ingredients"]] == ["of", "g", "tsp"]
    assert data["ingredients"][2]["quantity"] == "0.33"  # rounded to the 2 places the database keeps
    assert [s["description"] for s in data["steps"]] == ["Toast it.", "Butter it.", "Eat it."]
    assert set(Unit.objects.filter(owner=user).values_list("name", flat=True)) == {"of", "g", "tsp"}
    assert Ingredient.objects.filter(owner=user).count() == 3
    assert Step.objects.filter(owner=user).count() == 3


@pytest.mark.django_db
def test_detail_has_everything(client):
    slug = _create(client)["slug"]
    data = client.get(_detail(slug)).json()
    assert [i["name"] for i in data["ingredients"]] == ["bread", "butter", "salt"]
    assert [s["description"] for s in data["steps"]] == ["Toast it.", "Butter it.", "Eat it."]


@pytest.mark.django_db
def test_other_users_cant_see_it(client):
    _create(client)
    other = APIClient()
    other.force_authenticate(User.objects.create_user("other", password="pw"))
    assert other.get(_detail("toast")).status_code == 404


@pytest.mark.django_db
def test_duplicate_name_is_a_400(client):
    _create(client)
    response = client.post(reverse("recipe-list"), TOAST, format="json")
    assert response.status_code == 400
    assert "name" in response.json()


@pytest.mark.django_db
def test_rename_to_an_existing_name_is_a_400(client):
    _create(client, name="Beans")
    slug = _create(client)["slug"]
    assert client.patch(_detail(slug), {"name": "Beans"}, format="json").status_code == 400


@pytest.mark.django_db
def test_patch_steps_only_replaces_steps(client):
    slug = _create(client)["slug"]
    response = client.patch(_detail(slug), {"steps": [{"description": "Just eat the bread."}]}, format="json")
    assert response.status_code == 200, response.content
    data = response.json()
    assert [s["description"] for s in data["steps"]] == ["Just eat the bread."]
    assert len(data["ingredients"]) == 3
    assert Step.objects.count() == 1


@pytest.mark.django_db
def test_patch_name_keeps_lists(client):
    slug = _create(client)["slug"]
    data = client.patch(_detail(slug), {"name": "Better toast"}, format="json").json()
    assert data["name"] == "Better toast"
    assert len(data["ingredients"]) == 3
    assert len(data["steps"]) == 3


@pytest.mark.django_db
def test_put_reorders(client):
    created = _create(client)
    body = {**TOAST, "ingredients": list(reversed(TOAST["ingredients"])), "steps": TOAST["steps"][::-1]}
    data = client.put(_detail(created["slug"]), body, format="json").json()
    assert [i["name"] for i in data["ingredients"]] == ["salt", "butter", "bread"]
    assert [s["description"] for s in data["steps"]] == ["Eat it.", "Butter it.", "Toast it."]


@pytest.mark.django_db
def test_list_is_a_summary(client):
    _create(client)
    _create(client, name="Beans")
    response = client.get(reverse("recipe-list"))
    assert response.status_code == 200
    results = response.json()["results"]
    assert [r["name"] for r in results] == ["Beans", "Toast"]
    assert set(results[0]) == {"id", "name", "slug", "description", "time", "link", "created", "last_updated"}


@pytest.mark.django_db
def test_list_only_mine(client):
    _create(client)
    other = APIClient()
    other.force_authenticate(User.objects.create_user("other", password="pw"))
    assert other.get(reverse("recipe-list")).json()["results"] == []


@pytest.mark.django_db
def test_name_clash_found_at_save_is_still_a_400(client, monkeypatch):
    # Another request saves the same name between validation and the insert
    _create(client)
    monkeypatch.setattr("recipes.serializers.RecipeSerializer.validate_name", lambda self, value: value)
    response = client.post(reverse("recipe-list"), TOAST, format="json")
    assert response.status_code == 400
    assert "name" in response.json()


@pytest.mark.django_db
def test_import_race_updates_the_winner(user, monkeypatch):
    # The other import created "Soup" after our lookup but before our insert
    SchemaOrg(user).parse(_page(["1 l water"], ["Boil."]), "https://e.com/x")
    real_filter = Recipe.objects.filter
    monkeypatch.setattr(
        "recipes.services.Recipe.objects.filter",
        lambda *a, **k: real_filter(*a, **k).none() if k.get("name") == "Soup" else real_filter(*a, **k),
    )
    SchemaOrg(user).parse(_page(["2 l water"], ["Boil.", "Season."]), "https://e.com/x")
    recipe = Recipe.objects.get(name="Soup")
    assert [s.description for s in recipe.steps.all()] == ["Boil.", "Season."]
    assert Recipe.objects.count() == 1


@pytest.mark.django_db
def test_huge_quantity_is_a_400(client):
    response = client.post(
        reverse("recipe-list"),
        {**TOAST, "ingredients": [{"name": "flour", "quantity": "1e40"}]},
        format="json",
    )
    assert response.status_code == 400
    assert "ingredients" in response.json()


@pytest.mark.django_db
def test_step_endpoint_ignores_position(client, user):
    recipe = Recipe.objects.create(owner=user, name="Toast")
    client.post(reverse("step-list"), {"recipe": recipe.pk, "description": "First."}, format="json")
    response = client.post(
        reverse("step-list"), {"recipe": recipe.pk, "description": "Second.", "position": 1}, format="json"
    )
    assert response.status_code == 201
    assert [(s.description, s.position) for s in recipe.steps.all()] == [("First.", 1), ("Second.", 2)]


@pytest.mark.django_db
def test_detail_children_keep_their_old_fields(client):
    data = client.get(_detail(_create(client)["slug"])).json()
    for row in data["ingredients"] + data["steps"]:
        assert {"id", "recipe", "created", "last_updated", "position"} <= set(row)


@pytest.mark.django_db
def test_import_from_url_fetches_fresh_each_time(user, monkeypatch):
    # Local
    from .extrators import import_recipes_from_url

    pages = iter([_page(["1 l water"], ["Boil."]), _page(["1 l water"], ["Boil.", "Season."])])
    fetched = []

    def fake_get(url, **kwargs):
        fetched.append(url)
        body = next(pages).encode()
        return type(
            "Resp",
            (),
            {
                "__enter__": lambda self: self,
                "__exit__": lambda self, *a: None,
                "raise_for_status": lambda self: None,
                "iter_content": lambda self, size: [body],
                "encoding": "utf-8",
                "apparent_encoding": "utf-8",
            },
        )()

    monkeypatch.setattr("recipes.extrators.utils.requests.get", fake_get)
    assert import_recipes_from_url(user, "https://e.com/soup") == 1
    assert import_recipes_from_url(user, "https://e.com/soup") == 1
    assert fetched == ["https://e.com/soup", "https://e.com/soup"]  # one fetch per import, not cached
    assert [s.description for s in Recipe.objects.get(name="Soup").steps.all()] == ["Boil.", "Season."]
