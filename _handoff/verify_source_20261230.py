"""Compare guide HTML, public destinations and protected content with a Git archive."""

import argparse
from collections import Counter
import hashlib
from pathlib import Path
import re
import subprocess
from urllib.parse import unquote, urljoin, urlsplit
from urllib.request import Request, urlopen

import html5lib


PUBLIC_SITE = "https://guide.diveroid.com"
LEGACY = Path("docs/유저가이드_KR_1차.html")
REMOVED_CLAIMS = {
    Path("docs/universal-pro/en/index.html"): ("to ensure safe diving",),
    Path("docs/watch-dive/en/index.html"): (
        "Instead of buying a separate dive computer,",
        "The most affordable way into a dive computer for new divers",
    ),
    Path("docs/watch-dive/kr/index.html"): (
        "전용 다이브컴퓨터를 새로 구입하지 않아도,",
        "다이빙 입문자를 위한 가장 합리적인 다이브컴퓨터 솔루션",
        "안심하고 입수하세요.",
    ),
}


def parse(path):
    parser = html5lib.HTMLParser(namespaceHTMLElements=False)
    tree = parser.parse(path.read_bytes())
    errors = Counter((code, str(details)) for _, code, details in parser.errors)
    features = {
        "hrefs": Counter(node.get("href") for node in tree.iter("a") if node.get("href")),
        "ids": Counter(node.get("id") for node in tree.iter() if node.get("id")),
        "images": Counter(node.get("src") for node in tree.iter("img") if node.get("src")),
        "redirects": [node.get("content") for node in tree.iter("meta") if node.get("http-equiv", "").lower() == "refresh"],
    }
    return tree, errors, features


def find_missing(tree, url, root, pages):
    missing = []
    externals = set()
    for element in tree.iter():
        attr = {"a": "href", "img": "src", "link": "href", "script": "src"}.get(element.tag)
        value = element.get(attr) if attr else None
        if not value:
            continue
        resolved = urlsplit(urljoin(url, value))
        if resolved.scheme not in {"http", "https"}:
            continue
        if resolved.netloc != urlsplit(PUBLIC_SITE).netloc:
            if element.tag == "a":
                externals.add(resolved.geturl())
            continue
        target = Path("docs" + unquote(resolved.path))
        if (root / target).is_dir():
            target /= "index.html"
        if not (root / target).is_file():
            missing.append((element.tag, value, "file"))
        elif element.tag == "a" and resolved.fragment and target in pages:
            if unquote(resolved.fragment) not in pages[target][2]["ids"]:
                missing.append((element.tag, value, "fragment"))
    return missing, externals


def numbers(tree):
    text = "".join(
        "".join(node.itertext())
        for node in tree.iter()
        if node.tag in {"p", "li", "td", "th", "figcaption", "h1", "h2", "h3", "h4", "title"}
    )
    return Counter(re.findall(r"\d+(?:\.\d+)?", text))


def hash_file(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def table_text(tree, normalize_watch_name):
    tables = ["".join(node.itertext()) for node in tree.iter("table")]
    if normalize_watch_name:
        return [value.replace("Watch Dive", "WatchDive") for value in tables]
    return tables


def normalized_text(node):
    return " ".join(" ".join(node.itertext()).split())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True)
    args = parser.parse_args()
    raw = subprocess.check_output(["git", "ls-files", "-z", "docs"]).decode()
    files = [Path(name) for name in raw.split("\0") if name.endswith(".html")]
    before = {name: parse(args.baseline / name) for name in files}
    after = {name: parse(name) for name in files}
    failures = 0
    external = set()
    for name in files:
        old_tree, old_errors, old = before[name]
        new_tree, new_errors, new = after[name]
        url = PUBLIC_SITE + "/" + name.relative_to("docs").as_posix().removesuffix("index.html")
        old_missing, _ = find_missing(old_tree, url, args.baseline, before)
        new_missing, external_links = find_missing(new_tree, url, Path("."), after)
        external.update(external_links)
        lost = {key: old[key] - new[key] for key in ("hrefs", "images", "ids") if old[key] - new[key]}
        added_errors = new_errors - old_errors
        new_missing = sorted(set(new_missing) - set(old_missing))
        redirect_changed = old["redirects"] != new["redirects"]
        lost_numbers = numbers(old_tree) - numbers(new_tree)
        is_watch_manual = name.parent.parent == Path("docs/watch-dive")
        table_changed = table_text(old_tree, is_watch_manual) != table_text(new_tree, is_watch_manual)
        print(
            f"{name}: parse-before={sum(old_errors.values())} parse-after={sum(new_errors.values())} "
            f"existing-resource-missing={old_missing} new-resource-missing={new_missing}"
        )
        if old_errors:
            print(f"  baseline errors: {dict(old_errors)}")
        if lost_numbers:
            print(f"  numeric tokens removed from sampled text: {dict(lost_numbers)}")
        if lost or added_errors or new_missing or redirect_changed or table_changed or lost_numbers:
            print(f"  regression check: removed={lost} newParseErrors={dict(added_errors)} redirectsChanged={redirect_changed} tableChanged={table_changed}")
            failures += 1

    old_app = (args.baseline / "docs/app3/kr/index.html").read_bytes()
    new_app = Path("docs/app3/kr/index.html").read_bytes()
    app_content_equal = old_app.split(b'<main class="main">', 1)[1] == new_app.split(b'<main class="main">', 1)[1]
    old_assets = {path.relative_to(args.baseline): hash_file(path) for path in (args.baseline / "docs").rglob("*") if path.is_file() and path.suffix.lower() not in {".html", ".md"}}
    changed_assets = [str(path) for path, old_hash in old_assets.items() if not path.is_file() or hash_file(path) != old_hash]
    print(f"App3 main and script byte equality: {app_content_equal}")
    print(f"Baseline non-HTML and non-Markdown files: {len(old_assets)}, changed: {changed_assets}")

    legacy_same = hash_file(args.baseline / LEGACY) == hash_file(LEGACY)
    print(f"Protected KR guide byte equality: {legacy_same}; SHA-256 {hash_file(LEGACY)}")
    qr_target = PUBLIC_SITE + "/" + LEGACY.name
    qr = after[Path("docs/qr/index.html")][2]
    qr_equal = qr["redirects"] == [f"0; url={qr_target}"] and qr["hrefs"][qr_target] == 1
    print(f"QR refresh and fallback point to {qr_target}: {qr_equal}")

    for path, claims in REMOVED_CLAIMS.items():
        old_text = normalized_text(before[path][0].find("body"))
        new_text = normalized_text(after[path][0].find("body"))
        for claim in claims:
            removed = claim in old_text and claim not in new_text
            print(f"{path}: removed from baseline={removed} {claim!r}")
            failures += int(not removed)
    for path in (Path("docs/watch-dive/kr/index.html"), Path("docs/watch-dive/en/index.html")):
        old_warranty = before[path][0].find('.//section[@id="warranty"]')
        new_warranty = after[path][0].find('.//section[@id="warranty"]')
        warranty_equal = normalized_text(old_warranty) == normalized_text(new_warranty)
        print(f"{path}: warranty text equality={warranty_equal}")
        failures += int(not warranty_equal)

    print("External link targets (GET):")
    for url in sorted(external):
        try:
            with urlopen(Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=15) as response:
                print(f"  {response.status} {url} -> {response.geturl()}")
        except Exception as error:
            print(f"  {url}: {error}")
    return bool(failures or not app_content_equal or changed_assets or not legacy_same or not qr_equal)


if __name__ == "__main__":
    raise SystemExit(main())
