"""Capture the README and docs screenshots from the demo reports.

Build the two demo reports first, then capture:

    python scripts/build_demo.py /tmp/shots/demo.html
    python scripts/build_demo.py --synthetic 1500 /tmp/shots/scale.html
    python scripts/screenshots.py /tmp/shots docs/images

Needs Playwright and Chromium (``pip install -e ".[dev]"`` and ``playwright install chromium``).
The images are committed; rerun this after a visible change to the report.
"""

from __future__ import annotations

import argparse
import sys
import typing as t
from pathlib import Path

WIDTH, HEIGHT, SCALE = 1440, 900, 2

# (image name, report file, route, theme, viewport height)
SHOTS: t.List[t.Tuple[str, str, str, str, int]] = [
    ("dashboard", "scale.html", "overview", "light", HEIGHT),
    ("dashboard-dark", "scale.html", "overview", "dark", HEIGHT),
    ("models", "scale.html", "models", "light", HEIGHT),
    ("model", "demo.html", "model?name=%22demo%22.%22analytics%22.%22orders%22", "light", 1100),
    ("lineage", "demo.html", "lineage?model=%22demo%22.%22analytics%22.%22orders%22", "light", 540),
    ("incidents", "demo.html", "incidents", "light", 420),
]


def capture(reports: Path, out: Path, only: t.Sequence[str] = ()) -> None:
    from playwright.sync_api import sync_playwright

    out.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch()
        for name, report, route, theme, height in SHOTS:
            if only and name not in only:
                continue
            page = browser.new_page(
                viewport={"width": WIDTH, "height": height},
                device_scale_factor=SCALE,
                color_scheme=t.cast(t.Any, theme),
            )
            page.add_init_script(
                f"try {{ localStorage.setItem('sqlmesh-observe-theme', '{theme}') }} catch (e) {{}}"
            )
            page.goto(f"{(reports / report).resolve().as_uri()}#{route}")
            page.wait_for_selector("#app header")
            page.wait_for_timeout(400)  # charts draw after layout
            errors = page.evaluate("document.querySelectorAll('.error, .fatal').length")
            if errors:
                print(f"warning: {name} shows an error state", file=sys.stderr)
            page.screenshot(path=str(out / f"{name}.png"))
            page.close()
            print(f"wrote {out / name}.png")
        browser.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("reports", type=Path, help="directory with demo.html and scale.html")
    parser.add_argument("out", type=Path, help="where to write the PNGs (docs/images)")
    parser.add_argument("--only", nargs="*", default=(), help="capture only these images")
    args = parser.parse_args()
    capture(args.reports, args.out, args.only)


if __name__ == "__main__":
    main()
