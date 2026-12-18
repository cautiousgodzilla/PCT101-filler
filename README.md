# PCT → FORM 1 Filler

A deployable web app that reproduces the function of the original Colab
notebook: it extracts PCT bibliographic data and generates the filled Indian
Patent Office PCT national-phase forms:

| Form | Title |
|------|-------|
| **Form 1** | Application for Grant of Patent |
| **Form 2** | Complete specification cover with optional Word body |
| **Form 3** | Statement and Undertaking under Section 8 |
| **Form 5** | Declaration as to Inventorship |

Select any combination in the UI — one form downloads a `.docx`, several
download as a single `.zip`.

Unlike the notebook (which read RO/101 and ran Playwright + python-docx in
Colab), this app is built to run on Vercel serverless functions — no headless
browser is required.

## What it does

1. **Source data** — enter the international / publication number and/or attach
   PDFs (RO/101, IB-306, ISR, priority document). The app first **scrapes** as
   much bibliographic data as it can with **no API key** (see *How extraction
   works* below), then — if an `OLLAMA_API_KEY` is configured — asks Ollama Cloud
   to **fill the remaining gaps** (addresses, nationality, priority country /
   number, page counts) from the PatentScope page and/or the attached PDFs.
2. **Review & edit** — every field (title, applicants, inventors, priority, PCT
   number, page counts, claim/drawing counts) is shown in an editable form. A
   lawyer reviews and corrects before generating.
3. **Generate** — pick which forms (1 / 2 / 3 / 5) to produce; the reviewed data
   fills the bundled templates and downloads in the browser (`.docx` for one,
   `.zip` for several).

Form 3 has an explicit PCT publication selection: Published, Not published, or
Not confirmed. Missing publication details are highlighted for review. Confirmed
Published produces “Application Published”; confirmed Not published produces
“Application Filed”. Without confirmation or publication details, the PCT row
says “Publication status not confirmed”. A Not published selection that conflicts
with a WO number or publication date must be corrected before generating Form 3.

### Requirements baked in (per the PCT 101 spec)

| # | Requirement | Where it's handled |
|---|-------------|--------------------|
| 1 | Latest applicant / inventor / title from the HTML page (not RO/101) | `api/_extract.py` prompt rule 1 |
| 2 | Comma always before the country name in addresses; use ISR / IB-306 style | `normalize_address()` in `api/_form1.py` + prompt rule 2 |
| 3 | Priority country / number / filing date from HTML page; priority **title** only for English applications | `api/_extract.py` rule 3 + `ENGLISH_FILING_COUNTRIES` gate in `fill_priority_and_pct()` |
| 4 | PCT no. + filing date from HTML page | Section 9 fill in `api/_form1.py` |
| 5 | Inventor names in the signature portion | `add_inventor_names_to_signature()` |

> The original template left **Section 8 (priority)** and **Section 9 (PCT)** as
> "Nil". This app now populates both.

## Project layout

```
filler/
├─ index.html            # front-end (extract → review → generate)
├─ app.js
├─ api/
│  ├─ extract.py         # POST /api/extract  (Ollama Cloud extraction)
│  ├─ generate.py        # POST /api/generate (returns the .docx)
│  ├─ _extract.py        # Ollama Cloud logic + prompt
│  └─ _forms.py          # python-docx form-filling logic (Forms 1/2/3/5)
├─ templates/
│  ├─ form_1_template.docx   # FORM templates with {placeholders}
│  ├─ form_2_template.docx
│  ├─ form_3_template.docx
│  └─ form_5_template.docx
├─ requirements.txt
├─ vercel.json
└─ local_server.py       # run everything locally without Vercel
```

## Deploy to Vercel

1. Push this `filler/` folder to a Git repo (or run `vercel` from inside it).
2. In **Project → Settings → Environment Variables**, add:
   - `OLLAMA_API_KEY` = your Ollama Cloud API key.
3. Deploy. Vercel auto-detects the static front-end and the Python functions in
   `/api`. `vercel.json` bundles the `templates/` folder with the functions.

> Never commit API keys. Set `OLLAMA_API_KEY` as an environment variable.

## Run locally

```bash
cd filler
python -m pip install -r requirements.txt
set OLLAMA_API_KEY=your_key        # Windows  (export OLLAMA_API_KEY=... on macOS/Linux)
python local_server.py
# open http://localhost:8000
```

The server reads `OLLAMA_API_KEY` from the shell **or** from a local `filler/.env`
file automatically (existing env vars win). `/api/generate` works without any key
(it only needs the reviewed data), so you can fill the form manually and download
a FORM 1 even offline.

## Uploads and local testing

For English scans, place [eng.traineddata](https://github.com/tesseract-ocr/tessdata_fast/blob/main/eng.traineddata)
in `.tessdata/` or set `TESSDATA_PREFIX` to its directory. The Docker build installs
English OCR data. With an Ollama key, the server sends each page image separately
to DeepSeek with selectable text from that page. Before merging pages, it
checks RO/101 roles against labelled rows, using local OCR for scans even
when vision succeeds. Incomplete role rows trigger a review warning.
PDF uploads allow up to 12 seconds per vision call within a shared 45-second
cloud budget. The app stops starting OCR after 55 seconds. These limits
leave room for fallback on small scans, though a running OCR job can overrun.
Unparsed fallback text may also be sent to the model. Without a key, the local
English ePCT parser reads labelled RO/101 rows using selectable text or OCR.
The default 12-page budget spans all uploads. Later pages contribute selectable
text only. Review page-level notes and compare fields with the source preview.
Run `python -m unittest discover -s tests -v` for offline tests.

Select Form 2 and optionally attach a Word .docx body without a cover (15 MiB
maximum before base64 encoding, subject to lower hosting limits). It is sent
only to the generation endpoint. The server uses the uploaded package, replaces
headers and footers, and adds the cover ahead of the body. Use a clean copy
without comments, revisions or confidential metadata. Review pagination, wide
tables and drawings before filing. Line numbering starts enabled and recognises
standalone English abstract, drawings, description and claims headings.
Form 2 uses black text, bold section headings and bold capitals for the title
and abstract. Prose paragraphs are labelled [0001], [0002] and so on, including
the abstract. Claims and Word lists keep their own numbering. Use Word's Title
and Heading styles for custom headings. Check existing paragraph references
after renumbering.

## How extraction works

`/api/extract` never hard-fails on a missing/broken key. It runs in two layers:

1. **Key-free scrape (`api/_scrape.py`).** Given a WO / publication number it
   pulls the bibliographic record from **Google Patents**, which serves the same
   WIPO/PCT data fully server-rendered in machine-readable `<meta>` (Dublin Core
   / `citation_*`) tags and microdata. From this it reliably gets: title,
   abstract, inventors, applicant/assignee, international application number
   (e.g. `PCT/IB2023/062067`), publication number, international filing date,
   publication date and priority date — **with no API key**.
2. **Ollama Cloud fills the gaps (`api/_extract.py`).** If `OLLAMA_API_KEY` is set,
   Ollama reads the browser-supplied PatentScope text and text extracted from PDFs,
   then supplies what the
   scrape can't: addresses, nationality / residence, priority country & number,
   priority title and page/sheet counts. The two are merged with **scraped data
   as the base — the model only fills empty fields** (and enriches each
   inventor/applicant by name).

If no key is set or Ollama fails, available local RO/101 and public record
fields are returned. Empty results leave the review form unchanged.

### Why not scrape PatentScope directly?

`patentscope.wipo.int/search/en/detail.jsf?docId=WO…` returns only a
PrimeFaces/JSF **shell** (site chrome + a ViewState). The actual bibliographic
record is injected afterwards by a session-bound AJAX partial render, so a plain
server-side `GET` sees no title/applicant/inventor data — replaying that AJAX
needs the live `jsessionid` + ViewState and is brittle, and a headless browser
isn't available on Vercel serverless. Google Patents exposes the same record
server-rendered, which is why it's used as the key-free source.

## Notes & limitations

- The scrape covers the **core biblio**; addresses, nationality, priority
  country/number and page counts generally still need the Ollama step or manual
  entry. The review step exists precisely so a human verifies/corrects the data —
  and attaching the RO/101 / IB-306 / ISR PDFs gives the most reliable result.
- Google Patents may briefly rate-limit (HTTP 503) bursts of automated requests;
  the scraper retries with back-off. Human-paced use is fine.
- Forms **1, 2, 3 and 5** are implemented. Form 3's body-paragraph placeholders
  (application number / date) — which the original notebook left unfilled — are
  now populated.
- Form 3/5 `{application_number}` is the Indian national-phase number. It is
  usually not allotted at filing, so it defaults to blank (editable); `{date}` /
  `{filing_date}` default to the date the forms are signed (today).
- Extraction is AI-assisted and is not guaranteed 100% accurate; always review.

### Extraction time budgets

Local PDF preparation and OCR have their own `OCR_TOTAL_TIMEOUT_SECONDS`
budget (90 seconds by default). It is checked between pages, so a native OCR
call already running can finish past that limit. The independent
`OLLAMA_TOTAL_TIMEOUT_SECONDS` cloud budget (120 seconds by default) starts
after all attached PDFs have been prepared. Cloud requests use
`OLLAMA_REQUEST_TIMEOUT_SECONDS` (35 seconds by default), bounded by the
remaining cloud budget. Part of the cloud budget is reserved for supporting
text and English rendering. Uploads no longer have an additional 12-second
page limit or a shared 55-second OCR/cloud cap. Larger scans can therefore
take several minutes. The extraction notes report preparation time and the
number of vision requests that returned usable responses.
