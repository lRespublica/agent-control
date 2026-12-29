#!/usr/bin/env python3
"""Verify in headless Chromium that every owner HTML report opens media on 1st LMB click and closes on 2nd LMB click directly on the enlarged image/SVG."""

from __future__ import annotations

import importlib
import pathlib
import sys
from collections.abc import Callable, Mapping, Sequence
from typing import Protocol, runtime_checkable


class _Locator(Protocol):
    @property
    def first(self) -> _Locator: ...
    def count(self) -> int: ...
    def click(self) -> None: ...
    def evaluate(self, expression: str) -> object: ...


class _Page(Protocol):
    def goto(self, url: str) -> object: ...
    def evaluate(self, expression: str) -> object: ...
    def locator(self, selector: str) -> _Locator: ...
    def close(self) -> None: ...


class _Browser(Protocol):
    def new_page(self, *, viewport: Mapping[str, int]) -> _Page: ...
    def close(self) -> None: ...


class _BrowserType(Protocol):
    def launch(self, *, headless: bool) -> _Browser: ...


class _Playwright(Protocol):
    @property
    def chromium(self) -> _BrowserType: ...


class _PlaywrightContext(Protocol):
    def __enter__(self) -> _Playwright: ...
    def __exit__(self, exc_type: object, exc: object, tb: object) -> object: ...


@runtime_checkable
class _SyncPlaywrightModule(Protocol):
    sync_playwright: Callable[[], _PlaywrightContext]


def _load_sync_playwright() -> Callable[[], _PlaywrightContext]:
    mod = importlib.import_module("playwright.sync_api")
    if not isinstance(mod, _SyncPlaywrightModule):
        raise RuntimeError("playwright.sync_api does not expose sync_playwright")
    return mod.sync_playwright


def verify_reports(paths: Sequence[str]) -> None:
    sync_playwright = _load_sync_playwright()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        for path_str in paths:
            p = pathlib.Path(path_str).resolve()
            page = browser.new_page(viewport={"width": 1280, "height": 900})
            _ = page.goto(f"file://{p}")
            _ = page.evaluate('document.querySelectorAll("details").forEach(d => d.open = true)')
            targets = page.locator("img:visible, svg:visible")
            count = targets.count()
            if count == 0:
                print(f"OK (no media): {p.name}")
                page.close()
                continue
            box = page.locator("#jg-lightbox")
            assert box.count() == 1, f"{p.name}: missing single #jg-lightbox"
            assert not box.evaluate('el => el.classList.contains("open")'), f"{p.name}: initially open"
            targets.first.click()
            assert box.evaluate('el => el.classList.contains("open")'), f"{p.name}: 1st LMB click did not open"
            page.locator("#jg-lightbox-inner > *").first.click()
            assert not box.evaluate('el => el.classList.contains("open")'), (
                f"{p.name}: 2nd LMB click on enlarged media did not collapse!"
            )
            print(f"OK (open -> click-media-collapse verified, {count} media): {p.name}")
            page.close()
        browser.close()


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: check_report_lightbox.py <report.html> [...]", file=sys.stderr)
        sys.exit(2)
    verify_reports(sys.argv[1:])
