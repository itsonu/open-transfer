"""Images and files shared to Open Transfer from Android's share sheet.

The Android app hands the page what was shared through its native bridge
(``OpenTransferAndroid.takeShared()``) and serves the bytes itself on a
same-origin ``/__shared/…`` URL (see SharedFiles.kt). Here a fake bridge and
a routed URL stand in for the phone; the rest — staging, choosing a device,
sending, the other device saving it — is the real thing.
"""

from __future__ import annotations

import json

import pytest

from tests.e2e.test_devices_ui import tile
from tests.e2e.test_ui import Server, sync_api

pytestmark = pytest.mark.e2e
expect = sync_api.expect

PHOTO = b"\xff\xd8\xff\xe0" + b"p" * 40_000
PDF = b"%PDF-1.7\n" + b"d" * 9_000

FAKE_BRIDGE = """
window.__shares = [];
window.__taken = 0;
window.OpenTransferAndroid = {
  takeShared() {
    window.__taken += 1;
    const next = window.__shares.shift();
    return next ? JSON.stringify(next) : "";
  },
};
"""


def share(page, *files: dict) -> None:  # type: ignore[no-untyped-def,type-arg]
    """What the app does when something is shared while the window is open."""
    page.evaluate(
        "(files) => { window.__shares.push({ files });"
        " window.dispatchEvent(new Event('ot-native-share')); }",
        list(files),
    )


@pytest.fixture
def phone(page, devices: list[Server]):  # type: ignore[no-untyped-def]
    served: list[str] = []

    def fulfil(route) -> None:  # type: ignore[no-untyped-def]
        url = route.request.url
        served.append(url)
        if url.endswith("/0"):
            route.fulfill(status=200, body=PHOTO, content_type="image/jpeg")
        elif url.endswith("/1"):
            route.fulfill(status=200, body=PDF, content_type="application/pdf")
        else:
            route.fulfill(status=404, body="")

    page.add_init_script(FAKE_BRIDGE)
    page.route("**/__shared/**", fulfil)
    page.goto(devices[0].url)
    expect(tile(page, "Bravo")).to_be_visible(timeout=10_000)
    page.served = served
    return page


PHOTO_ITEM = {"url": "/__shared/t0k3n/0", "name": "IMG_2041.jpg", "mime": "image/jpeg"}
PDF_ITEM = {"url": "/__shared/t0k3n/1", "name": "Boarding pass.pdf", "mime": "application/pdf"}


def test_shared_files_are_ready_to_send(phone, second_page, devices: list[Server]) -> None:  # type: ignore[no-untyped-def]
    _alpha, bravo, charlie = devices
    second_page.goto(bravo.url)
    share(phone, PHOTO_ITEM, PDF_ITEM)
    expect(phone.locator("#send-bar-files")).to_contain_text("2 files")
    expect(phone.locator("#toasts")).to_contain_text("choose who to send to")

    tile(phone, "Bravo").locator(".device-button").click()
    phone.click("#send-go")
    second_page.locator("#incoming-accept").click(timeout=10_000)
    expect(phone.locator(".job-target", has_text="Bravo")).to_contain_text(
        "Delivered", timeout=10_000
    )
    assert (bravo.root / "IMG_2041.jpg").read_bytes() == PHOTO
    assert (bravo.root / "Boarding pass.pdf").read_bytes() == PDF
    assert not (charlie.root / "IMG_2041.jpg").exists()


def test_a_share_that_arrived_before_the_page_is_picked_up(page, devices: list[Server]) -> None:  # type: ignore[no-untyped-def]
    # Shared with the app closed: the bridge already holds it when the page loads.
    page.add_init_script(
        FAKE_BRIDGE + f"window.__shares.push({json.dumps({'files': [PHOTO_ITEM]})});"
    )
    page.route("**/__shared/**", lambda route: route.fulfill(status=200, body=PHOTO))
    page.goto(devices[0].url)
    expect(page.locator("#send-bar-files")).to_contain_text("IMG_2041.jpg", timeout=10_000)
    assert page.evaluate("window.__taken") == 1  # the app hands each share over once


def test_a_file_that_cant_be_read_is_reported(phone) -> None:  # type: ignore[no-untyped-def]
    share(
        phone,
        PHOTO_ITEM,
        {"url": "/__shared/t0k3n/9", "name": "gone.mov", "mime": "video/quicktime"},
    )
    expect(phone.locator("#send-bar-files")).to_contain_text("IMG_2041.jpg")
    expect(phone.locator("#send-bar-files")).not_to_contain_text("gone.mov")
    expect(phone.locator("#toasts")).to_contain_text("Couldn’t read 1 shared file")


def test_only_the_bridge_url_is_fetched(phone) -> None:  # type: ignore[no-untyped-def]
    # A page that isn't this app's own can't use the bridge to read other URLs.
    share(phone, {"url": "https://example.com/x", "name": "x.bin", "mime": ""}, PHOTO_ITEM)
    expect(phone.locator("#send-bar-files")).to_contain_text("IMG_2041.jpg")
    expect(phone.locator("#send-bar-files")).not_to_contain_text("x.bin")
    assert all("/__shared/" in url for url in phone.served)


def test_shared_text_files_keep_their_name(phone) -> None:  # type: ignore[no-untyped-def]
    phone.unroute("**/__shared/**")
    phone.route("**/__shared/**", lambda route: route.fulfill(status=200, body="hello"))
    share(phone, {"url": "/__shared/t/0", "name": "notes.txt", "mime": "text/plain"})
    expect(phone.locator("#send-bar-files")).to_contain_text("notes.txt")


def test_browsers_without_the_bridge_are_unaffected(page, devices: list[Server]) -> None:  # type: ignore[no-untyped-def]
    page.goto(devices[0].url)
    expect(tile(page, "Bravo")).to_be_visible(timeout=10_000)
    page.evaluate("window.dispatchEvent(new Event('ot-native-share'))")
    expect(page.locator("#send-bar")).to_be_hidden()


# ------------------------------------------------------- text, links, both


def share_text(page, text: str, *files: dict) -> None:  # type: ignore[no-untyped-def,type-arg]
    """A share with text (EXTRA_TEXT / EXTRA_SUBJECT / ClipData text, combined by the app)."""
    page.evaluate(
        "([text, files]) => { window.__shares.push({ files, text });"
        " window.dispatchEvent(new Event('ot-native-share')); }",
        [text, list(files)],
    )


def test_shared_text_is_ready_to_send_to_who_you_choose(
    phone, second_page, devices: list[Server]
) -> None:  # type: ignore[no-untyped-def]
    _alpha, bravo, charlie = devices
    second_page.goto(bravo.url)
    share_text(phone, "Meet at the north entrance at 5")
    expect(phone.locator("#send-bar-files")).to_contain_text("Shared text")
    tile(phone, "Bravo").locator(".device-button").click()
    phone.click("#send-go")
    second_page.locator("#incoming-accept").click(timeout=10_000)
    expect(phone.locator(".job-target", has_text="Bravo")).to_contain_text(
        "Delivered", timeout=10_000
    )
    [got] = list(bravo.root.glob("Shared text*.txt"))
    assert got.read_text() == "Meet at the north entrance at 5"
    assert not list(charlie.root.glob("*.txt"))  # only who was chosen


def test_a_shared_link_is_sent_as_a_link(phone) -> None:  # type: ignore[no-untyped-def]
    share_text(phone, "Open Transfer docs\nhttps://example.com/docs")
    expect(phone.locator("#send-bar-files")).to_contain_text("Link")


def test_text_shared_with_files_keeps_both(phone) -> None:  # type: ignore[no-untyped-def]
    share_text(phone, "Photos from Saturday", PHOTO_ITEM, PDF_ITEM)
    expect(phone.locator("#send-bar-files")).to_contain_text("3 files")


def test_private_looking_shared_text_asks_first(phone) -> None:  # type: ignore[no-untyped-def]
    share_text(phone, "password: hunter2-correct-horse")
    expect(phone.locator("#confirm-dialog")).to_be_visible()


def test_a_mixed_share_keeps_what_it_can_and_says_what_it_cant(phone) -> None:  # type: ignore[no-untyped-def]
    """Phase L: a photo, a file whose grant expired (404), a link and its title, in one share."""
    gone = {"url": "/__shared/t0k3n/2", "name": "gone.pdf", "mime": "application/pdf"}
    share_text(phone, "Holiday album\nhttps://example.com/album", PHOTO_ITEM, gone)
    expect(phone.locator(".toast", has_text="Couldn’t read 1 shared file")).to_be_visible()
    expect(phone.locator("#send-bar-files")).to_contain_text("2 files")  # the photo and the link


# ------------------------------------------------------- big shares

VIDEO = bytes(range(256)) * 24_000  # 6.1 MB: over the 4 MiB line where sending goes in pieces


def test_a_big_shared_file_is_listed_at_once_and_read_as_it_is_sent(
    page, second_page, devices: list[Server]
) -> None:  # type: ignore[no-untyped-def]
    """20 videos (3.1 GB) were copied into the page before any of them showed up.
    Now the app serves byte ranges and the page reads a big file only as it sends."""
    _alpha, bravo, _charlie = devices
    asked: list[str] = []

    def app(route) -> None:  # type: ignore[no-untyped-def]
        wanted = route.request.headers.get("range", "")
        asked.append(wanted)
        start, _, end = wanted.removeprefix("bytes=").partition("-")
        if not wanted:
            route.fulfill(status=200, body=VIDEO, content_type="video/mp4")
            return
        last = min(int(end), len(VIDEO) - 1)
        route.fulfill(
            status=206,
            body=VIDEO[int(start) : last + 1],
            headers={"Content-Range": f"bytes {start}-{last}/{len(VIDEO)}"},
            content_type="video/mp4",
        )

    page.add_init_script(FAKE_BRIDGE)
    page.route("**/__shared/**", app)
    page.goto(devices[0].url)
    second_page.goto(bravo.url)
    expect(tile(page, "Bravo")).to_be_visible(timeout=10_000)
    item = {
        "url": "/__shared/t0k3n/0",
        "name": "VID_2041.mp4",
        "mime": "video/mp4",
        "size": len(VIDEO),
    }
    share(page, item)
    expect(page.locator("#send-bar-files")).to_contain_text("VID_2041.mp4")
    assert asked == ["bytes=0-0"]  # only checked it can be read: nothing copied yet

    tile(page, "Bravo").locator(".device-button").click()
    page.click("#send-go")
    second_page.locator("#incoming-accept").click(timeout=10_000)
    expect(page.locator(".job-target", has_text="Bravo")).to_contain_text(
        "Delivered", timeout=15_000
    )
    assert (bravo.root / "VID_2041.mp4").read_bytes() == VIDEO
    assert all(asked), asked  # every read was a range, never the whole file


# ------------------------------------------- where photos were taken

PLACE_BRIDGE = """
window.__place = false;
window.__asked = 0;
window.__settings = 0;
window.OpenTransferAndroid = {
  mediaLocation() { return window.__place; },
  askMediaLocation() { window.__asked += 1; },
  openAppSettings() { window.__settings += 1; },
};
"""
KEEP_PLACE = "Keep where photos and videos were taken"


def open_keep_place(page) -> None:  # type: ignore[no-untyped-def]
    """The switch is in the send bar's "…", and only when a photo or video is going out."""
    page.set_input_files(
        "#file-input", {"name": "plan.pdf", "mimeType": "application/pdf", "buffer": b"x"}
    )
    page.click("#send-bar-more")
    expect(page.locator("#send-pick")).to_be_visible()
    expect(page.get_by_label(KEEP_PLACE)).to_be_hidden()
    page.keyboard.press("Escape")
    page.set_input_files(
        "#file-input", {"name": "beach.jpg", "mimeType": "image/jpeg", "buffer": b"x"}
    )
    page.click("#send-bar-more")
    expect(page.get_by_label(KEEP_PLACE)).to_be_visible()


def android_answers(page, allowed: bool) -> None:  # type: ignore[no-untyped-def]
    page.evaluate(
        "(a) => { window.__place = a; window.dispatchEvent(new Event('ot-media-location')); }",
        allowed,
    )


def test_photos_keep_where_they_were_taken_once_android_allows(page, devices: list[Server]) -> None:  # type: ignore[no-untyped-def]
    page.add_init_script(PLACE_BRIDGE)
    page.goto(devices[0].url)
    open_keep_place(page)
    switch = page.get_by_label(KEEP_PLACE)
    expect(switch).not_to_be_checked()
    switch.click()
    assert page.evaluate("window.__asked") == 1
    expect(switch).not_to_be_checked()  # until Android says yes
    android_answers(page, True)
    expect(switch).to_be_checked()
    switch.click()  # only Android's settings can take it back
    assert page.evaluate("window.__settings") == 1
    expect(switch).to_be_checked()


def test_limited_photo_access_says_what_keeps_them(page, devices: list[Server]) -> None:  # type: ignore[no-untyped-def]
    page.add_init_script(PLACE_BRIDGE)
    page.goto(devices[0].url)
    open_keep_place(page)
    page.get_by_label(KEEP_PLACE).click()
    android_answers(page, False)
    expect(page.locator(".toast", has_text="Allow all")).to_be_visible()
    expect(page.get_by_label(KEEP_PLACE)).not_to_be_checked()


def test_no_place_switch_outside_the_android_app(page, devices: list[Server]) -> None:  # type: ignore[no-untyped-def]
    page.goto(devices[0].url)
    expect(tile(page, "Bravo")).to_be_visible(timeout=10_000)
    expect(page.locator("#keep-place-row")).to_be_hidden()
