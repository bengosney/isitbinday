# Django
from django import forms
from django.contrib import admin

# Locals
from . import models


class IngredientInline(admin.TabularInline):
    model = models.Ingredient


class StepInline(admin.TabularInline):
    model = models.Step


class IngredientAdminForm(forms.ModelForm):
    class Meta:
        model = models.Ingredient
        fields = [
            "name",
            "unit",
            "quantity",
        ]


class IngredientAdmin(admin.ModelAdmin):
    form = IngredientAdminForm
    list_display = [
        "name",
        "last_updated",
        "created",
        "quantity",
    ]
    readonly_fields = [
        "last_updated",
        "created",
    ]


class RecipeAdminForm(forms.ModelForm):
    class Meta:
        model = models.Recipe
        fields = [
            "owner",
            "name",
            "time",
            "description",
        ]


class RecipeAdmin(admin.ModelAdmin):
    form = RecipeAdminForm
    list_filter = ["owner"]
    list_display = [
        "name",
        "owner",
        "time",
        "description",
        "last_updated",
        "link",
        "created",
    ]
    readonly_fields = [
        "last_updated",
        "created",
    ]

    inlines = [
        IngredientInline,
        StepInline,
    ]

    def save_related(self, request, form, formsets, change):
        # Runs after the inline ingredients and steps are saved, so they can't undo the move.
        # Ingredients, steps and units are owned too, so keep them with the recipe's owner;
        # this also gives new inline rows an owner, which the inline forms don't set.
        super().save_related(request, form, formsets, change)
        recipe = form.instance
        if recipe.owner is not None and (
            "owner" in form.changed_data or any(formset.new_objects for formset in formsets)
        ):
            recipe.move_to_owner(recipe.owner)


class UnitAdminForm(forms.ModelForm):
    class Meta:
        model = models.Unit
        fields = [
            "name",
        ]


class UnitAdmin(admin.ModelAdmin):
    form = UnitAdminForm
    list_display = [
        "created",
        "last_updated",
        "name",
    ]
    readonly_fields = [
        "last_updated",
        "created",
    ]


class StepAdminForm(forms.ModelForm):
    class Meta:
        model = models.Step
        fields = ["description"]


class StepAdmin(admin.ModelAdmin):
    form = StepAdminForm
    list_display = [
        "created",
        "last_updated",
        "description",
    ]
    readonly_fields = [
        "last_updated",
        "created",
    ]


admin.site.register(models.Ingredient, IngredientAdmin)
admin.site.register(models.Recipe, RecipeAdmin)
admin.site.register(models.Unit, UnitAdmin)
admin.site.register(models.Step, StepAdmin)
