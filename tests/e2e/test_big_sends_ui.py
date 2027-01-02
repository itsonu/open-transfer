"""Browser tests for sending many files, and for a link that goes away during a send."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.e2e.places import open_place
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


# The same for the pieces of a big file: time to press Pause.
SLOW_PIECES = """() => {
    const send = window.fetch;
    window.fetch = async (url, options = {}) => {
        if (options.method === "PUT") await new Promise((done) => setTimeout(done, 400));
        return send(url, options);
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
    open_place(page, "recent")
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


@pytest.mark.parametrize("big", [False, True], ids=["small", "big"])
def test_a_send_goes_on_after_the_page_lost_its_app(  # type: ignore[no-untyped-def]
    devices, page, second_page, tmp_path, big: bool
) -> None:
    """The page gave up, and the row stayed at 0% with no Pause and no Retry."""
    files = many_files(tmp_path / "pick", 12)
    if big:
        film = tmp_path / "pick" / "film.mov"
        film.write_bytes(b"film" * 5_000_000)
        files = {"film.mov": film.read_bytes()}
    page.add_init_script(f"({SLOW_PIECES if big else SLOW_UPLOADS})()")
    offer(page, second_page, devices, [tmp_path / "pick" / name for name in sorted(files)])
    expect(page.get_by_role("button", name="Pause sending")).to_be_visible(timeout=10_000)
    page.context.set_offline(True)
    page.wait_for_timeout(6000 if big else 1500)  # a big file's pieces are tried for 3 s
    expect(page.get_by_role("button", name="Pause sending")).to_be_visible()
    page.context.set_offline(False)
    # Not the notice: "Reconnected" may take its place.
    expect(page.locator("#history-list .history-dir")).to_have_text("Sent", timeout=20_000)
    assert arrived(devices[1]) == files  # each once


def test_a_file_that_is_gone_is_named(devices, page, second_page, tmp_path) -> None:  # type: ignore[no-untyped-def]
    """Looks like a lost link to the page, but trying again would never end."""
    many_files(tmp_path / "pick", 1)
    page.goto(devices[0].url)
    second_page.goto(devices[1].url)
    tile(page, "Bravo").locator(".device-button").click(timeout=10_000)
    page.set_input_files("#file-input", str(tmp_path / "pick" / "note 00.txt"))
    page.click("#send-go")
    (tmp_path / "pick" / "note 00.txt").unlink()
    second_page.click("#incoming-accept", timeout=10_000)
    expect(page.locator(".toast")).to_contain_text("Can’t read “note 00.txt”", timeout=10_000)
    expect(page.get_by_role("button", name="Cancel note 00.txt")).to_have_count(0)  # it's over
    expect(second_page.locator("#incoming-list li")).to_have_count(0, timeout=10_000)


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


def test_pause_says_how_much_arrived_and_stops_there(devices, page, second_page, tmp_path) -> None:  # type: ignore[no-untyped-def]
    """It read "Paused at 98%" (what the page had given its own app) and went on sending."""
    film = tmp_path / "film.mov"
    film.write_bytes(b"film" * 10_000_000)
    asked: list[bool] = []
    page.route(
        "**/api/send/*/pause",
        lambda route: (asked.append(route.request.post_data_json["paused"]), route.continue_()),
    )
    page.add_init_script(f"({SLOW_PIECES})()")

    def app(route) -> None:  # type: ignore[no-untyped-def]
        headers = {k: v for k, v in route.request.headers.items() if k != "if-none-match"}
        response = route.fetch(headers=headers)
        data = response.json()
        for job in data.get("outgoing", []):
            for target in job["targets"]:
                if target["state"] == "accepted":  # Bravo has this much of it already
                    target.update(sent=12_000_000)
        route.fulfill(response=response, json=data)

    page.route("**/api/state*", app)
    offer(page, second_page, devices, [film])
    expect(page.locator(".job .row-sub")).to_contain_text("12 MB of 40 MB", timeout=15_000)
    page.get_by_role("button", name="Pause sending film.mov").dispatch_event("click")
    expect(page.locator(".job .row-sub")).to_have_text("Paused · 12 MB of 40 MB")
    page.get_by_role("button", name="Resume sending film.mov").click()
    expect(page.locator(".toast", has_text="Sent to Bravo")).to_be_visible(timeout=20_000)
    assert asked == [True, False]
    assert arrived(devices[1]) == {"film.mov": film.read_bytes()}


def test_a_send_that_ends_while_paused_can_be_retried(devices, page, second_page, tmp_path) -> None:  # type: ignore[no-untyped-def]
    film = tmp_path / "film.mov"
    film.write_bytes(b"film" * 10_000_000)
    ended = {"now": False}

    def app(route) -> None:  # type: ignore[no-untyped-def]
        headers = {k: v for k, v in route.request.headers.items() if k != "if-none-match"}
        response = route.fetch(headers=headers)
        data = response.json()
        for job in data.get("outgoing", []):
            for target in job["targets"]:
                if ended["now"]:
                    target.update(state="failed", reason="Paused for over 10 minutes")
        route.fulfill(response=response, json=data)

    page.route("**/api/state*", app)
    page.add_init_script(f"({SLOW_PIECES})()")
    offer(page, second_page, devices, [film])
    page.get_by_role("button", name="Pause sending film.mov").dispatch_event("click")
    expect(page.get_by_role("button", name="Resume sending film.mov")).to_be_visible()
    ended["now"] = True
    expect(page.get_by_role("button", name="Retry sending film.mov")).to_be_visible(timeout=15_000)
    expect(page.get_by_role("button", name="Resume sending film.mov")).to_have_count(0)
