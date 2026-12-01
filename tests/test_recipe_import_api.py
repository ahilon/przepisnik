"""Exercise SQLite imports through the application with disposable collections."""

import json
import sqlite3
from contextlib import closing
from http import HTTPStatus
from http.client import HTTPConnection
from pathlib import Path
from typing import cast
from urllib.parse import urlsplit

import pytest
from recipe_import_fixtures import DUPLICATE_ID, NEW_WITH_PHOTO, NEW_WITHOUT_PHOTO

from przepisnik.cli import main
from przepisnik.core.database import DATABASE_NAME, SqliteStore
from przepisnik.core.models import recipe_id_for

PREVIEW = "/api/recipe-import/preview"
SAVE = "/api/recipe-import/save"


class ImportClient:
    """Send binary uploads to an isolated instance."""

    def __init__(self, app_url: str) -> None:
        """Store the host and origin of the test instance."""
        self._url = app_url

    def upload(
        self, path: str, content: bytes, *, origin: str | None = None
    ) -> tuple[int, dict[str, object]]:
        """Return the JSON response to an uploaded file or framed selection."""
        headers = {
            "Content-Type": "application/octet-stream",
            "Origin": origin or self._url,
        }
        with closing(HTTPConnection(urlsplit(self._url).netloc, timeout=5)) as client:
            client.request("POST", path, content, headers)
            response = client.getresponse()
            return response.status, cast(dict[str, object], json.loads(response.read()))

    def photo(self, recipe_id: str) -> tuple[int, bytes]:
        """Fetch the same recipe photo that the browser displays."""
        with closing(HTTPConnection(urlsplit(self._url).netloc, timeout=5)) as client:
            client.request("GET", f"/images/{recipe_id}")
            response = client.getresponse()
            return response.status, response.read()


def _selection(content: bytes, preview: dict[str, object], indexes: list[int]) -> bytes:
    """Frame the selected indexes and preview revision before the file bytes."""
    header = json.dumps({"selected": indexes, "revision": preview["revision"]})
    return header.encode() + b"\n" + content


def test_import_defaults_protect_original_and_copy_photo(
    app_url: str, recipe_data: Path, recipe_import_file: Path
) -> None:
    """Add the two new recipes and serve the embedded photo without changing the existing one."""
    api = ImportClient(app_url)
    with SqliteStore(recipe_data, read_only=True) as store:
        original = store.get(DUPLICATE_ID)
        assert original is not None
        initial = store.all()
    existing_photo = api.photo(DUPLICATE_ID)
    assert existing_photo[0] == HTTPStatus.OK
    content = recipe_import_file.read_bytes()
    before = (recipe_data / DATABASE_NAME).read_bytes()
    status, preview = api.upload(PREVIEW, content)
    assert status == HTTPStatus.OK
    rows = cast(list[dict[str, object]], preview["recipes"])
    assert rows == [
        {"index": 0, "title": original.title, "duplicate": "identical", "has_photo": True},
        {"index": 1, "title": NEW_WITH_PHOTO, "duplicate": None, "has_photo": True},
        {"index": 2, "title": NEW_WITHOUT_PHOTO, "duplicate": None, "has_photo": False},
    ]
    assert (recipe_data / DATABASE_NAME).read_bytes() == before

    selected = [cast(int, row["index"]) for row in rows if row["duplicate"] is None]
    status, result = api.upload(SAVE, _selection(content, preview, selected))
    assert status == HTTPStatus.CREATED
    assert result["recipes"] == [
        {"title": title, "id": recipe_id_for(title)}
        for title in (NEW_WITH_PHOTO, NEW_WITHOUT_PHOTO)
    ]
    with SqliteStore(recipe_data, read_only=True) as store:
        assert len(store.all()) == len(initial) + 2
        assert store.get(DUPLICATE_ID) == original
        new_recipe = store.get(recipe_id_for(NEW_WITHOUT_PHOTO))
        assert new_recipe is not None
        assert new_recipe.image is None
    assert api.photo(DUPLICATE_ID) == existing_photo
    assert api.photo(recipe_id_for(NEW_WITH_PHOTO)) == (
        HTTPStatus.OK,
        (recipe_data / "empty_dish.png").read_bytes(),
    )
    return None


def test_import_explicit_duplicate_and_deselection(
    app_url: str, recipe_data: Path, recipe_import_file: Path
) -> None:
    """Save an explicit duplicate as a copy, skip an unchecked recipe and reject stale retries."""
    api = ImportClient(app_url)
    content = recipe_import_file.read_bytes()
    status, preview = api.upload(PREVIEW, content)
    assert status == HTTPStatus.OK
    request = _selection(content, preview, [0, 1])
    old_photo = api.photo(DUPLICATE_ID)
    status, result = api.upload(SAVE, request)
    assert status == HTTPStatus.CREATED
    saved = cast(list[dict[str, str]], result["recipes"])
    assert len(saved) == 2
    assert saved[0]["id"] != DUPLICATE_ID
    assert saved[1]["id"] == recipe_id_for(NEW_WITH_PHOTO)
    with SqliteStore(recipe_data, read_only=True) as store:
        assert store.get(recipe_id_for(NEW_WITHOUT_PHOTO)) is None
        original = store.get(DUPLICATE_ID)
        copy = store.get(saved[0]["id"])
        assert original is not None
        assert copy is not None
        assert (copy.version, copy.title, copy.variants) == (2, original.title, original.variants)
    assert api.photo(DUPLICATE_ID) == old_photo
    assert api.photo(saved[0]["id"]) == (
        HTTPStatus.OK,
        (recipe_data / "empty_dish.png").read_bytes(),
    )

    status, updated = api.upload(SAVE, request)
    assert status == HTTPStatus.CONFLICT
    assert updated["revision"] != preview["revision"]
    with SqliteStore(recipe_data, read_only=True) as store:
        assert len(store.versions(original.title)) == 2
    return None


def test_plain_database_imports_data_and_checks_selection(
    app_url: str, recipe_data: Path, recipe_import_file: Path
) -> None:
    """Handle a plain database with external photo names and reject an invalid index."""
    with closing(sqlite3.connect(recipe_import_file)) as db, db:
        db.execute("DROP TABLE recipe_exchange_photos")
    api = ImportClient(app_url)
    content = recipe_import_file.read_bytes()
    status, preview = api.upload(PREVIEW, content)
    assert status == HTTPStatus.OK
    rows = cast(list[dict[str, object]], preview["recipes"])
    assert all(row["has_photo"] is False for row in rows)
    assert api.upload(SAVE, _selection(content, preview, [1, 999]))[0] == HTTPStatus.BAD_REQUEST
    with SqliteStore(recipe_data, read_only=True) as store:
        assert store.get(recipe_id_for(NEW_WITH_PHOTO)) is None
    assert api.upload(SAVE, _selection(content, preview, [1]))[0] == HTTPStatus.CREATED
    with SqliteStore(recipe_data, read_only=True) as store:
        imported = store.get(recipe_id_for(NEW_WITH_PHOTO))
        assert imported is not None
        assert imported.image is None
    return None


def test_invalid_database_photos_and_origin_are_rejected(
    app_url: str, recipe_data: Path, recipe_import_file: Path
) -> None:
    """Reject malformed data and disallowed origins before changing the collection."""
    before = (recipe_data / DATABASE_NAME).read_bytes()
    api = ImportClient(app_url)
    assert api.upload(PREVIEW, b"broken file")[0] == HTTPStatus.BAD_REQUEST
    assert (
        api.upload(PREVIEW, recipe_import_file.read_bytes(), origin="https://invalid.example")[0]
        == HTTPStatus.FORBIDDEN
    )
    with closing(sqlite3.connect(recipe_import_file)) as db, db:
        db.execute("UPDATE recipe_exchange_photos SET content = ?", (b"<svg/>",))
    assert api.upload(PREVIEW, recipe_import_file.read_bytes())[0] == HTTPStatus.BAD_REQUEST
    assert (recipe_data / DATABASE_NAME).read_bytes() == before
    return None


def test_cli_exports_a_new_file_without_overwriting(
    recipe_data: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Expose the portable exporter through the public CLI and protect an existing output."""
    output = tmp_path / "recipes-export.db"
    args = ["--data-dir", str(recipe_data), "export-db", str(output)]
    assert main(args) == 0
    with SqliteStore(recipe_data, read_only=True) as store:
        count = len(store.all())
    assert json.loads(capsys.readouterr().out) == {"file": str(output), "recipes": count}
    before = output.read_bytes()
    assert main(args) == 1
    assert output.read_bytes() == before
    return None
