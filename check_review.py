"""Optional offline browser regression check. Requires Playwright and local Chromium."""
import argparse
from pathlib import Path

from playwright.sync_api import sync_playwright

from recovery import example, plan
from review import render


def cases():
    circuit, factory = example()
    for budget in range(3):
        yield plan(circuit, factory, ["A", "B"], budget, 8)
    yield plan(circuit, {}, ["A", "B"], 0, 99)
    pair = ["A" * 48, "B" * 48]
    yield plan({(s, 1): (500, None) for s in pair}, {}, pair, 2, 1)


def exercise(page, report, width):
    page.set_viewport_size(dict(width=width, height=700))
    page.set_content(render(report, False))
    for mode, key in [("before", "baseline"), ("after", "chosen")]:
        page.locator(f'[for={mode}]').click()
        window = report[key]
        assert page.locator(f".{mode}").is_visible()
        assert page.locator(f".{mode} .selected").count() == window["length"]
        assert page.locator(f".{mode} .insert").count() == window["inserts"]
    for item in page.locator("details summary").all():
        item.click()
    assert page.locator("details[open]").count() == len(report["requests"]) + 1
    assert page.evaluate("document.documentElement.scrollWidth") == width


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("run with assertions enabled")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("chromium", type=Path)
    args = parser.parse_args()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=str(args.chromium.resolve()),
                                             args=["--disable-gpu"])
        page = browser.new_page()
        requests = []
        page.on("request", lambda r: requests.append(r.url))
        for data in cases():
            for width in (360, 1100):
                exercise(page, data, width)
        assert not requests
        browser.close()
        print("Five offline reports passed at 360 and 1100 pixels.")
