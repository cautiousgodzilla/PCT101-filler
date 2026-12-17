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
    "EXAMPLES", "ADVANTAGES", "INDUSTRIAL APPLICABILITY", "DISCLOSURE OF THE INVENTION",
}


def _number_paragraph(para, number):
    # Replace a pasted patent paragraph label even if split over several runs.
    nodes = para._p.xpath(".//w:t")
    old = re.match(r"^\s*\[\s*\d{1,6}\s*\]\s*", "".join(n.text or "" for n in nodes))
    if old:
        remaining = old.end()
        for node in nodes:
            text = node.text or ""
            node.text = text[remaining:]
            remaining -= len(text)
            if remaining <= 0:
                break
    marker = para.add_run(f"[{number:04d}] ")
    para._p.insert(1, marker._r)  # immediately after paragraph properties


def _format_body(doc, title):
    number = 0
    number_lines = True
    in_abstract = False
    in_claims = False
    title = " ".join(title.upper().split()).rstrip(":")
    first = True
    for el in doc.element.body.iter(qn("w:p")):
        para = Paragraph(el, doc)
        fmt = para.paragraph_format
        fmt.line_spacing = 1.5
        fmt.space_before = fmt.space_after = Pt(0)
        props = el.get_or_add_pPr()
        label = " ".join(para.text.upper().split()).rstrip(":").strip()
        if label and not el.xpath("ancestor::w:tbl | ancestor::w:txbxContent"):
            style = para.style.name.lower()
            section = label in _DESCRIPTION or label in _ABSTRACT or label in _CLAIMS or label == "DRAWINGS"
            # Some pasted titles and headings use Normal with direct bold formatting.
            runs = [r for r in para.runs if r.text.strip()]
            standalone_bold = (len(label) < 150 and not label.endswith((".", ";"))
                               and bool(runs) and all(r.bold for r in runs))
            is_title = (style == "title" or label in (title, "TITLE", "TITLE OF THE INVENTION")
                        or (first and not title and not section and standalone_bold))
            first = False
            heading = (is_title or section or style.startswith("heading")
                       or (standalone_bold and not in_abstract and not in_claims)
                       or bool(el.xpath("./w:pPr/w:outlineLvl[@w:val!='9']")))
            if heading and not is_title:
                in_abstract = label in _ABSTRACT
                in_claims = label in _CLAIMS
                number_lines = not in_abstract and label != "DRAWINGS"
            # Claims, bullets and other native Word lists have their own numbering.
            is_list = style.startswith("list") or bool(el.xpath("./w:pPr/w:numPr"))
            if not heading and not is_list and not in_claims and (number_lines or in_abstract):
                number += 1
                _number_paragraph(para, number)
            if heading:
                fmt.keep_with_next = True
            if heading or in_abstract:
                for run in el.iter(qn("w:r")):
                    font = Run(run, para).font
                    font.bold = True
                    if is_title or in_abstract:
                        # Display in capitals without rewriting case-sensitive technical text.
                        font.small_caps = False
                        font.all_caps = True
        for name in ("beforeLines", "afterLines", "beforeAutospacing", "afterAutospacing"):
            props.spacing.attrib.pop(qn("w:" + name), None)
        suppress = props.find(qn("w:suppressLineNumbers"))
        if suppress is None:
            suppress = OxmlElement("w:suppressLineNumbers")
            props.insert_element_before(suppress, "w:pBdr", "w:shd", "w:tabs", "w:spacing")
        suppress.set(qn("w:val"), "0" if number_lines else "1")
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


def _layout(doc):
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
        section.footer_distance = Cm(1.5)
        lines = OxmlElement("w:lnNumType")
        for attr, value in (("countBy", "5"), ("restart", "newPage"), ("distance", "360")):
            lines.set(qn("w:" + attr), value)
        props.insert_element_before(lines, "w:vAlign", "w:sectPrChange")

    footer = doc.sections[0].footer.paragraphs[0]
    footer.alignment = WD_ALIGN_PARAGRAPH.CENTER
    footer.paragraph_format.right_indent = Cm(1)  # asymmetric margins
    field = OxmlElement("w:fldSimple")
    field.set(qn("w:instr"), "PAGE \\* Arabic")
    footer._p.append(field)


def _sign_claims(doc, firm):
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
            if label.startswith("SIGNATURE"):
                return
            last_claim = paragraph
    if last_claim is None:
        raise ValueError("Add a Claims or We Claim heading and at least one claim to place the signature in Form 2.")
    reg = firm.get("agent_inpa", "")
    paragraph = doc.add_paragraph()
    last_claim._p.addnext(paragraph._p)
    paragraph.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    paragraph.paragraph_format.space_before = Pt(6)
    paragraph.paragraph_format.line_spacing = 1.5
    paragraph.paragraph_format.keep_together = True
    add_signature_image(paragraph, firm["signing_agent_signature"])
    paragraph.add_run(f"\n{firm['agent_name']} ({reg})\nAgent for the Applicant")
    for run in paragraph.runs:
        _font(run._r)


def append_specification(cover, encoded, title="", signing_firm=None):
    doc = _open_spec(encoded)
    _format_body(doc, title)
    if signing_firm:
        _sign_claims(doc, signing_firm)
    _layout(doc)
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
    # Form 2's template is a self-contained table. Prepend it to keep the
    # specification's numbering, hyperlinks, drawings, notes and styles intact.
    table = deepcopy(cover.tables[0]._tbl)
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
