"""Configurable recipe editor; one SQLite connection per request."""

from __future__ import annotations

import base64
import json
import logging
import mimetypes
import os
import secrets
import sqlite3
from functools import partial
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from przepisnik.core.combined import COMBINED_VARIANT, CombinedVariantBuilder
from przepisnik.core.components import RecipeComponentError, RecipeComponents
from przepisnik.core.database import DATABASE_NAME, SqliteStore
from przepisnik.core.models import (
    DishType,
    ImageData,
    MealType,
    Recipe,
    RecipeComponent,
    Source,
    VariantKind,
    slugify,
)
from przepisnik.core.recipe_exchange import (
    MAX_EXCHANGE_BYTES,
    MAX_EXCHANGE_RECIPES,
    MAX_IMAGE_BYTES,
    ExchangeFileError,
    RecipeExchange,
    raster_image,
)
from przepisnik.core.recipes import RecipeFilters, select_recipes
from przepisnik.core.shared_variants import (
    SHARED_SOURCES_STATE_PREFIX,
    SharedVariantMerger,
    VariantMergeConflictError,
)
from przepisnik.core.shopping import (
    ShoppingConflictError,
    ShoppingList,
    load_shopping_list,
    save_shopping_list,
)
from przepisnik.errors import StoreError
from przepisnik.web.chef import MAX_AI_BODY, OPENAI_API_KEY_ENV, Chef, configured_openai_key
from przepisnik.web.chef_ledger import ChefError, ChefLedger
from przepisnik.web.config import ServerConfig
from przepisnik.web.nutrition_ai import (
    MAX_ESTIMATE_BYTES,
    NutritionEstimateError,
    NutritionEstimateRequest,
    NutritionEstimator,
    OpenAINutritionEstimator,
    nutrition_input_fingerprint,
)

if TYPE_CHECKING:
    from socket import socket


logger = logging.getLogger(__name__)
STATIC_DIR = Path(__file__).parent / "static"
PAGE_SIZE = 24
MAX_PAGE = 100_000
MAX_BODY_BYTES = 12_000_000
IMPORT_PREVIEW_PATH = "/api/recipe-import/preview"
IMPORT_SAVE_PATH = "/api/recipe-import/save"
IMPORT_SELECTION_BYTES = 64_000
IMPORT_READ_CHUNK = 128 * 1024
NUTRITION_ESTIMATE_PATH = "/api/nutrition/estimate"
LEGACY_NUTRITION_API_KEY_ENV = "api_key"
_COMPONENT_LIST = TypeAdapter(list[RecipeComponent])
_NUTRITION_BASIS_HEADER = "X-Nutrition-Basis"


class ImportSelection(BaseModel):
    """Selection and revision sent before the SQLite bytes when saving an import."""

    model_config = ConfigDict(strict=True, extra="forbid")

    revision: str = Field(pattern=r"^[a-f0-9]{64}$")
    selected: list[int] = Field(min_length=1, max_length=MAX_EXCHANGE_RECIPES)


class RecipeServer(ThreadingHTTPServer):
    """Keep the configured estimator scoped to a single server instance."""

    nutrition_estimator: NutritionEstimator | None = None


class RecipeHandler(BaseHTTPRequestHandler):
    """Serve a fixed asset allowlist and validated recipe endpoints."""

    def __init__(
        self,
        request: socket,
        client_address: tuple[str, int],
        server: ThreadingHTTPServer,
        *,
        data_dir: Path,
        config: ServerConfig,
    ) -> None:
        """Set up the handler with its storage, network settings and optional estimator.

        Args:
            request: Client connection.
            client_address: Client host and port.
            server: Server handling the connection.
            data_dir: Directory containing recipes and their images.
            config: Allowed listener addresses and origins.
        """
        self._data_dir = data_dir
        self._config = config
        self._nutrition_estimator = (
            server.nutrition_estimator if isinstance(server, RecipeServer) else None
        )
        super().__init__(request, client_address, server)

    def do_GET(self) -> None:
        """Dispatch reads without exposing arbitrary filesystem paths."""
        host = self.headers.get("Host", "")
        if host not in self._config.allowed_hosts:
            self._json({"error": "Niedozwolony adres serwera."}, HTTPStatus.FORBIDDEN)
            return
        try:
            self._dispatch()
        except (ValueError, ValidationError):
            self._json({"error": "Nieprawidłowe parametry wyszukiwania."}, HTTPStatus.BAD_REQUEST)
        except (StoreError, sqlite3.Error, OSError):
            logger.exception("Recipe browser request failed")
            self._json(
                {"error": "Nie udało się odczytać danych. Spróbuj ponownie."},
                HTTPStatus.INTERNAL_SERVER_ERROR,
            )

    def _dispatch(self) -> None:
        location = urlsplit(self.path)
        assets = {
            "/": "index.html",
            "/app.css": "app.css",
            "/app.js": "app.js",
            "/recipe-import.js": "recipe-import.js",
            "/shopping.js": "shopping.js",
            "/chef.js": "chef.js",
        }
        if location.path in assets:
            self._file(STATIC_DIR / assets[location.path])
            return
        if location.path == "/api/chef":
            self._json(Chef(self._data_dir).status())
            return None
        if location.path == "/api/version":
            self._json({"version": version("przepisnik")})
            return
        if location.path == "/empty_dish.png":
            self._file(self._data_dir / "empty_dish.png")
            return
        self._read_data(location.path, parse_qs(location.query))

    def _read_data(self, path: str, query: dict[str, list[str]]) -> None:
        """Read validated application data and derived recipe capabilities.

        Args:
            path: Parsed request path.
            query: Parsed query parameters for collection filtering.

        Returns:
            None: Writes the requested data or a not-found response.
        """
        with SqliteStore(self._data_dir, read_only=True) as store:
            if path == "/api/shopping-list":
                self._json(load_shopping_list(store).model_dump(mode="json"))
                return
            if path == "/api/recipes":
                self._list(store, query)
                return
            if path == "/api/recipe-components":
                self._json(
                    [
                        {
                            "id": recipe.id,
                            "title": recipe.title,
                            "version": recipe.version,
                            "hidden": recipe.user.hidden,
                            "variants": list(recipe.variants),
                        }
                        for recipe in sorted(store.all(), key=lambda recipe: slugify(recipe.title))
                    ]
                )
                return None
            if path.startswith("/api/recipes/"):
                with store.transaction():
                    recipe = store.get(path.removeprefix("/api/recipes/"))
                    detail = self._recipe_detail(store, recipe) if recipe else None
                if detail is not None:
                    self._json(detail)
                    return None
            if path.startswith("/images/"):
                recipe = store.get(path.removeprefix("/images/"))
                if recipe and recipe.image:
                    image = self._data_dir / "recipes" / recipe.id / recipe.image
                    if image.is_file():
                        self._file(image)
                        return
        self._json({"error": "Nie znaleziono przepisu lub pliku."}, HTTPStatus.NOT_FOUND)
        return None

    def _recipe_detail(self, store: SqliteStore, recipe: Recipe) -> dict[str, object]:
        """Build the recipe detail response from one consistent collection snapshot.

        Args:
            store: Read transaction used for recipe and component lookups.
            recipe: Stored recipe requested by the client.

        Returns:
            dict[str, object]: Stored recipe and display-only data for all visible variants.
        """
        combined = CombinedVariantBuilder().build(recipe)
        variants = {kind.value: variant for kind, variant in recipe.variants.items()}
        if combined:
            variants[COMBINED_VARIANT] = combined
        resolver = RecipeComponents(store.get)
        linked = {
            kind: resolver.resolve(variant.components)
            for kind, variant in variants.items()
            if variant.components
        }
        stale: set[str] = set()
        for kind, variant in recipe.variants.items():
            if not variant.nutrition_estimated or variant.nutrition is None:
                continue
            ingredients = [
                *variant.ingredients,
                *(
                    ingredient
                    for component in linked.get(kind.value, [])
                    for ingredient in component.ingredients
                ),
            ]
            if variant.nutrition_basis is None:
                if variant.components:
                    stale.add(kind.value)
            elif variant.nutrition_basis != nutrition_input_fingerprint(
                variant.servings, ingredients
            ):
                stale.add(kind.value)
        if (
            combined
            and combined.nutrition
            and stale.intersection({VariantKind.FEMALE.value, VariantKind.MALE.value})
        ):
            stale.add(COMBINED_VARIANT)
        references = store.component_references(recipe.id)
        used_by: dict[str, dict[str, str]] = {}
        for identity, title, parent, _ in references:
            used_by.setdefault(identity, {"id": identity, "title": title, "variant": parent})
        can_merge = SharedVariantMerger().can_merge(recipe) and not any(
            source in {VariantKind.FEMALE, VariantKind.MALE} for _, _, _, source in references
        )
        return {
            **recipe.model_dump(mode="json"),
            "effective_meal_types": recipe.effective_meal_types,
            "effective_dish_types": recipe.effective_dish_types,
            "image_url": _image_url(recipe),
            "combined_variant": combined.model_dump(mode="json") if combined else None,
            "resolved_components": {
                kind: [component.model_dump(mode="json") for component in components]
                for kind, components in linked.items()
            },
            "stale_nutrition_variants": sorted(stale),
            "can_merge_variants": can_merge,
            "used_by": list(used_by.values()),
            "nutrition_ai_available": self._nutrition_estimator is not None,
            "shared_sources": [
                source.model_dump(mode="json") for source in self._shared_sources(store, recipe)
            ],
        }

    def do_POST(self) -> None:
        """Validate the origin and dispatch JSON requests or a recipe upload.

        Returns:
            None: Writes a success response or an appropriate validation error.
        """
        host = self.headers.get("Host", "")
        origin = self.headers.get("Origin")
        if host not in self._config.allowed_hosts or (
            origin is not None
            and (origin not in self._config.allowed_origins or urlsplit(origin).netloc != host)
        ):
            self._json({"error": "Niedozwolone źródło zapisu."}, HTTPStatus.FORBIDDEN)
            return
        path = urlsplit(self.path).path
        if path in {IMPORT_PREVIEW_PATH, IMPORT_SAVE_PATH}:
            self._import_recipes(saving=path == IMPORT_SAVE_PATH)
        else:
            self._post_json(path)
        return None

    def _post_json(self, path: str) -> None:
        """Validate and dispatch a JSON request after the origin check.

        Args:
            path: Application-relative route for the request.

        Returns:
            None: Writes the JSON result or an error response.
        """
        if self.headers.get_content_type() != "application/json":
            self._json({"error": "Wymagany format JSON."}, HTTPStatus.UNSUPPORTED_MEDIA_TYPE)
            return
        try:
            estimating = path == NUTRITION_ESTIMATE_PATH
            length = int(self.headers.get("Content-Length", "0"))
            if path.startswith("/api/chef/") and length > MAX_AI_BODY:
                self._json(
                    {"error": "Za długie zamówienie Kucharza."},
                    HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                )
                return None
            if not 0 < length <= (MAX_ESTIMATE_BYTES if estimating else MAX_BODY_BYTES):
                message = (
                    "Lista składników przekracza limit żądania."
                    if estimating
                    else "Formularz przekracza limit 12 MB."
                )
                self._json(
                    {"error": message},
                    HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                )
                return
            payload = json.loads(self.rfile.read(length))
            if not isinstance(payload, dict):
                raise ValueError("Invalid payload")
            self._write_payload(payload)
        except ChefError as exc:
            self._json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
        except ShoppingConflictError:
            self._json(
                {
                    "error": "Lista zmieniła się na innym urządzeniu. "
                    "Wczytano aktualną wersję — spróbuj ponownie."
                },
                HTTPStatus.CONFLICT,
            )
        except VariantMergeConflictError:
            self._json(
                {"error": "Nie można złączyć wariantów — ich dane się różnią. Odśwież przepis."},
                HTTPStatus.CONFLICT,
            )
        except RecipeComponentError as exc:
            self._json({"error": str(exc)}, HTTPStatus.CONFLICT)
        except (ValueError, KeyError, TypeError):
            if path.startswith("/api/chef/"):
                self._json(
                    {"error": "Sprawdź treść zamówienia, zadanie i liczbę porcji."},
                    HTTPStatus.BAD_REQUEST,
                )
                return None
            if path == "/api/shopping-list":
                self._json(
                    {"error": "Sprawdź nazwy produktów, ilości i jednostki na liście."},
                    HTTPStatus.BAD_REQUEST,
                )
                return
            self._json(
                {"error": "Sprawdź formularz i zdjęcie. Wymagane: nazwa, składniki i kroki."},
                HTTPStatus.BAD_REQUEST,
            )
        except (StoreError, sqlite3.Error, OSError):
            logger.exception("Recipe save failed")
            self._json(
                {"error": "Nie udało się zapisać przepisu. Spróbuj ponownie."},
                HTTPStatus.INTERNAL_SERVER_ERROR,
            )

    def _import_recipes(self, *, saving: bool) -> None:
        """Preview an uploaded database or save its confirmed selection.

        Args:
            saving: Whether the binary body starts with a newline-terminated selection.

        Returns:
            None: Writes the preview, saved recipes or an import error.
        """
        if self.headers.get_content_type() != "application/octet-stream":
            self._json({"error": "Wybierz plik SQLite."}, HTTPStatus.UNSUPPORTED_MEDIA_TYPE)
            return None
        try:
            length = int(self.headers.get("Content-Length", "0"))
            limit = MAX_EXCHANGE_BYTES + (IMPORT_SELECTION_BYTES if saving else 0)
            if not 0 < length <= limit:
                self._json(
                    {"error": "Wybierz plik SQLite o rozmiarze do 64 MB."},
                    HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                )
                return None
            with TemporaryDirectory(prefix="przepisnik-import-") as directory:
                path = Path(directory) / DATABASE_NAME
                selection = self._receive_import(path, length, saving=saving)
                exchange = RecipeExchange(path)
                if selection is None:
                    with SqliteStore(self._data_dir, read_only=True) as store, store.transaction():
                        preview = exchange.preview(store)
                    self._json(preview)
                else:
                    self._save_import(exchange, selection)
        except ExchangeFileError as exc:
            self._json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
        except ValueError:
            self._json({"error": "Nieprawidłowe zgłoszenie importu."}, HTTPStatus.BAD_REQUEST)
        except (StoreError, sqlite3.Error, OSError):
            logger.exception("Recipe database import failed")
            self._json(
                {"error": "Nie udało się ukończyć importu. Spróbuj ponownie."},
                HTTPStatus.INTERNAL_SERVER_ERROR,
            )
        return None

    def _receive_import(self, path: Path, length: int, *, saving: bool) -> ImportSelection | None:
        """Stream a bounded SQLite upload to a private temporary file."""
        selection = None
        if saving:
            header = self.rfile.readline(min(length, IMPORT_SELECTION_BYTES))
            if not header.endswith(b"\n"):
                raise ValueError("Missing import selection")
            selection = ImportSelection.model_validate_json(header)
            length -= len(header)
        if not 0 < length <= MAX_EXCHANGE_BYTES:
            raise ExchangeFileError("Wybierz plik SQLite o rozmiarze do 64 MB.")
        with path.open("wb") as target:
            while length:
                chunk = self.rfile.read(min(length, IMPORT_READ_CHUNK))
                if not chunk:
                    raise ExchangeFileError("Przesłany plik jest niekompletny.")
                target.write(chunk)
                length -= len(chunk)
        return selection

    def _save_import(self, exchange: RecipeExchange, selection: ImportSelection) -> None:
        """Recheck the preview under the write lock and append the selected recipes."""
        with SqliteStore(self._data_dir) as store, store.transaction():
            preview = exchange.preview(store)
            matches = preview["revision"] == selection.revision
            saved = exchange.save(store, selection.selected) if matches else []
        if not matches:
            self._json(
                {
                    **preview,
                    "error": "Kolekcja lub plik się zmieniły. Sprawdź zaznaczenie ponownie.",
                },
                HTTPStatus.CONFLICT,
            )
            return None
        self._json({"recipes": saved}, HTTPStatus.CREATED)
        return None

    def _write_payload(self, payload: dict[str, object]) -> None:
        """Dispatch validated JSON to the requested operation.

        Args:
            payload: Decoded JSON object from a same-origin request.

        Returns:
            None: Writes the operation's response.
        """
        path = urlsplit(self.path).path
        if path == NUTRITION_ESTIMATE_PATH:
            self._estimate_nutrition(payload)
            return None
        if path.startswith("/api/chef/"):
            chef = Chef(self._data_dir)
            result = chef.run(path.removeprefix("/api/chef/"), payload)
            if "recipe" in result:
                result["nutrition_ai_available"] = self._nutrition_estimator is not None
            self._json(result)
            return None
        if path.startswith("/api/recipes/") and path.endswith("/merge-variants"):
            recipe_id = path.removeprefix("/api/recipes/").removesuffix("/merge-variants")
            self._merge_variants(recipe_id, payload)
            return None
        if path == "/api/shopping-list":
            proposed = ShoppingList.model_validate(payload)
            with SqliteStore(self._data_dir) as store, store.transaction():
                shopping = save_shopping_list(store, proposed)
            self._json(shopping.model_dump(mode="json"))
            return None
        self._save_recipe(path, payload)
        return None

    def _save_recipe(self, path: str, payload: dict[str, object]) -> None:
        """Persist a recipe edit or a new recipe, including an accepted AI draft.

        Args:
            path: Application-relative recipe route.
            payload: Decoded, same-origin request body.

        Returns:
            None: Writes the result of the recipe transaction.
        """
        creating = path == "/api/recipes"
        if not creating and not path.startswith("/api/recipes/"):
            self._json({"error": "Nie znaleziono adresu."}, HTTPStatus.NOT_FOUND)
            return
        image = _uploaded_image(payload.get("upload"))
        draft_id = (
            UUID(str(payload["chef_draft"])).hex if creating and "chef_draft" in payload else None
        )
        with SqliteStore(self._data_dir) as store, store.transaction():
            if draft_id:
                identity = f"chef-{draft_id}"
                if store.get(identity):
                    self._json({"id": identity, "changed": False})
                    return None
            current = None if creating else store.get(path.removeprefix("/api/recipes/"))
            if not creating and current is None:
                self._json({"error": "Nie znaleziono przepisu."}, HTTPStatus.NOT_FOUND)
                return
            if (
                current
                and payload.get("updated_at") != current.model_dump(mode="json")["updated_at"]
            ):
                self._json(
                    {"error": "Przepis zmienił się. Otwórz go ponownie przed edycją."},
                    HTTPStatus.CONFLICT,
                )
                return
            fields = payload["recipe"]
            if not isinstance(fields, dict) or fields.keys() - {
                "title",
                "steps",
                "variants",
                "user",
                "notes",
            }:
                raise ValueError("Unexpected fields")
            original = current.model_dump() if current else {}
            identity = current.id if current else f"recipe-{secrets.token_hex(8)}"
            if draft_id:
                identity = f"chef-{draft_id}"
                original = Recipe.model_validate_json(
                    ChefLedger(self._data_dir).draft(draft_id)
                ).model_dump()
            recipe = Recipe.model_validate({**original, **fields, "id": identity})
            saved = store.save(recipe, image)
        self._json(
            {"id": saved.id, "changed": current is None or saved.updated_at != current.updated_at},
            HTTPStatus.CREATED if creating else HTTPStatus.OK,
        )

    def _estimate_nutrition(self, payload: dict[str, object]) -> None:
        """Return a draft estimate using the editor ingredients and any linked quantities.

        Args:
            payload: Ingredient quantities and servings from the editor.

        Returns:
            None: Writes an estimate or a user-facing error.
        """
        if self._nutrition_estimator is None:
            self._json(
                {"error": f"Szacowanie AI wymaga ustawienia {OPENAI_API_KEY_ENV} na serwerze."},
                HTTPStatus.SERVICE_UNAVAILABLE,
            )
            return None
        try:
            links = _COMPONENT_LIST.validate_python(payload.get("components", []))
            payload = {key: value for key, value in payload.items() if key != "components"}
            if links:
                ingredients = payload.get("ingredients")
                if not isinstance(ingredients, list):
                    raise ValueError("Expected an ingredient list")
                with SqliteStore(self._data_dir, read_only=True) as store, store.transaction():
                    resolved = RecipeComponents(store.get).resolve(links)
                payload["ingredients"] = [
                    *ingredients,
                    *(ingredient for component in resolved for ingredient in component.ingredients),
                ]
            request = NutritionEstimateRequest.model_validate(payload)
        except ValueError:
            self._json(
                {"error": "Sprawdź składniki, ich ilości i liczbę porcji."},
                HTTPStatus.BAD_REQUEST,
            )
            return None
        try:
            nutrition = self._nutrition_estimator.estimate(request)
        except NutritionEstimateError:
            self._json(
                {"error": "Nie udało się oszacować wartości odżywczych. Spróbuj ponownie."},
                HTTPStatus.BAD_GATEWAY,
            )
            return None
        basis = nutrition_input_fingerprint(request.servings, request.ingredients)
        self._json(nutrition.model_dump(mode="json"), headers={_NUTRITION_BASIS_HEADER: basis})
        return None

    def _merge_variants(self, recipe_id: str, payload: dict[str, object]) -> None:
        """Collapse current matching variants and preserve all source references atomically.

        Args:
            recipe_id: Stable identity of the recipe being merged.
            payload: The exact updated_at token observed by the browser.

        Returns:
            None: Writes the saved identity, or a missing/stale recipe response.

        Raises:
            ValueError: If the request contains unexpected fields.
            VariantMergeConflictError: If current variant content is incompatible.
        """
        if payload.keys() != {"updated_at"}:
            raise ValueError("Variant merge requires only an updated_at token")
        with SqliteStore(self._data_dir) as store, store.transaction():
            current = store.get(recipe_id)
            if current is None:
                self._json({"error": "Nie znaleziono przepisu."}, HTTPStatus.NOT_FOUND)
                return None
            if payload["updated_at"] != current.model_dump(mode="json")["updated_at"]:
                self._json(
                    {"error": "Przepis zmienił się. Odśwież go przed łączeniem wariantów."},
                    HTTPStatus.CONFLICT,
                )
                return None
            merged = SharedVariantMerger().merge(current)
            sources = self._shared_sources(store, current)
            for variant in current.variants.values():
                if variant.source is not None and variant.source not in sources:
                    sources.append(variant.source)
            saved = store.save(merged)
            store.set_state(
                f"{SHARED_SOURCES_STATE_PREFIX}{current.id}",
                json.dumps([source.model_dump(mode="json") for source in sources]),
            )
        self._json({"id": saved.id, "changed": True})
        return None

    @staticmethod
    def _shared_sources(store: SqliteStore, recipe: Recipe) -> list[Source]:
        """Load source references retained when audience variants were collapsed.

        Args:
            store: Current recipe database connection.
            recipe: Recipe whose shared variant and retained sources are requested.

        Returns:
            list[Source]: Unique shared provenance, including the active variant's source.
        """
        stored = store.get_state(f"{SHARED_SOURCES_STATE_PREFIX}{recipe.id}")
        sources = [Source.model_validate(value) for value in json.loads(stored or "[]")]
        shared = recipe.variants.get(VariantKind.FAMILY)
        if shared is not None and shared.source is not None and shared.source not in sources:
            sources.append(shared.source)
        return sources

    def _list(self, store: SqliteStore, query: dict[str, list[str]]) -> None:
        values = {key: value[-1] for key, value in query.items()}
        filters = RecipeFilters(
            query=values.get("q", ""),
            meal=MealType(values["meal"]) if values.get("meal") else None,
            dish=DishType(values["dish"]) if values.get("dish") else None,
            variant=VariantKind(values["variant"])
            if values.get("variant") and values["variant"] != COMBINED_VARIANT
            else None,
            favorite=values.get("favorite") == "1",
            tag=values.get("tag", ""),
            uncategorized=values.get("uncategorized") == "1",
            hidden=values.get("hidden") == "1",
        )
        requested_page = int(values.get("page", "1"))
        if not 1 <= requested_page <= MAX_PAGE:
            raise ValueError("Invalid page")
        recipes = store.all()
        active = [recipe for recipe in recipes if not recipe.user.hidden]
        collection = [recipe for recipe in recipes if recipe.user.hidden == filters.hidden]
        selected = sorted(
            select_recipes(recipes, filters), key=lambda recipe: slugify(recipe.title)
        )
        pages = max(1, (len(selected) + PAGE_SIZE - 1) // PAGE_SIZE)
        page = min(requested_page, pages)
        visible = selected[(page - 1) * PAGE_SIZE : page * PAGE_SIZE]
        self._json(
            {
                "items": [_summary(recipe) for recipe in visible],
                "total": len(selected),
                "page": page,
                "pages": pages,
                "tags": sorted({tag for recipe in collection for tag in recipe.user.tags}),
                "counts": {
                    "all": len(active),
                    "favorites": sum(r.user.favorite for r in active),
                    "uncategorized": sum(not r.effective_meal_types for r in active),
                    "hidden": len(recipes) - len(active),
                },
            }
        )

    def _json(
        self,
        payload: object,
        status: HTTPStatus = HTTPStatus.OK,
        *,
        headers: dict[str, str] | None = None,
    ) -> None:
        """Send a JSON body and optional endpoint-specific response headers.

        Args:
            payload: JSON-compatible response body.
            status: HTTP status for the response.
            headers: Additional headers supplied by the handler.

        Returns:
            None: The encoded response is written to the client.
        """
        self._respond(
            json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            "application/json",
            status,
            headers=headers,
        )
        return None

    def _file(self, path: Path) -> None:
        content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        self._respond(path.read_bytes(), content_type)

    def _respond(
        self,
        content: bytes,
        content_type: str,
        status: HTTPStatus = HTTPStatus.OK,
        *,
        headers: dict[str, str] | None = None,
    ) -> None:
        """Send encoded content with the common security and cache headers.

        Args:
            content: Encoded response body.
            content_type: MIME type of the response body.
            status: HTTP status for the response.
            headers: Additional headers supplied by the handler.

        Returns:
            None: Writes headers and content to the client.
        """
        self.send_response(status)
        self.send_header(
            "Content-Type",
            content_type + ("; charset=utf-8" if content_type.startswith("text/") else ""),
        )
        self.send_header("Content-Length", str(len(content)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data: blob:; style-src 'self'; "
            "script-src 'self'; frame-ancestors 'none'",
        )
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(content)
        return None

    def log_message(self, message: str, *args: object) -> None:
        """Send request diagnostics through application logging."""
        logger.info(message, *args)


def _uploaded_image(value: object) -> ImageData | None:
    """Decode a bounded raster upload without trusting a supplied file name."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("Invalid image")
    image = raster_image(base64.b64decode(value, validate=True), max_bytes=MAX_IMAGE_BYTES)
    if image.extension == "bmp":
        raise ValueError("Unsupported raster image")
    return image


def _image_url(recipe: Recipe) -> str:
    return f"/images/{recipe.id}" if recipe.image else "/empty_dish.png"


def _summary(recipe: Recipe) -> dict[str, object]:
    return {
        "id": recipe.id,
        "title": recipe.title,
        "image_url": _image_url(recipe),
        "meal_types": recipe.effective_meal_types,
        "dish_types": recipe.effective_dish_types,
        "variants": list(recipe.variants),
        "favorite": recipe.user.favorite,
        "hidden": recipe.user.hidden,
        "minutes": recipe.user.preparation_minutes,
        "tags": recipe.user.tags,
    }


def serve(data_dir: Path, config: ServerConfig) -> None:
    """Run the web server with instance network settings and optional nutrition AI.

    Args:
        data_dir: Directory containing the validated instance database and images.
        config: Listener configuration and allowed browser origins.

    Returns:
        None: Runs until the server is stopped.
    """
    if not (data_dir / DATABASE_NAME).is_file():
        raise StoreError("No SQLite database found; run migrate-json before starting the browser")
    with SqliteStore(data_dir) as store:
        store.all()  # Validate data before announcing a running application.
    api_key = configured_openai_key() or os.environ.get(LEGACY_NUTRITION_API_KEY_ENV, "").strip()
    handler = partial(RecipeHandler, data_dir=data_dir.resolve(), config=config)
    with RecipeServer((config.host, config.port), handler) as server:
        server.nutrition_estimator = OpenAINutritionEstimator(api_key) if api_key else None
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            logger.info("Recipe browser stopped")
