"""Capture and exercise every tracked guide route with Playwright Chromium."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
from urllib.parse import unquote, urlsplit

from playwright.sync_api import sync_playwright


VIEWPORTS = {"desktop": (1440, 900), "mobile": (390, 844)}
LEGACY = "/유저가이드_KR_1차.html"
REDIRECTS = {
    "/watch-dive/": "/watch-dive/en/",
    "/pro-controller/": "/pro-controller/kr/",
    "/universal-pro-2/": "/universal-pro-2/kr/",
    "/universal-pro-mini/": "/universal-pro-mini/kr/",
    "/universal-pro/": LEGACY,
    "/universal-pro/kr/": LEGACY,
    "/qr/": "https://guide.diveroid.com" + LEGACY,
}


def cases():
    tracked = subprocess.check_output(["git", "ls-files", "-z", "docs"]).decode()
    for name in tracked.split("\0"):
        if name.endswith(".html"):
            route = "/" + name.removeprefix("docs/").removesuffix("index.html")
            yield route, "en-US", True
    yield "/watch-dive/", "ko-KR", True
    yield "/watch-dive/", "en-US", False


def exercise_language_picker(page):
    results = []
    options = page.locator(".gh-lang-opt")
    for index in range(options.count()):
        page.locator("#ghLangPill").click()
        options.nth(index).click()
        results.append(page.evaluate("""() => [
            document.documentElement.lang,
            document.body.dir,
            document.querySelector('[data-i18n="cover.lang"]').textContent,
        ]"""))
    return results


def capture(args, device):
    width, height = VIEWPORTS[device]
    results = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        for route, locale, script in cases():
            page = browser.new_page(
                viewport={"width": width, "height": height},
                is_mobile=device == "mobile",
                has_touch=device == "mobile",
                locale=locale,
                java_script_enabled=script,
                reduced_motion="reduce",
            )
            errors, responses, failures = [], [], []
            page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("response", lambda item: responses.append([item.status, item.url, item.request.resource_type]))
            page.on("requestfailed", lambda req: failures.append([req.failure, req.url, req.resource_type]))
            expected = REDIRECTS.get(route, route) if script else route
            if route == "/watch-dive/" and locale == "ko-KR":
                expected = "/watch-dive/kr/"
            expected_url = expected if expected.startswith("http") else args.base + expected
            slug = route.strip("/").replace("/", "_").removesuffix(".html") or "home"
            if locale == "ko-KR":
                slug += "_ko-browser"
            if not script:
                slug += "_no-js"
            record = {"route": route, "device": device, "locale": locale, "javascript": script}
            try:
                try:
                    page.goto(args.base + route, wait_until="domcontentloaded", timeout=20_000)
                except Exception:
                    # A zero-delay client redirect may abort the initial navigation.
                    if expected == route:
                        raise
                page.wait_for_url(lambda url: unquote(url) == expected_url, wait_until="domcontentloaded", timeout=20_000)
                record["navigationUrl"] = unquote(page.url)
                page.evaluate("""async () => {
                    document.querySelectorAll('img[loading=lazy]').forEach(img => img.loading = 'eager');
                    await Promise.race([
                        Promise.allSettled([document.fonts.ready, ...Array.from(document.images, img => img.decode())]),
                        new Promise(resolve => setTimeout(resolve, 6000))
                    ]);
                }""")
                record.update(page.evaluate("""() => ({
                    title: document.title,
                    lang: document.documentElement.lang,
                    viewport: [innerWidth, innerHeight, document.documentElement.scrollWidth],
                    images: document.images.length,
                    badImages: [...document.images].filter(img => !img.complete || !img.naturalWidth).map(img => img.getAttribute('src')),
                    badAnchors: [...document.querySelectorAll('a[href^="#"]')].map(a => a.getAttribute('href')).filter(id => id.length > 1 && !document.getElementById(decodeURIComponent(id.slice(1)))),
                    pageFont: getComputedStyle(document.body).fontFamily,
                    loadedFonts: [...document.fonts].filter(font => font.status === 'loaded').map(font => font.family + ' ' + font.weight),
                })"""))
                output = args.output / args.phase / f"{slug}.{device}.jpg"
                page.screenshot(path=output, type="jpeg", quality=73, animations="disabled", timeout=12_000)
                record["screenshot"] = str(output)
                if route == LEGACY:
                    record["languages"] = exercise_language_picker(page)
                if route in ("/app3/kr/", "/watch-dive/en/", "/watch-dive/kr/"):
                    if device == "mobile":
                        page.locator(".menubtn").click()
                    first = page.locator(".nav a").first
                    fragment = first.get_attribute("href")
                    first.click()
                    page.wait_for_url(f"**{fragment}")
                    record["firstNavTarget"] = unquote(urlsplit(page.url).fragment)
                if route == "/smartphone-compatibility.html":
                    first_table = page.locator(".table-collapse").first
                    initial = first_table.evaluate("element => element.classList.contains('open')")
                    page.locator(".section-title").first.click()
                    toggled = first_table.evaluate("element => element.classList.contains('open')")
                    page.locator(".section-title").first.click()
                    closed = first_table.evaluate("element => element.classList.contains('open')")
                    record["tableToggle"] = [initial, toggled, closed]
            except Exception as error:
                record["testError"] = str(error)
            record.update(
                url=unquote(page.url),
                expected=expected_url,
                documents=[[status, unquote(url)] for status, url, kind in responses if kind == "document"],
                httpErrors=[[status, url, kind] for status, url, kind in responses if status >= 400],
                browserErrors=errors,
                requestFailures=failures,
            )
            results.append(record)
            page.close()
        browser.close()
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True)
    parser.add_argument("--phase", required=True, choices=("before", "after"))
    parser.add_argument("--output", default=Path("_handoff/shots_20261230"), type=Path)
    args = parser.parse_args()
    (args.output / args.phase).mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [row for rows in pool.map(lambda device: capture(args, device), VIEWPORTS) for row in rows]
    report = args.output / f"{args.phase}.json"
    report.write_text(json.dumps(results, ensure_ascii=False, indent=2) + "\n")
    print(f"{len(results)} cases, {sum('screenshot' in row for row in results)} captures, {report}")
    for row in results:
        if row.get("testError"):
            print(row["device"], row["route"], row["testError"])
    failed = [
        row for row in results
        if any(row.get(key) for key in ("testError", "badImages", "badAnchors", "httpErrors", "browserErrors"))
        or row.get("navigationUrl") != row["expected"]
        or row.get("viewport", [0, 0, 1])[0] != row.get("viewport", [0, 0, 1])[2]
        or row.get("tableToggle", [False, True, False]) != [False, True, False]
        or any(failure[0] != "net::ERR_ABORTED" or row["route"] not in REDIRECTS for failure in row["requestFailures"])
    ]
    print(f"Failing cases: {len(failed)}")
    return bool(failed)


if __name__ == "__main__":
    raise SystemExit(main())
