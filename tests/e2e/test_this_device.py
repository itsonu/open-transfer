"""Phase 2: the Send screen's "…", the notices, and This device."""

from __future__ import annotations

import json
import re

import pytest

from open_transfer import network
from tests.e2e.places import more_ways
from tests.e2e.test_devices_ui import call, tile
from tests.e2e.test_ui import Server, sync_api

pytestmark = pytest.mark.e2e
expect = sync_api.expect


def patch_state(page, change) -> None:  # type: ignore[no-untyped-def]
    """What the app reports, with ``change(data)`` made to it."""

    def handle(route) -> None:  # type: ignore[no-untyped-def]
        fresh = {k: v for k, v in route.request.headers.items() if k != "if-none-match"}
        response = route.fetch(headers=fresh)
        data = response.json()
        change(data)
        headers = {**response.headers, "etag": "patched"}
        route.fulfill(response=response, body=json.dumps(data), headers=headers)

    page.route("**/api/state*", handle)


def open_sheets(page) -> list[str]:  # type: ignore[no-untyped-def]
    return page.evaluate("[...document.querySelectorAll('dialog[open]')].map((d) => d.id)")  # type: ignore[no-any-return]


def test_back_closes_the_topmost_sheet_only(devices: list[Server], page) -> None:  # type: ignore[no-untyped-def]
    page.goto(devices[0].url)
    page.click("#dock [data-go=watch]")
    page.click("#device-button")
    page.click("#me-name")
    assert open_sheets(page) == ["device-dialog", "rename-dialog"]
    page.go_back()
    expect(page.locator("#rename-dialog")).to_be_hidden()
    assert open_sheets(page) == ["device-dialog"]
    page.go_back()
    expect(page.locator("#device-dialog")).to_be_hidden()
    assert page.evaluate("document.body.dataset.place") == "watch"
    page.go_back()  # and only then the place before
    page.wait_for_function("document.body.dataset.place === 'send'")


def test_closing_sheets_by_hand_leaves_nothing_behind_for_back(  # type: ignore[no-untyped-def]
    devices: list[Server], page
) -> None:
    page.goto(devices[0].url)
    page.click("#dock [data-go=watch]")
    page.click("#device-button")
    page.click("#me-name")
    page.evaluate(  # both at once, faster than their steps back can happen
        "document.querySelector('#rename-dialog').close(); document.querySelector('#device-dialog').close()"
    )
    page.wait_for_timeout(500)
    assert page.evaluate("history.state?.sheet ?? null") is None
    assert page.evaluate("document.body.dataset.place") == "watch"
    page.go_back()
    page.wait_for_function("document.body.dataset.place === 'send'")


def test_a_sheet_gives_the_focus_back(devices: list[Server], page) -> None:  # type: ignore[no-untyped-def]
    page.goto(devices[0].url)
    page.click("#device-button")
    expect(page.locator("#device-dialog")).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.locator("#device-button")).to_be_focused()
    page.click("#send-more")
    page.click("#send-text")
    expect(page.locator("#text-dialog")).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.locator("#send-more")).to_be_focused()


def test_remove_a_paired_device_and_a_guest(devices: list[Server], page, browser) -> None:  # type: ignore[no-untyped-def]
    ip = network.primary_ip()
    if not ip:
        pytest.skip("needs a LAN address")
    alpha, bravo, _ = devices
    code = call(bravo, "POST", "/api/pair/open")["code"]
    call(alpha, "POST", "/api/pair", {"code": code, "address": bravo.url.removeprefix("http://")})
    token = call(alpha, "POST", "/api/invites", {})["token"]
    guest_context = browser.new_context()
    guest = guest_context.new_page()
    try:
        guest.goto(f"http://{ip}:{alpha.url.rsplit(':', 1)[1]}/?invite={token}")
        guest.click("#device-button")
        expect(guest.locator("#guests-section")).to_be_hidden()  # the owner's to see
        guest.click("#me-name")
        guest.fill("#rename-input", "Asha’s iPhone")
        guest.keyboard.press("Enter")
        expect(guest.locator("#me-name-text")).to_have_text("Asha’s iPhone")

        page.goto(alpha.url)
        page.click("#device-button")
        expect(page.locator("#guests-list")).to_contain_text("Asha’s iPhone")
        expect(page.locator("#guests-list .row-sub")).to_have_text(re.compile(r"^Guest until .+\d"))
        page.get_by_role("button", name="Remove Asha’s iPhone").click()
        expect(page.locator("#confirm-text")).to_contain_text("Without a PIN")
        page.click("#confirm-ok")
        expect(page.locator("#guests-section")).to_be_hidden()
        assert call(alpha, "GET", "/api/guests")["guests"] == []
    finally:
        guest_context.close()
    page.get_by_role("button", name="Remove Bravo").click()
    expect(page.locator("#confirm-title")).to_have_text("Remove the pairing with Bravo?")
    page.click("#confirm-ok")
    expect(page.locator("#paired-section")).to_be_hidden(timeout=10_000)
    assert open_sheets(page) == ["device-dialog"]  # still here
    page.keyboard.press("Escape")
    expect(tile(page, "Bravo").locator(".device-sub")).to_have_text("Not paired", timeout=10_000)


def test_escape_on_a_sheet_keeps_what_is_waiting(devices: list[Server], page) -> None:  # type: ignore[no-untyped-def]
    page.goto(devices[0].url)
    tile(page, "Bravo").locator(".device-button").click(timeout=10_000)
    page.set_input_files("#file-input", {"name": "a.txt", "mimeType": "text/plain", "buffer": b"x"})
    page.click("#device-button")
    page.keyboard.press("Escape")
    expect(page.locator("#device-dialog")).to_be_hidden()
    expect(page.locator("#send-bar-to")).to_have_text("To Bravo")


def test_a_note_is_shown_over_an_open_sheet(devices: list[Server], page) -> None:  # type: ignore[no-untyped-def]
    page.goto(devices[0].url)
    page.route("**/api/guests", lambda r: r.fulfill(json={"guests": [
        {"id": "gone", "name": "Asha", "until": 1_900_000_000}]}))  # fmt: skip
    page.click("#device-button")
    page.get_by_role("button", name="Remove Asha").click()
    page.click("#confirm-ok")  # the app knows no such guest: it says so
    expect(page.locator(".toast")).to_be_visible()
    # In the browser's top layer, opened after the sheet: drawn above it. (elementFromPoint can't
    # tell: what's outside a modal dialog is inert.)
    assert page.evaluate("document.querySelector('.toasts').matches(':popover-open')")
    page.keyboard.press("Escape")
    expect(page.locator("#device-dialog")).to_be_hidden()
    expect(page.locator(".toast")).to_be_visible()


def test_start_at_login_is_in_this_device(devices: list[Server], page) -> None:  # type: ignore[no-untyped-def]
    app = {
        "desktop": True,
        "background": False,
        "can_start_at_login": True,
        "start_at_login": False,
    }
    asked: list[bool] = []

    def handle(route) -> None:  # type: ignore[no-untyped-def]
        if route.request.method == "PUT":
            app["start_at_login"] = route.request.post_data_json["start_at_login"]
            asked.append(app["start_at_login"])
        route.fulfill(json=app)

    page.route("**/api/app", handle)
    page.goto(devices[0].url)
    page.click("#device-button")
    switch = page.get_by_role("switch", name="Start at login")
    expect(switch).not_to_be_checked()
    page.locator("#login-row .row-title").click()  # the whole row is the switch
    expect(switch).to_be_checked()
    assert asked == [True]


def test_the_tile_says_what_is_unusual(devices: list[Server], page) -> None:  # type: ignore[no-untyped-def]
    """Paired: nothing extra. Asleep and slow come before "Not paired"."""
    now: dict[str, object] = {}

    def change(data) -> None:  # type: ignore[no-untyped-def]
        for d in data["devices"]:
            if d["name"] == "Bravo":
                d.update({"platform": "windows", "rtt": 5, "paired": True, **now})

    patch_state(page, change)
    page.goto(devices[0].url)
    line = tile(page, "Bravo").locator(".device-sub")
    for state, text in (
        ({}, "Windows"),
        ({"paired": False}, "Not paired"),
        ({"paired": False, "rtt": 400}, "Slow connection"),
        ({"paired": False, "rtt": 400, "online": False}, "Asleep"),
    ):
        now.clear()
        now.update(state)
        expect(line).to_have_text(text, timeout=10_000)
    # Asleep: still has its menu, without sending.
    tile(page, "Bravo").locator(".device-more").click()
    expect(page.get_by_role("menuitem")).to_have_text(["Favourite", "Pair…"])


def test_text_first_keeps_the_chosen_device(devices: list[Server], page) -> None:  # type: ignore[no-untyped-def]
    page.goto(devices[0].url)
    tile(page, "Bravo").locator(".device-button").click(timeout=10_000)
    page.click("#send-more")
    menu = page.locator("#send-options")
    assert [t.strip() for t in menu.locator("button:visible").all_inner_texts()] == [
        "Text",
        "Folder",
    ]
    page.keyboard.press("Escape")
    more_ways(page, "#send-text")
    page.fill("#text-input", "Back at six")
    page.click("#text-submit")
    expect(page.locator("#send-bar-to")).to_have_text("To Bravo")
    expect(page.locator("#send-go")).to_be_enabled()
    expect(page.locator("#dock")).to_be_hidden()
    page.click("#send-bar-more")
    first = [t.strip() for t in menu.locator("button:visible").all_inner_texts()][:3]
    assert first == ["Text", "Folder", "Add files"]
    # Fast is out of sight once the menu closes, so the bar says what it does.
    page.locator("#send-fast").check()
    page.keyboard.press("Escape")
    expect(page.locator("#send-bar-to")).to_have_text("To Bravo · not encrypted")


def test_escape_still_clears_a_selection(devices: list[Server], page) -> None:  # type: ignore[no-untyped-def]
    page.goto(devices[0].url)
    tile(page, "Bravo").locator(".device-button").click(timeout=10_000)
    page.keyboard.press("Escape")
    expect(tile(page, "Bravo")).not_to_have_class(re.compile(r"\bis-selected\b"))
    expect(page.locator("#send-for")).to_be_hidden()


def test_an_android_app_without_a_folder_picker_doesnt_offer_folders(
    devices: list[Server], page
) -> None:  # type: ignore[no-untyped-def]
    page.add_init_script("window.OpenTransferAndroid = {};")
    page.goto(devices[0].url)
    page.click("#send-more")
    expect(page.locator("#send-text")).to_be_visible()
    expect(page.locator("#send-folder")).to_be_hidden()


def test_losing_the_app_shows_one_notice(devices: list[Server], page) -> None:  # type: ignore[no-untyped-def]
    page.goto(devices[0].url)
    expect(tile(page, "Bravo")).to_be_visible(timeout=10_000)
    retry = page.locator("#connection-retry")
    expect(retry).to_be_hidden()  # quiet when fine
    page.route("**/api/**", lambda r: r.abort())
    expect(page.locator("#connection")).to_have_attribute("data-state", "offline", timeout=15_000)
    expect(page.locator("#connection-text")).to_contain_text("isn’t answering")
    page.unroute("**/api/**")
    retry.click()
    expect(page.locator("#connection")).to_have_attribute("data-state", "online")
    expect(retry).to_be_hidden()


def test_the_newest_file_opens_from_send(devices: list[Server], page) -> None:  # type: ignore[no-untyped-def]
    import os

    root = devices[0].root
    (root / "older.txt").write_text("old")
    os.utime(root / "older.txt", (1_700_000_000, 1_700_000_000))
    (root / "newer.txt").write_text("new")
    page.goto(devices[0].url)
    expect(page.locator("#latest .row")).to_have_count(1, timeout=10_000)
    page.get_by_role("button", name="Open newer.txt").click()
    expect(page.locator("#preview-title")).to_have_text("newer.txt")
