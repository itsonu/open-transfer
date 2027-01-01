"""One press, one send, one file: double clicks, slow answers and answers that get lost
(bugs 3, 4, 5 and 15 in docs/test-report-2027-01-01.md)."""

from __future__ import annotations

import time

import pytest

from open_transfer import network
from tests.e2e.places import open_place
from tests.e2e.test_devices_ui import PIXEL, _browser_page, tile
from tests.e2e.test_ui import Server, sync_api

pytestmark = pytest.mark.e2e
expect = sync_api.expect


def choose(page, server: Server, name: str = "notes.txt") -> None:  # type: ignore[no-untyped-def]
    page.goto(server.url)
    tile(page, "Bravo").locator(".device-button").click(timeout=10_000)
    page.set_input_files(
        "#file-input", files=[{"name": name, "mimeType": "text/plain", "buffer": b"hello"}]
    )


def sends(server: Server, page) -> list[str]:  # type: ignore[no-untyped-def]
    """What the app itself counts: one state per send."""
    state = page.evaluate("fetch('/api/state').then((r) => r.json())")
    return [t["state"] for j in state["outgoing"] for t in j["targets"]]


def slowly(route) -> None:  # type: ignore[no-untyped-def]
    time.sleep(0.6)
    route.continue_()


def lose_the_answer(route) -> None:  # type: ignore[no-untyped-def]
    route.fetch()  # the app got it…
    route.abort()  # …and the page never hears


@pytest.mark.parametrize("answer", ["quick", "slow"])
def test_a_double_click_on_send_sends_once(devices: list[Server], page, answer: str) -> None:  # type: ignore[no-untyped-def]
    choose(page, devices[0])
    if answer == "slow":
        page.route("**/api/send", slowly)
    spot = page.locator("#send-go").bounding_box()
    x, y = spot["x"] + spot["width"] / 2, spot["y"] + spot["height"] / 2
    page.mouse.click(x, y)
    if answer == "slow":
        expect(page.locator("#send-go")).to_be_disabled()
        page.wait_for_timeout(150)
    page.mouse.click(x, y)
    expect(page.locator(".job")).to_have_count(1)
    page.wait_for_timeout(1200)
    assert len(sends(devices[0], page)) == 1
    expect(page.locator(".job")).to_have_count(1)


def test_a_lost_answer_to_send_is_asked_for_again(devices: list[Server], page) -> None:  # type: ignore[no-untyped-def]
    choose(page, devices[0])
    page.route("**/api/send", lose_the_answer, times=1)
    page.click("#send-go")
    expect(page.locator(".job")).to_have_count(1)  # by itself: nothing to press again
    expect(page.locator("#send-bar")).to_be_hidden()
    assert len(sends(devices[0], page)) == 1


def test_pressing_send_again_after_no_answer_is_the_same_send(
    devices: list[Server], page, second_page
) -> None:  # type: ignore[no-untyped-def]
    choose(page, devices[0])
    second_page.goto(devices[1].url)
    page.route("**/api/send", lose_the_answer, times=2)  # the second try gets lost too
    page.click("#send-go")
    expect(page.locator(".toast")).to_contain_text("Can’t reach")
    expect(page.locator("#send-go")).to_be_enabled()  # the files are still there
    page.click("#send-go")
    expect(page.locator(".job")).to_have_count(1)
    assert len(sends(devices[0], page)) == 1
    second_page.locator("#incoming-accept").click(timeout=10_000)
    expect(page.locator(".job-target-state")).to_contain_text("Delivered", timeout=10_000)
    expect(second_page.locator("#incoming-dialog")).to_be_hidden()
    assert [p.name for p in devices[1].root.glob("notes*")] == ["notes.txt"]


def test_another_choice_after_no_answer_is_another_send(devices: list[Server], page) -> None:  # type: ignore[no-untyped-def]
    choose(page, devices[0])
    page.route("**/api/send", lose_the_answer, times=2)
    page.click("#send-go")
    expect(page.locator(".toast")).to_contain_text("Can’t reach")
    tile(page, "Charlie").locator(".device-button").click()
    page.click("#send-go")  # to Bravo and Charlie: not what was asked before
    page.click("#confirm-ok")
    expect(page.locator(".job")).to_have_count(1)
    expect(page.locator(".job-target")).to_have_count(2)


@pytest.mark.parametrize("trouble", ["slow", "lost"])
def test_retry_asks_once(devices: list[Server], page, second_page, trouble: str) -> None:  # type: ignore[no-untyped-def]
    choose(page, devices[0])
    second_page.goto(devices[1].url)
    page.click("#send-go")
    second_page.locator("#incoming-decline").click(timeout=10_000)
    open_place(page, "recent")
    retry = page.get_by_role("button", name="Retry sending notes.txt").first
    expect(retry).to_be_visible(timeout=10_000)
    if trouble == "slow":
        page.route("**/retry", slowly)
        retry.dblclick()
    else:
        page.route("**/retry", lose_the_answer, times=1)
        retry.click()
    expect(second_page.locator("#incoming-dialog")).to_be_visible(timeout=10_000)
    page.wait_for_timeout(1500)
    assert sorted(sends(devices[0], page)) == ["declined", "waiting"]
    expect(page.locator(".job")).to_have_count(1)


# One answer to "what's new?" is from before the send, and arrives just after it.
LATE_NEWS = """(until) => {
  const real = window.fetch;
  let release;
  const sent = new Promise((resolve) => (release = resolve));
  window.held = 0;
  window.fetch = async (url, init) => {
    if (url === "/api/state" && !window.held) {
      window.held = 1;
      const old = await real(url);
      window.held = 2;
      await sent;
      return old;
    }
    const res = await real(url, init);
    if (url.endsWith(until)) setTimeout(release, 100);
    return res;
  };
}"""


@pytest.mark.parametrize("press", ["/api/send", "/retry"])
def test_old_news_does_not_end_a_new_send(
    devices: list[Server], page, second_page, press: str
) -> None:  # type: ignore[no-untyped-def]
    """The send wasn't in it yet, so the page gave up: "Accepted", and nothing was ever sent."""
    choose(page, devices[0])
    second_page.goto(devices[1].url)
    button = page.locator("#send-go")
    if press == "/retry":
        button.click()
        second_page.locator("#incoming-decline").click(timeout=10_000)
        open_place(page, "recent")
        button = page.get_by_role("button", name="Retry sending notes.txt").first
        expect(button).to_be_visible(timeout=10_000)
    page.evaluate(LATE_NEWS, press)
    page.wait_for_function("() => window.held === 2", timeout=15_000)
    button.click()
    second_page.locator("#incoming-accept").click(timeout=10_000)
    expect(page.locator(".job-target-state")).to_contain_text("Delivered", timeout=10_000)
    assert [p.name for p in devices[1].root.glob("notes*")] == ["notes.txt"]


def test_a_double_click_on_download_saves_once(devices: list[Server], page) -> None:  # type: ignore[no-untyped-def]
    ip = network.primary_ip()
    if not ip:
        pytest.skip("needs a LAN address")
    alpha = devices[0]
    ctx, phone = _browser_page(page.context.browser, "phone", PIXEL)
    try:
        phone.goto(f"http://{ip}:{alpha.url.rsplit(':', 1)[1]}")
        page.goto(alpha.url)
        name = phone.locator("#me-name-text").text_content()
        for file in ("one.bin", "two.bin"):
            tile(page, name).locator(".device-button").click(timeout=10_000)
            page.set_input_files(
                "#file-input",
                files=[{"name": file, "mimeType": "application/octet-stream", "buffer": b"x" * 99}],
            )
            page.click("#send-go")
            phone.locator("#incoming-accept").click(timeout=10_000)
            expect(phone.locator(".file-row", has_text=file)).to_be_visible(timeout=10_000)

        # Received once, listed once (bug 15): not under Transfers or Activity as well.
        expect(phone.locator("#incoming-list li")).to_have_count(0)
        expect(phone.get_by_text("one.bin", exact=False).locator("visible=true")).to_have_count(1)

        saved: list[str] = []
        phone.on("download", lambda d: saved.append(d.suggested_filename))
        phone.get_by_role("link", name="Download one.bin").first.dblclick()
        phone.get_by_role("link", name="Download two.bin").first.click()  # another file is fine
        phone.locator("#download-all").dblclick()
        phone.wait_for_timeout(1500)
        assert len(saved) == 3, saved
        assert saved[:2] == ["one.bin", "two.bin"]
        phone.wait_for_timeout(4000)  # meant to save it once more, a moment later
        phone.get_by_role("link", name="Download one.bin").first.click()
        phone.wait_for_timeout(500)
        assert saved[3:] == ["one.bin"]

        # Gone from "Sent to you": then Activity is where it still shows.
        phone.get_by_role("button", name="Delete one.bin").first.click()
        expect(phone.locator(".file-row", has_text="one.bin")).to_have_count(0, timeout=15_000)
        expect(phone.locator("#history-list .history-row", has_text="one.bin")).to_have_count(1)
    finally:
        ctx.close()
