"""Activity holds what moves, what happened and what arrived; the pill over the dock leads there."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.e2e.places import open_place
from tests.e2e.test_activity import send_file
from tests.e2e.test_devices_ui import tile
from tests.e2e.test_ui import Server, sync_api

pytestmark = pytest.mark.e2e
expect = sync_api.expect


def test_five_transfers_show_one_pill(devices: list[Server], page, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    page.goto(devices[0].url)
    expect(tile(page, "Bravo")).to_be_visible(timeout=10_000)
    pill = page.locator("#live-pill")
    expect(pill).to_be_hidden()
    for i in range(5):
        path = tmp_path / f"file-{i}.txt"
        path.write_text(str(i))
        send_file(page, "Bravo", path)
        expect(pill).to_contain_text("Waiting for Bravo" if i == 0 else f"{i + 1} transfers")
    expect(page.locator(".live-pill:visible")).to_have_count(1)
    expect(page.locator("#job-list")).to_be_hidden()  # Send asks who gets it, nothing else

    box, dock = pill.bounding_box(), page.locator(".dock").bounding_box()
    assert box
    assert dock
    assert box["height"] == 44
    assert abs(dock["y"] - (box["y"] + box["height"]) - 10) < 1

    pill.click()
    expect(page.locator("#activity")).to_contain_text("Now")
    expect(page.locator("#job-list .job")).to_have_count(5)
    expect(pill).to_be_hidden()  # its rows are right here
    page.go_back()
    expect(pill).to_be_visible()
    open_place(page, "clipboard")
    expect(pill).to_be_visible()


def test_the_pill_says_how_far_and_goes_when_done(
    devices: list[Server], page, second_page, tmp_path: Path
) -> None:  # type: ignore[no-untyped-def]
    far = {"state": "accepted", "tenths": 4}  # the app says "sending" once data is on its way

    def app(route) -> None:  # type: ignore[no-untyped-def]
        headers = {k: v for k, v in route.request.headers.items() if k != "if-none-match"}
        response = route.fetch(headers=headers)
        data = response.json()
        for job in data.get("outgoing", []):
            for target in job["targets"]:
                if far["state"] and target["state"] in ("accepted", "sending", "done"):
                    target.update(state=far["state"], sent=job["total"] * far["tenths"] // 10)
        route.fulfill(response=response, json=data)

    page.route("**/api/state*", app)
    page.goto(devices[0].url)
    second_page.goto(devices[1].url)
    path = tmp_path / "film.bin"
    path.write_bytes(b"x" * 1000)
    send_file(page, "Bravo", path)
    second_page.locator("#incoming-accept").click(timeout=10_000)
    pill = page.locator("#live-pill")
    expect(pill).to_contain_text("Sending to Bravo", timeout=10_000)
    expect(page.locator("#live-pill-percent")).to_have_text("40%")
    far.update(state="sending", tenths=7)
    expect(page.locator("#live-pill-percent")).to_have_text("70%", timeout=10_000)
    expect(pill).to_contain_text("Sending to Bravo")
    far["state"] = ""
    expect(pill).to_be_hidden(timeout=10_000)


def test_one_missed_it_says_so_wherever_you_are(
    devices: list[Server], page, second_page, third_page, tmp_path: Path
) -> None:  # type: ignore[no-untyped-def]
    """The row is in Activity now, so Send has to say it: one got it, one failed."""

    def app(route) -> None:  # type: ignore[no-untyped-def]
        headers = {k: v for k, v in route.request.headers.items() if k != "if-none-match"}
        response = route.fetch(headers=headers)
        data = response.json()
        for job in data.get("outgoing", []):
            for target in job["targets"]:
                if target["name"] == "Charlie" and target["state"] == "done":
                    target.update(state="failed", reason="Lost connection to Charlie.")
        route.fulfill(response=response, json=data)

    page.route("**/api/state*", app)
    page.goto(devices[0].url)
    second_page.goto(devices[1].url)
    third_page.goto(devices[2].url)
    path = tmp_path / "plan.txt"
    path.write_text("plan")
    tile(page, "Bravo").locator(".device-button").click(timeout=10_000)
    tile(page, "Charlie").locator(".device-button").click(timeout=10_000)
    page.set_input_files("#file-input", str(path))
    page.click("#send-go")
    page.click("#confirm-ok")
    expect(page.locator(".job .row-sub")).to_contain_text("To 2 devices · 0 of 2 done")
    for other in (second_page, third_page):
        other.locator("#incoming-accept").click(timeout=10_000)
    toast = page.locator(".toast", has_text="1 of 2 delivered")
    expect(toast).to_be_visible(timeout=10_000)
    expect(toast.get_by_role("button", name="Retry")).to_be_visible()
    expect(page.locator(".job .row-sub")).to_contain_text("1 of 2 delivered")


def test_activity_shows_everything_or_received_or_sent(
    devices: list[Server], page, second_page, tmp_path: Path
) -> None:  # type: ignore[no-untyped-def]
    page.goto(devices[0].url + "/#recent")
    expect(page.locator("#recent-none")).to_contain_text("Nothing yet", timeout=10_000)
    (devices[0].root / "from-a-friend.txt").write_text("hi")
    second_page.goto(devices[1].url)
    path = tmp_path / "mine.txt"
    path.write_text("mine")
    open_place(page, "send")
    send_file(page, "Bravo", path)
    second_page.locator("#incoming-accept").click(timeout=10_000)

    open_place(page, "recent")
    row = page.locator("#history-list .history-row", has_text="mine.txt")
    expect(row).to_be_visible(timeout=10_000)
    expect(page.locator("#recent-none")).to_be_hidden()
    expect(page.locator("#library")).to_be_hidden()
    expect(page.locator("#clear-history")).to_be_visible()

    open_place(page, "sent")
    expect(row).to_be_visible()
    expect(page.locator("#clear-history")).to_be_hidden()  # it would clear what you received too

    open_place(page, "received")
    expect(page.locator("#history-section")).to_be_hidden()
    expect(page.locator(".file-row", has_text="from-a-friend.txt")).to_be_visible(timeout=10_000)
    expect(page.locator("#activity-show [aria-pressed=true]")).to_have_text("Received")
