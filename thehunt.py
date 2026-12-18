#!/usr/bin/env python3
"""Search Adzuna job listings from the command line.

The script intentionally uses only Python's standard library so it can be run
without installing dependencies. Credentials are read from AppID and
AdzunaKey in the environment or in a local .env file.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


BASE_URL = "https://api.adzuna.com/v1/api"
API_MAX_RESULTS_PER_PAGE = 50
DEFAULT_REQUEST_BUDGET = 25
COUNTRIES = (
    "gb",
    "us",
    "at",
    "au",
    "be",
    "br",
    "ca",
    "ch",
    "de",
    "es",
    "fr",
    "in",
    "it",
    "mx",
    "nl",
    "nz",
    "pl",
    "sg",
    "za",
)
SORT_OPTIONS = ("default", "hybrid", "date", "salary", "relevance")

REMOTE_RE = re.compile(
    r"\b(remote|fully remote|remote[- ]first|work from home|wfh|"
    r"distributed|telecommut(?:e|ing)|home[- ]based)\b",
    re.IGNORECASE,
)
HYBRID_RE = re.compile(
    r"\b(hybrid|partially remote|flexible workplace)\b", re.IGNORECASE
)
ONSITE_RE = re.compile(
    r"\b(on[- ]site|onsite|in[- ]office|office[- ]based)\b", re.IGNORECASE
)


def positive_int(value: str) -> int:
    """Argparse type for integer options that must be at least one."""

    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return number


def nonnegative_int(value: str) -> int:
    """Argparse type for integer options that may be zero."""

    number = int(value)
    if number < 0:
        raise argparse.ArgumentTypeError("must be zero or greater")
    return number


def results_per_page(value: str) -> int:
    """Argparse type for Adzuna's supported page-size range."""

    number = positive_int(value)
    if number > API_MAX_RESULTS_PER_PAGE:
        raise argparse.ArgumentTypeError(
            f"cannot exceed {API_MAX_RESULTS_PER_PAGE} results per page"
        )
    return number


def load_dotenv(path: Path = Path(".env")) -> None:
    """Load simple KEY=VALUE entries without replacing existing environment values."""

    if not path.is_file():
        return

    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key:
            os.environ.setdefault(key, value)


def add_arguments(parser: argparse.ArgumentParser) -> None:
    """Register documented API options and local CLI options."""

    parser.add_argument(
        "--country",
        choices=COUNTRIES,
        default="us",
        help="Country code to search (default: us).",
    )
    parser.add_argument(
        "--page", type=positive_int, default=1, help="Result page number (default: 1)."
    )
    parser.add_argument(
        "--results-per-page",
        type=results_per_page,
        default=API_MAX_RESULTS_PER_PAGE,
        help="Results per page, from 1 to 50 (default: 50).",
    )
    pagination_group = parser.add_argument_group("pagination and request safety")
    pagination_group.add_argument(
        "--max-pages",
        type=positive_int,
        help="Stop after this many pages; default is all available pages within the request budget.",
    )
    pagination_group.add_argument(
        "--request-budget",
        type=positive_int,
        default=DEFAULT_REQUEST_BUDGET,
        help=(
            "Maximum API requests for this run (default: 25); prevents a full harvest "
            "from exceeding the current plan."
        ),
    )

    keyword_group = parser.add_argument_group("keyword filters")
    keyword_group.add_argument("--what", help="Search keywords; multiple terms are allowed.")
    keyword_group.add_argument(
        "--what-and", help="Require all supplied keywords to be found."
    )
    keyword_group.add_argument(
        "--what-phrase", help="Require an exact phrase in the title or description."
    )
    keyword_group.add_argument(
        "--what-or", help="Match any of the supplied keywords."
    )
    keyword_group.add_argument(
        "--what-exclude", help="Exclude jobs containing these keywords."
    )
    keyword_group.add_argument(
        "--title-only", help="Search for these keywords only in job titles."
    )

    location_group = parser.add_argument_group("location filters")
    location_group.add_argument(
        "--where", help="Geographic search centre, such as a city or postal code."
    )
    location_group.add_argument(
        "--distance",
        type=nonnegative_int,
        help="Search radius in kilometres around --where (default: 5 km).",
    )
    for index in range(8):
        location_group.add_argument(
            f"--location{index}",
            help=f"Hierarchical location field {index}; may be combined through location7.",
        )

    filter_group = parser.add_argument_group("job filters")
    filter_group.add_argument(
        "--max-days-old",
        type=nonnegative_int,
        help="Return jobs no older than this many days.",
    )
    filter_group.add_argument("--category", help="Adzuna category tag, such as it-jobs.")
    filter_group.add_argument(
        "--salary-min", type=nonnegative_int, help="Minimum salary in local currency."
    )
    filter_group.add_argument(
        "--salary-max", type=nonnegative_int, help="Maximum salary in local currency."
    )
    filter_group.add_argument(
        "--salary-include-unknown",
        action="store_true",
        help="Include jobs whose salary is unknown (API value: 1).",
    )
    filter_group.add_argument(
        "--company", help="Canonical company name to search for."
    )

    employment_group = parser.add_argument_group("employment filters")
    employment_group.add_argument(
        "--full-time", action="store_true", help="Return full-time jobs only."
    )
    employment_group.add_argument(
        "--part-time", action="store_true", help="Return part-time jobs only."
    )
    employment_group.add_argument(
        "--contract", action="store_true", help="Return contract jobs only."
    )
    employment_group.add_argument(
        "--permanent", action="store_true", help="Return permanent jobs only."
    )

    sort_group = parser.add_argument_group("sorting")
    sort_group.add_argument(
        "--sort-by",
        choices=SORT_OPTIONS,
        help="Sort order: default, hybrid, date, salary, or relevance.",
    )
    sort_group.add_argument(
        "--sort-dir",
        choices=("up", "down"),
        help="Sort direction, where supported by the selected sort order.",
    )

    local_group = parser.add_argument_group("TheHunt local options")
    local_group.add_argument(
        "--work-mode",
        choices=("any", "remote", "hybrid", "onsite"),
        default="any",
        help="Locally filter returned text for a work mode; not sent to Adzuna.",
    )
    local_group.add_argument(
        "--format",
        choices=("text", "json"),
        default="text",
        help="Output format (default: text).",
    )
    local_group.add_argument(
        "--output-dir",
        default="output",
        help="Directory for saved JSON results (default: output).",
    )
    local_group.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the request with redacted credentials without sending it.",
    )


def build_query(args: argparse.Namespace, app_id: str, app_key: str) -> dict[str, Any]:
    """Translate CLI arguments into Adzuna query parameters."""

    query: dict[str, Any] = {"app_id": app_id, "app_key": app_key}
    direct_options = (
        "results_per_page",
        "what",
        "what_and",
        "what_phrase",
        "what_or",
        "what_exclude",
        "title_only",
        "where",
        "distance",
        "max_days_old",
        "category",
        "sort_dir",
        "sort_by",
        "salary_min",
        "salary_max",
        "company",
    )
    for name in direct_options:
        value = getattr(args, name)
        if value is not None:
            query[name] = value

    for index in range(8):
        name = f"location{index}"
        value = getattr(args, name)
        if value is not None:
            query[name] = value

    for name in (
        "salary_include_unknown",
        "full_time",
        "part_time",
        "contract",
        "permanent",
    ):
        if getattr(args, name):
            query[name] = "1"
    return query


def classify_work_mode(job: dict[str, Any]) -> str:
    """Classify work mode from the job title and available description text."""

    text = " ".join(
        str(value)
        for value in (
            job.get("title", ""),
            job.get("description", ""),
            (job.get("location") or {}).get("display_name", ""),
        )
    )
    if HYBRID_RE.search(text):
        return "hybrid"
    if REMOTE_RE.search(text):
        return "remote"
    if ONSITE_RE.search(text):
        return "onsite"
    return "unknown"


def location_area_contains(job: dict[str, Any], text: str) -> bool:
    """Return whether any location area value contains the supplied text."""

    area = (job.get("location") or {}).get("area") or []
    if isinstance(area, str):
        area_values = (area,)
    else:
        area_values = area
    return any(text.lower() in str(value).lower() for value in area_values)


def filter_results(payload: dict[str, Any], work_mode: str) -> dict[str, Any]:
    """Apply TheHunt's local work-mode and onsite-location filters."""

    results = payload.get("results", [])
    enriched = []
    for job in results:
        copy = dict(job)
        copy["work_mode"] = classify_work_mode(copy)
        if copy["work_mode"] == "onsite" and not location_area_contains(copy, "Michigan"):
            continue
        if work_mode == "any" or copy["work_mode"] == work_mode:
            enriched.append(copy)

    output = dict(payload)
    output["results"] = enriched
    output["returned_after_local_filter"] = len(enriched)
    return output


def job_location(job: dict[str, Any]) -> str:
    location = job.get("location") or {}
    return str(location.get("display_name", "Unknown location"))


def job_company(job: dict[str, Any]) -> str:
    company = job.get("company") or {}
    return str(company.get("display_name", "Unknown company"))


def print_text(payload: dict[str, Any]) -> None:
    results = payload.get("results", [])
    print(f"Found {payload.get('count', len(results))} matching jobs; displaying {len(results)}.")
    print()
    for number, job in enumerate(results, start=1):
        salary_min = job.get("salary_min")
        salary_max = job.get("salary_max")
        if salary_min is not None or salary_max is not None:
            salary = f"{salary_min or '?'}-{salary_max or '?'}"
        else:
            salary = "salary not listed"
        print(f"{number}. {job.get('title', 'Untitled')}")
        print(f"   Company: {job_company(job)}")
        print(f"   Location: {job_location(job)}")
        print(f"   Work mode: {job.get('work_mode', 'unknown')}")
        print(f"   Salary: {salary}")
        print(f"   URL: {job.get('redirect_url', 'not provided')}")
        description = " ".join(str(job.get("description", "")).split())
        if description:
            print(f"   {description}")
        print()


def keyword_slug(args: argparse.Namespace) -> str:
    """Build a readable filename component from all keyword filters used."""

    values = []
    for name in (
        "what",
        "what_and",
        "what_phrase",
        "what_or",
        "what_exclude",
        "title_only",
    ):
        value = getattr(args, name)
        if value:
            values.append(str(value))

    raw = "-".join(values) or "all-jobs"
    slug = re.sub(r"[^A-Za-z0-9]+", "-", raw).strip("-").lower()
    return (slug[:80].rstrip("-") or "all-jobs")


def save_json_output(payload: dict[str, Any], args: argparse.Namespace) -> Path:
    """Save a complete result payload and return its unique output path."""

    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    base_name = f"{timestamp}_{keyword_slug(args)}"
    output_path = output_dir / f"{base_name}.json"
    suffix = 1
    while output_path.exists():
        output_path = output_dir / f"{base_name}_{suffix}.json"
        suffix += 1
    output_path.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return output_path


def get_credentials() -> tuple[str | None, str | None]:
    """Read the project's documented credential names, with conventional aliases."""

    app_id = os.getenv("AppID") or os.getenv("ADZUNA_APP_ID")
    app_key = os.getenv("AdzunaKey") or os.getenv("ADZUNA_APP_KEY")
    return app_id, app_key


def configure_output_encoding() -> None:
    """Keep Windows console output from failing on Unicode job descriptions."""

    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")


def fetch_page(url: str) -> dict[str, Any] | None:
    """Fetch one JSON search page, reporting transport/API errors safely."""

    request = Request(
        url,
        headers={
            "Accept": "application/json",
            "User-Agent": "TheHunt/0.1",
        },
    )
    try:
        with urlopen(request, timeout=30) as response:
            return json.load(response)
    except HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")
        print(f"Adzuna returned HTTP {error.code}: {detail}", file=sys.stderr)
    except URLError as error:
        print(f"Unable to reach Adzuna: {error.reason}", file=sys.stderr)
    except json.JSONDecodeError:
        print("Adzuna returned a non-JSON response.", file=sys.stderr)
    return None


def fetch_all_pages(
    args: argparse.Namespace, query: dict[str, Any]
) -> dict[str, Any] | None:
    """Harvest pages until complete, explicitly capped, or locally budgeted."""

    first_payload: dict[str, Any] | None = None
    all_results: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    page = args.page
    pages_fetched = 0
    complete = False
    stop_reason = "result set exhausted"

    while True:
        if args.max_pages is not None and pages_fetched >= args.max_pages:
            stop_reason = "--max-pages reached"
            break
        if pages_fetched >= args.request_budget:
            stop_reason = "--request-budget reached"
            break

        page_url = (
            f"{BASE_URL}/jobs/{args.country}/search/{page}?{urlencode(query)}"
        )
        payload = fetch_page(page_url)
        if payload is None:
            return None
        if first_payload is None:
            first_payload = payload

        pages_fetched += 1
        page_results = payload.get("results") or []
        for result in page_results:
            result_id = str(result.get("id", ""))
            if result_id and result_id in seen_ids:
                continue
            if result_id:
                seen_ids.add(result_id)
            all_results.append(result)

        total = payload.get("count")
        if not page_results:
            break
        if isinstance(total, int) and len(all_results) >= total:
            break
        if len(page_results) < args.results_per_page:
            break
        page += 1

    if first_payload is None:
        return None

    combined = dict(first_payload)
    combined["results"] = all_results
    combined["pages_fetched"] = pages_fetched
    combined["requests_used"] = pages_fetched
    combined["complete"] = complete or stop_reason == "result set exhausted"
    combined["stop_reason"] = stop_reason
    if not combined["complete"]:
        print(
            f"Pagination stopped after {pages_fetched} page(s): {stop_reason}.",
            file=sys.stderr,
        )
    return combined


def main(argv: list[str] | None = None) -> int:
    configure_output_encoding()
    parser = argparse.ArgumentParser(
        prog="thehunt.py",
        description="Search Adzuna job listings with documented API filters.",
        epilog=(
            "Credentials are loaded from AppID and AdzunaKey in .env or the environment. "
            "By default, TheHunt harvests pages until the result set is exhausted, "
            "subject to --request-budget. Use --dry-run to inspect a request without "
            "spending an API request."
        ),
    )
    add_arguments(parser)
    args = parser.parse_args(argv)

    load_dotenv()
    app_id, app_key = get_credentials()
    if args.dry_run:
        query_app_id = "<redacted>"
        query_app_key = "<redacted>"
    elif not app_id or not app_key:
        parser.error("missing AppID or AdzunaKey; add them to .env or the environment")
    else:
        query_app_id = app_id
        query_app_key = app_key

    query = build_query(args, query_app_id, query_app_key)

    if args.dry_run:
        url = f"{BASE_URL}/jobs/{args.country}/search/{args.page}?{urlencode(query)}"
        print(f"GET {url}")
        print(
            f"Pagination: up to {args.results_per_page} results per page, "
            f"max-pages={args.max_pages or 'all'}, request-budget={args.request_budget}."
        )
        print("No request sent.")
        return 0

    payload = fetch_all_pages(args, query)
    if payload is None:
        return 1

    filtered = filter_results(payload, args.work_mode)
    output_path = save_json_output(filtered, args)
    if args.format == "json":
        print(json.dumps(filtered, indent=2, ensure_ascii=False))
    else:
        print_text(filtered)
    print(f"Saved JSON results to {output_path}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
