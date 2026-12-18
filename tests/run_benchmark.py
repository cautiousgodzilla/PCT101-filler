"""Generate review documents from private benchmark inputs without cloud services."""
import argparse
import base64
from io import BytesIO
import json
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

from docx import Document
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from api import _extract, _forms  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--samples', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    request = args.samples / 'RO101.pdf'
    specifications = list(args.samples.glob('*Filed*.docx'))
    if not request.is_file() or len(specifications) != 1:
        parser.error('Provide RO101.pdf and one *Filed*.docx specification in the sample folder.')
    output = args.output.resolve()
    if output == ROOT or ROOT in output.parents:
        parser.error('Choose an output directory outside the repository for private documents.')
    output.mkdir(parents=True, exist_ok=True)
    # Keep source labels and inferred review values separate.
    with patch.object(_extract, '_api_key', return_value=None):
        source = _extract.extract_patent_data(pdfs=[('application/pdf', request.read_bytes(), request.name)])
    assert len(source.get('applicants') or []) == 1, 'Review RO/101 applicant extraction'
    assert len(source.get('inventors') or []) == 2, 'Review RO/101 inventor extraction'
    js = """import {ReviewInferences as r} from './public/inferences.js';
import fs from 'node:fs';
const d=JSON.parse(fs.readFileSync(0,'utf8'));
d.priority_details=r.priority(d); d.inventors=d.inventors.map(i=>r.suggest(i));
console.log(JSON.stringify(d));"""
    reviewed = json.loads(subprocess.check_output(
        ['node', '--input-type=module', '-e', js], cwd=ROOT, input=json.dumps(source).encode()))
    invalid_pct = (reviewed.get("_invalid_fields") or {}).get("international_application_no")
    if invalid_pct:
        # Keep the rejected source value in the report, and leave the generated
        # draft blank for review. Do not manufacture a PCT prefix.
        reviewed["international_application_no"] = ""
    # A sample image and fictional firm avoid using anyone's saved signature.
    image = Image.new('RGB', (220, 40), 'white')
    ImageDraw.Draw(image).text((10, 12), 'SAMPLE SIGNATURE', fill='black')
    buffer = BytesIO()
    image.save(buffer, format='PNG')
    firm = dict(firm_name='Sample IP Firm', firm_address='1 Example Road, India',
                agent_name='Sample Agent', agent_inpa='9999', firm_email='test@example.invalid',
                agents=[dict(name='Sample Agent', inpa='9999', mobile='0000')],
                signing_agent_signature=base64.b64encode(buffer.getvalue()).decode())
    results = []

    def generate(name, number, case, signed=True):
        raw = _forms.fill_form(number, dict(case, include_signature=signed))
        doc = Document(BytesIO(raw))
        assert not doc.element.xpath('.//w:highlight'), name
        expected = (2 if number == '3' else 1) if signed else 0
        assert len(doc.element.xpath('.//wp:docPr[@descr="Patent agent signature"]')) == expected, name
        (output / (name + '.docx')).write_bytes(raw)
        results.append(dict(file=name+'.docx', status='passed'))
        return doc

    with patch.object(_forms, '_resolve_firm', return_value=firm):
        for number in ('1', '2', '3', '5', '18'):
            doc = generate('RO101 - Form '+number, number, reviewed, number != '2')
            for applicant in reviewed['applicants']:
                assert applicant['name'] in ''.join(doc.element.xpath('.//w:t/text()'))
        doc = generate('No priority - Form 1', '1', dict(reviewed, priority_details={}))
        text = ''.join(doc.element.xpath('.//w:t/text()'))
        assert '☑' not in text
        specification = specifications[0]
        spec = Document(specification)
        title = next((p.text.strip() for p in reversed(spec.paragraphs[:next(
            i for i,p in enumerate(spec.paragraphs) if p.text.strip().upper() == 'ABSTRACT')])
                      if p.text.strip()), '')
        assert title and len(title) < 250, 'Review the specification title'
        case = dict(title_of_invention=title,
                    applicants=[dict(name='[Applicant to confirm]', address='[Address to confirm]')],
                    specification=base64.b64encode(specification.read_bytes()).decode())
        for signed in (True, False):
            doc = generate('Separate specification - Form 2'+('' if signed else ' - text only'), '2', case, signed)
            for section in doc.sections:
                for actual, expected in ((section.left_margin.cm,4), (section.top_margin.cm,4),
                                         (section.right_margin.cm,3), (section.bottom_margin.cm,3),
                                         (section.header_distance.cm,1.25), (section.footer_distance.cm,1.25)):
                    assert abs(actual - expected) < 0.01
            texts = [p.text.strip() for p in doc.paragraphs]
            assert 'We Claim:' in texts and 'ABSTRACT' in texts
            assert texts[texts.index('ABSTRACT')+1:texts.index('ABSTRACT')+3] == ["", title.upper()]
            title_index = texts.index('ABSTRACT') + 2
            assert texts[title_index+1] == '' and texts[title_index+2].strip()
            claims_end = next(i for i,p in enumerate(doc.paragraphs) if 'Regd. Patent Agent' in p.text)
            assert not doc.paragraphs[claims_end-1]._p.xpath('./w:pPr/w:sectPr')
            assert texts[claims_end+1:texts.index('ABSTRACT')].count(title.upper()) == 0
            for p in doc.paragraphs:
                assert p.paragraph_format.space_before == 0 and p.paragraph_format.space_after == 0
                for run in p.runs:
                    if run.text.strip():
                        assert run.font.name == 'Times New Roman' and run.font.size.pt == 12
    report = dict(status='generation passed; PCT number requires review' if invalid_pct else 'passed',
                  rejected_pct_number=invalid_pct, files=results, source=source,
                  review_suggestions=reviewed, visual_word_review_required=True)
    (output / 'benchmark-results.json').write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding='utf8')
    print(f'Generation checks passed. Generated {len(results)} Word documents in {output}')
    if invalid_pct:
        print('Extraction review required: source application number is missing PCT. Drafts leave this field blank.')


if __name__ == '__main__':
    main()
