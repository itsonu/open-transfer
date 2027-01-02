"""Fast mode is gone from the page; an older app's Fast send still asks, with a warning."""

from __future__ import annotations

import json
import urllib.request
from typing import Any

import pytest

from tests.e2e.test_ui import Server, sync_api

pytestmark = pytest.mark.e2e
expect = sync_api.expect


def call(url: str, method: str = "GET", body: dict[str, Any] | None = None) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode() if body else None,
        method=method,
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=10) as res:
        return json.load(res)  # type: ignore[no-any-return]


def test_sending_offers_no_way_to_skip_encryption(devices: list[Server], page) -> None:  # type: ignore[no-untyped-def]
    (devices[0].root / "film.bin").write_bytes(b"x" * 5000)
    page.goto(devices[0].url)
    page.locator(".device", has_text="Bravo").locator(".device-button").click(timeout=10_000)
    page.set_input_files("#file-input", str(devices[0].root / "film.bin"))
    page.click("#send-bar-more")
    expect(page.locator("#send-pick")).to_be_visible()
    expect(page.locator("#send-options")).not_to_contain_text("encryption")
    page.keyboard.press("Escape")
    page.click("#send-go")
    expect(page.locator(".job-target-path")).to_contain_text("encrypted, not verified")


def test_a_fast_send_from_an_older_app_warns_before_it_is_let_in(
    devices: list[Server], page
) -> None:  # type: ignore[no-untyped-def]
    bravo = devices[1]
    call(f"{bravo.url}/api/settings", "PUT", {"encrypted_only": False})
    me = call(f"{bravo.url}/api/state")["me"]["id"]
    older = {"id": "older-app-0001", "name": "Older", "form": "desktop", "platform": "Windows"}
    page.goto(bravo.url)
    expect(page.locator("#me-name-text")).to_have_text("Bravo")
    call(
        f"{bravo.url}/api/p2p/v1/offers",
        "POST",
        {
            "from": older,
            "origin": older,
            "to": me,
            "files": [{"name": "film.bin", "size": 5}],
            "job": "j",
            "fast": True,
        },
    )
    expect(page.locator("#incoming-dialog")).to_be_visible()
    expect(page.locator("#incoming-fast")).to_be_visible()
    expect(page.locator("#incoming-fast")).to_contain_text("without encryption")
