"""Browser tests for previews and media: the preview dialog, thumbnails, the
gallery view and each file's quick actions."""

from __future__ import annotations

import itertools
import os
import re
import struct
import time
import zlib
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.e2e.places import open_place
from tests.e2e.test_devices_ui import tile
from tests.e2e.test_ui import Server, _start, sync_api

pytestmark = pytest.mark.e2e
expect = sync_api.expect


def png(rgb: tuple[int, int, int] = (40, 120, 220), size: int = 24) -> bytes:
    """A real PNG (solid colour), so <img> loads it."""
    row = b"\x00" + bytes(rgb) * size
    raw = zlib.compress(row * size)

    def chunk(kind: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
        )

    header = struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", raw) + chunk(b"IEND", b"")


@pytest.fixture
def mac(tmp_path: Path) -> Iterator[Server]:
    """One app with a few received files, newest last written."""
    gen = _start(tmp_path, name="Mac", owner=True)
    server = next(gen)
    files = [
        ("beach.png", png((30, 140, 230)), 300),
        ("notes.txt", b"Gate code 4411\nBring towels", 200),
        ("contract.pdf", b"%PDF-1.4\n%%EOF\n", 100),
        ("aurora.png", png((40, 200, 120)), 50),
        ("clip.mp4", b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64, 10),
    ]
    now = time.time()
    for name, data, age in files:
        path = server.root / name
        path.write_bytes(data)
        os.utime(path, (now - age, now - age))
    yield server
    for _ in gen:
        pass


def names(pg) -> list[str]:  # type: ignore[no-untyped-def]
    return pg.locator("#file-list .file-row .row-title").all_inner_texts()  # type: ignore[no-any-return]


# ----------------------------------------------------------------- preview


def test_preview_steps_through_files_and_closes(mac: Server, page) -> None:  # type: ignore[no-untyped-def]
    page.add_init_script(
        "Object.defineProperty(navigator, 'pdfViewerEnabled', { get: () => true })"
    )
    page.goto(mac.url + "/#recent")
    open_place(page, "received")
    row = page.locator(".file-row", has_text="beach.png")
    expect(row).to_be_visible(timeout=10_000)
    row.locator(".thumb").click()
    dialog = page.locator("#preview-dialog")
    expect(dialog).to_be_visible()
    expect(page.locator("#preview-title")).to_have_text("beach.png")
    expect(dialog.locator("img")).to_have_attribute("src", re.compile(r"beach\.png"))
    # Newest first: aurora, clip, contract, notes, beach. → wraps to aurora.
    page.keyboard.press("ArrowLeft")
    expect(page.locator("#preview-title")).to_have_text("notes.txt")
    expect(dialog.locator("pre")).to_contain_text("Gate code 4411")
    page.keyboard.press("ArrowLeft")
    expect(page.locator("#preview-title")).to_have_text("contract.pdf")
    expect(dialog.locator("iframe")).to_have_attribute(
        "src", re.compile(r"contract\.pdf\?inline=1")
    )
    page.keyboard.press("ArrowRight")
    page.keyboard.press("ArrowRight")
    expect(page.locator("#preview-title")).to_have_text("beach.png")
    expect(page.locator("#preview-count")).to_have_text("5 of 5")
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()


def test_no_pdf_viewer_means_no_pdf_preview(mac: Server, page) -> None:  # type: ignore[no-untyped-def]
    """Android's WebView can't show a PDF: framing one hands it to another app."""
    page.add_init_script(
        "Object.defineProperty(navigator, 'pdfViewerEnabled', { get: () => false })"
    )
    page.goto(mac.url + "/#recent")
    open_place(page, "received")
    row = page.locator(".file-row", has_text="contract.pdf")
    expect(row).to_be_visible(timeout=10_000)
    row.locator(".row-more").click()
    expect(page.locator("#file-menu [role=menuitem]", has_text="Save")).to_be_visible()
    expect(page.locator("#file-menu [role=menuitem]", has_text="Preview")).to_have_count(0)
    page.keyboard.press("Escape")
    # Stepping onto it from another file's preview shows Save, not a frame.
    page.locator(".file-row", has_text="aurora.png").locator(".thumb").click()
    title = page.locator("#preview-title")
    for _ in range(5):
        if title.inner_text() == "contract.pdf":
            break
        page.keyboard.press("ArrowRight")
    expect(title).to_have_text("contract.pdf")
    expect(page.locator("#preview-dialog .preview-none")).to_be_visible()
    assert page.locator("#preview-dialog iframe").count() == 0


def test_preview_keeps_text_as_text(mac: Server, page) -> None:  # type: ignore[no-untyped-def]
    (mac.root / "page.html").write_text("<img src=x onerror=alert(1)><b>bold</b>")
    page.goto(mac.url + "/#recent")
    open_place(page, "received")
    row = page.locator(".file-row", has_text="page.html")
    expect(row).to_be_visible(timeout=10_000)
    row.locator(".row-more").click()
    page.locator("#file-menu [role=menuitem]", has_text="Preview").click()
    pre = page.locator("#preview-dialog pre")
    expect(pre).to_have_text("<img src=x onerror=alert(1)><b>bold</b>")
    assert page.locator("#preview-dialog b").count() == 0


# --------------------------------------------------------------- thumbnails


def test_videos_get_a_frame_thumbnail(mac: Server, page) -> None:  # type: ignore[no-untyped-def]
    page.goto(mac.url + "/#recent")
    open_place(page, "received")
    row = page.locator(".file-row", has_text="clip.mp4")
    expect(row).to_be_visible(timeout=10_000)
    video = row.locator(".thumb video")
    expect(video).to_have_count(1)
    expect(video).to_have_attribute("preload", "metadata")


def test_a_video_this_browser_cannot_play_gets_no_frame_thumbnail(mac: Server, page) -> None:  # type: ignore[no-untyped-def]
    """Safari's engine reads a whole .mkv into memory for that one frame: with a 35 GB film
    the Mac app's page was ended at 16 GB and loaded again, every half minute. Chromium
    says no to .mov instead, so that is what stands in here."""
    (mac.root / "holiday.mov").write_bytes(b"\x00\x00\x00\x14ftypqt  " + b"\x00" * 64)
    page.goto(mac.url + "/#recent")
    open_place(page, "received")
    row = page.locator(".file-row", has_text="holiday.mov")
    expect(row).to_be_visible(timeout=10_000)
    assert page.evaluate("document.createElement('video').canPlayType('video/quicktime')") == ""
    expect(row.locator(".thumb video")).to_have_count(0)


def test_staged_and_sent_images_show_thumbnails(
    devices: list[Server], page, second_page, tmp_path: Path
) -> None:  # type: ignore[no-untyped-def]
    alpha, bravo, _ = devices
    page.goto(alpha.url)
    second_page.goto(bravo.url)
    expect(tile(page, "Bravo")).to_be_visible(timeout=10_000)
    pic = tmp_path / "sunset.png"
    pic.write_bytes(png((230, 120, 40)))
    page.set_input_files("#file-input", str(pic))
    thumb = page.locator("#send-bar-thumbs img")
    expect(thumb).to_have_count(1)
    expect(thumb).to_have_attribute("src", re.compile(r"^blob:"))
    tile(page, "Bravo").locator(".device-button").click()
    page.click("#send-go")
    expect(page.locator(".job", has_text="sunset.png").locator(".thumb img")).to_have_count(1)
    second_page.locator("#incoming-accept").click(timeout=10_000)
    history = page.locator(".history-row", has_text="sunset.png")
    expect(history.locator(".thumb img")).to_have_attribute(
        "src", re.compile(r"^data:image/"), timeout=10_000
    )


# ------------------------------------------------------------------ gallery


def test_gallery_view_filters_sorts_and_remembers(mac: Server, page) -> None:  # type: ignore[no-untyped-def]
    page.goto(mac.url + "/#recent")
    open_place(page, "received")
    expect(page.locator(".file-row")).to_have_count(5, timeout=10_000)
    assert names(page)[0] == "clip.mp4"  # newest first
    page.click("#view-grid")
    expect(page.locator("#view-grid")).to_have_attribute("aria-pressed", "true")
    expect(page.locator("#file-list")).to_have_class(re.compile(r"\bis-grid\b"))
    page.select_option("#library-filter", "image")
    expect(page.locator(".file-row")).to_have_count(2)
    page.select_option("#library-sort", "name")
    assert names(page) == ["aurora.png", "beach.png"]
    page.select_option("#library-filter", "document")
    assert names(page) == ["contract.pdf", "notes.txt"]
    page.reload()
    open_place(page, "received")
    expect(page.locator(".file-row")).to_have_count(2, timeout=10_000)
    expect(page.locator("#file-list")).to_have_class(re.compile(r"\bis-grid\b"))
    expect(page.locator("#library-filter")).to_have_value("document")
    expect(page.locator("#library-sort")).to_have_value("name")
    page.select_option("#library-filter", "all")
    page.select_option("#library-sort", "size")
    assert names(page)[-1] in {"contract.pdf", "notes.txt"}  # smallest last
    # In the grid, a click opens the full-screen preview.
    page.locator(".file-row", has_text="beach.png").locator(".thumb").click()
    expect(page.locator("#preview-dialog")).to_be_visible()


# ------------------------------------------------------------ quick actions


def test_quick_actions_menu_by_mouse_and_keyboard(mac: Server, browser) -> None:  # type: ignore[no-untyped-def]
    context = browser.new_context(permissions=["clipboard-read", "clipboard-write"])
    page = context.new_page()
    try:
        page.goto(mac.url + "/#recent")
        open_place(page, "received")
        row = page.locator(".file-row", has_text="notes.txt")
        expect(row).to_be_visible(timeout=10_000)
        more = row.locator(".row-more")
        expect(more).to_have_attribute("aria-label", "More actions for notes.txt")
        more.click()
        menu = page.locator("#file-menu")
        expect(menu).to_be_visible()
        items = menu.locator("[role=menuitem]").all_inner_texts()
        for wanted in ("Preview", "Copy text", "Copy link", "Save", "Delete"):
            assert wanted in items, items
        menu.locator("[role=menuitem]", has_text="Copy text").click()
        expect(menu).to_be_hidden()
        expect(page.locator(".toast", has_text="Copied to clipboard")).to_be_visible()
        assert page.evaluate("navigator.clipboard.readText()") == "Gate code 4411\nBring towels"

        # Keyboard: Enter opens with focus on the first item, arrows move, Esc returns focus.
        more.focus()
        page.keyboard.press("Enter")
        expect(menu.locator("[role=menuitem]").first).to_be_focused()
        page.keyboard.press("ArrowDown")
        expect(menu.locator("[role=menuitem]").nth(1)).to_be_focused()
        page.keyboard.press("Escape")
        expect(menu).to_be_hidden()
        expect(more).to_be_focused()

        # Right-click a row opens the same menu; "Copy link" copies the file's address.
        page.locator(".file-row", has_text="beach.png").click(button="right")
        expect(menu).to_be_visible()
        assert "Copy image" in menu.locator("[role=menuitem]").all_inner_texts()
        menu.locator("[role=menuitem]", has_text="Copy link").click()
        expect(page.locator(".toast", has_text="Link copied")).to_be_visible()
        link = page.evaluate("navigator.clipboard.readText()")
        assert link.endswith("/files/beach.png"), link
    finally:
        context.close()


# ------------------------------------------------------------------- layout


def test_choosing_files_is_one_row_that_fits(mac: Server, page) -> None:  # type: ignore[no-untyped-def]
    """Choose files, Clipboard and "…" stay side by side, even on the narrowest phone.
    (Was the compact drop zone's alignment: the dashed card is gone.)"""
    page.add_init_script("window.OpenTransferAndroid = { readClipboard: () => 'hi' };")
    page.goto(mac.url)
    expect(page.locator("#first-device")).to_be_visible(timeout=10_000)
    for width in (320, 1280):
        page.set_viewport_size({"width": width, "height": 900})
        page.evaluate(
            "document.body.classList.remove('is-first-run');"
            "document.querySelector('#send-section').classList.add('has-chosen')"
        )
        # All in one go: the page may still be sliding in.
        boxes = page.evaluate(
            "['#dropzone', '#dropzone-clipboard', '#send-more']"
            ".map((s) => document.querySelector(s).getBoundingClientRect().toJSON())"
        )
        assert all(b["width"] for b in boxes), boxes
        assert len({round(b["y"] + b["height"] / 2) for b in boxes}) == 1, boxes
        for left, right in itertools.pairwise(boxes):
            assert left["x"] + left["width"] <= right["x"], boxes
        assert boxes[0]["x"] >= 0, boxes
        assert boxes[-1]["x"] + boxes[-1]["width"] <= width, boxes


def test_the_android_app_shares_a_received_file_to_other_apps(mac: Server, page) -> None:  # type: ignore[no-untyped-def]
    # Android's WebView has no navigator.share: the app's bridge opens the system Sharesheet.
    page.add_init_script(
        "window.__out = []; window.OpenTransferAndroid = {"
        " openFile() {}, shareFile(name) { window.__out.push(name); } };"
    )
    page.goto(mac.url + "/#recent")
    open_place(page, "received")
    row = page.locator(".file-row", has_text="notes.txt")
    expect(row).to_be_visible(timeout=10_000)
    row.locator(".row-more").click()
    page.locator("#file-menu [role=menuitem]", has_text="Share…").click()
    assert page.evaluate("window.__out") == ["notes.txt"]


# ------------------------------------------------------- received text, links


def test_received_text_and_links_read_in_the_list(mac: Server, page) -> None:  # type: ignore[no-untyped-def]
    (mac.root / "Link Trip plan.txt").write_bytes(b"Trip plan\nhttps://example.com/trip?id=42")
    (mac.root / "sneaky.txt").write_bytes(b"javascript:alert(1)")
    (mac.root / "long.txt").write_bytes(b"https://example.com/big\n" + b"x" * 8_000)
    page.goto(mac.url + "/#recent")
    open_place(page, "received")

    trip = page.locator(".file-row", has_text="Link Trip plan.txt")
    expect(trip.locator(".row-text")).to_have_text("Trip plan")
    link = trip.get_by_role("link", name="Open link")
    expect(link).to_have_attribute("href", "https://example.com/trip?id=42")
    expect(link).to_have_attribute("target", "_blank")
    expect(link).to_have_attribute("rel", "noopener noreferrer")

    notes = page.locator(".file-row", has_text="notes.txt")
    expect(notes.locator(".row-text")).to_have_text("Gate code 4411")  # a note: its first line
    expect(notes.get_by_role("link", name="Open link")).to_have_count(0)

    sneaky = page.locator(".file-row", has_text="sneaky.txt")
    expect(sneaky.locator(".row-text")).to_have_text("javascript:alert(1)")  # shown, never a link
    expect(sneaky.get_by_role("link", name="Open link")).to_have_count(0)

    big = page.locator(".file-row", has_text="long.txt")
    expect(big).to_be_visible()
    expect(big.locator(".row-text")).to_have_count(0)  # only short texts are read
