"""Check formatted fields in documents produced by the normal generation path."""

from datetime import datetime, timezone
import base64
from io import BytesIO
import unittest
from unittest.mock import patch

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
        self.assertEqual(_db.public_firm_bundle(bundle)["firm"], {"has_signing_agent_signature": True})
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
