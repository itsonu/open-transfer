"""Watch in the browser: a video on this device plays and seeks in another
device's browser, streamed with Range requests, without being sent first."""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.e2e.places import open_place
from tests.e2e.test_ui import Server, _start, sync_api
from tests.test_mesh import lan_ip

pytestmark = pytest.mark.e2e
expect = sync_api.expect


@pytest.fixture
def mac(tmp_path: Path) -> Iterator[Server]:
    """An app on the network with an MKV, an MP4, a file that isn't a video, and one not shared."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("needs ffmpeg to make a real video")
    gen = _start(tmp_path, name="Mac", owner=True, host="0.0.0.0")
    server = next(gen)
    server.root.mkdir(parents=True, exist_ok=True)
    film = server.root / "film.mkv"
    subprocess.run(  # 90 s of VP9/Opus at 3 Mbit/s (no H.264 needed): more than a browser reads ahead
        [ffmpeg, "-nostdin", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=15",
         "-f", "lavfi", "-i", "sine=frequency=440", "-t", "90", "-c:v", "libvpx-vp9",
         "-deadline", "realtime", "-cpu-used", "8", "-b:v", "3M", "-g", "15", "-c:a", "libopus", str(film)],
        check=True,
    )  # fmt: skip
    subprocess.run(
        [ffmpeg, "-nostdin", "-v", "error", "-i", str(film), "-c", "copy", "-movflags", "+faststart",
         str(server.root / "clip.mp4")],
        check=True,
    )  # fmt: skip
    (server.root / "broken.mkv").write_bytes(os.urandom(200_000))
    shutil.copy(server.root / "clip.mp4", server.root / "private.mp4")
    yield server
    for _ in gen:
        pass


@pytest.fixture
def films(tmp_path: Path) -> Path:
    """Two minutes of video, 8 MB: far more than a player reads before it starts."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("needs ffmpeg to make a real video")
    out = tmp_path / "films"
    out.mkdir()
    subprocess.run(
        [ffmpeg, "-nostdin", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=15",
         "-f", "lavfi", "-i", "sine=frequency=440", "-t", "120", "-c:v", "libvpx-vp9", "-deadline",
         "realtime", "-cpu-used", "8", "-b:v", "500k", "-g", "30", "-c:a", "libopus",
         "-movflags", "+faststart", str(out / "movie.mp4")],
        check=True,
    )  # fmt: skip
    return out


def plays_past(video, seconds: float) -> None:  # type: ignore[no-untyped-def]
    """It's really playing: its own clock moves past ``seconds`` within 15 s."""
    video.evaluate(
        """(v, t) => new Promise((ok, fail) => {
          const check = () => v.currentTime > t && !v.paused && ok();
          v.addEventListener("timeupdate", check);
          setTimeout(() => fail(new Error(`stuck at ${v.currentTime}, ready ${v.readyState}`)), 15000);
          check();
        })""",
        seconds,
    )


def test_a_movie_on_one_app_plays_on_a_paired_one(  # type: ignore[no-untyped-def]
    devices: list[Server], films: Path, page, second_page
) -> None:
    """The whole way, as two people would: pair, share, tap Play, skip ahead, stop sharing."""
    mac, phone = devices[0], devices[1]
    movie = mac.root / "movie.mp4"
    shutil.copy(films / "movie.mp4", movie)
    page.goto(mac.url + "/#recent")
    open_place(page, "received")
    second_page.goto(phone.url + "/#watch")
    code = page.evaluate(
        "fetch('/api/pair/open', {method: 'POST'}).then(r => r.json()).then(d => d.code)"
    )
    paired = second_page.evaluate(
        "([code, address]) => fetch('/api/pair', {method: 'POST', headers: {'Content-Type':"
        " 'application/json'}, body: JSON.stringify({code, address})}).then(r => r.status)",
        [code, mac.url.removeprefix("http://")],
    )
    assert paired == 200
    expect(second_page.locator("#watch-list")).to_be_hidden()

    share(page, "movie.mp4")
    row = second_page.locator("#watch-list .row", has_text="movie.mp4")
    expect(row).to_contain_text("On Alpha", timeout=5_000)  # there by itself
    downloads: list[object] = []
    second_page.on("download", lambda d: downloads.append(d))
    second_page.get_by_role("button", name="Play: movie.mp4").click()
    video = second_page.locator("#preview-stage video")
    plays_past(video, 1)
    assert video.evaluate("v => [Math.round(v.duration), v.videoWidth]") == [120, 320]
    # Skip ahead: it plays on from there.
    video.evaluate("v => { v.currentTime = 100; }")
    plays_past(video, 101)

    # The browser's Back (a phone's Back button) closes the player and stays in the app.
    second_page.go_back()
    expect(second_page.locator("#preview-dialog")).to_be_hidden()
    expect(row).to_be_visible()
    assert downloads == []
    assert not list(phone.root.glob("*.mp4"))  # no copy on the phone

    open_place(page, "watch")
    page.get_by_role("button", name="Stop sharing: movie.mp4").click()
    expect(second_page.locator("#watch-list")).to_be_hidden(timeout=5_000)


def test_a_received_video_plays_with_one_tap_and_is_never_downloaded_again(  # type: ignore[no-untyped-def]
    devices: list[Server], films: Path, page
) -> None:
    here = devices[0]
    shutil.copy(films / "movie.mp4", here.root / "movie.mp4")
    downloads: list[object] = []
    page.on("download", lambda d: downloads.append(d))
    page.goto(here.url + "/#recent")
    open_place(page, "received")
    page.locator("#file-list .row-title", has_text="movie.mp4").click()
    video = page.locator("#preview-stage video")
    plays_past(video, 0)
    page.keyboard.press("Escape")
    expect(page.locator("#preview-dialog")).to_be_hidden()
    page.get_by_role("button", name="Play movie.mp4").click()
    plays_past(video, 0)
    assert downloads == []


def test_a_video_someone_sent_plays_from_the_message_that_it_arrived(  # type: ignore[no-untyped-def]
    devices: list[Server], films: Path, page, second_page
) -> None:
    sender, receiver = devices[0], devices[1]
    second_page.goto(receiver.url)
    page.goto(sender.url)
    page.set_input_files("#file-input", str(films / "movie.mp4"))
    page.locator(".device", has_text="Bravo").locator(".device-button").click()
    page.click("#send-go")
    second_page.locator("#incoming-accept").click()
    second_page.get_by_role("button", name="Play", exact=True).click()
    plays_past(second_page.locator("#preview-stage video"), 0)


def share(page, name: str) -> None:  # type: ignore[no-untyped-def]
    row = page.locator(".file-row", has_text=name)
    row.locator(".row-more").click()
    page.get_by_role("menuitem", name="Share to watch").click()
    expect(row.locator(".row-sub")).to_contain_text("shared to watch")


def test_watch_streams_seeks_and_says_when_it_cant(mac: Server, page, second_page) -> None:  # type: ignore[no-untyped-def]
    page.goto(mac.url + "/#recent")
    open_place(page, "received")
    for name in ("film.mkv", "clip.mp4", "broken.mkv"):
        share(page, name)

    visitor = second_page
    ranges: list[tuple[str, str, int]] = []
    visitor.on(
        "response",
        lambda r: (
            "/api/watch/" in r.url
            and ranges.append((r.url, r.request.headers.get("range", ""), r.status))
        ),
    )
    visitor.goto(f"http://{lan_ip()}:{mac.url.rsplit(':', 1)[1]}")
    rows = visitor.locator("#watch-list .row .row-title")
    expect(rows).to_have_count(3)
    assert sorted(rows.all_inner_texts()) == [
        "broken.mkv",
        "clip.mp4",
        "film.mkv",
    ]  # not private.mp4
    open_place(visitor, "watch")
    expect(visitor.locator("#file-list .file-row")).to_have_count(0)  # nothing was sent to it
    downloads: list[object] = []
    visitor.on("download", lambda d: downloads.append(d))

    for name in ("film.mkv", "clip.mp4"):
        ranges.clear()
        visitor.locator("#watch-list .row-title", has_text=name).click()  # one tap, and it plays
        video = visitor.locator("#preview-stage video")
        expect(video).to_be_visible()
        video.evaluate(
            "v => new Promise((ok, fail) => { v.onerror = () => fail(v.error.message);"
            " v.readyState >= 1 ? ok() : (v.onloadedmetadata = ok); })"
        )
        assert video.evaluate("v => [Math.round(v.duration), v.videoWidth]") == [90, 640]
        plays_past(video, 0)
        video.evaluate("v => new Promise(ok => { v.onseeked = ok; v.currentTime = 80; })")
        video.evaluate("v => new Promise(ok => v.readyState >= 2 ? ok() : (v.oncanplay = ok))")
        assert video.evaluate("v => v.currentTime") == pytest.approx(80, abs=1)
        later = [r for r in ranges if r[1] and not r[1].startswith("bytes=0-")]
        assert later, f"{name}: no Range request past the start: {ranges}"
        assert all(status == 206 for _, _, status in later), ranges
        visitor.locator("#preview-close").click()

    assert downloads == []
    visitor.get_by_role("button", name="Play: broken.mkv").click()
    stage = visitor.locator("#preview-stage")
    expect(stage.get_by_role("alert")).to_contain_text("This browser can’t play this video.")
    expect(stage).to_contain_text("MKV videos often play in Chrome or Edge, not in Safari")
    expect(stage.get_by_role("link", name="Save")).to_be_visible()
    expect(stage.locator("video")).to_have_count(0)

    # Sharing stops: the video leaves the visitor's list.
    page.locator(".file-row", has_text="clip.mp4").locator(".row-more").click()
    page.get_by_role("menuitem", name="Stop sharing to watch").click()
    visitor.locator("#preview-close").click()
    expect(rows).to_have_count(2)


def test_choose_a_video_from_anywhere_preview_it_then_share(  # type: ignore[no-untyped-def]
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, page, second_page
) -> None:
    """The system's file dialog is faked: a program that prints where the video is."""
    film = tmp_path / "Movies" / "holiday.mp4"
    film.parent.mkdir()
    film.write_bytes(os.urandom(50_000))
    fake = tmp_path / "bin"
    fake.mkdir()
    for dialog in ("osascript", "zenity", "xdg-open"):  # macOS, Linux, and what Linux checks for
        (fake / dialog).write_text(f'#!/bin/sh\nprintf %s "{film}"\n')
        (fake / dialog).chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("DISPLAY", ":0")
    gen = _start(tmp_path, name="Mac", owner=True, host="0.0.0.0")
    server = next(gen)
    try:
        page.goto(server.url + "/#watch")
        visitor = second_page
        visitor.goto(f"http://{lan_ip()}:{server.url.rsplit(':', 1)[1]}")

        page.get_by_role("button", name="Share a video…").click()
        expect(page.locator("#watch-card")).to_be_visible()
        expect(page.locator("#watch-card-name")).to_contain_text("holiday.mp4")
        expect(page.locator("#watch-card-note")).to_contain_text("Only you can see it")
        expect(page.locator("#watch-player")).to_be_visible()
        page.wait_for_timeout(1500)  # a visitor's list refreshes every second or so
        expect(visitor.locator("#watch-list .row")).to_have_count(0)

        page.get_by_role("button", name="Cancel").click()
        expect(page.locator("#watch-card")).to_be_hidden()
        expect(page.locator("#watch-list")).to_be_hidden()

        page.get_by_role("button", name="Share a video…").click()
        page.get_by_role("button", name="Share to watch").click()
        expect(page.locator("#watch-card")).to_be_hidden()
        expect(page.locator("#watch-list .row")).to_contain_text("holiday.mp4")
        expect(visitor.locator("#watch-list .row-title")).to_have_text(
            "holiday.mp4", timeout=10_000
        )

        page.get_by_role("button", name="Stop sharing: holiday.mp4").click()
        expect(page.locator("#watch-list")).to_be_hidden()
        expect(visitor.locator("#watch-list .row")).to_have_count(0, timeout=10_000)
    finally:
        for _ in gen:
            pass
