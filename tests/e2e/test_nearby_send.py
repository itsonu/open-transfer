"""Browser tests for sending faster: drop targets, several recipients at once,
favorites, quick send and the device grid on phones, tablets and desktops.

Same setup as ``test_devices_ui``: Alpha, plus Bravo and Charlie connected to it.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

import pytest

from tests.e2e.places import more_ways
from tests.e2e.test_devices_ui import tile
from tests.e2e.test_ui import Server, sync_api

pytestmark = pytest.mark.e2e
expect = sync_api.expect


def files_handle(pg, name: str = "dropped.txt", body: str = "dropped bytes"):  # type: ignore[no-untyped-def]
    return pg.evaluate_handle(
        """([name, body]) => {
            const dt = new DataTransfer();
            dt.items.add(new File([body], name, { type: "text/plain" }));
            return dt;
        }""",
        [name, body],
    )


def start_drag(pg, handle) -> None:  # type: ignore[no-untyped-def]
    pg.dispatch_event("body", "dragenter", {"dataTransfer": handle})


def drop_on(locator, handle) -> None:  # type: ignore[no-untyped-def]
    locator.dispatch_event("dragover", {"dataTransfer": handle})
    locator.dispatch_event("drop", {"dataTransfer": handle})


def grid_names(pg) -> list[str]:  # type: ignore[no-untyped-def]
    return pg.locator("#device-grid .device .device-name").all_inner_texts()  # type: ignore[no-any-return]


# ----------------------------------------------------------- drop targets


def test_dragging_shows_where_files_will_go(devices: list[Server], page) -> None:  # type: ignore[no-untyped-def]
    alpha = devices[0]
    page.goto(alpha.url)
    bravo = tile(page, "Bravo")
    expect(bravo).to_be_visible(timeout=10_000)
    handle = files_handle(page)
    start_drag(page, handle)
    expect(bravo.locator(".device-drop-hint")).to_be_visible()
    expect(bravo.locator(".device-drop-hint")).to_have_text("Drop to send")
    bravo.dispatch_event("dragover", {"dataTransfer": handle})
    expect(bravo).to_have_class(re.compile(r"\bis-drop-target\b"))
    expect(page.locator("#drop-live")).to_have_text("Release to send to Bravo")
    bravo.dispatch_event("dragleave", {"dataTransfer": handle})
    expect(bravo).not_to_have_class(re.compile(r"\bis-drop-target\b"))


def test_dropping_on_an_offline_device_says_why(devices: list[Server], page) -> None:  # type: ignore[no-untyped-def]
    alpha = devices[0]
    page.goto(alpha.url)
    ghost = {"id": "ghost-pc", "name": "Ghost PC", "form": "computer", "platform": "windows"}
    page.evaluate("(f) => localStorage.setItem('ot-favorites', JSON.stringify([f]))", ghost)
    page.reload()
    offline = tile(page, "Ghost PC")
    expect(offline).to_have_class(re.compile(r"\bis-offline\b"), timeout=10_000)
    handle = files_handle(page)
    start_drag(page, handle)
    expect(offline.locator(".device-drop-hint")).to_be_hidden()
    drop_on(offline, handle)
    expect(page.locator(".toast", has_text="Ghost PC isn’t nearby")).to_be_visible()
    expect(page.locator("#send-bar")).to_be_hidden()  # nothing was staged either


# ------------------------------------------------------ several recipients


def test_dropping_on_a_selected_device_sends_to_every_selected_one(
    devices: list[Server], page, second_page, third_page
) -> None:  # type: ignore[no-untyped-def]
    alpha, bravo, charlie = devices
    page.goto(alpha.url)
    second_page.goto(bravo.url)
    third_page.goto(charlie.url)
    expect(tile(page, "Charlie")).to_be_visible(timeout=10_000)
    tile(page, "Bravo").locator(".device-button").click()
    tile(page, "Charlie").locator(".device-button").click()
    handle = files_handle(page, "both.txt", "for both")
    start_drag(page, handle)
    expect(tile(page, "Bravo").locator(".device-drop-hint")).to_have_text("Drop to send to 2")
    drop_on(tile(page, "Bravo"), handle)
    # Both selected devices are everyone nearby, so it asks first (like Send).
    expect(page.locator("#confirm-title")).to_have_text("Send to everyone nearby?")
    page.click("#confirm-ok")
    second_page.locator("#incoming-accept").click(timeout=10_000)
    third_page.locator("#incoming-accept").click(timeout=10_000)
    for name in ("Bravo", "Charlie"):
        expect(page.locator(".job-target", has_text=name)).to_contain_text(
            "Delivered", timeout=10_000
        )
    assert (bravo.root / "both.txt").read_text() == "for both"
    assert (charlie.root / "both.txt").read_text() == "for both"


def test_everyone_target_sends_to_all_nearby_devices(
    devices: list[Server], page, second_page, third_page
) -> None:  # type: ignore[no-untyped-def]
    alpha, bravo, charlie = devices
    page.goto(alpha.url)
    second_page.goto(bravo.url)
    third_page.goto(charlie.url)
    expect(tile(page, "Charlie")).to_be_visible(timeout=10_000)
    everyone = page.locator("#everyone-target")
    expect(everyone).to_be_hidden()
    handle = files_handle(page, "all.txt", "for everyone")
    start_drag(page, handle)
    expect(everyone).to_be_visible()
    expect(everyone).to_contain_text("Everyone")
    drop_on(everyone, handle)
    expect(page.locator("#confirm-title")).to_have_text("Send to everyone nearby?")
    page.click("#confirm-ok")
    second_page.locator("#incoming-accept").click(timeout=10_000)
    third_page.locator("#incoming-accept").click(timeout=10_000)
    expect(page.locator(".job-target", has_text="Charlie")).to_contain_text(
        "Delivered", timeout=10_000
    )
    assert (bravo.root / "all.txt").read_text() == "for everyone"
    assert (charlie.root / "all.txt").read_text() == "for everyone"


# ------------------------------------------------------ favorites & quick send


def test_favorite_devices_come_first_and_are_remembered(devices: list[Server], page) -> None:  # type: ignore[no-untyped-def]
    alpha = devices[0]
    page.goto(alpha.url)
    expect(tile(page, "Charlie")).to_be_visible(timeout=10_000)
    assert grid_names(page) == ["Bravo", "Charlie"]
    more = tile(page, "Charlie").locator(".device-more")
    expect(more).to_have_attribute("aria-label", "More for Charlie")
    more.click()
    expect(tile(page, "Charlie")).not_to_have_class(re.compile(r"\bis-selected\b"))
    expect(page.get_by_role("menuitem")).to_have_text(["Send files", "Favourite", "Pair…"])
    page.get_by_role("menuitem", name="Favourite").click()
    expect(page.locator("#device-grid .device").first).to_contain_text("Charlie")
    expect(more).to_be_focused()  # its tile moved, the focus went with it
    page.reload()
    expect(tile(page, "Charlie")).to_be_visible(timeout=10_000)
    assert grid_names(page) == ["Charlie", "Bravo"]
    saved = json.loads(page.evaluate("localStorage.getItem('ot-favorites')"))
    assert [f["name"] for f in saved] == ["Charlie"]
    tile(page, "Charlie").locator(".device-more").click()
    page.get_by_role("menuitem", name="Remove favourite").click()
    expect(page.locator("#device-grid .device").first).to_contain_text("Bravo")


def test_quick_send_to_a_favorite_skips_the_send_bar(
    devices: list[Server], page, second_page, tmp_path: Path
) -> None:  # type: ignore[no-untyped-def]
    alpha, bravo, _ = devices
    page.goto(alpha.url)
    second_page.goto(bravo.url)
    expect(tile(page, "Bravo")).to_be_visible(timeout=10_000)
    tile(page, "Bravo").locator(".device-more").click()
    page.get_by_role("menuitem", name="Favourite").click()
    tile(page, "Bravo").locator(".device-more").click()
    quick = page.get_by_role("menuitem", name="Send files")
    sample = tmp_path / "quick.txt"
    sample.write_text("fast")
    with page.expect_file_chooser() as chooser:
        quick.click()
    chooser.value.set_files(str(sample))
    second_page.locator("#incoming-accept").click(timeout=10_000)
    expect(page.locator(".job-target", has_text="Bravo")).to_contain_text(
        "Delivered", timeout=10_000
    )
    assert (bravo.root / "quick.txt").read_text() == "fast"

    # Alt+1 quick-sends to the first favorite.
    again = tmp_path / "again.txt"
    again.write_text("faster")
    page.evaluate("document.activeElement.blur()")  # (a click could hit the home link)
    with page.expect_file_chooser() as chooser:
        page.keyboard.press("Alt+1")
    chooser.value.set_files(str(again))
    second_page.locator("#incoming-accept").click(timeout=10_000)
    again_row = page.locator(".job", has_text="again.txt")
    expect(again_row.locator(".job-target", has_text="Bravo")).to_contain_text(
        "Delivered", timeout=10_000
    )
    assert (bravo.root / "again.txt").read_text() == "faster"


# ------------------------------------------------------------------ layout


@pytest.mark.parametrize(
    ("width", "height", "touch"),
    [(360, 740, True), (390, 844, True), (800, 1280, True), (1280, 800, False)],
    ids=["small-phone", "phone", "tablet", "desktop"],
)
def test_device_grid_fits_phones_tablets_and_desktops(
    devices: list[Server], browser, width: int, height: int, touch: bool, tmp_path: Path
) -> None:  # type: ignore[no-untyped-def]
    alpha = devices[0]
    context = browser.new_context(
        viewport={"width": width, "height": height}, has_touch=touch, is_mobile=touch
    )
    pg = context.new_page()
    try:
        pg.goto(alpha.url)
        expect(tile(pg, "Charlie")).to_be_visible(timeout=10_000)
        overflow = pg.evaluate("document.scrollingElement.scrollWidth - innerWidth")
        assert overflow <= 0, f"horizontal scroll of {overflow}px"
        for button in pg.locator("#device-grid .device-button").all():
            box = button.bounding_box()
            assert box, button
            assert box["width"] >= 96, box
            assert box["height"] >= 44, box
        more = tile(pg, "Bravo").locator(".device-more")
        expect(more).to_be_visible()  # always there, not only on hover
        box = more.bounding_box()
        assert box, more
        assert min(box["width"], box["height"]) >= 44, box
        # The send bar never covers the last thing on the page.
        sample = tmp_path / "staged.txt"
        sample.write_text("x")
        pg.set_input_files("#file-input", str(sample))
        expect(pg.locator("#send-bar")).to_be_visible()
        pg.evaluate("window.scrollTo(0, document.scrollingElement.scrollHeight)")
        bar_top = pg.locator("#send-bar").bounding_box()["y"]
        last = pg.locator("main .view:not([hidden]) > section:visible").last.bounding_box()
        assert last["y"] + last["height"] <= bar_top + 1, (last, bar_top)
        # Every send-bar button fits: the bar is fixed, so one past the edge doesn't scroll.
        for button in pg.locator("#send-bar button:visible").all():
            box = button.bounding_box()
            assert box, button
            assert box["x"] >= 0, box
            assert box["x"] + box["width"] <= width, box
    finally:
        context.close()


def test_device_controls_have_names(devices: list[Server], page) -> None:  # type: ignore[no-untyped-def]
    alpha = devices[0]
    page.goto(alpha.url)
    expect(tile(page, "Charlie")).to_be_visible(timeout=10_000)
    unnamed = page.evaluate(
        """() => [...document.querySelectorAll('#nearby button')]
            .filter((b) => !(b.getAttribute('aria-label') || b.textContent.trim()))
            .map((b) => b.outerHTML.slice(0, 80))"""
    )
    assert unnamed == []


def test_progress_is_what_the_device_has_received(
    devices: list[Server], page, second_page, tmp_path: Path
) -> None:  # type: ignore[no-untyped-def]
    """The app takes the bytes far faster than slow Wi-Fi delivers them (an Android
    phone's own engine at 84 MB/s, its hotspot at 9): the headline counts delivery."""
    _alpha, bravo, _charlie = devices

    def slow_wifi(route) -> None:  # type: ignore[no-untyped-def]
        response = route.fetch()
        if response.status != 200:
            route.fulfill(response=response)
            return
        body = response.json()
        for job in body["outgoing"]:
            for target in job["targets"]:
                if target["state"] in ("sending", "done"):
                    target.update(state="sending", sent=1000)
        route.fulfill(response=response, json=body)

    page.route("**/api/state", slow_wifi)
    page.goto(devices[0].url)
    second_page.goto(bravo.url)
    sample = tmp_path / "video.mp4"
    sample.write_bytes(b"v" * 300_000)
    tile(page, "Bravo").locator(".device-button").click()
    page.set_input_files("#file-input", str(sample))
    page.click("#send-go")
    second_page.locator("#incoming-accept").click(timeout=10_000)
    expect(page.locator(".job .row-sub")).to_contain_text("1.0 KB of 300 KB", timeout=10_000)
    page.unroute_all(behavior="ignoreErrors")  # polls still in flight when the page closes


def test_a_long_hand_off_doesnt_stop_the_send(devices: list[Server], page) -> None:  # type: ignore[no-untyped-def]
    """The piece that completes a file is answered only once this app has passed the
    whole file on (593 MB over a phone hotspot: 66 s). That wait isn't a stall."""
    total = 5_000_000
    got = {"bytes": 0}

    def app(route) -> None:  # type: ignore[no-untyped-def]
        got["bytes"] += len(route.request.post_data_buffer or b"")
        if got["bytes"] < total:
            route.fulfill(status=308, json={"received": got["bytes"], "done": False})
            return
        time.sleep(1.5)  # handing the file on, three times the page's patience below
        route.fulfill(status=201, json={"received": total, "done": True})

    page.goto(devices[0].url)
    page.route("**/relay-test/**", app)
    data = page.evaluate(
        """async (total) => {
            const m = await import('/static/lib.js');
            const file = new Blob([new Uint8Array(total)]);
            const { data } = await m.uploadParallel('/relay-test/0', { file, uploadId: 'u1', timeout: 500 });
            return data;
        }""",
        total,
    )
    assert data == {"received": total, "done": True}
    assert got["bytes"] == total  # and nothing was sent twice


def test_the_owner_sees_a_browsers_big_file_arriving(page, devices: list[Server]) -> None:  # type: ignore[no-untyped-def]
    # A 35 GB file from a Windows browser read "Waiting for Windows PC…" on the Mac
    # for its whole upload.
    from tests.test_mesh import Client, lan_ip, send

    alpha = devices[0]
    me = Client(alpha.url)
    pc = Client(f"http://{lan_ip()}:{alpha.url.rsplit(':', 1)[1]}")
    assert (
        pc("POST", "/api/me", {"name": "Windows PC", "form": "computer", "platform": "windows"})[0]
        == 200
    )
    total = 5_000_000
    job = send(pc, [me.state()["me"]["id"]], [("film.mkv", b"x" * total)])
    page.goto(alpha.url)
    offer = next(s for s in me.state()["incoming"] if s["state"] == "pending")
    assert me("POST", f"/api/incoming/{offer['id']}/accept")[0] == 200
    piece = b"x" * (2 * 1024 * 1024)
    headers = {"Content-Range": f"bytes 0-{len(piece) - 1}/{total}", "X-Upload-Id": "u-pc"}
    assert pc("PUT", f"/api/send/{job}/files/0", data=piece, headers=headers)[0] == 308
    expect(page.locator(".job", has_text="film.mkv")).to_contain_text(
        "of 5.0 MB from Windows PC", timeout=10_000
    )


def test_a_chosen_video_can_be_looked_at_before_it_is_sent(
    devices: list[Server], page, tmp_path: Path
) -> None:  # type: ignore[no-untyped-def]
    page.goto(devices[0].url)
    film = tmp_path / "Holiday in Goa.mp4"
    film.write_bytes(b"v" * 50_000)
    note = tmp_path / "notes.txt"
    note.write_text("hello")

    page.set_input_files("#file-input", str(note))
    expect(page.locator("#send-bar")).to_be_visible()
    page.click("#send-bar-more")
    expect(page.locator("#send-pick")).to_be_visible()
    expect(page.locator("#send-preview")).to_be_hidden()  # nothing to look at in a text file
    page.keyboard.press("Escape")
    expect(page.locator("#send-options")).to_be_hidden()
    expect(page.locator("#send-bar")).to_be_visible()  # Esc closed the menu, not the send

    page.set_input_files("#file-input", str(film))
    expect(page.locator("#send-bar-thumbs .staged-video")).to_have_count(1)
    more_ways(page, "#send-preview")
    expect(page.locator("#preview-dialog")).to_be_visible()
    expect(page.locator("#preview-title")).to_have_text("Holiday in Goa.mp4")
    page.keyboard.press("Escape")
    expect(page.locator("#preview-dialog")).to_be_hidden()
    expect(page.locator("#send-bar")).to_be_visible()  # still ready to send

    page.click("#send-clear")
    expect(page.locator("#send-preview")).to_be_hidden()
