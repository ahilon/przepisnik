"""Verify the SQLite import dialog with a small portable file."""

import re
from pathlib import Path

from playwright.sync_api import Page, expect
from recipe_import_fixtures import NEW_WITH_PHOTO, NEW_WITHOUT_PHOTO


def test_import_dialog_saves_only_checked_recipes(app_page: Page, recipe_import_file: Path) -> None:
    """Preview a duplicate, change the defaults and list the recipe actually saved."""
    app_page.get_by_role("button", name="Importuj", exact=True).click()
    dialog = app_page.get_by_role("dialog", name="Importuj przepisy")
    dialog.get_by_label("Plik SQLite", exact=False).set_input_files(recipe_import_file)
    duplicate = dialog.get_by_role("checkbox", name=re.compile("Duplikat"))
    with_photo = dialog.get_by_role("checkbox", name=re.compile(NEW_WITH_PHOTO))
    without_photo = dialog.get_by_role("checkbox", name=NEW_WITHOUT_PHOTO)
    expect(duplicate).not_to_be_checked()
    expect(with_photo).to_be_checked()
    expect(without_photo).to_be_checked()
    without_photo.uncheck()
    dialog.get_by_role("button", name="Zapisz zaznaczone").click()
    expect(dialog.get_by_role("status")).to_have_text("Zapisano przepisów: 1.")
    expect(dialog.get_by_role("listitem")).to_have_text(NEW_WITH_PHOTO)
    dialog.get_by_role("button", name="Zamknij").click()
    expect(app_page.get_by_role("button", name=f"Otwórz przepis: {NEW_WITH_PHOTO}")).to_be_visible()
    expect(
        app_page.get_by_role("button", name=f"Otwórz przepis: {NEW_WITHOUT_PHOTO}")
    ).to_have_count(0)
    return None
