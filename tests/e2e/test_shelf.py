"""The Shelf's screens: put a file on it, choose who opens it, open one from another device."""

from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess
from pathlib import Path

import pytest

from tests.e2e.places import open_place
from tests.e2e.test_ui import Server, server, sync_api  # noqa: F401 - a fixture
from tests.e2e.test_watch import plays_past

pytestmark = pytest.mark.e2e
expect = sync_api.expect


@pytest.fixture
def long_film(tmp_path: Path) -> Path:
    """90 s at 5 Mbit/s: far more than a browser reads ahead."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("needs ffmpeg to make a real video")
    out = tmp_path / "long.mp4"
    subprocess.run(
        [ffmpeg, "-nostdin", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=15",
         "-vf", "noise=alls=40:allf=t", "-t", "90", "-c:v", "libvpx-vp9", "-deadline", "realtime",
         "-cpu-used", "8", "-b:v", "5M", "-g", "15", "-movflags", "+faststart", str(out)],
        check=True,
    )  # fmt: skip
    return out


@pytest.fixture
def file_dialog(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Linux offers Add only with a screen and a file dialog, and a test machine has neither.
    Ask for it before the apps start; ``choose`` answers in its place."""
    fake = tmp_path / "bin"
    fake.mkdir()
    for program in ("zenity", "xdg-open"):
        (fake / program).write_text("#!/bin/sh\n")
        (fake / program).chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("DISPLAY", ":0")


LIST = "fetch('/api/shelf').then(r => r.json())"


def call(page, method: str, path: str, body: object = None):  # type: ignore[no-untyped-def]
    """A request from this device's own window."""
    return page.evaluate(
        """([method, path, body]) => fetch(path, {method, headers: {'Content-Type': 'application/json'},
            body: body === null ? undefined : JSON.stringify(body)}).then((r) => r.json())""",
        [method, path, body],
    )


def pair(page, holder: Server, *others) -> None:  # type: ignore[no-untyped-def]
    for other in others:
        code = call(page, "POST", "/api/pair/open")["code"]
        address = holder.url.removeprefix("http://")
        assert "error" not in call(other, "POST", "/api/pair", {"code": code, "address": address})


def ids(page) -> dict[str, str]:  # type: ignore[no-untyped-def]
    """Paired devices by name."""
    return {d["name"]: d["id"] for d in page.evaluate(LIST)["devices"]}


def put(page, holder: Server, name: str, *devices: str, data: bytes = b"hello") -> str:  # type: ignore[no-untyped-def]
    if not (holder.root / name).exists():
        (holder.root / name).write_bytes(data)
    known = ids(page)
    body = {"name": name, "devices": [known[d] for d in devices]}
    return call(page, "POST", "/api/shelf", body)["id"]  # type: ignore[no-any-return]


def choose(page, holder: Server, *names: str) -> None:  # type: ignore[no-untyped-def]
    """Stands in for the system's file dialog, which the real Add would open on this computer."""

    def picked(route) -> None:  # type: ignore[no-untyped-def]
        files = []
        for name in names:
            (holder.root / name).write_bytes(b"x" * 2000)
            files.append(call_api(holder, {"name": name}))
        route.fulfill(json={"files": files})

    page.route("**/api/shelf/pick", picked)


def call_api(holder: Server, body: dict[str, object]) -> dict[str, object]:
    import json
    import urllib.request

    request = urllib.request.Request(
        holder.url + "/api/shelf",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=10) as res:
        return json.load(res)  # type: ignore[no-any-return]


def mine(page, name: str):  # type: ignore[no-untyped-def]
    return page.locator("#shelf-mine .row", has_text=name)


def theirs(page, name: str):  # type: ignore[no-untyped-def]
    return page.locator("#shelf-theirs .row", has_text=name)


def switch(page, name: str):  # type: ignore[no-untyped-def]
    return page.locator("#shelf-devices .switch-row", has_text=name).locator("input")


@pytest.mark.usefixtures("file_dialog")
def test_an_empty_shelf_says_what_goes_there(devices: list[Server], page) -> None:  # type: ignore[no-untyped-def]
    page.goto(devices[0].url)
    page.locator("#dock .dock-item", has_text="Shelf").click()
    expect(page.locator("#place-title")).to_have_text("Shelf")
    expect(page.locator("#shelf-section")).to_contain_text("Your Shelf is empty")
    expect(page.locator("#shelf-section")).to_contain_text("No shared files")
    # Nobody to share with yet: it says so, and where to go.
    choose(page, devices[0], "plan.pdf")
    page.click("#shelf-add")
    expect(page.locator("#shelf-dialog")).to_contain_text("Pair a device first")
    page.click("#shelf-pair button")
    expect(page.locator("#connect-dialog")).to_be_visible()


def test_a_visitor_never_sees_a_shelf(server: Server, page) -> None:  # type: ignore[no-untyped-def]  # noqa: F811
    asked: list[str] = []
    page.on("request", lambda r: "/api/shelf" in r.url and asked.append(r.url))
    page.goto(server.url + "/#shelf")
    expect(page.locator("#dropzone")).to_be_visible()
    expect(page.locator("#shelf-section")).to_be_hidden()
    page.wait_for_timeout(2000)
    assert asked == []


@pytest.mark.usefixtures("file_dialog")
def test_adding_files_asks_who_and_suggests_the_last_choice(  # type: ignore[no-untyped-def]
    devices: list[Server], page, second_page, third_page
) -> None:
    alpha, bravo, charlie = devices
    page.goto(alpha.url + "/#shelf")
    second_page.goto(bravo.url + "/#shelf")
    third_page.goto(charlie.url + "/#shelf")
    pair(page, alpha, second_page, third_page)
    choose(page, alpha, "one.pdf", "two.pdf")
    page.click("#shelf-add")
    sheet, ok = page.locator("#shelf-dialog"), page.locator("#shelf-ok")
    expect(sheet).to_contain_text("2 files")
    expect(switch(page, "Bravo")).not_to_be_checked()  # never added silently
    expect(switch(page, "Charlie")).not_to_be_checked()
    expect(ok).to_be_disabled()
    expect(ok).to_have_text("Choose who can open them")
    switch(page, "Bravo").check()
    expect(ok).to_have_text("Share with Bravo")
    expect(theirs(second_page, "one.pdf")).to_be_hidden()  # nobody can until it's pressed
    ok.click()
    expect(sheet).to_be_hidden()
    expect(mine(page, "one.pdf")).to_contain_text("Bravo")
    expect(mine(page, "two.pdf")).to_contain_text("Bravo")
    expect(theirs(second_page, "one.pdf")).to_be_visible(timeout=5_000)
    expect(third_page.locator("#shelf-theirs .row")).to_have_count(0)

    page.unroute("**/api/shelf/pick")
    choose(page, alpha, "three.pdf")
    page.click("#shelf-add")
    expect(sheet).to_contain_text("three.pdf")
    expect(switch(page, "Bravo")).to_be_checked()  # the last choice, in plain sight
    expect(switch(page, "Charlie")).not_to_be_checked()
    page.go_back()  # changed my mind
    expect(sheet).to_be_hidden()
    expect(page.locator("#shelf-section")).to_be_visible()
    expect(mine(page, "three.pdf")).to_have_count(0)
    assert (alpha.root / "three.pdf").exists()

    # Choosing one that's there already, then closing: it stays, and so does who can open it.
    page.unroute("**/api/shelf/pick")
    choose(page, alpha, "one.pdf")
    page.click("#shelf-add")
    expect(sheet).to_be_visible()
    page.keyboard.press("Escape")
    expect(sheet).to_be_hidden()
    page.wait_for_timeout(300)
    assert len(page.evaluate(LIST)["files"]) == 2


def test_who_can_open_it_changes_at_once(  # type: ignore[no-untyped-def]
    devices: list[Server], page, second_page, third_page
) -> None:
    alpha, bravo, charlie = devices
    page.goto(alpha.url + "/#shelf")
    second_page.goto(bravo.url + "/#shelf")
    third_page.goto(charlie.url + "/#shelf")
    pair(page, alpha, second_page, third_page)
    put(page, alpha, "notes.txt", "Bravo")
    theirs(second_page, "notes.txt").get_by_role("button", name="Open: notes.txt").click()
    expect(second_page.locator("#preview-stage")).to_contain_text("hello")

    mine(page, "notes.txt").click()  # anywhere on the row
    sheet = page.locator("#shelf-dialog")
    expect(sheet.locator("h2")).to_have_text("notes.txt")
    expect(switch(page, "Bravo")).to_be_checked()
    switch(page, "Charlie").check()
    expect(theirs(third_page, "notes.txt")).to_be_visible(timeout=5_000)
    switch(page, "Bravo").uncheck()
    # Off means off: it closes there, and says why.
    expect(second_page.locator("#preview-dialog")).to_be_hidden(timeout=5_000)
    expect(second_page.locator(".toast")).to_contain_text("notes.txt")
    expect(theirs(second_page, "notes.txt")).to_have_count(0)
    expect(theirs(third_page, "notes.txt")).to_be_visible()

    page.click("#shelf-remove")
    expect(sheet).to_be_hidden()
    expect(page.locator("#shelf-section")).to_contain_text("Your Shelf is empty")
    expect(theirs(third_page, "notes.txt")).to_have_count(0, timeout=5_000)
    assert (alpha.root / "notes.txt").read_bytes() == b"hello"


def test_a_received_file_goes_on_the_shelf_from_its_menu(  # type: ignore[no-untyped-def]
    devices: list[Server], page, second_page
) -> None:
    alpha = devices[0]
    (alpha.root / "photo.txt").write_text("hi")
    page.goto(alpha.url)
    second_page.goto(devices[1].url)
    pair(page, alpha, second_page)
    open_place(page, "received")
    page.locator(".row-more").first.click()
    page.locator("#file-menu").get_by_text("Put on Shelf").click()
    switch(page, "Bravo").check()
    page.click("#shelf-ok")
    open_place(second_page, "shelf")
    expect(theirs(second_page, "photo.txt")).to_be_visible(timeout=5_000)


def test_a_missing_file_says_so_and_can_be_removed(devices: list[Server], page) -> None:  # type: ignore[no-untyped-def]
    alpha = devices[0]
    page.goto(alpha.url + "/#shelf")
    put(page, alpha, "gone.pdf")
    expect(mine(page, "gone.pdf")).to_contain_text("No devices yet")
    (alpha.root / "gone.pdf").unlink()
    expect(mine(page, "gone.pdf")).to_contain_text("Missing", timeout=5_000)
    mine(page, "gone.pdf").get_by_role("button", name="Remove: gone.pdf").click()
    expect(mine(page, "gone.pdf")).to_have_count(0)


def test_a_film_pauses_while_its_device_sleeps_and_carries_on(  # type: ignore[no-untyped-def]
    devices: list[Server],
    long_film: Path,
    page,
    second_page,
) -> None:
    alpha, bravo, _ = devices
    shutil.copy(long_film, alpha.root / "movie.mp4")
    page.goto(alpha.url + "/#shelf")
    second_page.goto(bravo.url + "/#shelf")
    pair(page, alpha, second_page)
    put(page, alpha, "movie.mp4", "Bravo")
    row = theirs(second_page, "movie.mp4")
    expect(second_page.locator("#shelf-theirs")).to_contain_text("Alpha")
    row.get_by_role("button", name="Play: movie.mp4").click(timeout=5_000)
    video = second_page.locator("#preview-stage video")
    plays_past(video, 1)
    expect(mine(page, "movie.mp4")).to_contain_text("Open on Bravo")

    alpha.proc.send_signal(signal.SIGSTOP)  # as a sleeping computer: it just stops answering
    try:
        video.evaluate("(v) => { v.currentTime = 70; }")
        paused = second_page.locator("#preview-stage [role=status]")
        expect(paused).to_contain_text("Paused. Alpha is asleep.", timeout=25_000)
        assert second_page.get_by_text("can’t play this video").count() == 0
    finally:
        alpha.proc.send_signal(signal.SIGCONT)
    plays_past(video, 70.5)
    expect(paused).to_have_count(0)


def test_an_asleep_devices_files_are_dimmed(devices: list[Server], page, second_page) -> None:  # type: ignore[no-untyped-def]
    page.goto(devices[0].url + "/#shelf")
    second_page.goto(devices[1].url + "/#shelf")
    pair(page, devices[0], second_page)
    put(page, devices[0], "notes.txt", "Bravo")
    row = theirs(second_page, "notes.txt")
    expect(row).to_be_visible(timeout=5_000)

    def asleep(route) -> None:  # type: ignore[no-untyped-def]
        response = route.fetch()
        data = response.json()
        for f in data["nearby"]:
            f["asleep"] = True
        route.fulfill(response=response, json=data)

    second_page.route("**/api/shelf", asleep)
    group = second_page.locator("#shelf-theirs")
    expect(group.locator("h3")).to_have_text("Alpha · Asleep", timeout=5_000)
    expect(row.get_by_role("button")).to_have_count(0)
    assert float(row.evaluate("(e) => getComputedStyle(e).opacity")) < 0.6


def test_a_phone_shows_one_half_and_a_computer_both(  # type: ignore[no-untyped-def]
    devices: list[Server], page, second_page
) -> None:
    page.goto(devices[0].url + "/#shelf")
    second_page.goto(devices[1].url)
    pair(page, devices[0], second_page)
    put(page, devices[0], "notes.txt", "Bravo")
    second_page.set_viewport_size({"width": 360, "height": 740})
    open_place(second_page, "shelf")
    # Nothing of its own, something to open: it starts there.
    expect(theirs(second_page, "notes.txt")).to_be_visible(timeout=5_000)
    expect(second_page.locator("#shelf-add")).to_be_hidden()
    second_page.click("#shelf-show [data-show=mine]")
    expect(theirs(second_page, "notes.txt")).to_be_hidden()
    expect(second_page.locator("#shelf-section")).to_contain_text("Your Shelf is empty")
    assert second_page.evaluate("document.documentElement.scrollWidth") <= 360
    second_page.set_viewport_size({"width": 1280, "height": 800})
    expect(second_page.locator("#shelf-show")).to_be_hidden()
    expect(theirs(second_page, "notes.txt")).to_be_visible()
    expect(second_page.locator("#shelf-section")).to_contain_text("Your Shelf is empty")


def test_a_shelf_that_cant_be_read_leaves_the_rest_working(devices: list[Server], page) -> None:  # type: ignore[no-untyped-def]
    page.route("**/api/shelf", lambda route: route.fulfill(status=500, json={}))
    page.goto(devices[0].url)
    expect(page.locator(".device", has_text="Bravo")).to_be_visible(timeout=10_000)
    page.wait_for_timeout(3500)
    expect(page.locator("#connection")).not_to_have_attribute("data-state", re.compile("offline"))


def test_the_sheet_can_be_pulled_down_by_its_bar(devices: list[Server], browser) -> None:  # type: ignore[no-untyped-def]
    page = browser.new_context(viewport={"width": 375, "height": 740}).new_page()
    page.goto(devices[0].url + "/#shelf")
    put(page, devices[0], "notes.txt")
    mine(page, "notes.txt").click()
    dialog = page.locator("#shelf-dialog")
    expect(dialog).to_be_visible()
    page.wait_for_timeout(400)  # it has risen
    bar = dialog.locator(".drag-bar").bounding_box()
    page.mouse.move(bar["x"] + bar["width"] / 2, bar["y"] + bar["height"] / 2)
    page.mouse.down()
    page.mouse.move(bar["x"] + bar["width"] / 2, bar["y"] + 200, steps=5)
    page.mouse.up()
    expect(dialog).to_be_hidden()
