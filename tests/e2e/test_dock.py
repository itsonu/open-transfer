"""The dock: one place on screen at a time, on every size the app runs at.

The same page is the Android app, the Mac and Windows windows, Linux and any browser,
so the sizes below stand for those.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from tests.e2e.places import open_place
from tests.e2e.test_devices_ui import tile
from tests.e2e.test_ui import Server, server, sync_api  # noqa: F401 - a fixture

pytestmark = pytest.mark.e2e
expect = sync_api.expect

SIZES = {
    "small-phone": (320, 568),
    "android-phone": (412, 915),
    "phone-sideways": (844, 390),
    "tablet": (800, 1280),
    "desktop-window": (1000, 760),
    "large-window": (1920, 1080),
}


def place(pg) -> str:  # type: ignore[no-untyped-def]
    return pg.evaluate("document.body.dataset.place")  # type: ignore[no-any-return]


def item(pg, name: str):  # type: ignore[no-untyped-def]
    return pg.locator("#dock .dock-item", has_text=name)


def open_alpha(devices: list[Server], page) -> None:  # type: ignore[no-untyped-def]
    page.goto(devices[0].url)
    expect(tile(page, "Bravo")).to_be_visible(timeout=10_000)


def test_places_and_the_back_button(devices: list[Server], page) -> None:  # type: ignore[no-untyped-def]
    open_alpha(devices, page)
    expect(item(page, "Send")).to_have_attribute("aria-current", "page")
    page.locator("#dock-clipboard").click()
    expect(page.locator("#clipboard-none")).to_be_visible()
    expect(page.locator("#nearby")).to_be_hidden()
    expect(page.locator("#dock-clipboard")).to_have_attribute("aria-current", "page")
    page.locator("#recent-button").click()
    expect(page.locator("#activity-show")).to_be_visible()
    page.go_back()  # Android's Back does this
    expect(page.locator("#clipboard-none")).to_be_visible()
    page.go_back()
    expect(page.locator("#nearby")).to_be_visible()
    assert place(page) == "send"


def test_an_address_opens_its_place(devices: list[Server], page) -> None:  # type: ignore[no-untyped-def]
    page.goto(devices[0].url + "/#recent")
    open_place(page, "received")
    expect(page.locator("#library")).to_be_visible(timeout=10_000)
    page.goto(devices[0].url + "/#nonsense")
    expect(page.locator("#nearby")).to_be_visible(timeout=10_000)


def test_skip_to_content_stays_in_the_place(devices: list[Server], page) -> None:  # type: ignore[no-untyped-def]
    page.goto(devices[0].url + "/#clipboard")
    expect(page.locator("#clipboard-none")).to_be_visible(timeout=10_000)
    page.locator(".skip-link").focus()
    page.keyboard.press("Enter")
    expect(page.locator("#main")).to_be_focused()
    assert place(page) == "clipboard"


def test_the_dock_works_the_moment_a_preview_closes(devices: list[Server], page) -> None:  # type: ignore[no-untyped-def]
    """Closing a preview goes back in the page's history, a moment later. That late step
    must not undo where the dock was just asked to go."""
    (devices[0].root / "notes.txt").write_text("hi")
    page.goto(devices[0].url + "/#recent")
    open_place(page, "received")
    page.locator("#file-list .row-title", has_text="notes.txt").click()
    expect(page.locator("#preview-dialog")).to_be_visible()
    page.evaluate(
        """() => {
            const preview = document.querySelector("#preview-dialog");
            preview.addEventListener("close", () => document.querySelector("#dock [data-go=send]").click());
            preview.close();
        }"""
    )
    page.wait_for_timeout(500)
    assert place(page) == "send"
    expect(page.locator("#nearby")).to_be_visible()


def test_choosing_files_goes_to_send_and_hides_the_dock(  # type: ignore[no-untyped-def]
    devices: list[Server], page, tmp_path: Path
) -> None:
    open_alpha(devices, page)
    page.locator("#recent-button").click()
    sample = tmp_path / "hello.txt"
    sample.write_text("hi")
    page.locator("#file-input").set_input_files(str(sample))
    expect(page.locator("#send-bar")).to_be_visible()
    expect(page.locator("#nearby")).to_be_visible()
    expect(page.locator("#dock")).to_be_hidden()
    page.locator("#send-clear").click()
    expect(page.locator("#dock")).to_be_visible()


def test_slash_finds_the_search_box(devices: list[Server], page) -> None:  # type: ignore[no-untyped-def]
    open_alpha(devices, page)
    page.keyboard.press("/")
    assert place(page) == "recent"


def test_a_visitor_gets_one_page_and_no_dock(server: Server, page) -> None:  # type: ignore[no-untyped-def]  # noqa: F811
    page.goto(server.url)
    expect(page.locator("#dropzone")).to_be_visible()
    expect(page.locator("#library")).to_be_visible()
    expect(page.locator("#dock")).to_be_hidden()
    expect(page.locator("#recent-button")).to_be_hidden()


@pytest.mark.parametrize("size", SIZES)
def test_the_dock_fits(size: str, devices: list[Server], page) -> None:  # type: ignore[no-untyped-def]
    width, height = SIZES[size]
    page.set_viewport_size({"width": width, "height": height})
    open_alpha(devices, page)
    # Shelf isn't built yet; its section alone puts it in the dock, so test with all three.
    page.evaluate(
        """() => {
            const s = document.createElement("section");
            s.id = "shelf-section"; s.dataset.in = "shelf";
            document.querySelector("#main-view").append(s);
            const watch = document.querySelector("#watch-section");
            watch.hidden = true; watch.hidden = false;  // a change, so the dock looks again
        }"""
    )
    expect(page.locator("#dock .dock-item")).to_have_count(3)
    assert page.evaluate("document.documentElement.scrollWidth") <= width
    for box in page.locator("#dock .dock-item, #dock .dock-action").evaluate_all(
        """els => els.map(e => {
            const r = e.getBoundingClientRect(), t = e.querySelector("span").getBoundingClientRect();
            return { w: r.width, h: r.height, in: r.left >= 0 && r.right <= innerWidth && r.bottom <= innerHeight,
                     gap: Math.min(t.left - r.left, r.right - t.right) };
        })"""
    ):
        assert box["w"] >= 44, box
        assert box["h"] >= 40, box
        assert box["in"], box
        assert box["gap"] >= 4, box  # the label never touches the edge
    # The mark sits under the current place.
    item(page, "Watch").click()
    expect(item(page, "Watch")).to_have_attribute("aria-current", "page")
    page.wait_for_timeout(500)
    mark, target = (
        page.locator(s).bounding_box() for s in ("#dock .dock-mark", "#dock [data-go=watch]")
    )
    assert mark
    assert target
    assert abs(mark["x"] - target["x"]) < 2
    assert abs(mark["width"] - target["width"]) < 2


def test_reduced_motion_doesnt_slide(devices: list[Server], page) -> None:  # type: ignore[no-untyped-def]
    page.emulate_media(reduced_motion="reduce")
    open_alpha(devices, page)
    duration = page.locator("#dock .dock-mark").evaluate(
        "e => getComputedStyle(e).transitionDuration"
    )
    assert re.fullmatch(r"(0s|0\.0+1s|1e-05s)(, .*)?", duration), duration
