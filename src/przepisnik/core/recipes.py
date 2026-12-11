"""Shared application operations for skills, CLI and future web handlers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from przepisnik.core.components import RecipeComponents
from przepisnik.core.models import DishType, MealType, Recipe, UserMetadata, VariantKind, slugify
from przepisnik.errors import StoreError

if TYPE_CHECKING:
    from datetime import datetime

    from przepisnik.core.database import SqliteStore


@dataclass(frozen=True, slots=True)
class RecipeFilters:
    """Combined list filters shared by CLI and UI."""

    query: str = ""
    meal: MealType | None = None
    dish: DishType | None = None
    variant: VariantKind | None = None
    favorite: bool = False
    tag: str = ""
    uncategorized: bool = False
    hidden: bool = False


def select_recipes(recipes: list[Recipe], filters: RecipeFilters) -> list[Recipe]:
    """Apply filters to titles, categories and own or linked ingredients.

    Args:
        recipes: Collection, including the sources used by component links.
        filters: Combined search and visibility criteria.

    Returns:
        list[Recipe]: Matching recipes in the original collection order.
    """
    needle = slugify(filters.query)
    ingredient_matches = _ingredient_matches(recipes, needle) if needle else set()
    return [
        recipe
        for recipe in recipes
        if recipe.user.hidden == filters.hidden
        and (filters.meal is None or filters.meal in recipe.effective_meal_types)
        and (filters.dish is None or filters.dish in recipe.effective_dish_types)
        and (filters.variant is None or filters.variant in recipe.variants)
        and (not filters.favorite or recipe.user.favorite)
        and (not filters.tag or filters.tag in recipe.user.tags)
        and (not filters.uncategorized or not recipe.effective_meal_types)
        and (not needle or needle in slugify(recipe.title) or recipe.id in ingredient_matches)
    ]


def _ingredient_matches(recipes: list[Recipe], needle: str) -> set[str]:
    """Propagate ingredient matches from linked variants without scaling their amounts.

    Args:
        recipes: Collection used both for searching and component lookup.
        needle: Nonempty normalized search phrase.

    Returns:
        set[str]: IDs with a matching ingredient in at least one of their variants.
    """
    by_id = {recipe.id: recipe for recipe in recipes}
    ordered = RecipeComponents(by_id.get).ordered_recipes(recipes)
    matched: set[tuple[str, VariantKind]] = set()
    for recipe in ordered.values():
        for kind, variant in recipe.variants.items():
            if any(needle in slugify(ingredient.name) for ingredient in variant.ingredients) or any(
                (link.recipe_id, link.variant) in matched for link in variant.components
            ):
                matched.add((recipe.id, kind))
    return {identity for identity, _ in matched}


def update_metadata(
    store: SqliteStore,
    recipe_id: str,
    patch: dict[str, object],
    *,
    expected_updated_at: datetime | None = None,
) -> Recipe:
    """Validate and atomically update only user-owned fields."""
    with store.transaction():
        recipe = _editable(store, recipe_id, expected_updated_at)
        metadata = UserMetadata.model_validate({**recipe.user.model_dump(), **patch})
        if metadata == recipe.user:
            return recipe
        return store.save(recipe.model_copy(update={"user": metadata}))


def transfer_variant(
    store: SqliteStore,
    recipe_id: str,
    assignment: tuple[VariantKind, VariantKind],
    *,
    copy: bool = False,
    expected_updated_at: datetime | None = None,
) -> Recipe:
    """Move or copy a variant without scaling or overwriting a destination.

    Source provenance and original import receipts are deliberately retained.
    """
    source, target = assignment
    if source == target:
        raise StoreError("Source and target variants must differ")
    with store.transaction():
        recipe = _editable(store, recipe_id, expected_updated_at)
        if source not in recipe.variants:
            raise StoreError(f"Missing source variant: {source}")
        if target in recipe.variants:
            raise StoreError(f"Target variant already exists: {target}; compare before changing")
        variants = dict(recipe.variants)
        variants[target] = variants[source]
        if not copy:
            del variants[source]
        return store.save(recipe.model_copy(update={"variants": variants}))


def _editable(store: SqliteStore, recipe_id: str, expected: datetime | None) -> Recipe:
    recipe = store.get(recipe_id)
    if recipe is None:
        raise StoreError(f"Unknown recipe: {recipe_id}")
    if expected is not None and recipe.updated_at != expected:
        raise StoreError("Recipe changed since it was opened; reload before saving")
    return recipe
