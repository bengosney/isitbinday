# Standard Library
from types import SimpleNamespace

# Django
from django.contrib.auth.models import AnonymousUser, User
from django.test import TestCase

# Third Party
from rest_framework.test import APIClient

# Locals
from .mcp import RecipeTools
from .models import Recipe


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
