"""Notices, long names and small screens: what the device test of 2027-01-01 found."""

from __future__ import annotations

import time

import pytest

from tests.e2e.places import more_ways, open_place
from tests.e2e.test_devices_ui import tile
from tests.e2e.test_this_device import patch_state
from tests.e2e.test_ui import Server, sync_api

pytestmark = pytest.mark.e2e
expect = sync_api.expect

LONG = "Prakash’s really long living-room television computer"
LONG_FILE = "IMG_20261227_130421279 from the long trip home.jpg"

# What calls toast() on the page, in the page.
TOAST = """async ([message, options]) => {
    const lib = performance.getEntriesByType("resource").find((r) => r.name.includes("/lib.js"));
    const { toast } = await import(lib.name);
    if (options.undo) options.action = { label: "Undo", run: () => (window.undone = true) };
    toast(message, options);
}"""


def phone(browser, url: str, width: int = 320, height: int = 740):  # type: ignore[no-untyped-def]
    size = {"width": width, "height": height}
    page = browser.new_context(viewport=size, has_touch=True, is_mobile=True).new_page()
    page.goto(url)
    return page


def say(page, message: str, **options: object) -> None:  # type: ignore[no-untyped-def]
    page.evaluate(TOAST, [message, options])


# ------------------------------------------------------------------ notices


def test_one_notice_at_a_time(devices: list[Server], page) -> None:  # type: ignore[no-untyped-def]
    page.goto(devices[0].url)
    expect(tile(page, "Bravo")).to_be_visible(timeout=10_000)
    for name in ("one", "two", "three"):
        say(page, f"Received {name}")
        assert page.locator(".toast").all_inner_texts() == [f"Received {name}"]
    bar = page.locator(".topbar").bounding_box()
    page.wait_for_timeout(600)  # it slides in
    assert page.locator(".toast").bounding_box()["y"] >= bar["y"] + bar["height"]
    page.wait_for_timeout(1500)
    say(page, "Received four")  # the old one's clock doesn't take this one away
    page.wait_for_timeout(2200)
    assert page.locator(".toast").all_inner_texts() == ["Received four"]
    expect(page.locator(".toast")).to_have_count(0, timeout=5000)


def test_undo_stays_and_the_newest_notice_waits(devices: list[Server], page) -> None:  # type: ignore[no-untyped-def]
    page.goto(devices[0].url)
    expect(tile(page, "Bravo")).to_be_visible(timeout=10_000)
    say(page, "Deleted", undo=True, duration=1500)
    say(page, "Received one")
    say(page, "Couldn’t send", tone="error")
    assert page.locator(".toast-text").all_inner_texts() == ["Deleted"]
    expect(page.locator(".toast-text")).to_have_text(["Couldn’t send"], timeout=3000)
    # Two deletions: each can still be undone.
    say(page, "Deleted a", undo=True, duration=8000)
    say(page, "Deleted b", undo=True, duration=8000)
    say(page, "Received two")
    page.get_by_role("button", name="Undo").click()
    assert page.evaluate("window.undone")
    expect(page.locator(".toast-text")).to_have_text(["Deleted b"])
    page.get_by_role("button", name="Undo").click()
    expect(page.locator(".toast-text")).to_have_text(["Received two"])


def test_a_waiting_undo_still_works_when_its_turn_comes(devices: list[Server], page) -> None:  # type: ignore[no-untyped-def]
    """Each shows for 8 s and a deleted file is kept for 30: no more than three in a row."""
    page.goto(devices[0].url)
    expect(tile(page, "Bravo")).to_be_visible(timeout=10_000)
    for name in "abcd":
        say(page, f"Deleted {name}", undo=True, duration=8000)
    for name in "acd":
        expect(page.locator(".toast-text")).to_have_text([f"Deleted {name}"])
        page.get_by_role("button", name="Undo").click()
    expect(page.locator(".toast")).to_have_count(0)


def test_one_notice_over_an_open_sheet(devices: list[Server], page) -> None:  # type: ignore[no-untyped-def]
    page.goto(devices[0].url)
    page.click("#device-button")
    say(page, "Received one")
    say(page, "Received two")
    assert page.locator(".toast").all_inner_texts() == ["Received two"]
    assert page.evaluate("document.querySelector('.toasts').matches(':popover-open')")


def test_adding_text_gives_one_notice(devices: list[Server], page) -> None:  # type: ignore[no-untyped-def]
    page.goto(devices[0].url)
    expect(tile(page, "Bravo")).to_be_visible(timeout=10_000)
    page.evaluate("""() => {
        window.said = [];
        new MutationObserver((all) => all.forEach((m) => m.addedNodes.forEach((n) => said.push(n.textContent))))
            .observe(document.querySelector("#toasts"), { childList: true });
    }""")
    more_ways(page, "#send-text")
    page.fill("#text-input", "Back at six")
    page.click("#text-submit")
    expect(page.locator("#send-bar")).to_be_visible()
    page.wait_for_timeout(300)
    assert page.evaluate("said") == ["1 file ready — choose who to send to"]


# --------------------------------------------------------------------- zoom


def test_a_double_tap_on_a_button_does_not_zoom(browser, devices: list[Server]) -> None:  # type: ignore[no-untyped-def]
    page = phone(browser, devices[0].url)
    expect(tile(page, "Bravo")).to_be_visible(timeout=10_000)
    wrong = page.evaluate("""() => [...document.querySelectorAll("button, a[href], select, label, summary")]
        .filter((e) => getComputedStyle(e).touchAction !== "manipulation").map((e) => e.outerHTML.slice(0, 80))""")
    assert wrong == []
    # Pinching still zooms: nothing on the page or around it forbids that.
    assert page.evaluate("""() => getComputedStyle(document.body).touchAction""") == "auto"
    view = page.locator("meta[name=viewport]").get_attribute("content")
    assert "scalable" not in view
    assert "maximum-scale" not in view


# --------------------------------------------------------------- long names


def history(route) -> None:  # type: ignore[no-untyped-def]
    def entry(n: int, title: str, device: str, status: str = "done") -> dict[str, object]:
        return {
            "id": str(n), "at": time.time() - 60, "kind": "transfer", "direction": "sent",
            "title": title, "size": 200_000, "status": status, "speed": 4_400_000,
            "devices": [{"id": "d-1", "name": device, "status": status}],
        }  # fmt: skip

    route.fulfill(json={"latest": 4, "entries": [
        entry(1, "note.txt", LONG), entry(2, LONG_FILE, LONG),
        entry(3, LONG_FILE, "Bravo"), entry(4, "report.pdf", LONG, "failed"),
    ]})  # fmt: skip


@pytest.mark.parametrize("width", [320, 412])
def test_the_file_name_wins_in_activity(browser, devices: list[Server], width: int) -> None:  # type: ignore[no-untyped-def]
    page = phone(browser, "about:blank", width)
    page.route("**/api/history*", history)
    page.goto(devices[0].url + "/#recent")
    expect(page.locator(".history-row")).to_have_count(4)
    # The same letters everywhere: Linux without a phone's or a computer's usual font has a far wider one.
    page.evaluate("document.documentElement.style.setProperty('--font', 'Arial')")
    rows = page.evaluate("""() => [...document.querySelectorAll(".history-row")].map((row) => {
        const box = (s) => row.querySelector(s).getBoundingClientRect();
        const title = row.querySelector(".row-title");
        const text = document.createRange(); // scrollWidth rounds: a hair too narrow already cuts the name
        text.selectNodeContents(title);
        return { name: title.clientWidth, whole: text.getBoundingClientRect().width <= title.getBoundingClientRect().width + 0.01,
                 who: box(".history-who").width, end: box(".history-who").right, badge: box(".history-dir").left };
    })""")
    for row in rows:
        assert row["end"] <= row["badge"], row  # beside the badge, not under it
        assert row["whole"] or row["name"] >= row["who"], row
        assert row["who"] >= 30, row  # still there, shortened
    assert rows[0]["whole"]
    assert rows[3]["whole"]
    assert page.evaluate("innerWidth") == width  # nothing makes the page wider than the screen


@pytest.mark.parametrize("width", [320, 412])
def test_a_rows_buttons_stay_on_screen(browser, devices: list[Server], width: int) -> None:  # type: ignore[no-untyped-def]
    (devices[0].root / "A link to keep.txt").write_text("https://example.com/a")
    page = phone(browser, devices[0].url + "/#recent", width)
    open_place(page, "received")
    row = page.locator(".file-row", has_text="A link to keep")
    expect(row.get_by_label("Open link in")).to_be_visible()
    more = row.locator(".row-more").bounding_box()
    assert more["x"] + more["width"] <= width - 16
    assert row.locator(".row-title").bounding_box()["width"] >= 55


def test_an_ordinary_phone_keeps_a_videos_buttons(browser, devices: list[Server]) -> None:  # type: ignore[no-untyped-def]
    (devices[0].root / "Holiday in the mountains.mp4").write_bytes(b"0" * 999)
    page = phone(browser, devices[0].url + "/#recent", 360)
    open_place(page, "received")
    row = page.locator(".file-row", has_text="Holiday")
    expect(row.locator(".row-actions > *:visible")).to_have_count(3)  # play, folder, more
    row.locator(".row-more").click()
    expect(page.get_by_role("menuitem", name="Delete")).to_be_visible()
    page.keyboard.press("Escape")
    more = row.locator(".row-more").bounding_box()
    assert more["x"] + more["width"] <= 360 - 16
    assert row.locator(".row-title").bounding_box()["width"] >= 90


@pytest.mark.parametrize("width", [320, 412])
def test_a_tile_says_it_all(browser, devices: list[Server], width: int) -> None:  # type: ignore[no-untyped-def]
    page = phone(browser, "about:blank", width)

    def change(data) -> None:  # type: ignore[no-untyped-def]
        for d in data["devices"]:
            d.update(kind="browser", platform="macos", via_name="Office Mac")

    patch_state(page, change)
    page.goto(devices[0].url)
    line = tile(page, "Bravo").locator(".device-sub")
    expect(line).to_have_text("Mac browser · via Office Mac", timeout=10_000)
    assert line.evaluate(
        "(e) => e.scrollWidth <= e.clientWidth && e.scrollHeight <= e.clientHeight"
    )


def test_a_failed_send_keeps_the_receivers_name(browser, devices: list[Server], tmp_path) -> None:  # type: ignore[no-untyped-def]
    page = phone(browser, "about:blank")
    why = "Bravo didn’t start receiving. Check that it is on and try again."

    def change(data) -> None:  # type: ignore[no-untyped-def]
        for job in data.get("outgoing", []):
            for target in job["targets"]:
                target.update(state="failed", reason=why, sent=5, name="Living-room Bravo")

    patch_state(page, change)
    page.goto(devices[0].url)
    tile(page, "Bravo").locator(".device-button").click(timeout=10_000)
    (tmp_path / "a.txt").write_text("a")
    page.set_input_files("#file-input", str(tmp_path / "a.txt"))
    page.click("#send-go")
    open_place(page, "recent")
    state = page.locator(".job-target-state")
    expect(state).to_have_text(why, timeout=10_000)
    name = page.locator(".job-target-name")
    assert name.evaluate("(e) => e.scrollWidth <= e.clientWidth")
    assert state.bounding_box()["y"] >= name.bounding_box()["y"] + name.bounding_box()["height"]


# ---------------------------------------------------- large text, the keyboard


def test_large_text_fits(browser, devices: list[Server]) -> None:  # type: ignore[no-untyped-def]
    """Android's 200% text doubles the letters, not the boxes."""
    page = phone(browser, devices[0].url, 412)
    expect(page.locator("#dock")).to_be_visible()
    page.evaluate("""() => {
        document.querySelector("#clipboard-section").hidden = false;
        location.hash = "clipboard";
        for (const e of document.querySelectorAll(".dock-wrap *, #clipboard-section *"))
            e.dataset.size = parseFloat(getComputedStyle(e).fontSize) * 2;
        for (const e of document.querySelectorAll("[data-size]")) e.style.fontSize = `${e.dataset.size}px`;
    }""")
    button = page.locator("#dock-clipboard").bounding_box()
    word = page.locator("#dock-clipboard span").bounding_box()
    assert button["x"] <= word["x"]
    assert word["x"] + word["width"] <= button["x"] + button["width"]
    assert button["x"] + button["width"] <= 412
    assert page.locator("#clip-search").bounding_box()["width"] >= 100  # "Search" fits


def test_the_keyboard_covers_neither_button(browser, devices: list[Server]) -> None:  # type: ignore[no-untyped-def]
    page = phone(browser, devices[0].url, 412, 480)  # what is left above Android's keyboard
    more_ways(page, "#send-text")
    page.wait_for_timeout(700)
    for name in ("#text-cancel", "#text-submit"):
        box = page.locator(name).bounding_box()
        assert box["y"] + box["height"] <= 480
        assert page.evaluate(
            "([x, y, s]) => Boolean(document.elementFromPoint(x, y)?.closest(s))",
            [box["x"] + box["width"] / 2, box["y"] + box["height"] - 3, name],
        )


def test_the_dock_leaves_while_you_search(browser, devices: list[Server]) -> None:  # type: ignore[no-untyped-def]
    page = phone(browser, "about:blank", 412, 840)
    page.route("**/api/history*", history)
    page.goto(devices[0].url + "/#recent")
    page.locator("#history-search").focus()
    expect(page.locator("#dock")).to_be_visible()  # no keyboard (a real one is attached)
    page.set_viewport_size({"width": 412, "height": 500})
    expect(page.locator("#dock")).to_be_hidden()
    page.set_viewport_size({"width": 412, "height": 840})  # Back closes the keyboard only
    expect(page.locator("#dock")).to_be_visible()
