#!/usr/bin/env python3
"""Enrich Adzuna listings with Gemini Google Search grounding."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parent
GEMINI_ENDPOINT = (
    "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
)
DEFAULT_MODEL = "gemini-3.1-flash-lite"
DEFAULT_INPUT = ROOT / "output" / "2026-12-16_comptia-remote-telecommute-wfh-trimmed-no-maximus.json"
DEFAULT_OUTPUT = ROOT / "output" / "2026-12-16_comptia-remote-telecommute-wfh-web-enriched.json"

SALARY_SCHEMA = {
    "type": "object",
    "properties": {
        "min": {"type": ["integer", "null"]},
        "max": {"type": ["integer", "null"]},
        "currency": {"type": "string"},
        "period": {"type": "string"},
        "raw": {"type": "string"},
    },
    "required": ["min", "max", "currency", "period", "raw"],
    "additionalProperties": False,
}

RESPONSE_SCHEMA = {
    "type": "object",
    "properties": {
        "confidence_match": {"type": "integer", "minimum": 0, "maximum": 100},
        "job_summary": {"type": "string"},
        "requirements": {
            "type": "object",
            "properties": {
                "education": {"type": "array", "items": {"type": "string"}},
                "experience": {"type": "array", "items": {"type": "string"}},
                "other": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["education", "experience", "other"],
            "additionalProperties": False,
        },
        "skills": {
            "type": "object",
            "properties": {
                "technical": {"type": "array", "items": {"type": "string"}},
                "soft": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["technical", "soft"],
            "additionalProperties": False,
        },
        "isremote": {"type": "boolean"},
        "salary": SALARY_SCHEMA,
        "direct_urls": {"type": "array", "items": {"type": "string"}},
    },
    "required": [
        "confidence_match",
        "job_summary",
        "requirements",
        "skills",
        "isremote",
        "salary",
        "direct_urls",
    ],
    "additionalProperties": False,
}


def load_dotenv(path: Path) -> None:
    if not path.is_file():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        key, value = line.split("=", 1)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        os.environ.setdefault(key.strip(), value)


def request_json(url: str, api_key: str, body: dict[str, Any]) -> dict[str, Any]:
    request = Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": "TheHuntJobResearch/1.0",
            "x-goog-api-key": api_key,
        },
        method="POST",
    )
    try:
        with urlopen(request, timeout=90) as response:
            payload = json.load(response)
    except HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Gemini returned HTTP {error.code}: {detail[:500]}") from error
    except URLError as error:
        raise RuntimeError(f"Unable to reach Gemini: {error.reason}") from error
    except (TimeoutError, OSError) as error:
        raise RuntimeError(f"Gemini request failed: {error}") from error
    except json.JSONDecodeError as error:
        raise RuntimeError("Gemini returned invalid JSON") from error
    if not isinstance(payload, dict):
        raise RuntimeError("Gemini returned an unexpected JSON value")
    return payload


def response_text(payload: dict[str, Any]) -> str:
    candidates = payload.get("candidates") or []
    if not candidates:
        raise RuntimeError(f"Gemini returned no candidate: {payload.get('promptFeedback', {})}")
    parts = ((candidates[0].get("content") or {}).get("parts") or [])
    text = "".join(str(part.get("text", "")) for part in parts if isinstance(part, dict))
    if not text.strip():
        raise RuntimeError("Gemini returned an empty response")
    return text.strip()


def parse_json_text(text: str) -> dict[str, Any]:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        value = json.loads(cleaned)
    except json.JSONDecodeError as error:
        raise RuntimeError(f"Gemini did not return valid JSON: {text[:300]}") from error
    if not isinstance(value, dict):
        raise RuntimeError("Gemini response was not a JSON object")
    return value


def listing_state(listing: dict[str, Any]) -> str:
    area = ((listing.get("location") or {}).get("area") or [])
    if isinstance(area, list) and len(area) > 1:
        return str(area[1])
    if isinstance(area, str):
        return area
    return str((listing.get("location") or {}).get("display_name", ""))


def aggregate_listings(
    listings: list[dict[str, Any]], state: str, minimum_confidence: int = 95
) -> list[dict[str, Any]]:
    """Apply the optional final confidence/work-mode aggregate filter."""

    state_normalized = state.strip().casefold()
    aggregate: list[dict[str, Any]] = []
    for listing in listings:
        research = listing.get("web_research")
        if isinstance(research, dict):
            confidence = research.get("confidence_match")
            if isinstance(confidence, int) and confidence <= minimum_confidence:
                continue

            if research.get("isremote") is False:
                listing_state_value = listing_state(listing).strip().casefold()
                if listing_state_value != state_normalized:
                    continue
        aggregate.append(listing)
    return aggregate


def search_query(listing: dict[str, Any]) -> str:
    company = str((listing.get("company") or {}).get("display_name", "")).strip()
    title = str(listing.get("title", "")).strip()
    state = listing_state(listing).strip()
    return f'("{company}" AND "{title}") "{state}"'


def prompt_for(listing: dict[str, Any], query: str) -> str:
    company = (listing.get("company") or {}).get("display_name", "")
    title = listing.get("title", "")
    description = " ".join(str(listing.get("description", "")).split())
    return f"""Use Google Search to identify web pages describing this exact job listing.

Required search query:
{query}

Candidate listing:
- Company: {company}
- Title: {title}
- Location area: {listing_state(listing)}
- Adzuna description snippet: {description}

Return JSON matching the supplied schema. Aggregate only web evidence that plausibly refers
to this same company and role. The short Adzuna description is a matching signal, not a
complete job description. Lower confidence when the title, employer, location, or duties
do not align. Do not invent missing requirements, skills, salary, remote status, or URLs.
Use empty arrays and null salary bounds when the web results do not establish a value.
Set isremote true only when the web evidence explicitly supports remote or fully remote work;
hybrid and onsite roles are false. direct_urls must contain URLs actually used as evidence.
"""


def grounding_urls(payload: dict[str, Any]) -> list[str]:
    candidates = payload.get("candidates") or []
    if not candidates:
        return []
    metadata = candidates[0].get("groundingMetadata") or candidates[0].get("grounding_metadata") or {}
    chunks = metadata.get("groundingChunks") or metadata.get("grounding_chunks") or []
    urls: list[str] = []
    for chunk in chunks:
        web = chunk.get("web") if isinstance(chunk, dict) else None
        url = web.get("uri") if isinstance(web, dict) else None
        if isinstance(url, str) and url and url not in urls:
            urls.append(url)
    return urls


def enrich_listing(listing: dict[str, Any], api_key: str, model: str) -> dict[str, Any]:
    query = search_query(listing)
    body = {
        "contents": [{"parts": [{"text": prompt_for(listing, query)}]}],
        "tools": [{"google_search": {}}],
        "generationConfig": {
            "temperature": 0.1,
            "responseMimeType": "application/json",
            "responseJsonSchema": RESPONSE_SCHEMA,
        },
    }
    payload = request_json(GEMINI_ENDPOINT.format(model=model), api_key, body)
    value = parse_json_text(response_text(payload))
    urls = grounding_urls(payload)
    if urls:
        value["direct_urls"] = urls
    value["web_search_query"] = query
    return value


def save(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=DEFAULT_INPUT)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--model", default=os.getenv("GEMINI_MODEL", DEFAULT_MODEL))
    parser.add_argument("--start", type=int, default=0)
    parser.add_argument("--limit", type=int)
    parser.add_argument("--delay", type=float, default=0.25)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument(
        "--aggregate-state",
        help=(
            "After enrichment, create a separate aggregate containing only listings "
            "above the confidence threshold and false-remote listings from this state."
        ),
    )
    parser.add_argument(
        "--minimum-confidence",
        type=int,
        default=95,
        help="Aggregate threshold; listings at or below this score are removed (default: 95).",
    )
    parser.add_argument(
        "--aggregate-output",
        type=Path,
        help="Optional path for the aggregate JSON output.",
    )
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    load_dotenv(ROOT / ".env")
    api_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
    input_path = args.input if args.input.is_absolute() else ROOT / args.input
    output_path = args.output if args.output.is_absolute() else ROOT / args.output
    source = json.loads(input_path.read_text(encoding="utf-8"))
    listings = source.get("results") or []
    end = len(listings) if args.limit is None else min(len(listings), args.start + args.limit)

    if args.dry_run:
        print(f"Input: {input_path} ({len(listings)} listings)")
        print(f"Output: {output_path}")
        print(f"Model: {args.model}")
        print(f"Range: {args.start}:{end}")
        print(f"Gemini key: {'configured' if api_key else 'missing'}")
        if listings:
            print(f"Example query: {search_query(listings[min(args.start, len(listings) - 1)])}")
        return 0
    if not api_key:
        parser.error("missing GEMINI_API_KEY or GOOGLE_API_KEY in .env")

    output = dict(source)
    output["results"] = [dict(listing) for listing in listings]
    output["web_research_model"] = args.model
    output["web_research_completed"] = 0
    existing: dict[str, dict[str, Any]] = {}
    if args.resume and output_path.is_file():
        prior = json.loads(output_path.read_text(encoding="utf-8"))
        for listing in prior.get("results", []):
            if listing.get("web_research") and listing.get("id") is not None:
                existing[str(listing["id"])] = listing["web_research"]

    for index in range(args.start, end):
        listing = output["results"][index]
        listing_id = str(listing.get("id", index))
        if listing_id in existing:
            listing["web_research"] = existing[listing_id]
        else:
            try:
                listing["web_research"] = enrich_listing(listing, api_key, args.model)
            except RuntimeError as error:
                listing["web_research_error"] = str(error)
            output["web_research_completed"] = index - args.start + 1
            save(output_path, output)
            print(f"Processed {index + 1}/{end}: {listing_id}", file=sys.stderr)
            if args.delay and index + 1 < end:
                time.sleep(args.delay)

    save(output_path, output)
    print(f"Saved {end - args.start} listing result(s) to {output_path}")

    if args.aggregate_state:
        aggregate = dict(output)
        aggregate["results"] = aggregate_listings(
            output["results"], args.aggregate_state, args.minimum_confidence
        )
        aggregate["returned_after_aggregate"] = len(aggregate["results"])
        aggregate["aggregate_state"] = args.aggregate_state
        aggregate["aggregate_minimum_confidence"] = args.minimum_confidence
        aggregate["aggregate_rule"] = (
            "Removed confidence_match <= threshold; removed isremote=false unless "
            "location.area[1] matches aggregate_state"
        )
        if args.aggregate_output:
            aggregate_path = (
                args.aggregate_output
                if args.aggregate_output.is_absolute()
                else ROOT / args.aggregate_output
            )
        else:
            state_slug = re.sub(
                r"[^A-Za-z0-9]+", "-", args.aggregate_state
            ).strip("-").lower()
            aggregate_path = output_path.with_name(
                f"{output_path.stem}-aggregate-{state_slug or 'state'}.json"
            )
        save(aggregate_path, aggregate)
        print(
            f"Saved {len(aggregate['results'])} aggregate listing(s) to {aggregate_path}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
