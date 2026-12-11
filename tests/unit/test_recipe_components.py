"""Verify stored component links, quantity propagation and portable imports."""

from pathlib import Path

import pytest

from przepisnik.core.components import RecipeComponentError, RecipeComponents
from przepisnik.core.database import SqliteStore
from przepisnik.core.models import Ingredient, Recipe, RecipeComponent, Variant, VariantKind
from przepisnik.core.recipe_exchange import ExchangeFileError, RecipeExchange, export_recipes
from przepisnik.core.recipes import RecipeFilters, select_recipes, transfer_variant

_FAMILY = VariantKind.FAMILY


def _recipe(identity: str, variant: Variant) -> Recipe:
    """Make one recipe with a predictable ID and family variant.

    Args:
        identity: Stable recipe ID, also used as its title.
        variant: Ingredients and links for the family variant.

    Returns:
        Recipe: Valid unsaved recipe.
    """
    return Recipe(id=identity, title=identity, steps=["Prepare."], variants={_FAMILY: variant})


def test_nested_components_use_live_yields_and_preserve_local_ingredients(tmp_path: Path) -> None:
    """Sum direct and nested reads of the same source after its yield or quantities change."""
    flour = Ingredient(name="Flour", amount=1, unit="kg", metric_amount=1000, metric_unit="g")
    dough = _recipe("dough", Variant(servings=2, ingredients=[flour], steps=["Knead."]))
    dough_link = RecipeComponent(recipe_id=dough.id, variant=_FAMILY, portions=1)
    filling = _recipe("filling", Variant(ingredients=[], components=[dough_link]))
    filling_link = RecipeComponent(recipe_id=filling.id, variant=_FAMILY, portions=0.5)
    cheese = Ingredient(name="Cheese", amount=300, unit="g")
    pastry = _recipe("pastry", Variant(ingredients=[cheese], components=[dough_link, filling_link]))
    with SqliteStore(tmp_path) as store, store.transaction():
        store.save(dough)
        store.save(filling)
        saved = store.save(pastry)
        resolver = RecipeComponents(store.get)
        original = {item.recipe_id: item for item in resolver.resolve([dough_link, filling_link])}
        assert original[dough.id].portions == 1.5
        assert original[dough.id].ingredients[0].metric_amount == 750
        assert original[dough.id].steps == ["Knead."]
        assert original[filling.id].ingredients == []

        updated_flour = flour.model_copy(update={"amount": 1.2, "metric_amount": 1200})
        updated = Variant(servings=3, ingredients=[updated_flour], steps=["Let it rise."])
        store.save(dough.model_copy(update={"variants": {_FAMILY: updated}}))
        current = store.get(pastry.id)
        assert current == saved
        assert current is not None
        variant = current.variants[_FAMILY]
        assert variant.ingredients == [cheese]
        resolved = {item.recipe_id: item for item in resolver.resolve(variant.components)}
        assert resolved[dough.id].ingredients[0].amount == pytest.approx(0.6)
        assert resolved[dough.id].ingredients[0].metric_amount == 600
        assert resolved[dough.id].steps == ["Let it rise."]
    return None


def test_invalid_links_and_removing_a_used_variant_leave_recipes_intact(tmp_path: Path) -> None:
    """Reject missing variants and cycles, and only allow moving the source after detaching."""
    butter = Ingredient(name="Butter", amount=0.5, unit="kostka")
    dough = _recipe("dough", Variant(ingredients=[butter]))
    link = RecipeComponent(recipe_id=dough.id, variant=_FAMILY, portions=0.5)
    pastry = _recipe("pastry", Variant(ingredients=[butter], components=[link]))
    with SqliteStore(tmp_path) as store:
        with store.transaction():
            saved_dough = store.save(dough)
            saved_pastry = store.save(pastry)

        for invalid in (
            link.model_copy(update={"recipe_id": "missing"}),
            link.model_copy(update={"variant": VariantKind.MALE}),
            link.model_copy(update={"recipe_id": pastry.id}),
        ):
            updated = _recipe(dough.id, Variant(ingredients=[butter], components=[invalid]))
            with pytest.raises(RecipeComponentError), store.transaction():
                store.save(updated)
            assert store.get(dough.id) == saved_dough

        kinds = (_FAMILY, VariantKind.FEMALE)
        with pytest.raises(RecipeComponentError, match=pastry.title):
            transfer_variant(store, dough.id, kinds)
        assert store.get(pastry.id) == saved_pastry
        with store.transaction():
            detached = store.save(_recipe(pastry.id, Variant(ingredients=[butter])))
        assert detached.variants[_FAMILY].components == []
        assert set(transfer_variant(store, dough.id, kinds).variants) == {VariantKind.FEMALE}
    return None


def test_search_follows_only_linked_variants_through_multiple_recipes() -> None:
    """Find both direct and nested uses of flour while keeping other variants separate."""
    dough = Recipe(
        id="dough",
        title="Ciasto",
        steps=["Zagnieć."],
        variants={
            _FAMILY: Variant(ingredients=[Ingredient(name="Mąka")]),
            VariantKind.MALE: Variant(ingredients=[Ingredient(name="Otręby")]),
        },
    )
    dough_link = RecipeComponent(recipe_id=dough.id, variant=_FAMILY, portions=0.5)
    pastry = _recipe("pastry", Variant(ingredients=[], components=[dough_link]))
    roll_link = RecipeComponent(recipe_id=pastry.id, variant=_FAMILY, portions=1)
    roll = _recipe("roll", Variant(ingredients=[], components=[roll_link]))
    recipes = [roll, pastry, dough]

    assert select_recipes(recipes, RecipeFilters(query="maka")) == recipes
    assert select_recipes(recipes, RecipeFilters(query="otreby")) == [dough]
    return None


def test_import_remaps_component_to_the_imported_recipe(tmp_path: Path) -> None:
    """Preserve live links when the destination already has a recipe with the same ID."""
    base = _recipe(
        "z-dough", Variant(ingredients=[Ingredient(name="Flour", amount=1000, unit="g")])
    )
    link = RecipeComponent(recipe_id=base.id, variant=_FAMILY, portions=0.5)
    pastry = _recipe("a-pastry", Variant(ingredients=[], components=[link]))
    source = tmp_path / "source"
    with SqliteStore(source) as store, store.transaction():
        store.save(base)
        store.save(pastry)
    bundle = tmp_path / "recipes.db"
    assert export_recipes(source, bundle) == 2
    with SqliteStore(tmp_path / "destination") as store:
        with store.transaction():
            original = store.save(_recipe(base.id, Variant(ingredients=[Ingredient(name="Salt")])))
        exchange = RecipeExchange(bundle)
        with pytest.raises(ExchangeFileError, match=base.title), store.transaction():
            exchange.save(store, [0])
        assert store.get(pastry.id) is None

        with store.transaction():
            imported = exchange.save(store, [0, 1])
        saved = store.get(imported[0]["id"])
        assert saved is not None
        components = saved.variants[_FAMILY].components
        assert components[0].recipe_id == imported[1]["id"] != original.id
        assert RecipeComponents(store.get).resolve(components)[0].ingredients[0].amount == 500
        assert store.get(original.id) == original
    return None
