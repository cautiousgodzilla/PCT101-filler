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
    def test_priority_both_lines_follow_complete_claim(self):
        priority = dict(country="SE", application_number="2430369-5", filing_date="11/07/2024")
        for details, complete in ((priority, True), ({}, False), (dict(priority, filing_date="-"), False)):
            doc = Document(BytesIO(fill_form("1", dict(priority_details=details))))
            declarations = [p for p in doc.element.xpath(".//w:p")
                            if any(k in "".join(p.xpath(".//w:t/text()")) for k in
                                   ("given in Paragraph-8", "claim the priority from the above"))]
            self.assertEqual(len(declarations), 2)
            example = "There is no lawful ground" if complete else "I am/we are the true"
            reference = next(p for p in doc.element.xpath(".//w:p")
                             if "".join(p.xpath(".//w:t/text()")).startswith(example))
            expected = reference.xpath("./w:pPr/w:numPr/w:numId/@w:val")
            self.assertTrue(expected)
            for p in declarations:
                self.assertNotIn("☑", "".join(p.xpath(".//w:t/text()")))
                self.assertEqual(p.xpath("./w:pPr/w:numPr/w:numId/@w:val"), expected)

    def test_service_contact_and_roster_pagination(self):
        agents = [dict(name=f"Agent {i}", inpa=str(9000+i), mobile=f"111{i}") for i in range(28)]
        firm = dict(agents=agents, agent_mobile="1110", firm_email="a@example.org, b@example.org")
        with patch("api._forms._resolve_firm", return_value=firm):
            data = dict(firm_mobile="2222", form18_fax="3333", applicants=[dict(name="Demo")])
            doc = Document(BytesIO(fill_form("1", data)))
            text = doc.element.xpath(".//w:t/text()")
            self.assertEqual(text.count("2222"), 2)
            self.assertEqual(text.count("1110"), 1)
            self.assertEqual("\n".join(text).count("a@example.org"), 2)
            self.assertEqual("\n".join(text).count("b@example.org"), 1)
            for agent in agents:
                row = next(r for r in doc.element.xpath(".//w:tr") if agent["inpa"] in r.xpath(".//w:t/text()"))
                for i in range(3):
                    self.assertTrue(row.xpath("./w:trPr/w:cantSplit"))
                    self.assertEqual(bool(row.xpath(".//w:keepNext[@w:val='0']")), i == 2)
                    row = row.getnext()
            self.assertIn("1110, 2222", document_text("18", data))
            self.assertIn("Fax No. 3333", document_text("18", data))
            self.assertNotIn("1110, 1110", document_text("18", dict(firm_mobile="1110")))

    def test_multi_applicant_addresses_and_country_adjectives(self):
        people = [dict(name="Alpha", address="Street 1, Sweden.", nationality="Swedish"),
                  dict(name="Beta", address="Street 2, Singapore", nationality="Singaporean")]
        for num in ("1", "2", "3", "5", "18"):
            text = document_text(num, dict(applicants=people))
            for name, address in [("Alpha", "Street 1, Sweden."), ("Beta", "Street 2, Singapore.")]:
                if num == "3":
                    address = address.rstrip(".")
                self.assertLess(text.index(name), text.index(address))
                self.assertEqual(text.count(address), 1)
                self.assertNotIn(address + ".", text)
            if num in ("1", "2", "18"):
                self.assertIn("SE", text)
                self.assertIn("SG", text)
                self.assertNotIn("Swedish", text)
                self.assertNotIn("Singaporean", text)
            if num == "3":
                self.assertEqual(text.count(", hereby declare:"), 1)

    def test_publication_status_without_a_wo_number(self):
        for date, status in (("13/10/2022", "Application Published"),
                             ("-", "Publication status not confirmed"), ("", "Publication status not confirmed")):
            text = document_text("3", dict(international_application_no="PCT/SG2022/050013",
                                           publication_date=date, international_publication_no="-"))
            self.assertIn(status, text)
            if status == "Application Published":
                self.assertIn("13 October 2022", text)
                self.assertNotIn("13 October 2022 / -", text)

    def test_pct_publication_selection_and_missing_details(self):
        base = dict(international_application_no="PCT/KR2025/000105")
        for fields, expected in (
            ({}, "Publication status not confirmed"),
            (dict(pct_publication_status="unknown"), "Publication status not confirmed"),
            (dict(pct_publication_status="published"), "Application Published"),
            (dict(pct_publication_status="unpublished"), "Application Filed"),
            (dict(international_publication_no="WO2025239496"), "Application Published"),
            (dict(pct_publication_status="unknown", publication_date="20/11/2025"), "Publication status not confirmed"),
        ):
            with self.subTest(fields=fields):
                doc = Document(BytesIO(fill_form("3", {**base, **fields})))
                row = doc.tables[-1].rows[-1]
                self.assertEqual(row.cells[3].text.strip(), expected)
                self.assertFalse(doc.element.xpath(".//w:highlight"))
        for fields in (dict(publication_date="20/11/2025"),
                       dict(international_publication_no="WO2025239496")):
            with self.assertRaisesRegex(ValueError, "conflicts"):
                fill_form("3", {**base, **fields, "pct_publication_status": "unpublished"})
        with self.assertRaisesRegex(ValueError, "Select Published"):
            fill_form("3", {**base, "pct_publication_status": "something else"})
        # The PCT selection never changes the separate priority filing's status.
        doc = Document(BytesIO(fill_form("3", dict(base, pct_publication_status="published",
            priority_details=dict(country="KR", application_number="10-2024-0064709")))))
        self.assertEqual(doc.tables[-1].rows[1].cells[3].text.strip(), "Application Filed")
        self.assertEqual(doc.tables[-1].rows[-1].cells[3].text.strip(), "Application Published")

    def test_signing_date_is_independent_of_filing(self):
        for key in ("signing_date", "date"):
            data = dict(filing_date="17/07/2026", **{key: "06/07/2026"})
            for num in ("1", "3", "5", "18"):
                text = document_text(num, data)
                self.assertIn("06th day of July, 2026", text)
                if num in ("18", "3"):
                    self.assertIn("17/07/2026", text)
                if num == "3":
                    self.assertIn("17 July 2026", text)
                if num == "5":
                    self.assertIn("17th July, 2026", text)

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
                self.assertIn("10 Sample Road, India" + ("," if form == "3" else "."), visible.replace("\n", ""))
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


class SharedRosterTests(unittest.TestCase):
    def test_shared_domains_use_latest_roster_and_reject_similar_domains(self):
        from api import _forms
        domains = ["first.example", "partner.example"]
        config = {"firms": [{"domains": domains, "agents": [{"name": "Initial"}]}]}
        aliases = [{"domain": domain, "firm_id": "shared"} for domain in domains]
        bundle = {"firm": {"id": "shared"}, "agents": [{"name": "Updated"}]}
        with (patch.object(_forms, "_load_firm_config", return_value=config),
              patch.object(_db, "is_configured", return_value=True),
              patch.object(_db, "_rest", return_value=aliases),
              patch.object(_db, "_firm_bundle", return_value=bundle) as lookup):
            for domain in domains:
                email = "member@" + domain.upper()
                self.assertEqual(_forms._resolve_firm(email)["agents"][0]["name"], "Updated")
                lookup.assert_called_with("shared")
                self.assertEqual(_forms._firm_profile_for_email(email), config["firms"][0])
            for domain in ("first.example.unrelated", "notfirst.example", "partner"):
                self.assertIsNone(_forms._firm_profile_for_email("member@" + domain))
                self.assertIsNone(_db._firm_id_for_domain(domain))


class SignatureTests(unittest.TestCase):
    def test_automatic_signature_at_server_requires_a_verified_identity(self):
        import json
        from unittest.mock import Mock
        import local_server
        for verified, option, expected in ((False, None, False), (True, None, True),
                                           (True, False, False), (False, True, None)):
            with self.subTest(verified=verified, option=option):
                payload = dict(forms=["5"])
                if option is not None:
                    payload["include_signature"] = option
                raw = json.dumps(payload).encode()
                handler = local_server.Handler.__new__(local_server.Handler)
                handler.path = "/api/generate"
                handler.headers = {"Content-Length": str(len(raw))}
                handler.rfile, handler.wfile = BytesIO(raw), BytesIO()
                handler._require_auth = Mock(return_value=dict(email="member@firm.example",
                    email_confirmed_at="2026-01-01" if verified else None))
                handler._json = Mock()
                handler.send_response = Mock()
                handler.send_header = Mock()
                handler.end_headers = Mock()
                with patch.object(local_server, "fill_form", return_value=b"DOCX") as fill:
                    handler.do_POST()
                if expected is None:
                    fill.assert_not_called()
                    self.assertEqual(handler._json.call_args.args[0], 403)
                else:
                    self.assertIs(fill.call_args.args[1]["include_signature"], expected)
                    handler.send_response.assert_called_once_with(200)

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

    def test_saved_signature_is_automatic_with_an_explicit_opt_out(self):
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
            for form, count in (("1", 1), ("2", 1), ("3", 2), ("5", 1), ("18", 1)):
                with self.subTest(form=form):
                    data = {"specification": encoded_specification} if form == "2" else {}
                    signed = Document(BytesIO(fill_form(form, {**data, "include_signature": True})))
                    automatic = Document(BytesIO(fill_form(form, data)))
                    unsigned = Document(BytesIO(fill_form(form, {**data, "include_signature": False})))
                    self.assertEqual(len(unsigned.inline_shapes), 0)
                    self.assertEqual(len(signed.inline_shapes), count)
                    self.assertEqual(len(automatic.inline_shapes), count)
                    if form == "2":
                        bare = Document(BytesIO(fill_form("2", {})))
                        self.assertEqual(bare.tables[0]._tbl.xpath("./w:tblGrid/w:gridCol/@w:w"),
                                         signed.tables[0]._tbl.xpath("./w:tblGrid/w:gridCol/@w:w"))
                        self.assertFalse(bare.element.xpath(".//w:lnNumType"))
                        self.assertEqual(bare.element.body[0].tag, bare.tables[0]._tbl.tag)
                        self.assertEqual(bare.styles["Normal"].font.size, signed.styles["Normal"].font.size)
                        self.assertAlmostEqual(bare.sections[0].left_margin.cm, 4, places=2)
                        self.assertIn("Sample Agent\nRegd. Patent Agent [IN/PA-9999]", "\n".join(p.text for p in unsigned.paragraphs))
                        self.assertFalse(any("image" in r.reltype for r in unsigned.part.rels.values()))
                        paragraphs = signed.paragraphs
                        index = next(i for i, p in enumerate(paragraphs) if "A test sensor" in p.text)
                        self.assertIn("Sample Agent", paragraphs[index + 1].text)

    def test_form3_opening_weight_and_signature_order(self):
        from docx.enum.text import WD_ALIGN_PARAGRAPH
        firm = dict(agent_name="Sample Agent", agent_inpa="9999",
                    firm_name="Test Firm", signing_agent_signature=self.signature())
        data = dict(applicants=[dict(name="Example AB", address="1 Street, Sweden.")],
                    filing_date="17/12/2026", application_number="202617123456")
        with patch("api._forms._resolve_firm", return_value=firm):
            for signed in (False, True):
                doc = Document(BytesIO(fill_form("3", dict(data, include_signature=signed))))
                text = "".join(doc.element.xpath(".//w:t/text()"))
                self.assertIn("I/We Example AB of the address 1 Street, Sweden, hereby declare:", text)
                for value in ("Example AB", "1 Street, Sweden", "202617_______", "17/12/2026"):
                    run = next(r for r in doc.element.xpath(".//w:r") if r.xpath("./w:t/text()") == [value])
                    self.assertTrue(run.xpath("./w:rPr/w:b[not(@w:val) or @w:val='1']"))
                for p in doc.element.xpath(".//w:p"):
                    t = "".join(p.xpath(".//w:t/text()")).strip()
                    if t in ("Sample Agent", "(INPA-9999)", "Test Firm", "Signature") or t.lower().startswith(
                            ("agent for the applicant", "(digitally signed")):
                        in_cell = bool(p.xpath("ancestor::w:tc"))
                        self.assertEqual(p.xpath("./w:pPr/w:jc/@w:val"), ["left" if in_cell else "right"])
                    if t.lower().startswith("(digitally signed"):
                        following = p.getnext()
                        if signed:
                            self.assertTrue(following.xpath(".//w:drawing"))
                            following = following.getnext()
                        if p.xpath("ancestor::w:tc"):
                            self.assertEqual("".join(following.xpath(".//w:t/text()")), "Signature")
                        else:
                            self.assertTrue(following is None or "".join(following.xpath(".//w:t/text()")) != "Signature")
                self.assertEqual(len(doc.inline_shapes), 2 if signed else 0)

    def test_request_cannot_supply_a_signature_image_or_override_the_signer(self):
        with patch("api._forms._resolve_firm", return_value={}):
            with self.assertRaisesRegex(ValueError, "firm profile"):
                fill_form("5", {"include_signature": True, "signing_agent_signature": self.signature()})
        firm = {"agent_name": "Sample Agent", "agent_inpa": "9999", "signing_agent_signature": self.signature()}
        with patch("api._forms._resolve_firm", return_value=firm):
            with self.assertRaisesRegex(ValueError, "configured signing agent"):
                fill_form("5", {"include_signature": True, "agent_name": "Someone Else"})


class BenchmarkFormatTests(unittest.TestCase):
    def test_titles_and_form1_agent_names_are_stored_in_uppercase(self):
        title = "Method and apparatus for wireless communication"
        firm = dict(agent_name="Sample Agent", agents=[dict(name="Another Agent", inpa="9999")])
        with patch("api._forms._resolve_firm", return_value=firm):
            for form in ("1", "2", "18"):
                text = document_text(form, dict(title_of_invention=title))
                self.assertIn(title.upper(), text)
                self.assertNotIn(title, text)
            text = document_text("1", {})
            for name in ("SAMPLE AGENT", "ANOTHER AGENT"):
                self.assertIn(name, text)
            # This change does not alter the agent's case in the other forms.
            self.assertIn("Sample Agent", document_text("3", {}))

    def test_form5_wrapped_address_aligns_with_its_list_label(self):
        from docx.text.paragraph import Paragraph
        doc = Document(BytesIO(fill_form("5", dict(inventors=[dict(
            name="Example", nationality="CN", address="Long street, District, City, China")]))))
        paragraphs = [Paragraph(p, doc) for p in doc.element.xpath(".//w:p")]
        address = next(p for p in paragraphs if "Long street" in p.text)
        nationality = next(p for p in paragraphs if "b. Nationality" in p.text)
        self.assertEqual(address.paragraph_format.left_indent, nationality.paragraph_format.left_indent)
        self.assertAlmostEqual(address.paragraph_format.left_indent.cm, 1.25, places=2)
        self.assertAlmostEqual(address.paragraph_format.first_line_indent.cm, -1.25, places=2)

    def test_optional_signature_does_not_require_a_saved_image(self):
        with patch("api._forms._resolve_firm", return_value={}):
            for form in ("1", "2", "3", "5", "18"):
                for option in ({}, dict(include_signature=True), dict(include_signature=False)):
                    self.assertFalse(Document(BytesIO(fill_form(form, option))).inline_shapes)

    def test_form2_section_boundaries_stay_after_claims_signature(self):
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn
        # Covers a section break on the last claim, an empty carrier, and
        # breaks on either side of the old misplaced abstract title.
        for carrier in ("claim", "before_title", "title", "after_title"):
            with self.subTest(carrier=carrier):
                src = Document()
                for text in ("DESCRIPTION", "Body text.", "CLAIMS", "1. A sensor.",
                             "", "Sensor", "", "ABSTRACT", "Abstract content."):
                    src.add_paragraph(text)
                index = dict(claim=3, before_title=4, title=5, after_title=6)[carrier]
                section = OxmlElement("w:sectPr")
                kind = OxmlElement("w:type")
                kind.set(qn("w:val"), "nextPage")
                section.append(kind)
                src.paragraphs[index]._p.get_or_add_pPr().append(section)
                src.paragraphs[5].paragraph_format.page_break_before = True
                buf = BytesIO()
                src.save(buf)
                firm = dict(agent_name="Sample Agent", agent_inpa="9999",
                            signing_agent_signature=SignatureTests.signature())
                data = dict(title_of_invention="Sensor", specification=base64.b64encode(buf.getvalue()).decode())
                with patch("api._forms._resolve_firm", return_value=firm):
                    doc = Document(BytesIO(fill_form("2", data)))
                paragraphs = doc.paragraphs
                texts = [p.text for p in paragraphs]
                claim = texts.index("1. A sensor.")
                signer = paragraphs[claim + 1]
                self.assertIn("Regd. Patent Agent", signer.text)
                self.assertTrue(signer._p.xpath(".//w:drawing"))
                self.assertFalse(paragraphs[claim]._p.xpath("./w:pPr/w:sectPr"))
                self.assertFalse(signer._p.xpath("./w:pPr/w:sectPr | .//w:br[@w:type='page']"))
                abstract = texts.index("ABSTRACT")
                self.assertGreater(abstract, claim + 1)
                self.assertEqual(texts[abstract:], ["ABSTRACT", "", "SENSOR", "", "Abstract content."])
                self.assertIn("SENSOR\n\nAbstract content.", "\n".join(texts))
                self.assertNotIn("SENSOR\n\n\nAbstract content.", "\n".join(texts))
                self.assertFalse(paragraphs[abstract + 2].paragraph_format.page_break_before)
                self.assertFalse(paragraphs[abstract + 2]._p.xpath("./w:pPr/w:sectPr"))

    def test_priority_declaration_and_categories(self):
        details = dict(country="SE", application_number="1234-5", filing_date="2024-07-11",
                       applicant_name="Original applicant", title="Earlier title", ipc="B01")
        text = document_text("1", dict(priority_details=details))
        for v in ("Original applicant", "Earlier title", "B01", "11 July 2024",
                  "Other than Natural Person (", "Others ("):
            self.assertIn(v, text)
        self.assertNotIn("☑", text)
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
        for row in doc.tables[-1].rows:
            for cell in row.cells:
                self.assertEqual(cell._tc.xpath("./w:tcPr/w:vAlign/@w:val"), ["center"])
                self.assertTrue(all(p.alignment == 1 for p in cell.paragraphs))
                self.assertTrue(all(p.text.strip() for p in cell.paragraphs))
        for count, verb in ((1, "is"), (2, "are")):
            text = document_text("5", dict(data, inventors=people*count))
            self.assertIn("CN", text)
            self.assertNotIn("China", text)
            self.assertRegex(text.replace("\n", " "), r"Dated\s+[^\n]+\s+" + verb + r"\b")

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
        for p in doc.element.xpath(".//w:p"):
            if "".join(p.xpath(".//w:t/text()")).startswith(("(a) Name:", "(b) Nationality:", "(c) Address:")):
                self.assertFalse(p.xpath("./w:pPr/w:framePr"))
                self.assertEqual(p.xpath("./w:pPr/w:ind/@w:right"), ["240"])

    def test_form18_bold_fields_and_independent_dates(self):
        from docx.text.run import Run
        data = dict(applicants=[dict(name="Alpha Test AB", nationality="SE", address="1 Example Road")],
                    application_number="202617123456", filing_date="17/07/2026",
                    signing_date="06/07/2026", title_of_invention="EXAMPLE SENSOR",
                    firm_name="Sample IP Firm", firm_address="2 Example Road")
        doc = Document(BytesIO(fill_form("18", data)))
        for value in ("Alpha Test AB", "202617_______", "17/07/2026", "EXAMPLE SENSOR",
                      "Sample IP Firm", "2 Example Road.", "06th day of July, 2026"):
            runs = [r for r in doc.element.xpath(".//w:r") if r.xpath("./w:t/text()") == [value]]
            self.assertTrue(runs, value)
            if value == "Alpha Test AB":
                self.assertFalse(Run(runs[0], doc).bold)
                self.assertTrue(Run(runs[1], doc).bold)
            else:
                self.assertTrue(all(Run(r, doc).bold for r in runs), value)
        self.assertNotIn("202617123456", "".join(doc.element.xpath(".//w:t/text()")))

    def test_form5_application_number_and_filing_date_are_bold(self):
        from docx.text.run import Run
        data = dict(application_number="202617123456", filing_date="17/07/2026",
                    inventors=[dict(name="Example", nationality="SE", address="1 Example Road")])
        doc = Document(BytesIO(fill_form("5", data)))
        for value in ("202617_______", "17th July, 2026"):
            run = next(r for r in doc.element.xpath(".//w:r") if r.xpath("./w:t/text()") == [value])
            self.assertTrue(Run(run, doc).bold, value)
        for value in ("SE", "1 Example Road."):
            run = next(r for r in doc.element.xpath(".//w:r") if r.xpath("./w:t/text()") == [value])
            self.assertFalse(Run(run, doc).bold, value)

    def test_pct_validation_prevents_priority_numbers_and_recovers_valid_values(self):
        from api import _extract
        for value in ("EP2025069885", "WO2024116111", "2430369-5"):
            with self.assertRaisesRegex(ValueError, "must include PCT"):
                fill_form("1", dict(international_application_no=value))
        for value in ("PCT/EP2025/069885", "IB/PCT/US2024/123456"):
            self.assertIn(value, document_text("1", dict(international_application_no=value)))
        result = _extract._merge(dict(international_application_no="2430369-5"),
                                 dict(international_application_no="PCT/EP2025/069885"))
        self.assertEqual(result["international_application_no"], "PCT/EP2025/069885")

    def test_specification_keeps_its_own_title_and_right_aligned_signing_block(self):
        from docx.text.run import Run
        src = Document()
        for text in ("FIELD OF THE INVENTION", "Source body.", "CLAIMS", "1. A sensor.",
                     "ORIGINAL SOURCE TITLE", "", "ABSTRACT", "Abstract content."):
            src.add_paragraph(text)
        buf = BytesIO()
        src.save(buf)
        firm = dict(agent_name="TEST AGENT", agent_inpa="9999", signing_agent_signature=SignatureTests.signature())
        data = dict(title_of_invention="DIFFERENT COVER TITLE", applicants=[dict(name="Example AB")],
                    signing_date="28/10/2026", include_signature=True,
                    specification=base64.b64encode(buf.getvalue()).decode())
        with patch("api._forms._resolve_firm",return_value=firm):
            doc=Document(BytesIO(fill_form("2",data)))
        texts=[p.text for p in doc.paragraphs]
        self.assertNotIn("DIFFERENT COVER TITLE", texts)
        self.assertEqual(next(t for t in texts if t.strip()), "FIELD OF THE INVENTION")
        signature=doc.paragraphs[texts.index("1. A sensor.")+1]
        self.assertEqual(signature.alignment,2)
        for text in ("FOR EXAMPLE AB", "Test Agent", "Regd. Patent Agent [IN/PA-9999]", "Dated: 28th October, 2026"):
            self.assertIn(text,signature.text)
        self.assertNotIn("ORIGINAL SOURCE TITLE",signature.text)
        self.assertEqual(texts[texts.index("ABSTRACT"):],["ABSTRACT","","ORIGINAL SOURCE TITLE","","Abstract content."])
        claims=doc.paragraphs[texts.index("We Claim:")]
        self.assertTrue(claims.runs[0].bold)
        self.assertFalse(claims.runs[0].underline)

    def test_compact_international_number(self):
        from api._ro101 import parse_request
        result = parse_request(["PCT REQUEST\nInternational Application No. EP2025069885\nFiling Date (11.07.2025)\nRO/EP"])
        self.assertEqual(result["international_application_no"], "PCT/EP2025/069885")
        self.assertIn("EP2025069885", result["_inferred"]["international_application_no"])
        from api import _extract
        checked = _extract._post_process(result)
        self.assertNotIn("international_application_no", checked.get("_invalid_fields", {}))
        self.assertIn("PCT/EP2025/069885", document_text("1", checked))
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
            self.assertFalse(Document(BytesIO(fill_form("2", data))).inline_shapes)
            data["specification"] = base64.b64encode(buf.getvalue()).decode()
            doc = Document(BytesIO(fill_form("2", data)))
        self.assertEqual(len(doc.inline_shapes), 1)
        texts = [p.text for p in doc.paragraphs]
        self.assertIn("No number.", texts)
        self.assertEqual(texts[-5:], ["ABSTRACT", "", "SENSOR", "", "A pH sensor."])
        self.assertEqual(texts[texts.index("1. A sensor.") + 1], "")
        signer = doc.paragraphs[texts.index("2. The sensor of claim 1.") + 1]
        self.assertIn("Regd. Patent Agent [IN/PA-9999]", signer.text)
        self.assertTrue(next(r for r in signer.runs if "Regd. Patent Agent" in r.text).bold)

    def test_form2_preamble_abstract_spacing_and_applicant(self):
        src = Document()
        for text in ("Description", "Example", "CLAIMS", "1. A sensor.", "ABSTRACT", "",
                     "Sensor", "", "A pH sensor."):
            src.add_paragraph(text)
        buf = BytesIO()
        src.save(buf)
        data = dict(title_of_invention="Sensor", applicants=[dict(name="Example AB", nationality="SE",
                                                                  address="Uppsala, Sweden")])
        for attached in (False, True):
            if attached:
                data["specification"] = base64.b64encode(buf.getvalue()).decode()
            doc = Document(BytesIO(fill_form("2", data)))
            rows = doc.tables[0].rows
            self.assertEqual([c.text.strip() for c in rows[4].cells], ["Example AB", "SE", "Uppsala, Sweden."])
            preamble = rows[-1].cells[0].paragraphs
            self.assertEqual([p.text for p in preamble[:2]], ["", "COMPLETE SPECIFICATION"])
            self.assertTrue(preamble[2].text.startswith("The following specification"))
            self.assertEqual(rows[0].cells[0].paragraphs[0].text, "FORM 2")
            if attached:
                self.assertEqual([p.text for p in doc.paragraphs[-5:]], ["ABSTRACT", "", "SENSOR", "", "A pH sensor."])
                for p in doc.paragraphs:
                    self.assertEqual(p.paragraph_format.space_before, 0)
                    self.assertEqual(p.paragraph_format.space_after, 0)
