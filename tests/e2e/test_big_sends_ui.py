"""Browser tests for sending many files, and for a link that goes away during a send."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.e2e.test_devices_ui import tile
from tests.e2e.test_ui import Server, sync_api

pytestmark = pytest.mark.e2e
expect = sync_api.expect

# Each file takes a while to go out, as on Wi-Fi; notes how many go at the same time.
SLOW_UPLOADS = """() => {
    const send = XMLHttpRequest.prototype.send;
    window.uploads = { now: 0, most: 0, started: 0 };
    XMLHttpRequest.prototype.send = function (body) {
        if (!(body instanceof Blob)) return send.call(this, body);
        let gone = false;
        uploads.now += 1;
        uploads.started += 1;
        uploads.most = Math.max(uploads.most, uploads.now);
        this.addEventListener("readystatechange", () => this.readyState === 4 && !gone && (uploads.now -= 1));
        const abort = this.abort;
        this.abort = () => { if (!gone && this.readyState < 2) { gone = true; uploads.now -= 1; } abort.call(this); };
        setTimeout(() => gone || send.call(this, body), 120);
    };
}"""


def many_files(folder: Path, n: int) -> dict[str, bytes]:
    folder.mkdir()
    files = {f"note {i:02}.txt": f"note {i}".encode() * (i + 1) for i in range(n)}
    for name, data in files.items():
        (folder / name).write_bytes(data)
    return files


def offer(page, second_page, devices: list[Server], paths: list[Path]) -> None:  # type: ignore[no-untyped-def]
    page.goto(devices[0].url)
    second_page.goto(devices[1].url)
    tile(page, "Bravo").locator(".device-button").click(timeout=10_000)
    page.set_input_files("#file-input", [str(p) for p in paths])
    page.click("#send-go")
    second_page.click("#incoming-accept", timeout=10_000)


def arrived(server: Server) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in server.root.iterdir() if p.is_file()}


def test_many_files_go_a_few_at_a_time(devices, page, second_page, tmp_path) -> None:  # type: ignore[no-untyped-def]
    files = many_files(tmp_path / "pick", 12)
    page.add_init_script(f"({SLOW_UPLOADS})()")
    offer(page, second_page, devices, sorted((tmp_path / "pick").iterdir()))
    expect(page.locator(".toast", has_text="Sent to Bravo")).to_be_visible(timeout=15_000)
    assert arrived(devices[1]) == files
    assert page.evaluate("uploads") == {"now": 0, "most": 3, "started": 12}


def test_pausing_many_files_and_going_on_sends_each_once(  # type: ignore[no-untyped-def]
    devices, page, second_page, tmp_path
) -> None:
    files = many_files(tmp_path / "pick", 12)
    big = tmp_path / "pick" / "film.mov"  # between the small ones: it goes on its own, in pieces
    big.write_bytes(b"film" * 1_500_000)
    files["film.mov"] = big.read_bytes()
    page.add_init_script(f"({SLOW_UPLOADS})()")
    offer(
        page, second_page, devices, sorted((tmp_path / "pick").iterdir(), key=lambda p: p.name[-6:])
    )
    for _ in range(2):
        before = page.evaluate("uploads.started")
        page.wait_for_function("n => uploads.started > n + 1", arg=before, timeout=10_000)
        page.get_by_role("button", name="Pause sending 13 files").click()
        expect(page.locator(".job .row-sub")).to_contain_text("Paused")
        page.get_by_role("button", name="Resume sending 13 files").click()
    expect(page.locator(".toast", has_text="Sent to Bravo")).to_be_visible(timeout=20_000)
    assert arrived(devices[1]) == files  # all of them, and no "note 03 (1).txt"


def test_a_lost_link_says_reconnecting(devices, page, second_page, tmp_path) -> None:  # type: ignore[no-untyped-def]
    film = tmp_path / "film.mov"
    film.write_bytes(b"film" * 1_500_000)
    gone = {"now": False}

    def app(route) -> None:  # type: ignore[no-untyped-def]
        headers = {k: v for k, v in route.request.headers.items() if k != "if-none-match"}
        response = route.fetch(headers=headers)
        data = response.json()
        for job in data.get("outgoing", []):
            for target in job["targets"]:
                if gone["now"] and target["state"] in ("accepted", "sending", "done"):
                    target.update(state="accepted", sent=2_097_152, reconnecting=True)
        route.fulfill(response=response, json=data)

    gone["now"] = True
    page.route("**/api/state*", app)
    offer(page, second_page, devices, [film])
    row = page.locator(".job")
    expect(row.locator(".job-target-state")).to_have_text("Reconnecting…", timeout=10_000)
    expect(row.locator(".row-sub")).to_contain_text("Reconnecting…")
    expect(row.locator(".row-sub")).not_to_contain_text("/s")  # no speed while nothing moves
    expect(tile(page, "Bravo")).to_contain_text("Reconnecting…")
    gone["now"] = False
    expect(page.locator(".toast", has_text="Sent to Bravo")).to_be_visible(timeout=10_000)
