"""Fast mode in the page: a toggle in the send bar for one send, a warning where it lands."""

from __future__ import annotations

import re

import pytest

from tests.e2e.test_ui import Server, sync_api

pytestmark = pytest.mark.e2e
expect = sync_api.expect


def test_a_fast_send_asks_the_other_device_and_the_toggle_is_for_one_send(
    browser,
    devices: list[Server],  # type: ignore[no-untyped-def]
) -> None:
    alpha, bravo = devices[0], devices[1]
    (alpha.root).mkdir(parents=True, exist_ok=True)
    (alpha.root / "film.bin").write_bytes(b"x" * 5000)
    mine, theirs = browser.new_context().new_page(), browser.new_context().new_page()
    mine.goto(alpha.url)
    theirs.goto(bravo.url)
    mine.locator(".device", has_text="Bravo").wait_for()
    mine.set_input_files("#file-input", str(alpha.root / "film.bin"))
    fast = mine.get_by_label("Fast: send without encryption")
    mine.click("#send-bar-more")
    expect(mine.locator("#send-pick")).to_be_visible()
    expect(fast).to_be_hidden()  # nobody chosen yet
    mine.keyboard.press("Escape")
    mine.locator(".device", has_text="Bravo").locator(".device-button").click()
    mine.click("#send-bar-more")
    expect(fast).to_be_visible()
    fast.check()
    mine.keyboard.press("Escape")
    mine.click("#send-go")

    expect(theirs.locator("#incoming-dialog")).to_be_visible()
    expect(theirs.locator("#incoming-fast")).to_be_visible()
    expect(theirs.locator("#incoming-fast")).to_contain_text("without encryption")
    theirs.locator("#incoming-accept").click()
    expect(mine.locator(".job-target-state", has_text="Delivered")).to_be_visible()
    expect(mine.locator(".job-target-path")).to_contain_text("not encrypted")
    expect(mine.locator(".job-target-path")).to_have_attribute(
        "title", re.compile("because you chose Fast")
    )

    mine.set_input_files("#file-input", str(alpha.root / "film.bin"))
    mine.locator(".device", has_text="Bravo").locator(".device-button").click()
    mine.click("#send-bar-more")
    expect(fast).to_be_visible()
    expect(fast).not_to_be_checked()  # it was for that one send
