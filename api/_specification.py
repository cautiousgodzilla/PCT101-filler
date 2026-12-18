"""Build a Form 2 using the uploaded DOCX as the package, preserving body relationships."""
import base64
import re
from copy import deepcopy
from io import BytesIO
from zipfile import ZipFile

from docx import Document
from docx.enum.section import WD_ORIENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor
from docx.text.paragraph import Paragraph
from docx.text.run import Run

if __package__:
    from ._signatures import add_signature_image
else:
    from _signatures import add_signature_image


def _open_spec(encoded):
    try:
        if not isinstance(encoded, str) or not encoded or len(encoded) > 20 * 1024**2:
            raise ValueError
        stream = BytesIO(base64.b64decode(encoded, validate=True))
        with ZipFile(stream) as archive:
            entries = archive.infolist()
            if len(entries) > 2000 or sum(e.file_size for e in entries) > 80 * 1024**2:
                raise ValueError
            if any(e.filename.lower().endswith("vbaproject.bin") for e in entries):
                raise ValueError
        doc = Document(stream)
        if not doc.element.body.xpath(".//w:t[normalize-space()] | .//w:drawing | .//m:oMath"):
            raise ValueError
        return doc
    except Exception as exc:
        raise ValueError("Upload a readable, non-empty .docx specification without macros or password protection (maximum 15 MB).") from exc


def _black(props):
    # Theme tint and Word text effects can override an explicit RGB value.
    for child in list(props):
        if child.tag == qn("w:color") or child.tag.endswith("}textFill"):
            props.remove(child)
    props.get_or_add_color().val = RGBColor(0, 0, 0)


def _font(element):
    run = Run(element, None)
    run.font.name = "Times New Roman"
    run.font.size = Pt(12)
    props = element.get_or_add_rPr()
    _black(props)
    _clear_font_theme(props)
    size = props.find(qn("w:szCs"))
    if size is None:
        size = OxmlElement("w:szCs")
        props.append(size)
    size.set(qn("w:val"), "24")


def _clear_font_theme(props):
    fonts = props.rFonts
    for key in list(fonts.attrib):
        if key.lower().endswith("theme"):
            del fonts.attrib[key]
    for key in ("eastAsia", "cs"):
        fonts.set(qn("w:" + key), "Times New Roman")


_ABSTRACT = {"ABSTRACT", "ABSTRACT OF THE DISCLOSURE", "ABSTRACT OF THE INVENTION"}
_CLAIMS = {"CLAIMS", "WE CLAIM", "I CLAIM", "WHAT IS CLAIMED IS"}
_DESCRIPTION = {
    "DESCRIPTION", "FIELD", "TECHNICAL FIELD", "FIELD OF INVENTION", "FIELD OF THE INVENTION",
    "BACKGROUND", "BACKGROUND ART", "BACKGROUND OF THE INVENTION", "BACKGROUND OF INVENTION",
    "PRIOR ART", "OBJECTS OF THE INVENTION", "OBJECT OF THE INVENTION", "OBJECTS OF INVENTION",
    "SUMMARY", "SUMMARY OF INVENTION", "SUMMARY OF THE INVENTION", "STATEMENT OF INVENTION",
    "BRIEF DESCRIPTION OF DRAWINGS", "BRIEF DESCRIPTION OF THE DRAWINGS",
    "DETAILED DESCRIPTION", "DETAILED DESCRIPTION OF THE INVENTION", "DETAILED DESCRIPTION OF INVENTION",
    "DETAILED DESCRIPTION OF EMBODIMENT(S)", "NUMBERED STATEMENTS",
    "EXAMPLES", "ADVANTAGES", "INDUSTRIAL APPLICABILITY", "DISCLOSURE OF THE INVENTION",
}


def _label(para):
    return " ".join(para.text.upper().split()).rstrip(":").strip()


def _trim_abstract_gap(anchor, doc):
    """Drop only empty spacer paragraphs. Preserve breaks, figures and fields."""
    following = anchor.getnext()
    while following is not None and following.tag == qn("w:p"):
        if (_label(Paragraph(following, doc)) or
                following.xpath("./w:pPr/w:sectPr | ./w:pPr/w:pageBreakBefore | "
                                "./*[not(self::w:pPr or self::w:r)] | "
                                "./w:r/*[not(self::w:rPr or self::w:t)]")):
            break
        following.getparent().remove(following)
        following = anchor.getnext()
    return following


def _source_title(doc, cover_title):
    """Use a title already in the specification; never insert the cover title."""
    for i, p in enumerate(doc.paragraphs):
        if _label(p) in _ABSTRACT:
            for direction in (-1, 1):
                j = i + direction
                while 0 <= j < len(doc.paragraphs) and not doc.paragraphs[j].text.strip():
                    j += direction
                if 0 <= j < len(doc.paragraphs):
                    candidate = doc.paragraphs[j]
                    text = candidate.text.strip()
                    if (text and len(text) < 200 and _label(candidate) not in _DESCRIPTION | _CLAIMS
                            and (candidate.style.name.lower() == "title"
                                 or (text.isupper() and not re.match(r"^\[?\d", text))
                                 or _label(candidate) == " ".join(cover_title.upper().split()).rstrip(":"))):
                        return _label(candidate)
    return " ".join(cover_title.upper().split()).rstrip(":")


def _abstract_title_breaks(title, abstract):
    """Keep source section boundaries before ABSTRACT, never on its title."""
    for section in title._p.xpath("./w:pPr/w:sectPr"):
        boundary = OxmlElement("w:p")
        boundary.get_or_add_pPr().append(section)
        abstract._p.addprevious(boundary)
    title.paragraph_format.page_break_before = False
    for page_break in title._p.xpath(".//w:br[@w:type='page']"):
        page_break.getparent().remove(page_break)


def _prepare_sections(doc, title):
    """Leave source description and claim numbers intact. Separate only top-level claims."""
    # Some specifications begin their abstract section with the title above the label.
    # Move that title below the label before locating the end of the claims.
    for p in doc.paragraphs:
        if _label(p) not in _ABSTRACT:
            continue
        prior = p._p.getprevious()
        while prior is not None and prior.tag == qn("w:p") and not _label(Paragraph(prior, doc)):
            if prior.xpath(".//w:drawing | .//w:pict | .//w:fldChar | .//w:bookmarkStart"):
                break
            prior = prior.getprevious()
        if prior is not None and prior.tag == qn("w:p"):
            candidate = Paragraph(prior, doc)
            if title and _label(candidate) == title:
                _abstract_title_breaks(candidate, p)
                p._p.addnext(prior)
                # Empty spacer paragraphs left behind after moving the title
                # would occupy a page between a section break and the label.
                prev = p._p.getprevious()
                while (prev is not None and prev.tag == qn("w:p")
                       and not _label(Paragraph(prev, doc))
                       and not prev.xpath("./w:pPr/w:sectPr | .//w:drawing | .//w:pict | .//w:br | .//w:fldChar | .//w:bookmarkStart")):
                    prev.getparent().remove(prev)
                    prev = p._p.getprevious()
    claims = False
    previous_claim = False
    abstract = False
    for p in doc.paragraphs:
        label = _label(p)
        if not label:
            continue
        if label in _CLAIMS | _ABSTRACT:
            prev = p._p.getprevious()
            needs_break = (prev is None or prev.tag != qn("w:p") or not prev.xpath(
                "./w:pPr/w:sectPr[not(w:type) or w:type/@w:val='nextPage'] | .//w:br[@w:type='page']"))
        if label in _CLAIMS:
            claims, abstract, previous_claim = True, False, False
            p.text = "We Claim:"
            p.paragraph_format.page_break_before = needs_break
        elif label in _ABSTRACT:
            claims, abstract = False, True
            p.text = "ABSTRACT"
            p.paragraph_format.page_break_before = needs_break
            following = _trim_abstract_gap(p._p, doc)
            if title:
                if following is not None and following.tag == qn("w:p") and _label(Paragraph(following, doc)) == title:
                    _abstract_title_breaks(Paragraph(following, doc), p)
                    # One blank line between ABSTRACT and its existing title.
                    p._p.addnext(OxmlElement("w:p"))
                    _trim_abstract_gap(following, doc)
                    # The title's paragraph ending plus one blank paragraph
                    # give exactly two newline characters before the body.
                    following.addnext(OxmlElement("w:p"))
        elif label in _DESCRIPTION or label == "DRAWINGS":
            claims = abstract = False
        elif claims:
            numbered = (re.match(r"^\s*(?:claim\s+)?\d+[.)\s]", p.text, re.I)
                        or p.style.name.lower().startswith("list number")
                        or bool(p._p.xpath("./w:pPr/w:numPr[not(w:ilvl) or w:ilvl/@w:val='0']")))
            if numbered and previous_claim:
                prev = p._p.getprevious()
                if prev is not None and (prev.tag != qn("w:p") or _label(Paragraph(prev, doc))):
                    p.insert_paragraph_before()
            previous_claim = True
        elif abstract and label != title:
            # Remove patent paragraph labels only in the abstract. Keep technical text and runs.
            nodes = p._p.xpath(".//w:t")
            prefix = re.match(r"^\s*\[\s*\d{1,6}\s*\]\s*", "".join(n.text or "" for n in nodes))
            if prefix:
                remaining = prefix.end()
                for node in nodes:
                    text = node.text or ""
                    node.text = text[remaining:]
                    remaining -= len(text)
                    if remaining <= 0:
                        break
            if p.style.name.lower().startswith("list"):
                p.style = "Normal"
            for num in p._p.xpath("./w:pPr/w:numPr"):
                num.getparent().remove(num)


def _format_body(doc, title):
    title = _source_title(doc, title)
    _prepare_sections(doc, title)
    in_abstract = False
    for el in doc.element.body.iter(qn("w:p")):
        para = Paragraph(el, doc)
        fmt = para.paragraph_format
        fmt.line_spacing = 1.5
        fmt.space_before = fmt.space_after = Pt(0)
        props = el.get_or_add_pPr()
        label = _label(para)
        if label and not el.xpath("ancestor::w:tbl | ancestor::w:txbxContent"):
            if label in _ABSTRACT | _CLAIMS | _DESCRIPTION | {"DRAWINGS"}:
                in_abstract = label in _ABSTRACT
            is_title = label == title or para.style.name.lower() == "title"
            if is_title:
                # Store capitals in the text itself as well as Word's caps property.
                for node in el.xpath(".//w:t"):
                    node.text = (node.text or "").upper()
            heading = (is_title or label in _ABSTRACT | _CLAIMS | _DESCRIPTION | {"DRAWINGS"}
                       or para.style.name.lower().startswith("heading"))
            if heading:
                fmt.keep_with_next = True
            if is_title or label in _ABSTRACT:
                para.alignment = WD_ALIGN_PARAGRAPH.CENTER
                fmt.first_line_indent = fmt.left_indent = fmt.right_indent = Pt(0)
            elif in_abstract:
                para.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
            elif label in _CLAIMS:
                para.alignment = WD_ALIGN_PARAGRAPH.LEFT
            if heading or in_abstract:
                for run in el.iter(qn("w:r")):
                    font = Run(run, para).font
                    font.bold = heading
                    if is_title or in_abstract or label in _CLAIMS:
                        font.small_caps = False
                        font.all_caps = is_title or label in _ABSTRACT
                        font.underline = label in _ABSTRACT
        for name in ("beforeLines", "afterLines", "beforeAutospacing", "afterAutospacing"):
            props.spacing.attrib.pop(qn("w:" + name), None)
        for suppress in props.xpath("./w:suppressLineNumbers"):
            props.remove(suppress)
    for el in doc.element.body.iter(qn("w:r")):
        _font(el)


def _fit_tables(doc):
    # Fixed-width grids (including the supplied cover) often exceed 14 cm.
    limit = Cm(14).twips
    for table in doc.element.body.iter(qn("w:tbl")):
        widths = table.xpath("./w:tblGrid/w:gridCol/@w:w")
        total = sum(int(w) for w in widths)
        if total <= limit:
            continue
        for node in table.xpath("./w:tblGrid/w:gridCol | ./w:tr/w:tc/w:tcPr/w:tcW[@w:type='dxa'] | ./w:tblPr/w:tblW[@w:type='dxa']"):
            width = int(node.get(qn("w:w"), "0"))
            node.set(qn("w:w"), str(round(width * limit / total)))
    for shape in doc.inline_shapes:
        if shape.width > Cm(14):
            shape.height = round(shape.height * Cm(14) / shape.width)
            shape.width = Cm(14)


def _layout(doc, number_lines=True):
    settings = doc.settings.element
    for item in settings.xpath("./w:mirrorMargins | ./w:evenAndOddHeaders | ./w:gutterAtTop"):
        settings.remove(item)
    for section in doc.sections:
        props = section._sectPr
        for item in props.xpath("./w:headerReference | ./w:footerReference | ./w:pgNumType | ./w:lnNumType | ./w:titlePg | ./w:cols | ./w:docGrid"):
            props.remove(item)
        section.orientation = WD_ORIENT.PORTRAIT
        section.page_width, section.page_height = Cm(21), Cm(29.7)
        section.left_margin = section.top_margin = Cm(4)
        section.right_margin = section.bottom_margin = Cm(3)
        section.gutter = Cm(0)
        section.header_distance = section.footer_distance = Cm(1.25)
        if not number_lines:
            continue
        lines = OxmlElement("w:lnNumType")
        for attr, value in (("countBy", "5"), ("restart", "newPage"), ("start", "0")):
            lines.set(qn("w:" + attr), value)
        props.insert_element_before(lines, "w:vAlign", "w:sectPrChange")

    # Includes generated list labels, hyperlinks, line numbers and page fields.
    for name in ("Normal", "Footer", "Line Number", "Page Number", "List Number"):
        if name in doc.styles:
            style = doc.styles[name]
            style.font.name = "Times New Roman"
            style.font.size = Pt(12)
            _clear_font_theme(style.element.get_or_add_rPr())
    roots = [doc.styles.element]
    roots.extend(rel.target_part.element for rel in doc.part.rels.values()
                 if rel.reltype == RT.NUMBERING and not rel.is_external)
    for root in roots:
        for props in root.iter(qn("w:rPr")):
            _black(props)

    footer = doc.sections[0].footer.paragraphs[0]
    footer.alignment = WD_ALIGN_PARAGRAPH.CENTER
    footer.paragraph_format.right_indent = Cm(1)  # asymmetric margins
    field = OxmlElement("w:fldSimple")
    field.set(qn("w:instr"), "PAGE \\* Arabic")
    footer._p.append(field)


def _sign_claims(doc, firm):
    signature = firm.get("signing_agent_signature")
    in_claims = False
    last_claim = None
    for paragraph in doc.paragraphs:
        text = paragraph.text.strip()
        label = text.upper().rstrip(":").strip()
        if label in _CLAIMS:
            in_claims = True
        elif in_claims and label in _ABSTRACT | _DESCRIPTION | {"DRAWINGS"}:
            break
        elif in_claims and text:
            if label.startswith("SIGNATURE") and not signature:
                return
            if re.fullmatch(r"SIGNATURE[\s.:_\-]*", label):
                if paragraph._p.xpath(".//w:drawing | .//w:pict"):
                    raise ValueError("The claims already contain a signature image. Review the uploaded specification.")
                paragraph._p.getparent().remove(paragraph._p)
                break
            last_claim = paragraph
    if last_claim is None:
        if not signature:
            return
        raise ValueError("Add a Claims or We Claim heading and at least one claim to place the signature in Form 2.")
    reg = re.sub(r"^INPA-", "IN/PA-", firm.get("agent_inpa", ""), flags=re.I)
    # A source section can end on the final claim paragraph. Its properties
    # must remain after the signing block, so the signature stays with claims.
    for section in last_claim._p.xpath("./w:pPr/w:sectPr"):
        boundary = OxmlElement("w:p")
        boundary.get_or_add_pPr().append(section)
        last_claim._p.addnext(boundary)
    last_claim.paragraph_format.keep_with_next = True
    paragraph = doc.add_paragraph()
    last_claim._p.addnext(paragraph._p)
    paragraph.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    paragraph.paragraph_format.space_before = paragraph.paragraph_format.space_after = Pt(0)
    paragraph.paragraph_format.line_spacing = 1.5
    paragraph.paragraph_format.first_line_indent = paragraph.paragraph_format.left_indent = paragraph.paragraph_format.right_indent = Pt(0)
    paragraph.paragraph_format.keep_together = True
    applicant = firm.get("applicant_name")
    if applicant:
        paragraph.add_run("FOR " + applicant.upper() + "\n").bold = True
    if signature:
        add_signature_image(paragraph, signature)
        paragraph.add_run().add_break()
    name = firm["agent_name"]
    name = name.title() if name.isupper() else name
    details = paragraph.add_run(f"{name}\nRegd. Patent Agent [{reg}]")
    if firm.get("signing_date"):
        details.add_break()
        details.add_text("Dated: " + firm["signing_date"])
    details.bold = details.font.cs_bold = True
    for run in paragraph.runs:
        _font(run._r)


def format_standalone_cover(cover):
    _layout(cover, number_lines=False)
    table = cover.tables[0]._tbl
    # The standalone template has a spacer before the table that is omitted
    # when the cover is prepended to an uploaded specification.
    previous = table.getprevious()
    if previous is not None and previous.tag == qn("w:p") and not previous.xpath(
            ".//w:t | .//w:sectPr | .//w:drawing | .//w:pict"):
        previous.getparent().remove(previous)
    _format_cover_table(table, cover)


def _format_cover_table(table, doc):
    # The source document may reuse the cover's numbering ID for another list.
    for index, numbering in enumerate(table.xpath(".//w:pPr/w:numPr"), 1):
        props = numbering.getparent()
        props.remove(numbering)
        label = props.getparent().xpath(".//w:t")[0]
        label.text = f"{index}. {label.text}"
    # Leave enough space for the full NATIONALITY heading at 12 pt.
    widths = [Cm(n).twips for n in (4.6, 3.9, 5.5)]
    for col, width in zip(table.xpath("./w:tblGrid/w:gridCol"), widths):
        col.set(qn("w:w"), str(width))
    table.xpath("./w:tblPr/w:tblW")[0].set(qn("w:w"), str(sum(widths)))
    for row in table.xpath("./w:tr"):
        cells = row.xpath("./w:tc/w:tcPr/w:tcW")
        for cell, width in zip(cells, widths if len(cells) == 3 else [sum(widths)]):
            cell.set(qn("w:w"), str(width))
    for style in table.xpath("./w:tblPr/w:tblStyle"):
        style.getparent().remove(style)
    for p in table.iter(qn("w:p")):
        fmt = Paragraph(p, doc).paragraph_format
        fmt.space_before = fmt.space_after = Pt(0)
        fmt.line_spacing = 1.5
    for run in table.iter(qn("w:r")):
        _font(run)


def append_specification(cover, encoded, title="", signing_firm=None):
    doc = _open_spec(encoded)
    _format_body(doc, title)
    if signing_firm:
        _sign_claims(doc, signing_firm)
    _layout(doc)
    # Form 2's template is a self-contained table. Prepend it to keep the
    # specification's numbering, hyperlinks, drawings, notes and styles intact.
    table = deepcopy(cover.tables[0]._tbl)
    _format_cover_table(table, doc)
    body = doc.element.body
    body.insert(0, table)
    if body[1].tag == qn("w:p"):
        Paragraph(body[1], doc).paragraph_format.page_break_before = True
    else:
        separator = OxmlElement("w:p")
        body.insert(1, separator)
        Paragraph(separator, doc).paragraph_format.page_break_before = True
    _fit_tables(doc)
    return doc
