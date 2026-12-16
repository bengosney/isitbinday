# Standard Library
from contextlib import contextmanager
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

# Django
from django.db import IntegrityError

# Third Party
from rest_framework import serializers

# Locals
from . import models
from .services import DEFAULT_UNIT, IngredientData, save_recipe


class BaseSerializerMeta:
    exclude = ("owner",)
    read_only_fields = (
        "last_updated",
        "created",
    )
    owner = serializers.ReadOnlyField(source="owner.username")


class IngredientSerializer(serializers.ModelSerializer):
    class Meta(BaseSerializerMeta):
        model = models.Ingredient
        # New rows go at the end; reorder by writing the recipe's ingredients list
        read_only_fields = (*BaseSerializerMeta.read_only_fields, "position")

    quantity_unit = serializers.CharField(read_only=True)
    quantity_metric = serializers.FloatField(read_only=True)
    quantity_metric_unit = serializers.CharField(read_only=True)


class UnitSerializer(serializers.ModelSerializer):
    class Meta(BaseSerializerMeta):
        model = models.Unit


class StepSerializer(serializers.ModelSerializer):
    class Meta(BaseSerializerMeta):
        model = models.Step
        # New rows go at the end; reorder by writing the recipe's steps list
        read_only_fields = (*BaseSerializerMeta.read_only_fields, "position")


class RoundedDecimalField(serializers.DecimalField):
    """Rounds to ``decimal_places`` instead of refusing, so "0.333" tsp is saved as 0.33."""

    def to_internal_value(self, data):
        try:
            value = Decimal(str(data).strip())
        except InvalidOperation, ValueError:
            self.fail("invalid")
        if not value.is_finite():
            self.fail("invalid")
        try:
            value = value.quantize(Decimal(1).scaleb(-self.decimal_places), ROUND_HALF_UP)
        except InvalidOperation:
            self.fail("max_digits", max_digits=self.max_digits)
        return super().to_internal_value(value)


class RecipeIngredientSerializer(serializers.ModelSerializer):
    """An ingredient inside a recipe. Written with the unit's name, e.g. {"name": "flour", "quantity": 200, "unit_name": "g"}."""

    class Meta:
        model = models.Ingredient
        fields = [
            "id",
            "name",
            "quantity",
            "unit",
            "unit_name",
            "position",
            "quantity_unit",
            "quantity_metric",
            "quantity_metric_unit",
            "recipe",
            "created",
            "last_updated",
        ]
        read_only_fields = ["id", "unit", "position", "recipe", "created", "last_updated"]

    unit_name = serializers.CharField(source="unit.name", required=False, default=DEFAULT_UNIT, max_length=127)
    quantity = RoundedDecimalField(max_digits=10, decimal_places=2)
    quantity_unit = serializers.CharField(read_only=True)
    quantity_metric = serializers.FloatField(read_only=True)
    quantity_metric_unit = serializers.CharField(read_only=True)


class RecipeStepSerializer(serializers.ModelSerializer):
    class Meta:
        model = models.Step
        fields = ["id", "description", "position", "recipe", "created", "last_updated"]
        read_only_fields = ["id", "position", "recipe", "created", "last_updated"]


class RecipeListSerializer(serializers.ModelSerializer):
    """What the recipe list returns: enough to show and link to each recipe, without its ingredients and steps."""

    class Meta:
        model = models.Recipe
        fields = ["id", "name", "slug", "description", "time", "link", "created", "last_updated"]
        read_only_fields = fields


@contextmanager
def _name_clash_is_a_validation_error():
    """validate_name checks for a clash, but another request can save the same name in between."""
    try:
        yield
    except IntegrityError as e:
        raise serializers.ValidationError({"name": ["You already have a recipe with this name."]}) from e


class RecipeSerializer(serializers.ModelSerializer):
    """A whole recipe. Writing ingredients or steps replaces that list, in the order given."""

    class Meta(BaseSerializerMeta):
        model = models.Recipe

    ingredients = RecipeIngredientSerializer(many=True, required=False, max_length=200)
    steps = RecipeStepSerializer(many=True, required=False, max_length=200)

    def validate_name(self, value):
        request = self.context.get("request")
        owner = getattr(request, "user", None) or getattr(self.instance, "owner", None)
        clash = models.Recipe.objects.filter(owner=owner, name=value)
        if self.instance is not None:
            clash = clash.exclude(pk=self.instance.pk)
        if owner is not None and clash.exists():
            raise serializers.ValidationError("You already have a recipe with this name.")
        return value

    def _lists(self, validated_data):
        ingredients = validated_data.pop("ingredients", None)
        steps = validated_data.pop("steps", None)
        if ingredients is not None:
            ingredients = [
                IngredientData(name=i["name"], quantity=i["quantity"], unit=i.get("unit", {}).get("name", DEFAULT_UNIT))
                for i in ingredients
            ]
        if steps is not None:
            steps = [s["description"] for s in steps]
        return ingredients, steps

    def create(self, validated_data):
        owner = validated_data.pop("owner")
        ingredients, steps = self._lists(validated_data)
        with _name_clash_is_a_validation_error():
            return save_recipe(owner, ingredients=ingredients or [], steps=steps or [], **validated_data)

    def update(self, instance, validated_data):
        ingredients, steps = self._lists(validated_data)
        with _name_clash_is_a_validation_error():
            return save_recipe(instance.owner, recipe=instance, ingredients=ingredients, steps=steps, **validated_data)


class RecipeURLSerializer(serializers.Serializer):
    url = serializers.URLField()
