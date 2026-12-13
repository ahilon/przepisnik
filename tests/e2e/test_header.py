"""Exercise the recipe and shopping controls during page scrolling."""

import pytest
from playwright.sync_api import Page, expect


@pytest.mark.parametrize(
    ("width", "height"),
    [(1366, 600), (320, 480)],
    ids=["desktop", "narrow-mobile"],
)
def test_header_actions_stay_in_viewport(app_page: Page, width: int, height: int) -> None:
    """Keep the complete action buttons on screen as the recipe list scrolls.

    Args:
        app_page: Browser showing a disposable recipe collection.
        width: Viewport width in CSS pixels.
        height: Viewport height in CSS pixels.

    Returns:
        None: All three actions stay visible before and after scrolling.
    """
    app_page.set_viewport_size({"width": width, "height": height})
    expect(app_page.locator("#grid")).to_have_attribute("aria-busy", "false")
    header = app_page.get_by_role("banner")
    expect(header.get_by_text("Przepisy", exact=True)).to_have_count(0)
    actions = [
        header.get_by_role("button", name="+ Dodaj przepis", exact=True),
        header.get_by_role("button", name="Importuj", exact=True),
        header.get_by_role("button", name="Lista zakupów"),
    ]
    for action in actions:
        expect(action).to_be_in_viewport(ratio=1)

    if width == 320:
        add, import_button, shopping = [action.bounding_box() for action in actions]
        assert add and import_button and shopping
        assert add["height"] >= 44
        assert add["y"] + add["height"] <= min(import_button["y"], shopping["y"])
        assert add["width"] >= import_button["width"] + shopping["width"]

    app_page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
    expect(app_page.get_by_role("heading", level=1)).not_to_be_in_viewport()
    for action in actions:
        expect(action).to_be_in_viewport(ratio=1)
    return None
