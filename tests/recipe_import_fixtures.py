"""Disposable source collection for exercising recipe imports."""

from pathlib import Path

from przepisnik.core.database import SqliteStore
from przepisnik.core.models import (
    ImageData,
    Ingredient,
    Recipe,
    Variant,
    VariantKind,
    recipe_id_for,
)

DUPLICATE_ID = "bajgiel-z-domowym-twarozkiem"
NEW_WITH_PHOTO = "Ryż testowy z groszkiem"
NEW_WITHOUT_PHOTO = "Zupa testowa z soczewicą"


def write_import_source(collection: Path, source: Path) -> None:
    """Create two new recipes and a copy of the demo bagel with a different photo."""
    with SqliteStore(collection, read_only=True) as original:
        duplicate = original.get(DUPLICATE_ID)
    if duplicate is None:
        raise ValueError(f"The sample requires the demo recipe {DUPLICATE_ID}")
    photo = ImageData((collection / "empty_dish.png").read_bytes(), "png")
    rice = _sample_recipe(NEW_WITH_PHOTO, ["Ryż", "Groszek"], "Ugotuj ryż i dodaj groszek.")
    soup = _sample_recipe(
        NEW_WITHOUT_PHOTO, ["Soczewica", "Marchew"], "Ugotuj soczewicę i marchew w bulionie."
    )
    with SqliteStore(source) as store, store.transaction():
        store.save(duplicate, photo)
        store.save(rice, photo)
        store.save(soup)
    return None


def _sample_recipe(title: str, ingredients: list[str], step: str) -> Recipe:
    """Build one shared recipe using the supplied ingredients and preparation."""
    return Recipe(
        id=recipe_id_for(title),
        title=title,
        steps=[step],
        variants={
            VariantKind.FAMILY: Variant(
                servings=1,
                ingredients=[Ingredient(name=name) for name in ingredients],
            )
        },
    )
