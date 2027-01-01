"""Folder in the Android app: Android's picker, then the page's own ZIP.

The app lists the chosen folder (``SharedFiles.folder``), tells the page with
``ot-folder-picked`` and serves each file on ``/__shared/…``. A fake bridge and a
routed URL stand in for it; zipping, sending and saving are the real thing.
"""

from __future__ import annotations

import json
import re
import time
import unicodedata
import zipfile

import pytest

from tests.e2e.places import more_ways
from tests.e2e.test_devices_ui import tile
from tests.e2e.test_ui import Server, sync_api

pytestmark = pytest.mark.e2e
expect = sync_api.expect

LONG = bytes(range(256)) * 20_000  # 5.1 MB: more than the page reads at a time
FILES = {"Trip/notes.txt": b"hello", "Trip/Day 1/été.bin": LONG, "Trip/Day 1/empty.txt": b""}
MODIFIED = 1_700_000_000_000


@pytest.fixture
def phone(page, devices: list[Server]):  # type: ignore[no-untyped-def]
    bodies = list(FILES.values())
    page.ranges = []

    def fulfil(route) -> None:  # type: ignore[no-untyped-def]
        index = int(route.request.url.rsplit("/", 1)[1])
        span = re.fullmatch(r"bytes=(\d+)-(\d+)", route.request.headers.get("range", ""))
        if index >= len(bodies) or not span:
            route.fulfill(status=404, body="")
            return
        start, end = int(span[1]), int(span[2])
        page.ranges.append(end - start + 1)
        route.fulfill(status=206, body=bodies[index][start : end + 1])

    page.route("**/__shared/**", fulfil)
    page.add_init_script(
        "window.OpenTransferAndroid = { pickFolder() {"
        " window.dispatchEvent(new CustomEvent('ot-folder-picked', { detail: window.__picked })); } };"
    )
    page.goto(devices[0].url)
    expect(tile(page, "Bravo")).to_be_visible(timeout=10_000)
    return page


def pick(page, detail: dict) -> None:  # type: ignore[no-untyped-def,type-arg]
    page.evaluate("(detail) => { window.__picked = detail; }", detail)
    more_ways(page, "#send-folder")


def listed(**extra: int) -> list[dict]:  # type: ignore[type-arg]
    sizes = {name: len(body) for name, body in FILES.items()} | extra
    return [
        {"url": f"/__shared/t/{i}", "name": name, "mime": "", "size": size, "modified": MODIFIED}
        for i, (name, size) in enumerate(sizes.items())
    ]


def deliver(page, second_page, bravo: Server) -> zipfile.ZipFile:  # type: ignore[no-untyped-def]
    """Send the waiting folder to Bravo; the ZIP that arrived there."""
    second_page.goto(bravo.url)
    expect(page.locator("#send-bar-files")).to_contain_text("Trip.zip")
    tile(page, "Bravo").locator(".device-button").click()
    page.click("#send-go")
    second_page.locator("#incoming-accept").click(timeout=10_000)
    expect(page.locator(".job-target", has_text="Bravo")).to_contain_text(
        "Delivered", timeout=10_000
    )
    got = zipfile.ZipFile(bravo.root / "Trip.zip")
    assert got.testzip() is None
    return got


def test_a_folder_arrives_whole(phone, second_page, devices: list[Server]) -> None:  # type: ignore[no-untyped-def]
    pick(phone, {"files": listed(), "missed": 0})
    with deliver(phone, second_page, devices[1]) as got:
        assert {name: got.read(name) for name in got.namelist()} == FILES
        assert got.getinfo("Trip/notes.txt").date_time[:3] == time.localtime(MODIFIED / 1000)[:3]
    assert max(phone.ranges) < len(LONG)  # a big file is never read in one go


def test_a_small_folder_goes_in_one_request(phone, second_page, devices: list[Server]) -> None:  # type: ignore[no-untyped-def]
    small = [f for f in listed() if f["size"] < 1000]
    pick(phone, {"files": small, "missed": 0})
    with deliver(phone, second_page, devices[1]) as got:
        assert {name: got.read(name) for name in got.namelist()} == {
            f["name"]: FILES[f["name"]] for f in small
        }


def test_a_folder_from_a_computer_still_arrives_whole(  # type: ignore[no-untyped-def]
    page, second_page, devices: list[Server], tmp_path
) -> None:
    for name, body in FILES.items():
        path = tmp_path / "picked" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
    page.goto(devices[0].url)
    expect(tile(page, "Bravo")).to_be_visible(timeout=10_000)
    page.set_input_files("#folder-input", str(tmp_path / "picked" / "Trip"))
    with deliver(page, second_page, devices[1]) as got:
        names = {unicodedata.normalize("NFC", name): got.read(name) for name in got.namelist()}
        assert names == FILES


def test_what_cant_be_read_is_said(phone) -> None:  # type: ignore[no-untyped-def]
    # One gone since it was listed, one of unknown size, one subfolder that wouldn't open.
    pick(phone, {"files": listed(**{"Trip/gone.jpg": 9, "Trip/cloud.doc": -1}), "missed": 1})
    expect(phone.locator("#toasts")).to_contain_text("Couldn’t read 3 items in that folder")
    expect(phone.locator("#send-bar-files")).to_contain_text("Trip.zip")


def test_a_zip_past_its_limits_is_refused_not_broken(page, devices: list[Server]) -> None:  # type: ignore[no-untyped-def]
    page.goto(devices[0].url)
    said = page.evaluate(
        "import('/static/zip.js').then((zip) =>"
        " zip.zipFiles([{ path: 'V/film.mkv', file: { size: 5e9 } }])).catch((err) => err.message)"
    )
    assert said == "Too big for a ZIP."


@pytest.mark.parametrize(
    ("detail", "says"),
    [
        ({"files": [], "missed": 0}, "There are no files in that folder"),
        ({"files": [], "missed": 1}, "Couldn’t read that folder"),
        ({"error": "unreadable"}, "Couldn’t read that folder"),
        ({"error": "too_big"}, "too big to send in one go"),
        ({"files": [{"url": "/__shared/t/0", "name": "V/a", "size": 5e9}]}, "too big to send"),
        ({"files": [{"url": "/__shared/t/9", "name": "V/a", "size": 5}]}, "Couldn’t read that"),
        ({"files": [{"url": "https://example.com/x", "name": "V/a", "size": 5}]}, "Couldn’t read"),
    ],
    ids=lambda v: v if isinstance(v, str) else json.dumps(v)[:40],
)
def test_a_folder_with_nothing_to_send(phone, detail: dict, says: str) -> None:  # type: ignore[no-untyped-def,type-arg]
    pick(phone, detail)
    expect(phone.locator("#toasts")).to_contain_text(says)
    expect(phone.locator("#send-bar")).to_be_hidden()
