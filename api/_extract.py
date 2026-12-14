"""
Data extraction for the PCT Form 1 filler.

Two complementary sources are supported (you can combine them):

  * A PCT / WO number  -> Ollama Cloud reads the PatentScope bibliographic
    HTML text supplied by the browser.
  * One or more uploaded PDFs (RO/101, IB-306, ISR, priority document). Their
    selectable text is read with pypdf as an independent backup source and their
    rendered pages are sent to the vision-capable Ollama model.

The result is the structured JSON the front-end review form edits before it is
sent to /api/generate.

Requirements baked into the prompt:
  1. Latest applicant / inventor / title from the HTML page (not RO/101).
  2. Addresses keep a comma before the country name (ISR / IB-306 style).
  3. Priority country / number / filing date from the HTML page; priority TITLE
     only for English-language priority applications.
  4. PCT number + international filing date from the HTML page.
"""

import json
import os
import re
from base64 import b64encode
from io import BytesIO
from typing import List, Optional

try:
    from _scrape import scrape_patent
except ImportError:  # when imported as a package
    from ._scrape import scrape_patent

MODEL = "deepseek-v4.1-flash:cloud"
DEFAULT_OLLAMA_API_URL = "https://ollama.com/api/chat"


def _load_dotenv():
    """Load KEY=VALUE pairs from a local .env (filler/.env) into os.environ.

    Vercel injects real environment variables, so this is a no-op there; it only
    matters for local runs where the key lives in .env rather than the shell.
    Existing environment variables always win.
    """
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env")
    if not os.path.isfile(path):
        return
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, val = line.split("=", 1)
                key, val = key.strip(), val.strip().strip('"').strip("'")
                os.environ.setdefault(key, val)
    except OSError:
        pass


_load_dotenv()

RESPONSE_SHAPE = """
{
  "title_of_invention": "string",
  "international_application_no": "string",        // PCT number, e.g. PCT/IB2023/062067
  "international_filing_date": "string",           // DD/MM/YYYY
  "international_publication_no": "string",         // WO number if published
  "priority_details": {
    "country": "string",                            // 2-letter or full country
    "application_number": "string",
    "filing_date": "string",                        // DD/MM/YYYY
    "applicant_name": "string",
    "title": "string",                              // ONLY for English priority apps, else ""
    "ipc": "string"
  },
  "applicants": [
    { "name": "string", "nationality": "string", "country_of_residence": "string", "address": "string" }
  ],
  "category_of_applicant": "string",               // one of: Natural Person, Other than Natural Person, Educational Institution, Small Entity, Startup, Others
  "inventors": [
    { "name": "string", "nationality": "string", "country_of_residence": "string", "address": "string" }
  ],
  "description_pages": 0,
  "claims_pages_listed": 0,
  "abstract_pages_listed": 0,
  "drawings_pages_listed": 0
}
"""

PROMPT = """You are a meticulous patent paralegal extracting bibliographic data to
fill an Indian Patent Office FORM 1 for the PCT national-phase entry of an
international (PCT) application.

Extract the data and return ONLY a single JSON object matching this exact shape
(no markdown, no commentary):
""" + RESPONSE_SHAPE + """

Rules — follow precisely:
1. Use the LATEST recorded applicant(s), inventor(s) and title of invention as
   shown on the WIPO PatentScope bibliographic (HTML) page. If a published
   pamphlet / IB-306 differs from RO/101, prefer the published bibliographic
   data. Names of applicants and inventors must reflect the most recent record.
2. ADDRESSES: always keep a comma immediately before the country name, e.g.
   "12 Main Street, Tokyo 100-0001, Japan". Use the address exactly as it
   appears on the ISR or, if the application is published, the IB-306 / front
   page. Combine "First LAST" name order for inventors.
3. PRIORITY: provide the priority country, application number and filing date
   from the bibliographic page. Provide the priority application TITLE ONLY when
   the priority application was filed in English (e.g. US, GB, AU, CA, IN, NZ,
   SG). For non-English priority applications leave "title" as "".
4. PCT number and international filing date come from the bibliographic page.
5. category_of_applicant: Choose exactly one of "Natural Person", "Other than
   Natural Person", "Educational Institution", "Small Entity", "Startup", or
   "Others". Choose "Educational Institution" only when the source identifies
   it as one. Choose "Small Entity" or "Startup" only when that status is in
   the source. Otherwise use "Other than Natural Person" for a company or other
   organisation and "Natural Person" for individual applicants.
6. For page counts, use the number of sheets/pages of description, claims,
   abstract and drawings if present in the documents; use 0 if unknown.
7. If a value is unknown, use "" (or 0 for integers). Never invent data.
8. When uploaded PDF page images are provided, inspect them visually. They are
   especially important for scanned RO/101 forms, tick boxes, tables, addresses
   and any text pypdf could not recover. Selectable PDF text is an independent
   backup source; reconcile conflicts against the visible page and the latest
   PatentScope bibliographic text.
"""


def _api_key():
    # Hosts can preserve a pasted line ending in a secret value. It is invalid
    # in an HTTP header, so normalise surrounding whitespace at the boundary.
    return (os.environ.get("OLLAMA_API_KEY") or "").strip() or None


def _request_headers():
    api_key = _api_key()
    if not api_key:
        raise RuntimeError(
            "OLLAMA_API_KEY environment variable is not set. "
            "Add it in your Vercel project settings (or a local .env)."
        )
    return {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}


def _strip_json(text: str) -> dict:
    text = text.strip()
    # Remove ```json ... ``` fences if present.
    text = re.sub(r"^```(?:json)?", "", text).strip()
    text = re.sub(r"```$", "", text).strip()
    # Grab the outermost JSON object.
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end != -1:
        text = text[start : end + 1]
    return json.loads(text)


def extract_patent_data(pct_number: str = "", pdfs: list = None, biblio_text: str = "") -> dict:
    """Extract bibliographic data for the review form.

    Sources, in order of preference:
      1. PatentScope rendered text (`biblio_text`, scraped by the browser) — the
         authoritative "latest data". When present it is the Ollama source and
         the Google Patents fallback is skipped.
      2. Google Patents structured scrape — only as a key-free fallback when no
         PatentScope text was supplied (it resolves WO/publication numbers).
      3. Ollama fills the gaps (addresses, nationality, priority, page counts)
         from the PatentScope text and/or any attached PDFs.

    Never fatal on a missing key. Returns the structured dict (always) with a
    "_meta.notes" list describing what happened.
    """
    pdfs = pdfs or []
    notes = []
    pdf_context = _prepare_pdf_context(pdfs)
    notes.extend(_pdf_notes(pdf_context))

    scraped = {}
    if biblio_text:
        notes.append("Using PatentScope-rendered bibliographic text as the source.")
    elif pct_number:
        # Fallback only — Google Patents may lag the live PatentScope record.
        scraped, snote = scrape_patent(pct_number)
        notes.append("PatentScope text unavailable; " + snote)

    model_data = {}
    if _api_key():
        if pct_number or pdfs or biblio_text:
            try:
                model_data = _ollama_extract(
                    pct_number,
                    biblio_text,
                    pdf_text=pdf_context["text"],
                    pdf_images=pdf_context["images"],
                )
                notes.append("Ollama Cloud extraction succeeded.")
            except Exception as e:  # noqa: BLE001
                # A text-only retry keeps selectable PDF text useful even if a
                # model deployment temporarily refuses image input.
                if pdf_context["images"] and (pdf_context["text"] or biblio_text):
                    try:
                        model_data = _ollama_extract(
                            pct_number,
                            biblio_text,
                            pdf_text=pdf_context["text"],
                            pdf_images=[],
                        )
                        notes.append(
                            "Ollama Cloud vision request failed; pypdf text backup extraction succeeded."
                        )
                    except Exception as text_error:  # noqa: BLE001
                        notes.append(
                            "Ollama Cloud extraction failed "
                            f"({text_error.__class__.__name__}: {text_error})."
                        )
                else:
                    notes.append(f"Ollama Cloud extraction failed ({e.__class__.__name__}: {e}).")
    else:
        notes.append(
            "OLLAMA_API_KEY not set - used scraping only. "
            "Add it (Vercel env var or local .env) to auto-fill the remaining "
            "fields; otherwise complete them manually below."
        )

    data = _post_process(_merge(scraped, model_data))

    # If nothing meaningful came back, say so clearly (an empty form otherwise
    # looks like a silent failure). The usual cause: a PCT/application number was
    # entered (Google Patents only resolves WO/publication numbers) and no
    # supplied source contained bibliographic data.
    if not data.get("title_of_invention") and not data.get("applicants"):
        notes.append(
            "No bibliographic data found. Tip: enter the WO PUBLICATION number "
            "(e.g. WO2024116111) — those resolve reliably — or attach the RO/101 / "
            "ISR PDF, then review/fill the form manually."
        )

    data["_meta"] = {
        "notes": notes,
        "scraped": bool(scraped),
        "ollama": bool(model_data),
        "documents": pdf_context["documents"],
        "vision_pages": len(pdf_context["images"]),
    }
    return data


def _pdf_parts(pdf: tuple, index: int) -> tuple[str, bytes, str]:
    """Return mime, bytes and a safe display name from old/new upload tuples."""
    mime = pdf[0] if len(pdf) > 0 else "application/pdf"
    raw = pdf[1] if len(pdf) > 1 else b""
    name = pdf[2] if len(pdf) > 2 and pdf[2] else f"Uploaded PDF {index}"
    if not isinstance(raw, bytes):
        raw = bytes(raw)
    return str(mime), raw, str(name)


def _bounded_env_int(name: str, default: int, minimum: int, maximum: int) -> int:
    try:
        value = int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, value))


def _prepare_pdf_context(pdfs: list) -> dict:
    """Build independent pypdf-text and rendered-page inputs for Ollama.

    The text path deliberately remains active even when vision works: it makes
    ordinary digital PDFs cheaper/easier to parse and is a usable fallback when
    image input is unavailable. Rendering is capped to bound request size; the
    cap can be increased on Render with OLLAMA_VISION_MAX_PAGES.
    """
    context = {"text": "", "images": [], "documents": []}
    if not pdfs:
        return context

    try:
        from pypdf import PdfReader
    except ImportError:
        PdfReader = None

    text_chunks = []
    for index, pdf in enumerate(pdfs, start=1):
        mime, raw, name = _pdf_parts(pdf, index)
        record = {
            "name": name,
            "mime": mime,
            "bytes": len(raw),
            "pypdf_pages": 0,
            "pypdf_characters": 0,
            "pypdf_status": "unavailable" if PdfReader is None else "not_read",
            "vision_pages_rendered": 0,
            "vision_status": "not_rendered",
        }
        context["documents"].append(record)
        if PdfReader is None:
            continue
        try:
            reader = PdfReader(BytesIO(raw))
            if reader.is_encrypted:
                reader.decrypt("")
            record["pypdf_pages"] = len(reader.pages)
            text = "\n".join(page.extract_text() or "" for page in reader.pages).strip()
            record["pypdf_characters"] = len(text)
            record["pypdf_status"] = "text_extracted" if text else "no_selectable_text"
            if text:
                text_chunks.append(f"--- {name} ---\n{text}")
        except Exception as e:  # noqa: BLE001
            record["pypdf_status"] = f"failed: {e.__class__.__name__}"

    context["text"] = "\n\n".join(text_chunks)

    try:
        # PyMuPDF's current import is `pymupdf`; older compatible releases use
        # `fitz`, so retain that import as a deployment compatibility fallback.
        try:
            import pymupdf
        except ImportError:  # pragma: no cover - depends on PyMuPDF version
            import fitz as pymupdf
    except ImportError:
        for record in context["documents"]:
            record["vision_status"] = "unavailable (PyMuPDF is not installed)"
        return context

    max_pages = _bounded_env_int("OLLAMA_VISION_MAX_PAGES", 12, 1, 40)
    dpi = _bounded_env_int("OLLAMA_VISION_DPI", 200, 100, 300)
    scale = dpi / 72
    for index, pdf in enumerate(pdfs, start=1):
        if len(context["images"]) >= max_pages:
            context["documents"][index - 1]["vision_status"] = "skipped (page limit reached)"
            continue
        _, raw, _ = _pdf_parts(pdf, index)
        record = context["documents"][index - 1]
        try:
            document = pymupdf.open(stream=raw, filetype="pdf")
            page_count = len(document)
            pages_to_render = min(page_count, max_pages - len(context["images"]))
            for page_number in range(pages_to_render):
                pixmap = document[page_number].get_pixmap(
                    matrix=pymupdf.Matrix(scale, scale), alpha=False
                )
                try:
                    image = pixmap.tobytes("jpeg", jpg_quality=82)
                except TypeError:  # compatibility with older PyMuPDF releases
                    image = pixmap.tobytes("jpeg")
                context["images"].append(b64encode(image).decode("ascii"))
                record["vision_pages_rendered"] += 1
            document.close()
            if pages_to_render < page_count:
                record["vision_status"] = f"partial ({pages_to_render} of {page_count} pages; limit reached)"
            elif page_count:
                record["vision_status"] = "rendered"
            else:
                record["vision_status"] = "no_pages"
        except Exception as e:  # noqa: BLE001
            record["vision_status"] = f"failed: {e.__class__.__name__}"
    return context


def _pdf_notes(context: dict) -> list[str]:
    """Make the source/fallback state transparent to the review screen."""
    notes = []
    for doc in context["documents"]:
        text = doc["pypdf_characters"]
        rendered = doc["vision_pages_rendered"]
        notes.append(
            f"{doc['name']}: pypdf read {text:,} selectable character(s) from "
            f"{doc['pypdf_pages']} page(s); vision {doc['vision_status']} "
            f"({rendered} page image(s))."
        )
    return notes


def _ollama_extract(
    pct_number: str = "",
    biblio_text: str = "",
    pdf_text: str = "",
    pdf_images: Optional[List[str]] = None,
) -> dict:
    """Return the structured dict from Ollama Cloud's chat API."""
    pdf_images = pdf_images or []

    prompt = PROMPT

    if biblio_text:
        # The browser already rendered the PatentScope page, so provide it directly.
        prompt += (
            "\n\nRendered text of the WIPO PatentScope bibliographic page for "
            "this application (use this as the authoritative latest data):\n\n"
            + biblio_text[:200000]
        )
        if pct_number:
            prompt += f"\n\nThe international / publication number is: {pct_number}"
    if pdf_text:
        prompt += "\n\nSelectable text extracted by pypdf from the uploaded PDF document(s) (backup source):\n\n" + pdf_text[:200000]
    if pdf_images:
        prompt += (
            "\n\nRendered page images from the uploaded PDF document(s) are attached to this "
            "message. Inspect every image for fields and check boxes that are not present "
            "in the selectable text."
        )
    if pct_number and not biblio_text:
        prompt += (
            f"\n\nThe international application / publication number is: {pct_number}\n"
            "Use only the supplied document text and any reliable bibliographic "
            "facts present in the prompt. Never invent missing values."
        )
    import urllib.error
    import urllib.request
    message = {"role": "user", "content": prompt}
    if pdf_images:
        # Ollama's chat API accepts base64-encoded images alongside the text.
        message["images"] = pdf_images
    payload = json.dumps({"model": os.environ.get("OLLAMA_MODEL", MODEL), "messages": [message], "stream": False, "options": {"temperature": 0}}).encode("utf-8")
    api_url = os.environ.get("OLLAMA_API_URL", DEFAULT_OLLAMA_API_URL)
    request = urllib.request.Request(api_url, data=payload, headers=_request_headers(), method="POST")
    try:
        timeout = _bounded_env_int("OLLAMA_REQUEST_TIMEOUT_SECONDS", 90, 20, 180)
        with urllib.request.urlopen(request, timeout=timeout) as response:
            response_data = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", errors="replace")[:1000]
        raise RuntimeError(f"Ollama Cloud returned HTTP {e.code}: {detail}") from e
    text = ((response_data.get("message") or {}).get("content") or "")
    if not text or not text.strip():
        raise RuntimeError("Ollama Cloud returned no text.")
    data = _strip_json(text)
    return _post_process(data)


def _name_key(name: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", (name or "").upper())


def _merge_people(base: list, extra: list) -> list:
    """Enrich scraped people from matching model results, then append extras."""
    base = [dict(p) for p in (base or [])]
    extra = list(extra or [])
    if not base:
        return extra
    by_key = {_name_key(p.get("name", "")): p for p in base if p.get("name")}
    used = set()
    for ep in extra:
        k = _name_key(ep.get("name", ""))
        target = by_key.get(k)
        if target:
            used.add(k)
            for field in ("nationality", "country_of_residence", "address"):
                if not target.get(field) and ep.get(field):
                    target[field] = ep[field]
    for ep in extra:
        if _name_key(ep.get("name", "")) not in by_key:
            base.append(ep)
    return base


def _merge(scraped: dict, enrichment: dict) -> dict:
    """Scraped data is the base; model data fills only missing values."""
    if not enrichment:
        return dict(scraped or {})
    if not scraped:
        return dict(enrichment)

    out = dict(scraped)
    scalar_fields = (
        "title_of_invention", "international_application_no",
        "international_filing_date", "international_publication_no",
        "publication_date", "category_of_applicant", "abstract_text",
    )
    for f in scalar_fields:
        if not out.get(f) and enrichment.get(f):
            out[f] = enrichment[f]

    # Priority details: per-key fill-if-empty.
    sp = dict(scraped.get("priority_details") or {})
    gp = enrichment.get("priority_details") or {}
    for k, v in gp.items():
        if not sp.get(k) and v:
            sp[k] = v
    out["priority_details"] = sp

    out["applicants"] = _merge_people(scraped.get("applicants"), enrichment.get("applicants"))
    out["inventors"] = _merge_people(scraped.get("inventors"), enrichment.get("inventors"))

    # Page counts: scraping cannot read sheet counts, so use the model's.
    for k in ("description_pages", "claims_pages_listed",
              "abstract_pages_listed", "drawings_pages_listed"):
        if not out.get(k) and enrichment.get(k):
            out[k] = enrichment[k]
    return out


def _post_process(data: dict) -> dict:
    """Light normalisation so the front-end always gets a complete shape."""
    data.setdefault("title_of_invention", "")
    data.setdefault("international_application_no", "")
    data.setdefault("international_filing_date", "")
    data.setdefault("category_of_applicant", "")
    data.setdefault("applicants", [])
    data.setdefault("inventors", [])
    pr = data.setdefault("priority_details", {})
    for k in ("country", "application_number", "filing_date", "applicant_name", "title", "ipc"):
        pr.setdefault(k, "")
    for k in ("description_pages", "claims_pages_listed", "abstract_pages_listed", "drawings_pages_listed"):
        try:
            data[k] = int(data.get(k) or 0)
        except (TypeError, ValueError):
            data[k] = 0
    # Convenience comma-joined applicant name.
    names = [a.get("name", "") for a in data.get("applicants", []) if a.get("name")]
    data["applicant_name"] = ", ".join(names)
    return data
