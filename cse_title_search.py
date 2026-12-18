#!/usr/bin/env python3
"""Search job titles through the supplied Google Programmable Search Engine."""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright


DEFAULT_INPUT = Path(
    "output/2026-11-13_15-14-32_comptia-remote-telecommute-wfh-combined.json"
)
DEFAULT_OUTPUT = Path("output/2026-12-15_cse-title-search.json")
DEFAULT_CSE_URL = "https://cse.google.com/cse?cx=835067e7d1f394372"


def compact_text(value: str) -> str:
    return " ".join(value.split())


def exact_query(title: str) -> str:
    return f'"{title.replace(chr(34), "")}"'


def load_source(path: Path) -> tuple[list[dict[str, Any]], list[str]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    listings = data.get("results", [])
    title_to_ids: dict[str, list[str]] = {}
    for listing in listings:
        title = compact_text(str(listing.get("title", ""))).strip()
        if not title:
            continue
        title_to_ids.setdefault(title, []).append(str(listing.get("id", "")))
    return listings, list(title_to_ids)


def empty_output(input_path: Path, cse_url: str) -> dict[str, Any]:
    return {
        "source_file": str(input_path),
        "cse_url": cse_url,
        "query_mode": "exact_phrase",
        "started_at": datetime.now(timezone.utc).isoformat(),
        "title_results": {},
    }


def save_progress(path: Path, output: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(output, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def extract_results(page: Any) -> list[dict[str, str]]:
    extracted: list[dict[str, str]] = []
    results = page.locator(".gsc-webResult.gsc-result")
    for index in range(results.count()):
        item = results.nth(index)
        data = item.evaluate(
            """
            element => {
                const link = element.querySelector('a.gs-title');
                if (!link) return null;
                const snippet = element.querySelector('.gs-snippet');
                return {
                    title: link.textContent || '',
                    url: link.href || link.getAttribute('href') || '',
                    snippet: snippet ? (snippet.textContent || '') : ''
                };
            }
            """
        )
        if not data:
            continue
        href = data.get("url", "").strip()
        title = data.get("title", "").strip()
        if not href or not title:
            continue
        snippet = data.get("snippet", "").strip()
        extracted.append(
            {
                "title": compact_text(title),
                "url": href,
                "snippet": compact_text(snippet),
                "domain": urlparse(href).netloc,
            }
        )
    return extracted


def page_is_blocked(page: Any) -> bool:
    body = page.locator("body").inner_text().lower()
    markers = (
        "unusual traffic",
        "i'm not a robot",
        "captcha",
        "automated queries",
        "sorry, but your computer or network may be sending automated queries",
    )
    return any(marker in body for marker in markers)


def search_title(page: Any, title: str) -> dict[str, Any]:
    query = exact_query(title)
    if page_is_blocked(page):
        return {"query": query, "status": "blocked", "results": []}

    box = page.locator("input.gsc-input").first
    box.fill(query)
    box.press("Enter")
    page.wait_for_timeout(2200)
    if page_is_blocked(page):
        return {"query": query, "status": "blocked", "results": []}
    return {
        "query": query,
        "status": "ok",
        "result_count": page.locator(".gsc-webResult.gsc-result").count(),
        "results": extract_results(page),
    }


def positive_float(value: str) -> float:
    number = float(value)
    if number < 0:
        raise argparse.ArgumentTypeError("must be zero or greater")
    return number


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Search unique job titles through a Google CSE using Playwright."
    )
    parser.add_argument("--input", type=Path, default=DEFAULT_INPUT)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--cse-url", default=DEFAULT_CSE_URL)
    parser.add_argument(
        "--delay",
        type=positive_float,
        default=1.0,
        help="Seconds to wait between title searches (default: 1).",
    )
    parser.add_argument(
        "--max-titles",
        type=int,
        help="Test or limit the number of unique titles searched.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    listings, titles = load_source(args.input)
    if args.max_titles is not None:
        titles = titles[: args.max_titles]

    output = empty_output(args.input, args.cse_url)
    if args.output.is_file():
        try:
            existing = json.loads(args.output.read_text(encoding="utf-8"))
            output["title_results"] = existing.get("title_results", {})
        except json.JSONDecodeError:
            print(f"Ignoring invalid existing output: {args.output}", file=sys.stderr)

    output["listing_count"] = len(listings)
    output["unique_title_count"] = len(titles)
    save_progress(args.output, output)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        try:
            page.goto(args.cse_url, wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(2500)
            for index, title in enumerate(titles, start=1):
                previous = output["title_results"].get(title)
                if previous and previous.get("status") == "ok":
                    continue
                try:
                    result = search_title(page, title)
                except PlaywrightTimeoutError as error:
                    result = {
                        "query": exact_query(title),
                        "status": "timeout",
                        "error": str(error),
                        "results": [],
                    }
                output["title_results"][title] = result
                save_progress(args.output, output)
                print(
                    f"[{index}/{len(titles)}] {title}: "
                    f"{result['status']} {len(result.get('results', []))} result(s)"
                )
                if result["status"] == "blocked":
                    print("Stopping because the CSE reported automated-query blocking.")
                    break
                time.sleep(args.delay)
        finally:
            browser.close()

    output["completed_title_count"] = len(output["title_results"])
    output["finished_at"] = datetime.now(timezone.utc).isoformat()
    save_progress(args.output, output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
