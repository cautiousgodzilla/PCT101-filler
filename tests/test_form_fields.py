"""Check formatted fields in documents produced by the normal generation path."""

from datetime import datetime, timezone
import base64
from io import BytesIO
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from docx import Document
from PIL import Image

from api import _db
from api._forms import fill_form
from api._signatures import clean_signature


def document_text(form, data):
    document = Document(BytesIO(fill_form(form, data)))
    return "\n".join(document.element.xpath(".//w:t/text()"))


class FormFieldTests(unittest.TestCase):
    def test_blank_application_number_uses_current_indian_year(self):
        instant = datetime(2026, 12, 31, 19, 0, tzinfo=timezone.utc)
        with patch("api._forms.datetime", wraps=datetime) as clock:
            clock.now.side_effect = instant.astimezone
            for form, occurrences in (("3", 2), ("5", 1)):
                with self.subTest(form=form):
                    result = document_text(form, {"application_number": " ", "filing_date": "11/10/2024"})
                    self.assertEqual(result.count("202717_______"), occurrences)

    def test_actual_application_number_provides_only_the_first_six_digits(self):
        data = {"application_number": "202417123456", "national_application_number": "202517654321"}
        for form in ("3", "5"):
            with self.subTest(form=form):
                result = document_text(form, data)
                self.assertIn("202417_______", result)
                self.assertNotIn("123456", result)
                self.assertNotIn("202517654321", result)
                self.assertIn("202517_______", document_text(form, {"national_application_number": "202517654321"}))

    def test_claim_line_uses_same_indent_as_page_count(self):
        doc = Document(BytesIO(fill_form("1", {"claims_count": 17, "claims_pages_listed": 3})))
        claims = next(p for p in doc.element.xpath(".//w:p") if "No. of claims: 17" in "".join(p.xpath(".//w:t/text()")))
        pages = claims.getnext()
        self.assertIn("No. of pages: 3", "".join(pages.xpath(".//w:t/text()")))
        self.assertEqual(claims.pPr.ind.attrib, pages.pPr.ind.attrib)

    def test_addresses_end_in_one_period_and_form5_values_are_unbolded(self):
        data = {"applicants": [{"name": "Firm", "address": "10 Sample Road, India."}],
                "inventors": [{"name": "Jane Example", "nationality": "IN", "address": "20 Sample Road, India"}]}
        for form in ("1", "2", "3", "5"):
            with self.subTest(form=form):
                visible = document_text(form, data)
                self.assertIn("10 Sample Road, India.", visible)
                self.assertNotIn("India..", visible)
        doc = Document(BytesIO(fill_form("5", data)))
        for value in ("IN", "20 Sample Road, India."):
            run = next(r for r in doc.element.xpath(".//w:r") if value == "".join(r.xpath("./w:t/text()")))
            self.assertEqual(run.xpath("./w:rPr/w:b/@w:val"), ["0"])

    def test_application_dates_use_unabbreviated_months(self):
        data = {
            "filing_date": "09/12/2026",
            "international_application_no": "PCT/EP2025/000999",
            "international_filing_date": "2025-02-04",
            "priority_details": {"application_number": "PRIORITY-1", "filing_date": "05/09/2024"},
            "corresponding_applications": [{"app_no": "FOREIGN-1", "app_date": "06 Sep 2024"}],
        }
        self.assertIn("04 February 2025", document_text("1", data))
        annexure = document_text("3", data)
        self.assertIn("04 February 2025", annexure)
        self.assertIn("05 September 2024", annexure)
        self.assertIn("06 September 2024", annexure)
        self.assertIn("09 December 2026", annexure)
        self.assertIn("09/12/2026", annexure)

    def test_absent_or_unreadable_dates_are_not_replaced_with_today(self):
        data = {"international_application_no": "PCT/EP2025/000999"}
        self.assertNotIn(datetime.now().strftime("%d %B %Y"), document_text("1", data))
        self.assertIn("February 2025", document_text("1", {**data, "international_filing_date": "February 2025"}))

    def test_form3_registration_has_one_hyphen(self):
        for registration in ("1325", "INPA1325", "INPA-1325", "IN/PA-1325"):
            with self.subTest(registration=registration):
                self.assertEqual(document_text("3", {"agent_inpa": registration}).count("INPA-1325"), 2)
        with patch("api._forms._resolve_firm", return_value={"agent_inpa": "IN/PA-1325"}):
            self.assertEqual(document_text("3", {}).count("INPA-1325"), 2)

    def test_inference_flags_do_not_change_generated_word_markup(self):
        data = {
            "title_of_invention": "Example sensor",
            "applicants": [{"name": "Example Limited", "nationality": "GB", "address": "123 Road"}],
            "inventors": [{"name": "Example Person", "nationality": "GB"}],
        }
        flagged = {
            **data,
            "_inferred": {"title_of_invention": "Review this title"},
            "applicants": [{**data["applicants"][0], "_inferred": {"nationality": "Check nationality"}}],
            "inventors": [{**data["inventors"][0], "_inferred": {"nationality": "Check nationality"}}],
        }
        for form in ("1", "2", "3", "5"):
            with self.subTest(form=form):
                normal = Document(BytesIO(fill_form(form, data)))
                reviewed = Document(BytesIO(fill_form(form, flagged)))
                self.assertEqual(reviewed.element.xml, normal.element.xml)
                self.assertIn("Example Limited", " ".join(reviewed.element.xpath(".//w:t/text()")))


class SignatureTests(unittest.TestCase):
    @staticmethod
    def signature():
        buffer = BytesIO()
        Image.new("RGB", (120, 40), "white").save(buffer, "JPEG")
        return clean_signature(base64.b64encode(buffer.getvalue()).decode())

    def test_validation_and_public_profile(self):
        signature = self.signature()
        self.assertTrue(base64.b64decode(signature).startswith(b"\x89PNG"))
        self.assertRaises(ValueError, clean_signature, "not an image")
        bundle = {"firm": {"signing_agent_signature": signature}, "agents": []}
        self.assertEqual(_db.public_firm_bundle(bundle)["firm"],
                         {"signature_upload_available": True, "has_signing_agent_signature": True})
        with patch.object(_db, "_rest", return_value=[{"domain": "firm.example", "firm_id": "a"}]):
            self.assertEqual(_db._firm_id_for_domain("firm.example"), "a")
            self.assertIsNone(_db._firm_id_for_domain("firm.example.unrelated"))

    def test_saving_firm_profile_preserves_replaces_or_clears_signature(self):
        saved = self.signature()
        prior = {"id": "firm-1", "signing_agent_name": "Sample Agent", "signing_agent_inpa": "9999",
                 "signing_agent_signature": saved}
        bundle = {"firm": prior, "agents": []}
        fields = {"signing_agent_name": "Sample Agent", "signing_agent_inpa": "9999"}
        with (patch.object(_db, "is_configured", return_value=True),
              patch.object(_db, "ensure_firm_bundle", return_value=bundle),
              patch.object(_db, "_firm_bundle", return_value=bundle),
              patch.object(_db, "_rest") as rest):
            _db.save_firm("agent@firm.example", fields, [])
            self.assertNotIn("signing_agent_signature", rest.call_args_list[0].kwargs["body"])
            rest.reset_mock()
            _db.save_firm("agent@firm.example", fields, [], saved)
            self.assertEqual(rest.call_args_list[0].args, ("PATCH", "/firms?id=eq.firm-1"))
            self.assertEqual(rest.call_args_list[0].kwargs["body"]["signing_agent_signature"], saved)
            rest.reset_mock()
            _db.save_firm("agent@firm.example", {**fields, "signing_agent_name": "New Agent"}, [])
            self.assertEqual(rest.call_args_list[0].kwargs["body"]["signing_agent_signature"], "")
            rest.reset_mock()
            _db.save_firm("agent@firm.example", fields, [], "")
            self.assertEqual(rest.call_args_list[0].kwargs["body"]["signing_agent_signature"], "")

    def test_pre_migration_profile_can_save_other_details_but_cannot_upload(self):
        bundle = {"firm": {"id": "firm-1"}, "agents": []}
        fields = {"firm_fax": "123", "signing_agent_name": "Sample Agent", "signing_agent_inpa": "9999"}
        self.assertFalse(_db.public_firm_bundle(bundle)["firm"]["signature_upload_available"])
        with (patch.object(_db, "is_configured", return_value=True),
              patch.object(_db, "ensure_firm_bundle", return_value=bundle),
              patch.object(_db, "_firm_bundle", return_value=bundle),
              patch.object(_db, "_rest") as rest):
            with self.assertRaisesRegex(_db.SignatureSchemaRequired, "SQL Editor"):
                _db.save_firm("agent@firm.example", fields, [], self.signature())
            rest.assert_not_called()
            self.assertEqual(_db.save_firm("agent@firm.example", fields, []), bundle)
            self.assertNotIn("firm_fax", rest.call_args_list[0].kwargs["body"])

    def test_stale_postgrest_schema_for_signature_gets_actionable_error(self):
        bundle = {"firm": {"id": "firm-1", "signing_agent_signature": ""}, "agents": []}
        fields = {"signing_agent_name": "Sample Agent", "signing_agent_inpa": "9999"}
        for code in ("PGRST204", "42703"):
            with self.subTest(code=code):
                body = BytesIO(('{"code": "%s", "message": "missing signing_agent_signature"}' % code).encode())
                api_error = HTTPError("", 400, "Bad Request", {}, body)
                with (patch.object(_db, "is_configured", return_value=True),
                      patch.object(_db, "ensure_firm_bundle", return_value=bundle),
                      patch.object(_db, "_rest", side_effect=api_error) as rest):
                    with self.assertRaises(_db.SignatureSchemaRequired):
                        _db.save_firm("agent@firm.example", fields, [], self.signature())
                    rest.assert_called_once()

    def test_signature_is_opt_in_and_inserts_at_form_signature_locations(self):
        firm = {"agent_name": "Sample Agent", "agent_inpa": "9999", "signing_agent_signature": self.signature()}
        spec = Document()
        spec.add_heading("Claims")
        spec.add_paragraph("1. A test sensor.")
        spec.add_heading("Abstract")
        spec.add_paragraph("An example.")
        buf = BytesIO()
        spec.save(buf)
        encoded_specification = base64.b64encode(buf.getvalue()).decode()
        with patch("api._forms._resolve_firm", return_value=firm):
            for form, count in (("1", 1), ("2", 1), ("3", 2), ("5", 1)):
                with self.subTest(form=form):
                    data = {"specification": encoded_specification} if form == "2" else {}
                    signed = Document(BytesIO(fill_form(form, {**data, "include_signature": True})))
                    unsigned = Document(BytesIO(fill_form(form, data)))
                    self.assertEqual(len(unsigned.inline_shapes), 0)
                    self.assertEqual(len(signed.inline_shapes), count)
                    if form == "2":
                        paragraphs = signed.paragraphs
                        index = next(i for i, p in enumerate(paragraphs) if "A test sensor" in p.text)
                        self.assertIn("Sample Agent", paragraphs[index + 1].text)

    def test_request_cannot_supply_a_signature_image_or_override_the_signer(self):
        with patch("api._forms._resolve_firm", return_value={}):
            with self.assertRaisesRegex(ValueError, "firm profile"):
                fill_form("5", {"include_signature": True, "signing_agent_signature": self.signature()})
        firm = {"agent_name": "Sample Agent", "agent_inpa": "9999", "signing_agent_signature": self.signature()}
        with patch("api._forms._resolve_firm", return_value=firm):
            with self.assertRaisesRegex(ValueError, "configured signing agent"):
                fill_form("5", {"include_signature": True, "agent_name": "Someone Else"})


class BenchmarkFormatTests(unittest.TestCase):
    def test_priority_declaration_and_categories(self):
        details = dict(country="SE", application_number="1234-5", filing_date="2024-07-11",
                       applicant_name="Original applicant", title="Earlier title", ipc="B01")
        text = document_text("1", dict(priority_details=details))
        for v in ("Original applicant", "Earlier title", "B01", "11 July 2024", "☑",
                  "Other than Natural Person (", "Others ("):
            self.assertIn(v, text)
        self.assertIn("☒", document_text("1", {}))
        for cat in ("Natural Person", "Other than Natural Person", "Educational Institution", "Startup", "Small Entity"):
            doc = Document(BytesIO(fill_form("1", dict(category_of_applicant=cat))))
            checked = ["".join(p.xpath(".//w:t/text()")).split(" (")[0] for p in doc.element.xpath(".//w:p")
                       if "(\uf0fc)" in "".join(p.xpath(".//w:t/text()"))]
            self.assertIn(cat, checked)
            self.assertIn("Yes" if cat == "Natural Person" else "No", checked)
            if cat != "Natural Person":
                self.assertIn("Other than Natural Person", checked)
            self.assertEqual("Others" in checked, cat == "Other than Natural Person")

    def test_form3_publication_and_form5_verb(self):
        people = [dict(name="Test applicant", nationality="China", country_of_residence="China", address="Main Street")]
        data = dict(applicants=people, inventors=people, international_application_no="PCT/EP2025/010203",
                    international_publication_no="WO2026000111", publication_date="2026-01-02")
        self.assertIn("02 January 2026 / WO2026000111", document_text("3", data))
        doc = Document(BytesIO(fill_form("3", data)))
        name = next(r for r in doc.element.xpath(".//w:r") if "".join(r.xpath("./w:t/text()")) == "Test applicant")
        self.assertTrue(name.xpath("./w:rPr/w:b"))
        self.assertEqual(doc.tables[-1]._tbl.xpath("./w:tblPr/w:jc/@w:val"), ["center"])
        for count, verb in ((1, "is"), (2, "are")):
            text = document_text("5", dict(data, inventors=people*count))
            self.assertIn("CN", text)
            self.assertNotIn("China", text)
            self.assertRegex(text, r"Dated [^\n]+ " + verb + r"\b")

    def test_form18_is_clean_and_has_independent_publication_date(self):
        data = dict(applicants=[dict(name="Alpha", nationality="China", address="Road 1"),
                                dict(name="Beta", nationality="India", address="Road 2")],
                    publication_date="2024-02-02", india_publication_date="2026-08-08")
        doc = Document(BytesIO(fill_form("18", data)))
        self.assertEqual(len(doc.inline_shapes), 0)
        text = "".join(doc.element.xpath(".//w:t/text()"))
        for value in ("08 August 2026", "Alpha", "Beta", "CN", "IN", "Road 1.", "Road 2."):
            self.assertIn(value, text)
        for value in ("WYOMING", "1325", "February 2024", "{person"):
            self.assertNotIn(value, text)

    def test_compact_international_number(self):
        from api._ro101 import parse_request
        result = parse_request(["PCT REQUEST\nInternational Application No. EP2025069885\nFiling Date (11.07.2025)"])
        self.assertEqual(result["international_application_no"], "PCT/EP2025/069885")
        self.assertEqual(result["international_filing_date"], "11/07/2025")

    def test_form2_claims_and_abstract_title_order(self):
        src = Document()
        for text in ("Description", "No number.", "CLAIMS", "1. A sensor.", "2. The sensor of claim 1.",
                     "Signature: ____", "Sensor", "", "ABSTRACT", "[0008] A pH sensor."):
            src.add_paragraph(text)
        buf = BytesIO()
        src.save(buf)
        data = dict(title_of_invention="Sensor", include_signature=True)
        firm = dict(agent_name="Test", agent_inpa="9999", signing_agent_signature=SignatureTests.signature())
        with patch("api._forms._resolve_firm", return_value=firm):
            with self.assertRaisesRegex(ValueError, "specification"):
                fill_form("2", data)
            data["specification"] = base64.b64encode(buf.getvalue()).decode()
            doc = Document(BytesIO(fill_form("2", data)))
        self.assertEqual(len(doc.inline_shapes), 1)
        texts = [p.text for p in doc.paragraphs]
        self.assertIn("No number.", texts)
        self.assertEqual(texts[-3:], ["ABSTRACT", "Sensor", "A pH sensor."])
        self.assertEqual(texts[texts.index("1. A sensor.") + 1], "")
        self.assertIn("INPA-9999", texts[texts.index("2. The sensor of claim 1.") + 1])
