"""Exercise recipe details in a small viewport."""

from playwright.sync_api import Page, expect
from ui_actions import ApplicationActions


def test_recipe_scrolls_without_moving_collection(app_page: Page) -> None:
    """Keep the close button available and restore the collection position.

    Args:
        app_page: Browser showing the disposable demo collection.

    Returns:
        None: The details scroll independently and start at the top on reopening.
    """
    page = app_page
    page.set_viewport_size({"width": 320, "height": 480})
    app = ApplicationActions(page)
    title = "Kurczak w łagodnym sosie pomidorowo-maślanym z ryżem"
    card = page.get_by_role("button", name=f"Otwórz przepis: {title}", exact=True)
    card.evaluate("card => card.scrollIntoView({block: 'center'})")
    scroll_before = page.evaluate("window.scrollY")
    assert scroll_before > 0
    app.open_recipe(title)
    dialog = page.get_by_role("dialog", name=title, exact=True)
    content = dialog.locator("#detail-content")
    close = dialog.get_by_role("button", name="Zamknij szczegóły", exact=True)
    expect(close).to_be_in_viewport(ratio=1)
    expect(content).to_have_js_property("scrollTop", 0)
    assert content.evaluate("el => el.scrollWidth <= el.clientWidth")
    assert page.evaluate("getComputedStyle(document.documentElement).overflowY") == "hidden"

    content.hover()
    page.mouse.wheel(0, 5000)
    page.wait_for_function(
        """() => {
          const content = document.querySelector('#detail-content');
          return content.scrollTop > 0
            && content.scrollHeight - content.clientHeight - content.scrollTop <= 1;
        }"""
    )
    page.mouse.wheel(0, 500)
    expect(close).to_be_in_viewport(ratio=1)
    assert page.evaluate("window.scrollY") == scroll_before

    close.click()
    expect(dialog).to_be_hidden()
    assert page.evaluate("window.scrollY") == scroll_before
    app.open_recipe(title)
    expect(content).to_have_js_property("scrollTop", 0)
    expect(close).to_be_in_viewport(ratio=1)
    return None
