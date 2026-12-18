#!/usr/bin/env python3
"""Score listings against the master CV."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

from job_research import (
    GEMINI_ENDPOINT,
    load_dotenv,
    parse_json_text,
    request_json,
    response_text,
)


ROOT = Path(__file__).resolve().parent
DEFAULT_MODEL = "gemini-3.1-flash-lite"
DEFAULT_INPUT = ROOT / "output" / "2026-12-16_comptia-remote-telecommute-wfh-aggregate.json"
DEFAULT_CV = ROOT / "MASTER_CV.json"
DEFAULT_OUTPUT = ROOT / "output" / "2026-12-16_comptia-remote-telecommute-wfh-fit-enriched.json"

FIT_SCHEMA = {
    "type": "object",
    "properties": {
        "job_securing_confidence": {
            "type": "integer",
            "minimum": 0,
            "maximum": 100,
        }
    },
    "required": ["job_securing_confidence"],
    "additionalProperties": False,
}

def json_block(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2)


def fit_prompt(cv: dict[str, Any], listing: dict[str, Any]) -> str:
    return f"""Evaluate the likelihood that this candidate could secure the specific job listing.

Return JSON only using the supplied schema. Score job_securing_confidence from 0 to 100.
Use the candidate's actual qualifications, relevant experience, education, certifications,
location/work-mode constraints, and the researched job requirements. This is a realistic
hiring-likelihood score, not merely a keyword-overlap score. Do not infer qualifications
that are absent from the CV, and do not give extra credit for skills that are irrelevant to
the listing. The listing may contain web_research.requirements and web_research.skills;
use those as the best available requirement summary.

MASTER CV:
{json_block(cv)}

JOB LISTING:
{json_block(listing)}
"""


def call_structured(
    prompt: str, schema: dict[str, Any], api_key: str, model: str
) -> dict[str, Any]:
    body = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.1,
            "responseMimeType": "application/json",
            "responseJsonSchema": schema,
        },
    }
    return parse_json_text(
        response_text(request_json(GEMINI_ENDPOINT.format(model=model), api_key, body))
    )


def score_listing(
    cv: dict[str, Any], listing: dict[str, Any], api_key: str, model: str
) -> int:
    value = call_structured(fit_prompt(cv, listing), FIT_SCHEMA, api_key, model)
    score = value.get("job_securing_confidence")
    if not isinstance(score, int) or isinstance(score, bool) or not 0 <= score <= 100:
        raise RuntimeError("Gemini returned an invalid job_securing_confidence")
    return score


def save(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=DEFAULT_INPUT)
    parser.add_argument("--cv", type=Path, default=DEFAULT_CV)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--model", default=os.getenv("GEMINI_MODEL", DEFAULT_MODEL))
    parser.add_argument(
        "--threshold",
        type=int,
        default=30,
        help="Threshold used to identify scores above the split boundary (default: 30).",
    )
    parser.add_argument("--start", type=int, default=0)
    parser.add_argument("--limit", type=int)
    parser.add_argument("--delay", type=float, default=0.25)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    load_dotenv(ROOT / ".env")
    api_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
    input_path = args.input if args.input.is_absolute() else ROOT / args.input
    cv_path = args.cv if args.cv.is_absolute() else ROOT / args.cv
    output_path = args.output if args.output.is_absolute() else ROOT / args.output
    source = json.loads(input_path.read_text(encoding="utf-8"))
    cv = json.loads(cv_path.read_text(encoding="utf-8"))
    listings = source.get("results") or []
    end = len(listings) if args.limit is None else min(len(listings), args.start + args.limit)

    if args.dry_run:
        print(f"Input: {input_path} ({len(listings)} listings)")
        print(f"CV: {cv_path}")
        print(f"Output: {output_path}")
        print(f"Model: {args.model}")
        print(f"Score threshold: > {args.threshold}")
        print(f"Range: {args.start}:{end}")
        print(f"Gemini key: {'configured' if api_key else 'missing'}")
        return 0
    if not api_key:
        parser.error("missing GEMINI_API_KEY or GOOGLE_API_KEY in .env")

    output = dict(source)
    output["results"] = [dict(listing) for listing in listings]
    output["fit_research_model"] = args.model
    output["fit_research_threshold"] = args.threshold
    existing: dict[str, dict[str, Any]] = {}
    if args.resume and output_path.is_file():
        prior = json.loads(output_path.read_text(encoding="utf-8"))
        for listing in prior.get("results", []):
            if listing.get("fit_research") and listing.get("id") is not None:
                existing[str(listing["id"])] = listing["fit_research"]

    for index in range(args.start, end):
        listing = output["results"][index]
        listing_id = str(listing.get("id", index))
        prior_fit = existing.get(listing_id)
        if isinstance(prior_fit, dict) and isinstance(
            prior_fit.get("job_securing_confidence"), int
        ):
            prior_fit = dict(prior_fit)
            prior_fit.pop("tailored_resume", None)
            prior_fit["above_threshold"] = (
                prior_fit["job_securing_confidence"] > args.threshold
            )
            listing["fit_research"] = prior_fit
            continue

        try:
            confidence = (
                prior_fit.get("job_securing_confidence")
                if isinstance(prior_fit, dict)
                else None
            )
            if not isinstance(confidence, int):
                confidence = score_listing(cv, listing, api_key, args.model)

            listing["fit_research"] = {
                "job_securing_confidence": confidence,
                "above_threshold": confidence > args.threshold,
            }
        except RuntimeError as error:
            listing["fit_research_error"] = str(error)

        save(output_path, output)
        print(f"Processed {index + 1}/{end}: {listing_id}", file=sys.stderr)
        if args.delay and index + 1 < end:
            time.sleep(args.delay)

    save(output_path, output)
    print(f"Saved {end - args.start} fit result(s) to {output_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
