# TheHunt

TheHunt is a local job-search and resume-generation pipeline built around Adzuna listings, Gemini web research, job-fit scoring, and tailored PDF resumes.

## Progress so far

### Listing collection

- Adzuna API search supports keyword, title, location, salary, category, employment, sorting, pagination, and request-budget controls.
- API credentials are loaded from `.env` or the environment and are never intended to be stored in source.
- Results are saved as JSON under `output/`.
- A local work-mode classifier labels listings as `remote`, `hybrid`, `onsite`, or `unknown` from listing text.
- Onsite listings are removed unless `location.area` contains `Michigan`.

Run `python thehunt.py --dry-run` to inspect a request without spending an API call. Use `--request-budget` and `--max-pages` to control a harvest.

### Company and listing review

- `company_info.json` records company-level research, listing counts, locations, employee estimates, and source notes.
- Listing results can be reviewed by company, duplicate title, location, and listing count.
- Generated and research-heavy data directories are ignored by Git to keep personal and high-volume data local.

### Web research

`job_research.py` enriches each listing with Gemini Search grounding using the company, title, state, and the available description. It records:

- match confidence;
- an aggregated job summary;
- requirements and skills;
- remote-status determination;
- salary information when found; and
- direct URLs used as evidence.

The optional aggregate step removes listings at or below the confidence threshold and retains false-remote listings only for the requested state. It can resume from an existing checkpoint with `--resume`.

Example:

```powershell
python job_research.py --input output/input.json --output output/web-enriched.json --resume
python job_research.py --input output/web-enriched.json --aggregate-state Michigan --aggregate-output output/michigan-aggregate.json
```

### Job-fit scoring

`job_fit_research.py` scores each listing against `MASTER_CV.json` with `job_securing_confidence` from 0–100. The `--threshold` value is used as a split boundary, and processing supports `--start`, `--limit`, `--delay`, and `--resume`.

### Tailored resume PDFs

`generate_resume_pdfs.py` creates one ATS-friendly PDF and one JSON sidecar per listing. The default output directory is `resumes/`, with filenames in the form:

```text
Candidate_<adzuna_id>.pdf
Candidate_<adzuna_id>.json
```

Current resume-generation behavior:

- single-column Letter layout with approximately 0.65-inch margins and a 10-point sans-serif font;
- concise, listing-specific summaries, skills, experience, projects, education, and certifications;
- explicit `section_order` returned by the model and honored by the HTML renderer;
- certifications and education can be placed before experience for IT operations, systems, endpoint, infrastructure, cybersecurity, and federal roles;
- languages and awards remain at the end and may be omitted from compact one-page rendering;
- GitHub and LinkedIn contact links render in classic blue with underlining;
- a word-count check and one-page height check, with a compact regeneration pass when necessary;
- JSON sidecars preserve the structured resume and analysis used to create each PDF;
- `--render-only` rebuilds PDFs from existing sidecars without calling Gemini; and
- `--debug-footer` is available for development but target footers are excluded by default.

Example:

```powershell
python generate_resume_pdfs.py --input output/fit-enriched.json --resume
python generate_resume_pdfs.py --input output/fit-enriched.json --render-only
python generate_resume_pdfs.py --dry-run
```

The default model is `gemini-3.8-flash`; override it with `--model` or `GEMINI_MODEL`.

## Data and privacy

`.env`, the master CV, generated listings, web-research output, and generated resumes are ignored by Git. A repository scan of the non-ignored text files found no personal email addresses, phone numbers, street addresses, private keys, or exposed API-key values. Keep credentials and candidate data in the ignored files and verify `git status --ignored` before sharing the project.

## Validation

```powershell
python -m py_compile generate_resume_pdfs.py
python generate_resume_pdfs.py --dry-run
```
