# Standard Library
from types import SimpleNamespace

# Django
from django.contrib.auth.models import AnonymousUser, User
from django.test import TestCase

# Third Party
from rest_framework.test import APIClient

# Locals
from .mcp import RecipeTools
from .extrators import SchemaOrg, YoastSchemaGraph
from .models import Recipe, Unit


class RecipeToolsTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("cook", password="pw")
        self.other = User.objects.create_user("someone-else", password="pw")
        self.tools = RecipeTools(request=SimpleNamespace(user=self.user))

    def _create(self, name="Crispy potatoes", **kwargs):
        return self.tools.create_recipe(
            name=name,
            ingredients=[
                {"name": "potatoes", "quantity": 600, "unit": "g"},
                {"name": "dark soy sauce", "quantity": "1", "unit": "tbsp"},
                {"name": "garlic cloves", "quantity": 2},
            ],
            steps=["Parboil the potatoes.", "Fry until dark and crisp."],
            time_minutes=40,
            **kwargs,
        )

    def test_create_recipe(self):
        data = self._create()
        recipe = Recipe.objects.get(slug=data["slug"])
        self.assertEqual(recipe.owner, self.user)
        self.assertEqual(recipe.ingredients.count(), 3)
        self.assertEqual(recipe.steps.count(), 2)
        self.assertEqual(recipe.ingredients.get(name="garlic cloves").unit.name, "of")
        self.assertEqual(recipe.time.total_seconds(), 40 * 60)

    def test_create_duplicate_name_fails(self):
        self._create()
        with self.assertRaises(ValueError):
            self._create()

    def test_list_and_search(self):
        self._create()
        self._create(name="Chips")
        self.assertEqual(len(self.tools.list_recipes()), 2)
        self.assertEqual([r["name"] for r in self.tools.list_recipes(search="chip")], ["Chips"])
        self.assertEqual(len(self.tools.list_recipes(search="soy")), 2)

    def test_only_my_recipes(self):
        slug = self._create()["slug"]
        other_tools = RecipeTools(request=SimpleNamespace(user=self.other))
        self.assertEqual(other_tools.list_recipes(), [])
        with self.assertRaises(ValueError):
            other_tools.get_recipe(slug)

    def test_get_recipe(self):
        slug = self._create()["slug"]
        data = self.tools.get_recipe(slug)
        self.assertEqual(data["name"], "Crispy potatoes")
        self.assertEqual(len(data["ingredients"]), 3)
        self.assertEqual(len(data["steps"]), 2)

    def test_anonymous_is_refused(self):
        tools = RecipeTools(request=SimpleNamespace(user=AnonymousUser()))
        with self.assertRaises(PermissionError):
            tools.list_recipes()


class MCPEndpointTestCase(TestCase):
    def test_requires_auth(self):
        response = APIClient().post("/api/mcp", {}, format="json")
        self.assertIn(response.status_code, (401, 403))


class CreateRecipeValidationTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("cook", password="pw")
        self.tools = RecipeTools(request=SimpleNamespace(user=self.user))

    def _create(self, **kwargs):
        args = {
            "name": "Toast",
            "ingredients": [{"name": "bread", "quantity": 2, "unit": "of"}],
            "steps": ["Toast it."],
        }
        args.update(kwargs)
        return self.tools.create_recipe(**args)

    def test_rejects_bad_link(self):
        with self.assertRaises(ValueError):
            self._create(link="not a url")
        self.assertFalse(Recipe.objects.exists())

    def test_rejects_long_step_instead_of_truncating(self):
        with self.assertRaises(ValueError):
            self._create(steps=["x" * 513])
        self.assertFalse(Recipe.objects.exists())

    def test_rejects_duplicate_ingredient(self):
        with self.assertRaises(ValueError):
            self._create(ingredients=[{"name": "bread", "quantity": 1}, {"name": "bread", "quantity": 1}])

    def test_rejects_too_many_steps(self):
        with self.assertRaises(ValueError):
            self._create(steps=[f"Step {i}" for i in range(101)])

    def test_steps_keep_their_order(self):
        steps = ["Zest the lemon.", "Add the butter.", "Mix."]
        self.assertEqual([s["description"] for s in self._create(steps=steps)["steps"]], steps)

    def test_mcp_units_do_not_break_url_import(self):
        # An "of" unit owned by another user used to make the extractors' unscoped
        # Unit lookup raise MultipleObjectsReturned.
        other = User.objects.create_user("other", password="pw")
        Unit.objects.create(owner=other, name="of")
        self._create()
        html = """<script type="application/ld+json">{"@type": "Recipe", "name": "Soup",
            "description": "", "recipeIngredient": ["1 of water"],
            "recipeInstructions": [{"text": "Boil."}]}</script>"""
        self.assertEqual(SchemaOrg(self.user).parse(html, "https://example.com/soup"), 1)


class ImportAtomicityTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("cook", password="pw")

    def test_schema_org_failure_saves_nothing(self):
        # No recipeInstructions: the recipe and ingredients are written before the KeyError.
        html = """<script type="application/ld+json">{"@type": "Recipe", "name": "Soup",
            "description": "", "recipeIngredient": ["1 of water"]}</script>"""
        with self.assertRaises(KeyError):
            SchemaOrg(self.user).parse(html, "https://example.com/soup")
        self.assertFalse(Recipe.objects.exists())
        self.assertFalse(Unit.objects.exists())

    def test_yoast_failure_saves_nothing(self):
        html = """<script type="application/ld+json">{"@graph": [{"@type": "Recipe", "name": "Soup",
            "recipeIngredient": ["1 of water"], "recipeInstructions": [{"name": "no text"}]}]}</script>"""
        with self.assertRaises(KeyError):
            YoastSchemaGraph(self.user).parse(html, "https://example.com/soup")
        self.assertFalse(Recipe.objects.exists())
