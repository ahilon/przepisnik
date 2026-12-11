"""Transfer selected recipe snapshots and optional photos between Przepiśnik collections."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from pydantic import ValidationError

from przepisnik.core.components import RecipeComponentError, RecipeComponents
from przepisnik.core.database import DATABASE_NAME, SqliteStore
from przepisnik.core.identity import content_fingerprint
from przepisnik.core.models import ImageData, Recipe, slugify
from przepisnik.core.schema import DATABASE_VERSION, initialize_schema
from przepisnik.errors import StoreError

MAX_EXCHANGE_BYTES = 64_000_000
MAX_EXCHANGE_RECIPES = 5_000
MAX_IMAGE_BYTES = 8_000_000
_MIN_DATABASE_VERSION = 1
_PHOTO_TABLE = "recipe_exchange_photos"
_RASTER_HEADERS = {
    b"\x89PNG\r\n\x1a\n": "png",
    b"\xff\xd8\xff": "jpg",
    b"GIF87a": "gif",
    b"GIF89a": "gif",
    b"BM": "bmp",
}


class ExchangeFileError(ValueError):
    """The uploaded file or selected entries cannot be imported."""


def raster_image(content: bytes, *, max_bytes: int = MAX_IMAGE_BYTES) -> ImageData:
    """Detect the raster file type within the caller's byte limit."""
    if not 0 < len(content) <= max_bytes:
        raise ValueError("Image exceeds the size limit or is empty")
    if content.startswith(b"RIFF") and content[8:12] == b"WEBP":
        return ImageData(content=content, extension="webp")
    for header, extension in _RASTER_HEADERS.items():
        if content.startswith(header):
            return ImageData(content=content, extension=extension)
    raise ValueError("Unsupported raster image")


@dataclass(frozen=True)
class ExchangeEntry:
    """One validated source recipe and its optional embedded photo."""

    recipe: Recipe
    photo: ImageData | None


class RecipeExchange:
    """Read an immutable source snapshot and offer append-only imports."""

    def __init__(self, path: Path) -> None:
        """Validate a plain collection or a portable SQLite file."""
        try:
            with path.open("rb") as source:
                self._digest = hashlib.file_digest(source, "sha256").hexdigest()
            with closing(sqlite3.connect(f"{path.resolve().as_uri()}?immutable=1", uri=True)) as db:
                db.execute("PRAGMA trusted_schema = OFF")
                db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, MAX_EXCHANGE_BYTES)
                self._entries = self._read(db)
        except (sqlite3.Error, ValidationError, TypeError) as exc:
            raise ExchangeFileError("Plik nie jest poprawną bazą Przepiśnika.") from exc

    @staticmethod
    def _read(db: sqlite3.Connection) -> list[ExchangeEntry]:
        """Read recipe rows and validate any photos embedded in the transport file."""
        version = db.execute("PRAGMA user_version").fetchone()[0]
        tables = {row[1]: row[2] for row in db.execute("PRAGMA main.table_list")}
        if (
            not _MIN_DATABASE_VERSION <= version <= DATABASE_VERSION
            or tables.get("recipes") != "table"
        ):
            raise ExchangeFileError("Plik nie jest obsługiwaną bazą Przepiśnika.")
        if _PHOTO_TABLE in tables and tables[_PHOTO_TABLE] != "table":
            raise ExchangeFileError("Nieprawidłowa tabela zdjęć w pliku importu.")
        rows = db.execute("SELECT id, payload FROM main.recipes ORDER BY id").fetchmany(
            MAX_EXCHANGE_RECIPES + 1
        )
        if len(rows) > MAX_EXCHANGE_RECIPES:
            raise ExchangeFileError(f"Plik zawiera więcej niż {MAX_EXCHANGE_RECIPES} przepisów.")
        entries = []
        seen_ids = set()
        for recipe_id, payload in rows:
            recipe = Recipe.model_validate_json(payload)
            if recipe.id != recipe_id or recipe.id in seen_ids:
                raise ExchangeFileError("Plik zawiera niespójne identyfikatory przepisów.")
            seen_ids.add(recipe.id)
            photo = None
            if _PHOTO_TABLE in tables and recipe.image is not None:
                photo = RecipeExchange._read_photo(db, recipe.id)
            entries.append(ExchangeEntry(recipe, photo))
        return entries

    @staticmethod
    def _read_photo(db: sqlite3.Connection, recipe_id: str) -> ImageData:
        """Load a single bounded raster BLOB for a recipe with a photo."""
        rows = db.execute(
            "SELECT content FROM main.recipe_exchange_photos "
            "WHERE recipe_id = ? AND typeof(content) = 'blob' AND length(content) <= ? LIMIT 2",
            (recipe_id, MAX_IMAGE_BYTES),
        ).fetchall()
        if len(rows) != 1:
            raise ExchangeFileError("Brakuje zdjęcia lub zdjęcie przekracza 8 MB.")
        try:
            return raster_image(rows[0][0])
        except ValueError as exc:
            raise ExchangeFileError("Plik zawiera nieobsługiwane zdjęcie.") from exc

    def preview(self, store: SqliteStore) -> dict[str, object]:
        """Return recipe titles, duplicate labels, photo availability and a revision."""
        by_title: dict[str, set[tuple[tuple[str, str], ...]]] = {}
        destination_ids: list[list[str]] = []
        rows = []
        for index, entry in enumerate(self._entries):
            recipe = entry.recipe
            title = slugify(recipe.title)
            if title not in by_title:
                matches = store.versions(recipe.title)
                by_title[title] = {_fingerprints(match) for match in matches}
                destination_ids.append([match.id for match in matches])
            fingerprints = by_title[title]
            fingerprint = _fingerprints(recipe)
            duplicate = None
            if fingerprints:
                duplicate = "identical" if fingerprint in fingerprints else "title"
            rows.append(
                {
                    "index": index,
                    "title": recipe.title,
                    "duplicate": duplicate,
                    "has_photo": entry.photo is not None,
                }
            )
            fingerprints.add(fingerprint)
        revision_data = json.dumps([self._digest, rows, destination_ids]).encode()
        return {"recipes": rows, "revision": hashlib.sha256(revision_data).hexdigest()}

    def save(self, store: SqliteStore, selected: list[int]) -> list[dict[str, str]]:
        """Append selected recipes and retain links using their newly allocated IDs.

        Args:
            store: Destination collection inside the caller's write transaction.
            selected: Source row indexes approved for import.

        Returns:
            list[dict[str, str]]: New identities and titles in source order.

        Raises:
            ExchangeFileError: If selected entries have invalid or omitted dependencies.
        """
        if any(index < 0 or index >= len(self._entries) for index in selected):
            raise ExchangeFileError("Zaznaczenie zawiera nieznany przepis.")
        entries = [self._entries[index] for index in sorted(set(selected))]
        by_id = {entry.recipe.id: entry for entry in entries}
        missing = {
            link.recipe_id
            for entry in entries
            for variant in entry.recipe.variants.values()
            for link in variant.components
            if link.recipe_id not in by_id
        }
        if missing:
            titles = {entry.recipe.id: entry.recipe.title for entry in self._entries}
            sources = ", ".join(sorted(titles.get(identity, identity) for identity in missing))
            raise ExchangeFileError(f"Zaznacz także podpięte przepisy: {sources}.")
        try:
            ordered = RecipeComponents(lambda _identity: None).ordered_recipes(
                entry.recipe for entry in entries
            )
        except RecipeComponentError as exc:
            raise ExchangeFileError(str(exc)) from exc

        identities: dict[str, tuple[str, int]] = {}
        reserved: set[str] = set()
        next_versions: dict[str, int] = {}
        for entry in entries:
            recipe = entry.recipe
            title = slugify(recipe.title)
            if title not in next_versions:
                existing = store.versions(recipe.title)
                next_versions[title] = max((match.version for match in existing), default=0) + 1
            version = next_versions[title]
            base = title or recipe.id
            identity = base if version == 1 else f"{base}-{version}"
            while identity in reserved or store.get(identity) is not None:
                version += 1
                identity = f"{base}-{version}"
            identities[recipe.id] = (identity, version)
            reserved.add(identity)
            next_versions[title] = version + 1

        for recipe in ordered.values():
            identity, version = identities[recipe.id]
            variants = {
                kind: variant.model_copy(
                    update={
                        "components": [
                            link.model_copy(update={"recipe_id": identities[link.recipe_id][0]})
                            for link in variant.components
                        ]
                    }
                )
                for kind, variant in recipe.variants.items()
            }
            copy = recipe.model_copy(
                update={
                    "id": identity,
                    "version": version,
                    "image": None,
                    "created_at": None,
                    "updated_at": None,
                    "variants": variants,
                }
            )
            store.save(copy, by_id[recipe.id].photo)
        return [
            {"id": identities[entry.recipe.id][0], "title": entry.recipe.title} for entry in entries
        ]


def export_recipes(data_dir: Path, output: Path) -> int:
    """Write a new portable SQLite file of recipe snapshots and embedded photos."""
    if not (data_dir / DATABASE_NAME).is_file():
        raise StoreError("No recipe database in the supplied data directory.")
    with SqliteStore(data_dir, read_only=True) as store:
        recipes = store.all()
    if len(recipes) > MAX_EXCHANGE_RECIPES:
        raise StoreError(f"The collection exceeds the limit of {MAX_EXCHANGE_RECIPES} recipes.")
    output.touch(exist_ok=False)
    try:
        with closing(sqlite3.connect(output)) as db:
            initialize_schema(db, output, read_only=False)
            _write_export(db, data_dir, recipes)
        if output.stat().st_size > MAX_EXCHANGE_BYTES:
            raise StoreError("The export exceeds the 64 MB upload limit.")
    except BaseException:
        output.unlink()
        raise
    return len(recipes)


def _write_export(db: sqlite3.Connection, data_dir: Path, recipes: list[Recipe]) -> None:
    """Populate the exchange file with recipes and validated raster bytes."""
    with db:
        db.execute(
            "CREATE TABLE recipe_exchange_photos (recipe_id TEXT PRIMARY KEY "
            "REFERENCES recipes(id), content BLOB NOT NULL)"
        )
        db.executemany(
            "INSERT INTO recipes(id, title_key, payload) VALUES (?, ?, ?)",
            ((recipe.id, slugify(recipe.title), recipe.model_dump_json()) for recipe in recipes),
        )
        for recipe in recipes:
            if recipe.image is None:
                continue
            with (data_dir / "recipes" / recipe.id / recipe.image).open("rb") as source:
                photo = raster_image(source.read(MAX_IMAGE_BYTES + 1))
            db.execute(
                "INSERT INTO recipe_exchange_photos (recipe_id, content) VALUES (?, ?)",
                (recipe.id, photo.content),
            )
    return None


def _fingerprints(recipe: Recipe) -> tuple[tuple[str, str], ...]:
    """Compare complete variant content independently of recipe metadata and photos."""
    return tuple(
        sorted(
            (kind.value, content_fingerprint(recipe.title, variant, recipe.steps_for(kind)))
            for kind, variant in recipe.variants.items()
        )
    )
