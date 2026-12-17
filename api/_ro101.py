"""Offline reading of English ePCT request sheets. Never infer citizenship."""
import os
import re
from pathlib import Path


def ocr_page(page):
    import pymupdf
    from PIL import Image

    local = Path(__file__).resolve().parents[1] / ".tessdata"
    tessdata = os.environ.get("TESSDATA_PREFIX") or (
        str(local) if (local / "eng.traineddata").is_file() else pymupdf.get_tessdata()
    )
    dpi = min(250, int(3200 * 72 / max(page.rect.width, page.rect.height)))
    if dpi < 72:
        raise ValueError("Oversized page")
    pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY)
    im = Image.frombytes("L", (pix.width, pix.height), pix.samples)
    # Erase long horizontal/vertical rules on a copy. Tesseract otherwise
    # reads narrow checklist cells as part of the surrounding border.
    for _ in range(2):
        width = im.width
        for match in re.finditer(rb"[\x00-\x99]{150,}", im.tobytes()):
            y, x = divmod(match.start(), width)
            im.paste(255, (x, y, min(width, x + len(match[0])), y + 1))
        im = im.transpose(Image.Transpose.TRANSPOSE)
    gray = pymupdf.Pixmap(pymupdf.csGRAY, *im.size, im.tobytes(), False)
    rgb = pymupdf.Pixmap(pymupdf.csRGB, gray)
    rgb.set_dpi(dpi, dpi)
    pdf = rgb.pdfocr_tobytes(language="eng", tessdata=tessdata)
    with pymupdf.open("pdf", pdf) as result:
        return re.sub(" +", " ", result[0].get_text(sort=True)).strip()


def _get(pattern, text):
    match = re.search(pattern, text, re.I | re.M)
    return match[1].strip() if match else ""


def _date(block):
    return _get(r"\((\d{2}\.\d{2}\.\d{4})\)", block).replace(".", "/")


def role_coverage(text, parsed):
    """Return 'complete' only when each visible role row has a named entry."""
    if not re.search(r"\bPCT(?: REQUEST|/RO/101)\b", text, re.I):
        return ""
    rows = re.findall(r"This person is\b", text, re.I)
    headers = re.findall(r"Applicant and/or inventor\b", text, re.I)
    roles = re.findall(r"This person is[ \t|\[\]]+(Applicant only|Inventor only|Applicant and inventor)\b",
                       text, re.I)
    first_applicant = bool(re.search(r"(?im)^.{0,10}\bApplicant\s*$", text))
    if not rows and not headers and not first_applicant:
        if re.search(r"Agent or common representative|Signature of applicant, agent|Check list +Number of sheets|FOR RECEIVING OFFICE USE ONLY|Declarations", text, re.I):
            return "no people"
        return ""
    if not roles or len(roles) != len(rows) or len(headers) + first_applicant > len(rows):
        return "partial"
    for role in ("applicant", "inventor"):
        if sum(role in r.lower() for r in roles) != len(parsed.get(role + "s", [])):
            return "partial"
    return "complete"


def parse_request(pages):
    """Read labelled rows only. Stop each person before the next box/page."""
    out = {"applicants": [], "inventors": []}
    for page in pages:
        text = re.sub(r"[ \t|\[\]]+", " ", page)
        text = "\n".join(line.strip() for line in text.splitlines() if line.strip())
        if not re.search(r"\bPCT(?: REQUEST|/RO/101)\b", text, re.I):
            continue
        out["is_ro101"] = True
        number = _get(r"International Application No\.?[ \t]+([A-Z0-9][A-Z0-9/ .-]{4,70})$", text)
        if number:
            out["international_application_no"] = number
            compact = re.fullmatch(r"([A-Z]{2})(\d{4})(\d{6})", number)
            receiving_office = _get(r"\bRO/([A-Z]{2})\b", text).upper()
            if compact and compact[1] == receiving_office:
                # Require both the labelled international field and a matching
                # receiving-office code. Never normalize a priority candidate.
                out["international_application_no"] = f"PCT/{compact[1]}{compact[2]}/{compact[3]}"
                out.setdefault("_inferred", {})["international_application_no"] = (
                    "Normalized compact international number " + number + " from the labelled PCT request field")
            out["international_filing_date"] = _date(text.split(number, 1)[1][:120])
        title = _get(r"Title of Invention\s+([\s\S]{1,800}?)\n.{0,10}Applicant$", text)
        if title:
            out["title_of_invention"] = " ".join(title.replace("-\n", "-").split())

        for block in re.split(r"(?im)^.*?This person is\s+|^.*?Agent or common representative.*$", text):
            role = _get(r"\A(Applicant only|Inventor only|Applicant and inventor)\b", block)
            if not role:
                continue
            name = _get(r"\bName(?: \(LAST, First\))? +(.+)$", block)
            if not name:
                continue
            if "(LAST, First)" in block and "," in name:
                last, first = name.split(",", 1)
                name = f"{first.strip()} {last.strip()}"
            address = _get(r"\bAddress +(.+(?:\n.+)*)", block)
            address = re.split(r"(?im)\n.*?(?:State of |Applicant and/or inventor|Agent or common|DESIGNATIONS)", address)[0]
            address = re.sub(r"^clo\s+", "c/o ", address)
            lines = address.splitlines()
            address = " ".join(lines[:-1]).rstrip(",") + ", " + lines[-1] if len(lines) > 1 else address
            person = dict(name=name, address=address,
                          nationality=_get(r"State of nationality +([A-Z]{2})$", block),
                          country_of_residence=_get(r"State of residence +([A-Z]{2})$", block))
            if "applicant" in role.lower():
                out["applicants"].append(person)
            if "inventor" in role.lower():
                out["inventors"].append(dict(person))

        priority = _get(r"Priority claim of earlier([\s\S]{1,450})", text)
        if priority and "priority_details" not in out:
            out["priority_details"] = {
                "country": _get(r"Country or Member of WTO +([A-Z]{2})$", priority),
                "application_number": _get(r"\bNumber +([A-Z0-9./-]+)$", priority),
                "filing_date": _date(priority),
            }
        checklist = _get(r"Check list +Number of sheets([\s\S]{1,650})", text)
        for label, key in (("Description", "description_pages"), ("Claims", "claims_pages_listed"),
                           ("Abstract", "abstract_pages_listed"), ("Drawings", "drawings_pages_listed")):
            count = _get(rf"\b{label} +(\d+)\b", checklist)
            if count:
                out[key] = int(count)
    if out["applicants"] and all(re.search(r"\b(?:LIMITED|LTD|INC|GMBH|LLC|AB|CORPORATION)\.?$", a["name"], re.I)
                                 for a in out["applicants"]):
        out["category_of_applicant"] = "Other than Natural Person"
        out.setdefault("_inferred", {})["category_of_applicant"] = "Applicant name"
    return out if any(v for k, v in out.items() if k != "is_ro101") else {}
