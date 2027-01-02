"""The dock shows one place at a time: open the one a test needs."""

from __future__ import annotations


def open_place(page, name: str) -> None:  # type: ignore[no-untyped-def]
    """send · watch · recent · clipboard. Same as pressing its button. received · sent: inside recent."""
    place = "recent" if name in ("received", "sent") else name
    page.evaluate("(name) => { location.hash = name; }", place)
    page.wait_for_function("(name) => document.body.dataset.place === name", arg=place)
    if place != name:
        page.click(f"#activity-show [data-show={name}]")


def more_ways(page, item: str) -> None:  # type: ignore[no-untyped-def]
    """Press something in the "…" menu: the send bar's when files wait, else the one by Choose files."""
    bar = page.locator("#send-bar-more")
    (bar if bar.is_visible() else page.locator("#send-more")).click()
    page.click(item)
