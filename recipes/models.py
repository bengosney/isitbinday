# Standard Library
from datetime import timedelta

# Django
from django.db import models, transaction
from django.utils import timezone
from django.urls import reverse
from django.utils.translation import gettext as _

# Third Party
import pint
from django_extensions.db.fields import AutoSlugField

# First Party
from utils.models import OwnedTimeStampedModel


def _save_at_end(row, related_name, save, *args, **kwargs):
    """Save a row added on its own (e.g. through the ingredient or step endpoints) at the end of its list.

    The recipe row is locked first (the same lock save_recipe takes when it replaces a list), so two
    rows added at once can't get the same position or land in the middle of a replacement.
    """
    if not (row._state.adding and not row.position and row.recipe_id):
        return save(*args, **kwargs)
    with transaction.atomic():
        Recipe.objects.select_for_update().filter(pk=row.recipe_id).exists()
        siblings = getattr(Recipe(pk=row.recipe_id), related_name)
        row.position = (siblings.aggregate(m=models.Max("position"))["m"] or 0) + 1
        return save(*args, **kwargs)


class Ingredient(OwnedTimeStampedModel):
    unit = models.ForeignKey("recipes.unit", related_name="ingredients", on_delete=models.CASCADE)
    recipe = models.ForeignKey("recipes.recipe", related_name="ingredients", on_delete=models.CASCADE)

    name = models.CharField(max_length=255)
    quantity = models.DecimalField(max_digits=10, decimal_places=2)
    position = models.PositiveIntegerField(default=0, db_default=0, blank=True)

    class Meta:
        ordering = ["position", "pk"]

    def save(self, *args, **kwargs):
        return _save_at_end(self, "ingredients", super().save, *args, **kwargs)

    def __str__(self):
        return str(self.name)

    def get_absolute_url(self):
        return reverse("recipes_ingredient_detail", args=(self.pk,))

    def get_update_url(self):
        return reverse("recipes_ingredient_update", args=(self.pk,))

    @property
    def quantity_unit(self):
        return self.unit.name

    @property
    def quantity_class(self) -> pint.Quantity:
        if self.unit.unit_class is None:
            raise pint.UndefinedUnitError("unknown unit")

        return self.quantity * self.unit.unit_class

    @property
    def quantity_base_units(self):
        return self.quantity_class.to_base_units()

    @property
    def quantity_metric(self):
        try:
            return self.quantity_base_units.magnitude
        except pint.UndefinedUnitError:
            return self.quantity

    @property
    def quantity_metric_unit(self):
        try:
            return self.quantity_base_units.units
        except pint.UndefinedUnitError:
            return self.unit.name


class Recipe(OwnedTimeStampedModel):
    name = models.CharField(_("Name"), max_length=255)
    time = models.DurationField(_("Time to cook"), default=timedelta)
    description = models.TextField(_("Description"), max_length=512, default="", blank=True)
    slug = AutoSlugField(_("Slug"), populate_from=("name",))
    link = models.URLField(_("Original URL"), max_length=200, default="", blank=True)

    class Meta:
        unique_together = [["owner", "name"]]
        ordering = ["name"]

    def __str__(self):
        return str(self.name)

    def get_absolute_url(self):
        return reverse("recipes_recipe_detail", args=(self.pk,))

    def get_update_url(self):
        return reverse("recipes_recipe_update", args=(self.pk,))

    def move_to_owner(self, owner) -> None:
        """Give this recipe, its ingredients, steps and units to another user."""
        with transaction.atomic():
            self.owner = owner
            self.save(update_fields=["owner", "last_updated"])
            for ingredient in self.ingredients.select_related("unit"):
                ingredient.unit, _ = Unit.objects.get_or_create(owner=owner, name=ingredient.unit.name)
                ingredient.owner = owner
                ingredient.save(update_fields=["owner", "unit", "last_updated"])
            self.steps.update(owner=owner, last_updated=timezone.now())


class Unit(OwnedTimeStampedModel):
    name = models.CharField(max_length=127)

    class Meta:
        unique_together = [["owner", "name"]]

    _units = None

    def __str__(self):
        return str(self.name)

    def get_absolute_url(self):
        return reverse("recipes_unit_detail", args=(self.pk,))

    def get_update_url(self):
        return reverse("recipes_unit_update", args=(self.pk,))

    @classmethod
    def _get_units(cls) -> pint.UnitRegistry:
        if cls._units is None:
            cls._units = pint.UnitRegistry(system="cooking")
            cls._units.load_definitions(
                """
@system cooking using international, Gaussian, ESU
    centimeter
    gram
    second
    millilitres
@end
            """.splitlines(),
                is_resource=False,
            )

        return cls._units

    @property
    def unit_class(self) -> pint.Quantity | None:
        reg = self._get_units()
        try:
            name = f"{self.name}".replace(" ", "_").lower()
            cls = reg(name)
            if not isinstance(cls, pint.Quantity):
                raise pint.UndefinedUnitError(name)

            return cls
        except pint.UndefinedUnitError:
            return None

    @classmethod
    def is_unit(cls, unit: str) -> bool:
        reg = cls._get_units()
        try:
            cls = reg(unit.lower())
            if not isinstance(cls, pint.Quantity):
                raise pint.UndefinedUnitError(unit.lower())

            return True
        except pint.UndefinedUnitError:
            return False


class Step(OwnedTimeStampedModel):
    recipe = models.ForeignKey("recipes.recipe", related_name="steps", on_delete=models.CASCADE)
    description = models.TextField(max_length=512)
    position = models.PositiveIntegerField(default=0, db_default=0, blank=True)

    class Meta:
        ordering = ["position", "pk"]

    def save(self, *args, **kwargs):
        return _save_at_end(self, "steps", super().save, *args, **kwargs)

    def __str__(self):
        return str(self.pk)

    def get_absolute_url(self):
        return reverse("recipes_step_detail", args=(self.pk,))

    def get_update_url(self):
        return reverse("recipes_step_update", args=(self.pk,))
