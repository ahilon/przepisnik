"""Exercise display-only shared recipes through the real HTTP handler."""

import json
from contextlib import closing
from http import HTTPStatus
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from przepisnik.core.database import SqliteStore
from przepisnik.core.models import Ingredient, Recipe, RecipeComponent, Variant, VariantKind


@pytest.mark.parametrize("different_steps", [False, True])
def test_shared_detail_and_listing_never_write_recipe_data(
    recipe_data: Path, app_url: str, different_steps: bool
) -> None:
    """Expose a transient shared variant while preserving the stored document.

    Args:
        recipe_data: Disposable collection used by this test's HTTP server.
        app_url: Address of the real isolated application handler.
        different_steps: Whether the male instructions prevent combination.

    Returns:
        None: API filtering, availability and read-only behavior are verified.
    """
    recipe = Recipe(
        id="api-shared",
        title="API shared",
        steps=["Cook."],
        variants={
            VariantKind.FEMALE: Variant(ingredients=[Ingredient(name="Rice", amount=60, unit="g")]),
            VariantKind.MALE: Variant(
                ingredients=[Ingredient(name="Rice", amount=100, unit="g")],
                steps=["Bake."] if different_steps else None,
            ),
        },
    )
    with SqliteStore(recipe_data) as store, store.transaction():
        saved = store.save(recipe)
    before = (recipe_data / "recipes.sqlite3").read_bytes()
    with closing(HTTPConnection(urlsplit(app_url).netloc, timeout=5)) as client:
        client.request("GET", "/api/recipes/api-shared")
        response = client.getresponse()
        assert response.status == HTTPStatus.OK
        detail = json.loads(response.read())
        assert set(detail["variants"]) == {"female", "male"}
        if different_steps:
            assert detail["combined_variant"] is None
        else:
            assert detail["combined_variant"]["servings"] == 2
            assert detail["combined_variant"]["ingredients"][0]["amount"] == 160
        client.request("GET", "/api/recipes?variant=combined&q=API")
        response = client.getresponse()
        assert response.status == HTTPStatus.OK
        assert [item["id"] for item in json.loads(response.read())["items"]] == [saved.id]
        client.request("GET", "/api/recipes?variant=invalid")
        response = client.getresponse()
        assert response.status == HTTPStatus.BAD_REQUEST
        response.read()
    with SqliteStore(recipe_data, read_only=True) as store:
        assert store.get(saved.id) == saved
    assert (recipe_data / "recipes.sqlite3").read_bytes() == before


def test_combined_details_resolve_component_from_two_portion_sizes(
    recipe_data: Path, app_url: str
) -> None:
    """Derive a shared component quantity and expose the stored reference separately."""
    dough = Recipe(
        id="combined-dough",
        title="Dough",
        steps=["Knead."],
        variants={
            VariantKind.FAMILY: Variant(
                servings=2, ingredients=[Ingredient(name="Flour", amount=1000, unit="g")]
            )
        },
    )
    link = RecipeComponent(recipe_id=dough.id, variant=VariantKind.FAMILY, portions=1)
    pastry = Recipe(
        id="combined-pastry",
        title="Pastry",
        steps=["Shape."],
        variants={
            VariantKind.FEMALE: Variant(servings=2, ingredients=[], components=[link]),
            VariantKind.MALE: Variant(
                servings=1, ingredients=[], components=[link.model_copy(update={"portions": 0.75})]
            ),
        },
    )
    with SqliteStore(recipe_data) as store, store.transaction():
        store.save(dough)
        store.save(pastry)
    with closing(HTTPConnection(urlsplit(app_url).netloc, timeout=5)) as client:
        client.request("GET", f"/api/recipes/{pastry.id}")
        response = client.getresponse()
        assert response.status == HTTPStatus.OK
        detail = json.loads(response.read())
        assert detail["variants"]["female"]["ingredients"] == []
        assert detail["variants"]["female"]["components"] == [link.model_dump(mode="json")]
        combined = detail["resolved_components"]["combined"][0]
        assert combined["title"] == dough.title
        assert combined["portions"] == 1.25
        assert combined["ingredients"][0]["amount"] == 625
        assert combined["steps"] == ["Knead."]
        assert detail["used_by"] == []

        client.request("GET", f"/api/recipes/{dough.id}")
        response = client.getresponse()
        assert response.status == HTTPStatus.OK
        assert json.loads(response.read())["used_by"] == [
            {"id": pastry.id, "title": pastry.title, "variant": "female"}
        ]
    return None
