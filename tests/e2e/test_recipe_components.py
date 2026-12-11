"""Exercise recipe linking, serving scaling and shopping from the editor."""

from pathlib import Path

from playwright.sync_api import Page, expect
from ui_actions import ApplicationActions

from przepisnik.core.database import SqliteStore
from przepisnik.core.models import Ingredient, Recipe, Variant, VariantKind


def test_link_edit_source_and_detach_recipe(app_page: Page, recipe_data: Path) -> None:
    """Link dough, buy scaled ingredients, see a source edit and detach it again."""
    titles = ("Ciasto testowe", "Paszteciki testowe")
    with SqliteStore(recipe_data) as store, store.transaction():
        store.save(
            Recipe(
                id="test-dough",
                title=titles[0],
                steps=["Zagnieć ciasto."],
                variants={
                    VariantKind.FAMILY: Variant(
                        ingredients=[Ingredient(name="Mąka testowa", amount=1000, unit="g")]
                    )
                },
            )
        )
        store.save(
            Recipe(
                id="test-pastry",
                title=titles[1],
                steps=["Uformuj paszteciki."],
                variants={
                    VariantKind.FAMILY: Variant(
                        ingredients=[Ingredient(name="Masło testowe", amount=0.5, unit="szt.")]
                    )
                },
            )
        )

    page = app_page
    app = ApplicationActions(page)
    app.search_product(titles[1])
    app.open_recipe(titles[1])
    app.open_editor()
    editor = page.locator("#editor")
    editor.get_by_label("Jednostka", exact=True).select_option("kostka")
    editor.get_by_role("button", name="+ Podłącz przepis", exact=True).click()
    editor.get_by_role("searchbox", name="Szukaj przepisu").fill(titles[0])
    editor.get_by_label("Przepis i wariant").select_option(label=f"{titles[0]} · Wspólne")
    editor.get_by_role("button", name="Podłącz wybrany przepis").click()
    editor.get_by_label("Liczba porcji na cały wariant").fill("0.5")
    expect(editor.get_by_label("Nazwa składnika")).to_have_value("Masło testowe")
    app.save_recipe()

    component = page.locator(".component-preview")
    expect(component).to_contain_text("Mąka testowa — 500 g")
    expect(component).to_contain_text("Zagnieć ciasto.")
    app.set_servings("2")
    expect(component).to_contain_text("Mąka testowa — 1000 g")
    app.add_recipe_to_shopping()
    app.show_shopping_list()
    for product, amount, unit in (("Mąka testowa", "1000", "g"), ("Masło testowe", "1", "kostka")):
        row = page.locator(".shopping-row").filter(has=page.get_by_text(product, exact=True))
        expect(row.get_by_label("Ilość", exact=True)).to_have_value(amount)
        expect(row.get_by_label("Jednostka", exact=True)).to_have_value(unit)
    page.locator("#close-shopping").click()

    component.get_by_role("button", name=f"Otwórz przepis: {titles[0]} · Wspólne").click()
    expect(page.locator("#detail-title")).to_have_text(titles[0])
    app.open_editor()
    editor.get_by_label("Ilość", exact=True).fill("1200")
    app.save_recipe()
    expect(page.locator("#detail .ingredients")).to_contain_text("Mąka testowa — 1200 g")
    page.locator("#close-detail").click()
    app.open_recipe(titles[1])
    expect(component).to_contain_text("Mąka testowa — 600 g")
    app.open_editor()
    expect(editor.get_by_label("Liczba porcji na cały wariant")).to_have_value("0.5")
    editor.get_by_role("button", name=f"Odepnij przepis: {titles[0]} · Wspólne").click()
    app.save_recipe()
    expect(page.locator("#detail .ingredients")).to_contain_text("Masło testowe — 0,5 kostka")
    expect(component).to_have_count(0)
    return None
