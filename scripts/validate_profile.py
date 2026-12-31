#!/usr/bin/env python3
"""Validate profile README files (FR/EN) structure, URLs, and GitHub Actions YAML files."""

from __future__ import annotations

import argparse
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
README_FILES = (
    ROOT / "README.md",
    ROOT / "README.en.md",
)
WORKFLOWS_DIR = ROOT / ".github" / "workflows"

FORBIDDEN_PLACEHOLDERS = (
    "YOUR_USERNAME",
    "your-username",
    "FIXME",
    "TODO",
    "example.com",
)

VOID_TAGS = {"img", "br", "hr", "source", "meta", "link", "input"}
CHECKED_TAGS = {"div", "p", "picture", "a", "table", "thead", "tbody", "tr", "td", "th", "h1", "h2", "h3", "strong", "em", "code"}

URL_REGEX = re.compile(r'https?://[^\s"\')<>]+')

# Third-party dynamic SVG services that can experience transient rate limits/timeouts.
SOFT_FAIL_HOSTS = {
    "github-stats-extended.vercel.app",
    "streak-stats.demolab.com",
    "capsule-render.vercel.app",
    "readme-typing-svg.demolab.com",
    "komarev.com",
    "www.linkedin.com",
    "linkedin.com",
}

# Upcoming repositories that are not pushed publicly yet.
PENDING_URLS = {
    "https://github.com/Sirkoulou/oneline-store",
}


class TagBalanceChecker(HTMLParser):
    """Checks basic nesting/balance for HTML tags embedded in README.md."""

    def __init__(self) -> None:
        super().__init__()
        self.stack: list[str] = []
        self.errors: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in VOID_TAGS or t not in CHECKED_TAGS:
            return
        self.stack.append(t)

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in VOID_TAGS or t not in CHECKED_TAGS:
            return
        if not self.stack:
            self.errors.append(f"Unexpected closing tag </{t}>")
            return
        if self.stack[-1] == t:
            self.stack.pop()
            return
        if t in self.stack:
            while self.stack and self.stack[-1] != t:
                unclosed = self.stack.pop()
                self.errors.append(f"Unclosed tag <{unclosed}> before </{t}>")
            if self.stack:
                self.stack.pop()
        else:
            self.errors.append(f"Mismatched closing tag </{t}>")


def strip_html_comments(text: str) -> str:
    return re.sub(r"<!--.*?-->", "", text, flags=re.DOTALL)


def validate_readme(path: Path, content: str) -> list[str]:
    errors: list[str] = []
    name = path.name
    if not content.strip():
        return [f"{name} is empty"]

    visible = strip_html_comments(content)
    for token in FORBIDDEN_PLACEHOLDERS:
        if token in visible:
            errors.append(f"Found placeholder text in {name}: {token}")

    checker = TagBalanceChecker()
    checker.feed(visible)
    errors.extend(f"{name}: {err}" for err in checker.errors)
    for unclosed in checker.stack:
        errors.append(f"{name}: Unclosed tag <{unclosed}> at end of file")

    return errors


def validate_workflows() -> list[str]:
    errors: list[str] = []
    if not WORKFLOWS_DIR.is_dir():
        return [f"Workflows directory not found: {WORKFLOWS_DIR}"]

    files = sorted(list(WORKFLOWS_DIR.glob("*.yml")) + list(WORKFLOWS_DIR.glob("*.yaml")))
    if not files:
        return ["No workflow YAML files found in .github/workflows/"]

    try:
        import yaml  # type: ignore
    except ImportError:
        print("WARN: PyYAML not installed; skipping strict YAML parsing")
        return errors

    for wf in files:
        try:
            data = yaml.safe_load(wf.read_text(encoding="utf-8"))
        except Exception as exc:
            errors.append(f"Invalid YAML in {wf.relative_to(ROOT)}: {exc}")
            continue
        if not isinstance(data, dict):
            errors.append(f"Workflow {wf.relative_to(ROOT)} did not parse as a mapping")
            continue
        if "jobs" not in data or not isinstance(data["jobs"], dict) or not data["jobs"]:
            errors.append(f"Workflow {wf.relative_to(ROOT)} has no jobs defined")
        # PyYAML parses bare `on` key as boolean True in YAML 1.1.
        if "on" not in data and True not in data:
            errors.append(f"Workflow {wf.relative_to(ROOT)} has no trigger ('on') defined")

    return errors


def check_url(url: str, timeout: int = 10) -> tuple[bool, str]:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return False, "invalid URL syntax"

    # Skip upcoming repositories that are not published yet.
    if url in PENDING_URLS:
        return True, "SKIP (upcoming repository)"

    # Skip output branch assets/tree that are created asynchronously by profile-build.
    if (
        (parsed.netloc == "raw.githubusercontent.com" and "/output/" in parsed.path)
        or (parsed.netloc == "github.com" and parsed.path.endswith("/tree/output"))
    ):
        return True, "SKIP (generated on output branch)"

    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Sirkoulou-Profile-Validator/1.0 (+https://github.com/Sirkoulou/Sirkoulou)"
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = resp.getcode()
            content_type = resp.headers.get("Content-Type", "")
            body = resp.read(256)
            if status >= 400:
                return False, f"HTTP {status}"
            if "image/svg+xml" in content_type and not body.strip():
                return False, "empty SVG response"
            return True, f"HTTP {status} ({content_type.split(';')[0]})"
    except urllib.error.HTTPError as exc:
        return False, f"HTTP {exc.code}"
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"


def extract_urls(content: str) -> list[str]:
    visible = strip_html_comments(content)
    urls = URL_REGEX.findall(visible)
    # Deduplicate while preserving order; strip trailing punctuation.
    seen: set[str] = set()
    result: list[str] = []
    for raw in urls:
        clean = raw.rstrip(".,;")
        if clean not in seen:
            seen.add(clean)
            result.append(clean)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check-urls",
        action="store_true",
        help="Verify HTTP reachability of external URLs in README.md",
    )
    args = parser.parse_args()

    errors: list[str] = []
    warnings: list[str] = []

    if not README_FILES:
        print("ERROR: No README files configured")
        return 1

    all_urls: list[str] = []
    seen_urls: set[str] = set()
    for path in README_FILES:
        if not path.is_file():
            errors.append(f"Missing {path.relative_to(ROOT)}")
            continue
        content = path.read_text(encoding="utf-8")
        errors.extend(validate_readme(path, content))
        for u in extract_urls(content):
            if u not in seen_urls:
                seen_urls.add(u)
                all_urls.append(u)

    errors.extend(validate_workflows())

    print(
        f"Validated {len(README_FILES)} README file(s) with {len(all_urls)} unique URL(s)"
    )

    if args.check_urls:
        for url in all_urls:
            # Unescape HTML ampersands for HTTP requests.
            req_url = url.replace("&amp;", "&")
            host = urllib.parse.urlparse(req_url).netloc.lower()
            ok, msg = check_url(req_url)
            if ok:
                print(f"  OK   {msg:32s} {req_url}")
            elif host in SOFT_FAIL_HOSTS:
                print(f"  WARN {msg:32s} {req_url}")
                warnings.append(f"{req_url} -> {msg}")
            else:
                print(f"  FAIL {msg:32s} {req_url}")
                errors.append(f"Broken URL {req_url}: {msg}")

    if warnings:
        print(f"\nWarnings ({len(warnings)}):")
        for w in warnings:
            print(f"  - {w}")

    if errors:
        print(f"\nValidation FAILED with {len(errors)} error(s):")
        for e in errors:
            print(f"  - {e}")
        return 1

    print("\nValidation PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
