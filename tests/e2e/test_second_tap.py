"""The second tap of a double tap mustn't press what was behind the thing that closed."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.e2e.places import open_place
from tests.e2e.test_devices_ui import tile
from tests.e2e.test_dock import place
from tests.e2e.test_ui import Server, sync_api

pytestmark = pytest.mark.e2e
expect = sync_api.expect

# Presses the same spot again ``after`` ms from the moment ``selector`` goes away.
AGAIN = """([selector, x, y, after]) => {
    const el = document.querySelector(selector);
    const shown = () => el.matches("dialog") ? el.open : !el.hidden;
    window.again = new Promise((done) => new MutationObserver((_, watcher) => {
        if (shown()) return;
        watcher.disconnect();
        setTimeout(() => {
            const under = document.elementFromPoint(x, y);
            under.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true, clientX: x, clientY: y, detail: 2 }));
            done(under.closest("a, button, label, [data-go]")?.textContent.trim() || under.tagName);
        }, after);
    }).observe(el, { attributes: true }));
}"""


def press_twice(pg, button: str, closes: str, after: int) -> str:  # type: ignore[no-untyped-def]
    """Press ``button``, and its spot again once ``closes`` is gone; returns what was there."""
    expect(pg.locator(button)).to_be_visible(timeout=10_000)
    expect(pg.locator(button)).to_be_enabled()
    pg.wait_for_timeout(500)  # it has slid in
    box = pg.locator(button).bounding_box()
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    pg.evaluate(AGAIN, [closes, x, y, after])
    pg.mouse.click(x, y)
    return str(pg.evaluate("window.again"))


def choose(page, devices: list[Server], path: Path) -> None:  # type: ignore[no-untyped-def]
    path.write_text("hi")
    page.goto(devices[0].url)
    tile(page, "Bravo").locator(".device-button").click(timeout=10_000)
    page.set_input_files("#file-input", str(path))


def test_double_tapping_send_stays_on_send(devices, page, tmp_path) -> None:  # type: ignore[no-untyped-def]
    page.set_viewport_size({"width": 390, "height": 844})
    choose(page, devices, tmp_path / "a.txt")
    under = press_twice(page, "#send-go", "#send-bar", 60)
    assert under in {"Watch", "Clipboard"}  # the dock is there at once…
    page.wait_for_timeout(100)
    assert place(page) == "send"  # …but that tap wasn't for it
    page.wait_for_timeout(400)
    page.locator("#dock [data-go=watch]").click()
    assert place(page) == "watch"


def test_a_later_tap_in_that_spot_works(devices, page, tmp_path) -> None:  # type: ignore[no-untyped-def]
    page.set_viewport_size({"width": 390, "height": 844})
    choose(page, devices, tmp_path / "a.txt")
    press_twice(page, "#send-go", "#send-bar", 450)
    page.wait_for_timeout(100)
    assert place(page) != "send"


@pytest.mark.parametrize("closed_by", ["accept", "sender"])
def test_a_tap_when_the_request_has_just_closed(  # type: ignore[no-untyped-def]
    devices, page, second_page, tmp_path, closed_by
) -> None:
    second_page.set_viewport_size({"width": 390, "height": 844})
    second_page.goto(devices[1].url)
    second_page.evaluate(
        "() => { window.pressed = 0; document.addEventListener('click', (e) => { if (!e.target.closest('dialog')) pressed += 1; }); }"
    )
    choose(page, devices, tmp_path / "a.txt")
    page.click("#send-go")
    open_place(page, "recent")  # its Cancel button
    if closed_by == "accept":
        press_twice(second_page, "#incoming-accept", "#incoming-dialog", 60)
    else:
        expect(second_page.locator("#incoming-accept")).to_be_visible(timeout=10_000)
        second_page.wait_for_timeout(500)
        box = second_page.locator("#incoming-accept").bounding_box()
        second_page.evaluate(AGAIN, ["#incoming-dialog", box["x"] + 20, box["y"] + 20, 60])
        page.get_by_role("button", name="Cancel a.txt").click()
        second_page.evaluate("window.again")
    assert second_page.evaluate("pressed") == 0


def test_double_tapping_accept_answers_one_of_two_requests(  # type: ignore[no-untyped-def]
    devices, page, second_page, tmp_path
) -> None:
    second_page.goto(devices[1].url)
    for name in ("a.txt", "b.txt"):
        choose(page, devices, tmp_path / name)
        page.click("#send-go")
        expect(page.locator("#send-bar")).to_be_hidden()
        page.wait_for_timeout(300)
        page.on("dialog", lambda d: d.accept()) if name == "a.txt" else None
    expect(second_page.locator("#incoming-dialog")).to_be_visible(timeout=10_000)
    press_twice(second_page, "#incoming-accept", "#incoming-dialog", 150)
    second_page.wait_for_timeout(1500)
    states = second_page.evaluate(
        "fetch('/api/state').then(r => r.json()).then(d => d.incoming.map(s => s.state).sort())"
    )
    assert states.count("pending") == 1


def test_enter_still_works_right_after_a_close(devices, page, tmp_path) -> None:  # type: ignore[no-untyped-def]
    page.set_viewport_size({"width": 390, "height": 844})
    choose(page, devices, tmp_path / "a.txt")
    page.locator("#send-clear").click()
    page.locator("#dock [data-go=watch]").focus()
    page.keyboard.press("Enter")
    assert place(page) == "watch"
