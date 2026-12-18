#!/usr/bin/env python3
"""Generate one ATS-friendly PDF resume per job listing."""

from __future__ import annotations

import argparse
import html
import json
import os
import re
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
DEFAULT_MODEL = "gemini-3.8-flash"
DEFAULT_INPUT = ROOT / "output" / "2026-12-16_comptia-remote-telecommute-wfh-confidence-31-plus.json"
DEFAULT_CV = ROOT / "MASTER_CV.json"
DEFAULT_OUTPUT_DIR = ROOT / "resumes"
LEGACY_DOMAIN_RE = re.compile(
    r"(?i)(?:https?://)?(?:www\.)?instaconverto\.com(?:/[^\s<]*)?"
)
LEGACY_DOMAIN_NOTICE = "InstaConverto.com is no longer under our control."

RESUME_SCHEMA = {
    "type": "object",
    "properties": {
        "section_order": {
            "type": "array",
            "items": {
                "type": "string",
                "enum": [
                    "skills",
                    "certifications",
                    "education",
                    "experience",
                    "projects",
                    "languages",
                    "awards",
                ],
            },
        },
        "analysis": {
            "type": "object",
            "properties": {
                "experience_gap_detected": {"type": "boolean"},
                "gap_strategy": {"type": "string"},
                "matched_keywords": {"type": "array", "items": {"type": "string"}},
                "missing_required_keywords": {"type": "array", "items": {"type": "string"}},
                "omitted_roles": {"type": "array", "items": {"type": "string"}},
            },
            "required": [
                "experience_gap_detected",
                "gap_strategy",
                "matched_keywords",
                "missing_required_keywords",
                "omitted_roles",
            ],
            "additionalProperties": False,
        },
        "headline": {"type": "string"},
        "summary": {"type": "string"},
        "skills": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "category": {"type": "string"},
                    "items": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["category", "items"],
                "additionalProperties": False,
            },
        },
        "experience": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "employer": {"type": "string"},
                    "title": {"type": "string"},
                    "dates": {"type": "string"},
                    "bullets": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["employer", "title", "dates", "bullets"],
                "additionalProperties": False,
            },
        },
        "projects": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "role": {"type": "string"},
                    "bullets": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["name", "role", "bullets"],
                "additionalProperties": False,
            },
        },
        "education": {"type": "array", "items": {"type": "string"}},
        "certifications": {"type": "array", "items": {"type": "string"}},
        "languages": {"type": "array", "items": {"type": "string"}},
        "awards": {"type": "array", "items": {"type": "string"}},
    },
    "required": [
        "section_order",
        "analysis",
        "headline",
        "summary",
        "skills",
        "experience",
        "projects",
        "education",
        "certifications",
        "languages",
        "awards",
    ],
    "additionalProperties": False,
}


def json_block(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2)


def resume_prompt(cv: dict[str, Any], listing: dict[str, Any], max_words: int) -> str:
    company = (listing.get("company") or {}).get("display_name", "")
    title = listing.get("title", "")
    target_min = int(max_words * 0.85)
    target_max = int(max_words * 0.95)
    return f"""Create a one-page, ATS-friendly resume for this specific job listing.

Return JSON only using the supplied schema. Stay below {max_words} words excluding the
contact header; target approximately {target_min}-{target_max} words. Use a single-column
structure with concise bullets. First analyze the job requirements and the CV, then select
and rewrite the strongest relevant qualifications. Save the analysis in the analysis object
so it can be reviewed outside the PDF. Explicitly align truthful CV evidence with the job's
researched requirements and skills. Use the job's language and keywords naturally where the
CV supports them.

Hard constraints:
- Never invent employers, dates, degrees, certifications, clearance, tools, metrics, or duties.
- Do not copy a job requirement into the resume as if the candidate possesses it.
- Do not include a street address or an objective statement.
- Prefer 3-5 relevant experience entries, 1-3 relevant projects, and a focused skills list.
- Group skills into concise categories such as Endpoint & MDM, Networking, Scripting & Databases, or Cloud & Infrastructure.
- Keep bullets achievement- and evidence-oriented, concise, and readable in a 10pt PDF.
- The contact header will be rendered from the master CV separately.
- If the listing asks for more years of experience than the CV supports, do not emphasize the
  deficit or state raw years in the summary. Lead with technical scope, certifications,
  hands-on labs, independent systems administration, and end-to-end production ownership.
- Elevate relevant hands-on labs, independent systems administration, and production projects.
  Aggressively condense or omit non-technical roles unless they provide direct transferable value.
- Include languages or awards only when they strengthen this application; otherwise return empty arrays.
- Treat InstaConverto.com as a former project only. Never create a hyperlink or URL for it. If it
  is mentioned, include this exact notice: "InstaConverto.com is no longer under our control."
- Return section_order using these section names: skills, certifications, education, experience,
  projects, languages, awards. For IT operations, systems administration, endpoint, helpdesk,
  infrastructure, cybersecurity, or federal roles, place certifications and education before
  experience. Keep languages and awards at the end. For software/data roles, place experience
  and projects according to their relevance, while still keeping languages and awards last.

Target listing: {title} at {company}

MASTER CV:
{json_block(cv)}

LISTING INCLUDING WEB RESEARCH:
{json_block(listing)}
"""


def compact_prompt(
    cv: dict[str, Any], listing: dict[str, Any], draft: dict[str, Any], max_words: int
) -> str:
    return f"""Condense this tailored resume to fit a one-page ATS-friendly resume.

Return JSON only using the supplied schema. The result must be no more than {max_words}
words excluding the contact header, while preserving the strongest evidence for the target
listing. Remove weaker or redundant bullets and unrelated material. Do not invent or alter
facts, employers, dates, credentials, tools, metrics, or duties. Keep job-specific keywords
only where supported by the master CV and listing requirements.

MASTER CV:
{json_block(cv)}

JOB LISTING:
{json_block(listing)}

CURRENT RESUME DRAFT:
{json_block(draft)}

Preserve or recompute section_order using the same section names and role-specific ordering
rules. Keep languages and awards last, and keep certifications and education before experience
for IT operations, systems administration, endpoint, helpdesk, infrastructure, cybersecurity,
or federal roles.
"""


def call_structured(
    prompt: str, schema: dict[str, Any], api_key: str, model: str
) -> dict[str, Any]:
    body = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.2,
            "responseMimeType": "application/json",
            "responseJsonSchema": schema,
        },
    }
    return parse_json_text(
        response_text(request_json(GEMINI_ENDPOINT.format(model=model), api_key, body))
    )


def generate_resume(
    cv: dict[str, Any],
    listing: dict[str, Any],
    api_key: str,
    model: str,
    max_words: int,
) -> dict[str, Any]:
    value = call_structured(
        resume_prompt(cv, listing, max_words), RESUME_SCHEMA, api_key, model
    )
    if word_count(value) > max_words:
        compacted = call_structured(
            compact_prompt(cv, listing, value, max_words), RESUME_SCHEMA, api_key, model
        )
        return compacted
    return value


def esc(value: Any) -> str:
    text = str(value or "")
    if LEGACY_DOMAIN_RE.search(text):
        text = LEGACY_DOMAIN_RE.sub("InstaConverto.com", text)
        if LEGACY_DOMAIN_NOTICE.casefold() not in text.casefold():
            text = f"{text} {LEGACY_DOMAIN_NOTICE}"
    return html.escape(text, quote=True)


def safe_profile_url(value: Any) -> str:
    url = str(value or "")
    if LEGACY_DOMAIN_RE.search(url):
        return ""
    return html.escape(url, quote=True)


def list_items(items: Any) -> str:
    values = items if isinstance(items, list) else []
    return "".join(f"<li>{esc(item)}</li>" for item in values if str(item).strip())


def resume_html(
    cv: dict[str, Any],
    listing: dict[str, Any],
    resume: dict[str, Any],
    debug_footer: bool = False,
    compact: bool = False,
) -> str:
    basics = cv.get("basics") or {}
    location = basics.get("location") or {}
    city_state = ", ".join(
        str(value).strip()
        for value in (location.get("city", ""), location.get("region", ""))
        if str(value).strip()
    )
    profiles = basics.get("profiles") or []
    links = " | ".join(
        f'<a href="{safe_profile_url(profile.get("url"))}">{esc(profile.get("network"))}</a>'
        for profile in profiles
        if profile.get("url") and safe_profile_url(profile.get("url"))
    )
    contact = " | ".join(
        value for value in (city_state, basics.get("email"), basics.get("phone"), links) if value
    )
    experience = resume.get("experience") or []
    experience_html = "".join(
        f"""<div class="entry">
          <div class="entry-head"><strong>{esc(item.get('title'))}</strong><span>{esc(item.get('dates'))}</span></div>
          <div class="employer">{esc(item.get('employer'))}</div>
          <ul>{list_items(item.get('bullets'))}</ul>
        </div>"""
        for item in experience
    )
    projects = resume.get("projects") or []
    projects_html = "".join(
        f"""<div class="entry">
          <div class="entry-head"><strong>{esc(item.get('name'))}</strong><span>{esc(item.get('role'))}</span></div>
          <ul>{list_items(item.get('bullets'))}</ul>
        </div>"""
        for item in projects
    )
    education = list_items(resume.get("education"))
    certifications = list_items(resume.get("certifications"))
    skills_html = "".join(
        f'<div class="skill-group"><strong>{esc(group.get("category"))}:</strong> '
        f'{esc(" | ".join(str(item) for item in (group.get("items") or []) if str(item).strip()))}</div>'
        for group in (resume.get("skills") or [])
        if isinstance(group, dict) and group.get("category")
    )
    languages = list_items(resume.get("languages"))
    awards = list_items(resume.get("awards"))
    section_html = {
        "skills": (
            '<h2>Core Skills</h2><div class="skills">' + skills_html + '</div>'
            if skills_html
            else ""
        ),
        "certifications": (
            '<h2>Certifications</h2><ul>' + certifications + '</ul>'
            if certifications
            else ""
        ),
        "education": (
            '<h2>Education</h2><ul>' + education + '</ul>' if education else ""
        ),
        "experience": (
            '<h2>Professional Experience</h2>' + experience_html
            if experience_html
            else ""
        ),
        "projects": (
            '<h2>Selected Projects</h2>' + projects_html if projects_html else ""
        ),
        # Compact rendering drops these optional sections to protect the one-page layout.
        "languages": (
            '<h2>Languages</h2><ul>' + languages + '</ul>'
            if languages and not compact
            else ""
        ),
        "awards": (
            '<h2>Awards</h2><ul>' + awards + '</ul>'
            if awards and not compact
            else ""
        ),
    }
    default_order = [
        "skills",
        "experience",
        "projects",
        "education",
        "certifications",
        "languages",
        "awards",
    ]
    requested_order = resume.get("section_order")
    if not isinstance(requested_order, list):
        requested_order = default_order
    section_order: list[str] = []
    for name in requested_order:
        if name in section_html and name not in section_order:
            section_order.append(name)
    section_order.extend(name for name in default_order if name not in section_order)
    ordered_sections_html = "".join(section_html[name] for name in section_order)
    target = f"{(listing.get('title') or '')} — {(listing.get('company') or {}).get('display_name', '')}"
    debug_footer_html = f'<div class="target">Targeted for: {esc(target)}</div>' if debug_footer else ""
    body_font_size = "9.5pt" if compact else "10pt"
    body_line_height = "1.02" if compact else "1.14"
    heading_margin = "4pt 0 2pt" if compact else "8pt 0 4pt"
    entry_margin = "0 0 2pt" if compact else "0 0 5pt"
    list_item_margin = "0" if compact else "0 0 1.5pt"
    heading_size = "9.8pt" if compact else "10.5pt"
    name_size = "16.5pt" if compact else "18pt"
    headline_size = "9.8pt" if compact else "10.5pt"
    contact_margin = "4pt" if compact else "7pt"
    return f"""<!doctype html>
<html><head><meta charset="utf-8"><style>
@page {{ size: Letter; margin: 0.65in; }}
* {{ box-sizing: border-box; }}
body {{ font-family: Arial, Calibri, sans-serif; color: #171717; font-size: {body_font_size}; line-height: {body_line_height}; margin: 0; }}
h1 {{ font-size: {name_size}; margin: 0 0 2pt; letter-spacing: .2pt; }}
h2 {{ font-size: {heading_size}; text-transform: uppercase; letter-spacing: .65pt; border-bottom: 1px solid #444; margin: {heading_margin}; padding-bottom: 2pt; }}
.headline {{ font-size: {headline_size}; font-weight: bold; margin-bottom: 2pt; }}
.contact {{ font-size: 8.8pt; margin-bottom: {contact_margin}; }}
a {{ color: #171717; text-decoration: none; }}
.contact a {{ color: #0000EE; text-decoration: underline; }}
.summary {{ margin: 0; text-align: left; }}
.entry {{ margin: {entry_margin}; }}
.entry-head {{ display: flex; justify-content: space-between; gap: 10pt; }}
.entry-head span {{ white-space: nowrap; }}
.employer {{ font-style: italic; margin-top: 1pt; }}
ul {{ margin: 1pt 0 0 12pt; padding: 0; }}
li {{ margin: {list_item_margin}; }}
.skills {{ margin: 0; }}
.skill-group {{ margin: 0 0 1pt; }}
.target {{ color: #555; font-size: 8.5pt; margin-top: 5pt; }}
</style></head><body>
<h1>{esc(basics.get('name'))}</h1>
<div class="headline">{esc(resume.get('headline'))}</div>
<div class="contact">{contact}</div>
<h2>Professional Summary</h2>
<p class="summary">{esc(resume.get('summary'))}</p>
{ordered_sections_html}
{debug_footer_html}
</body></html>"""


def safe_component(value: str) -> str:
    value = re.sub(r"[^A-Za-z0-9]+", "_", value.strip())
    return value.strip("_") or "candidate"


def word_count(resume: dict[str, Any]) -> int:
    text: list[str] = [str(resume.get("headline", "")), str(resume.get("summary", ""))]
    for group in resume.get("skills", []):
        if isinstance(group, dict):
            text.append(str(group.get("category", "")))
            text.extend(str(item) for item in group.get("items", []))
    for section in ("experience", "projects"):
        for item in resume.get(section, []):
            text.extend(str(value) for value in item.values() if not isinstance(value, list))
            for bullet in item.get("bullets", []):
                text.append(str(bullet))
    for section in ("education", "certifications", "languages", "awards"):
        text.extend(str(item) for item in resume.get(section, []))
    return len(" ".join(text).split())


MAX_CONTENT_HEIGHT = 900
PRINTABLE_WIDTH_PX = 691


def render_pdf(
    browser: Any,
    cv: dict[str, Any],
    listing: dict[str, Any],
    resume: dict[str, Any],
    path: Path,
    debug_footer: bool = False,
    compact: bool = False,
) -> int:
    page = browser.new_page()
    try:
        page.set_viewport_size({"width": PRINTABLE_WIDTH_PX, "height": 1056})
        page.emulate_media(media="print")
        page.set_content(
            resume_html(cv, listing, resume, debug_footer, compact), wait_until="load"
        )
        content_height = int(page.evaluate("document.body.scrollHeight"))
        page.pdf(
            path=str(path),
            format="Letter",
            print_background=True,
            margin={"top": "0", "right": "0", "bottom": "0", "left": "0"},
            prefer_css_page_size=True,
        )
        return content_height
    finally:
        page.close()


def save_manifest(path: Path, manifest: dict[str, Any]) -> None:
    path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def save_json(path: Path, payload: dict[str, Any]) -> None:
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=DEFAULT_INPUT)
    parser.add_argument("--cv", type=Path, default=DEFAULT_CV)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--model", default=os.getenv("GEMINI_MODEL", DEFAULT_MODEL))
    parser.add_argument(
        "--max-words",
        type=int,
        default=600,
        help="Maximum resume body word count excluding the contact header (default: 600).",
    )
    parser.add_argument("--candidate-name")
    parser.add_argument("--start", type=int, default=0)
    parser.add_argument("--limit", type=int)
    parser.add_argument("--delay", type=float, default=1.0)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument(
        "--render-only",
        action="store_true",
        help="Render existing per-listing JSON sidecars without calling Gemini.",
    )
    parser.add_argument(
        "--debug-footer",
        action="store_true",
        help="Include the target listing footer in PDFs for debugging only.",
    )
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    load_dotenv(ROOT / ".env")
    api_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
    input_path = args.input if args.input.is_absolute() else ROOT / args.input
    cv_path = args.cv if args.cv.is_absolute() else ROOT / args.cv
    output_dir = args.output_dir if args.output_dir.is_absolute() else ROOT / args.output_dir
    source = json.loads(input_path.read_text(encoding="utf-8"))
    cv = json.loads(cv_path.read_text(encoding="utf-8"))
    listings = source.get("results") or []
    candidate_name = args.candidate_name or (cv.get("basics") or {}).get("name", "candidate")
    prefix = safe_component(candidate_name)
    end = len(listings) if args.limit is None else min(len(listings), args.start + args.limit)

    if args.dry_run:
        print(f"Input: {input_path} ({len(listings)} listings)")
        print(f"CV: {cv_path}")
        print(f"Output directory: {output_dir}")
        print(f"Model: {args.model}")
        print(f"Filename example: {prefix}_{listings[min(args.start, len(listings) - 1)].get('id', 'id')}.pdf" if listings else "Filename example: none")
        print(f"Range: {args.start}:{end}")
        print(f"Gemini key: {'configured' if api_key else 'not required for render-only' if args.render_only else 'missing'}")
        try:
            from playwright.sync_api import sync_playwright

            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                browser.close()
            print("Playwright PDF renderer: available")
        except Exception as error:
            print(f"Playwright PDF renderer: unavailable ({error})")
        return 0
    if not api_key and not args.render_only:
        parser.error("missing GEMINI_API_KEY or GOOGLE_API_KEY in .env")

    output_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = output_dir / "resume_generation_manifest.json"
    manifest: dict[str, Any] = {
        "input": str(input_path),
        "model": args.model,
        "max_words": args.max_words,
        "files": {},
    }
    if args.resume and manifest_path.is_file():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest.setdefault("files", {})

    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            for index in range(args.start, end):
                listing = listings[index]
                listing_id = str(listing.get("id", index))
                filename = f"{prefix}_{safe_component(listing_id)}.pdf"
                pdf_path = output_dir / filename
                json_path = output_dir / f"{prefix}_{safe_component(listing_id)}.json"
                pdf_ready = pdf_path.is_file() and pdf_path.stat().st_size > 0
                json_ready = json_path.is_file() and json_path.stat().st_size > 0
                if args.resume and pdf_ready and json_ready:
                    continue
                try:
                    if args.render_only or (args.resume and json_ready):
                        resume = json.loads(json_path.read_text(encoding="utf-8"))
                    else:
                        resume = generate_resume(
                            cv, listing, api_key, args.model, args.max_words
                        )
                    save_json(json_path, resume)
                    compact_layout = False
                    content_height = render_pdf(
                        browser, cv, listing, resume, pdf_path, args.debug_footer
                    )
                    if content_height > MAX_CONTENT_HEIGHT and not args.render_only:
                        resume = call_structured(
                            compact_prompt(cv, listing, resume, args.max_words),
                            RESUME_SCHEMA,
                            api_key,
                            args.model,
                        )
                        save_json(json_path, resume)
                        content_height = render_pdf(
                            browser, cv, listing, resume, pdf_path, args.debug_footer
                        )
                    if content_height > MAX_CONTENT_HEIGHT:
                        compact_layout = True
                        content_height = render_pdf(
                            browser,
                            cv,
                            listing,
                            resume,
                            pdf_path,
                            args.debug_footer,
                            compact=True,
                        )
                    manifest["files"][listing_id] = {
                        "pdf": str(pdf_path),
                        "json": str(json_path),
                        "title": listing.get("title", ""),
                        "company": (listing.get("company") or {}).get("display_name", ""),
                        "word_count": word_count(resume),
                        "content_height_px": content_height,
                        "compact_layout": compact_layout,
                        "analysis": resume.get("analysis", {}),
                    }
                except Exception as error:  # checkpoint failures per listing
                    manifest["files"][listing_id] = {"error": str(error)}
                save_manifest(manifest_path, manifest)
                print(f"Processed {index + 1}/{end}: {listing_id}", file=sys.stderr)
                if args.delay and index + 1 < end:
                    time.sleep(args.delay)
        finally:
            browser.close()
    print(f"Saved resume manifest to {manifest_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
