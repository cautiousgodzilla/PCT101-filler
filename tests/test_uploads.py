"""Run with python -m unittest discover -s tests. No external API calls."""
import base64
from io import BytesIO
from pathlib import Path
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from docx import Document
from docx.shared import Cm, Pt, RGBColor
from PIL import Image

from api import _extract
from api._forms import build_zip, fill_form
from api._ro101 import parse_request


class UploadTests(unittest.TestCase):
    def test_inference_provenance_follows_values(self):
        derived = {
            "priority_details": {"applicant_name": "Example", "_inferred": {"applicant_name": "Assignee"}},
            "applicants": [{"name": "Example", "_inferred": {"name": "Listed assignee"}}],
            "category_of_applicant": "Natural Person",
            "_inferred": {"category_of_applicant": "Name"},
        }
        explicit = {
            "priority_details": {"applicant_name": "Original filer"},
            "applicants": [{"name": "EXAMPLE", "nationality": "CA"}],
            "category_of_applicant": "Startup",
        }
        for sources in [(derived, explicit), (explicit, derived)]:
            merged = _extract._merge(*sources)
            self.assertEqual(merged["category_of_applicant"], "Startup")
            self.assertEqual(merged["priority_details"]["applicant_name"], "Original filer")
            self.assertEqual(merged["applicants"][0]["name"], "EXAMPLE")
            for item in (merged, merged["priority_details"], merged["applicants"][0]):
                self.assertNotIn("_inferred", item)

    def test_translation_provenance_survives_merges_without_duplicating_people(self):
        original = dict(title_of_invention="测试", applicants=[dict(name="原名", address="原地址")])
        english = dict(title_of_invention="Test", _translated={"title_of_invention": "测试"},
                       applicants=[dict(name="English Name", address="English Address",
                                        _translated={"name": "原名", "address": "原地址"})])
        for a,b in ((original,english),(english,original)):
            result = _extract._post_process(_extract._merge(a,b))
            self.assertEqual(result["title_of_invention"], "Test")
            self.assertEqual(result["_translated"]["title_of_invention"], "测试")
            self.assertEqual(len(result["applicants"]), 1)
            self.assertEqual(result["applicants"][0]["address"], "English Address")
            self.assertEqual(result["applicants"][0]["_translated"]["name"], "原名")
        explicit = dict(applicants=[dict(name="English Name", address="Source English Address")])
        result = _extract._merge(english, explicit)["applicants"][0]
        self.assertEqual(result["address"], "Source English Address")
        self.assertNotIn("address", result.get("_translated", {}))

    def test_translation_flags_are_validated_and_do_not_appear_in_forms(self):
        source = dict(title_of_invention="Sensor", _translated={"title_of_invention": "原文",
                      "unknown": "x", "publication_date": None},
                      applicants=[dict(name="English Name", address="Street",
                                       _translated={"name": "原名", "address": "Street"})])
        result = _extract._post_process(source)
        self.assertEqual(result["_translated"], {"title_of_invention": "原文"})
        self.assertEqual(result["applicants"][0]["_translated"], {"name": "原名"})
        for num in ("1","2","3","5","18"):
            doc = Document(BytesIO(fill_form(num, result)))
            text = "".join(doc.element.xpath(".//w:t/text()"))
            self.assertNotIn("原文", text)
            self.assertNotIn("原名", text)
            self.assertNotIn("Translated", text)
            self.assertFalse(doc.element.xpath(".//w:highlight"))

    def test_request(self):
        data = parse_request(["""PCT REQUEST
0-1 International Application No. PCT/GB2024/000001
0-2 International Filing Date 1 May 2024 (01.05.2024)
Title of Invention WATER SENSOR
II Applicant
II-1 This person is Applicant only
II-4 Name Example Limited
II-5 Address 123 Road,
London
United Kingdom
II-6 State of nationality GB
II-7 State of residence GB
III-1 Applicant and/or inventor
III-1-1 This person is Inventor only
III-1-4 Name (LAST, First) EXAMPLE, Alex
III-1-5 Address One Road
United Kingdom
IV-1 Agent or common representative
IV-1-1 Name Do not import
IX Check list Number of sheets
IX-2 Description 15
IX-3 Claims 3
"""])
        self.assertEqual(data["applicants"][0]["nationality"], "GB")
        self.assertEqual(data["inventors"][0]["name"], "Alex EXAMPLE")
        self.assertEqual(data["inventors"][0]["address"], "One Road, United Kingdom")
        self.assertFalse(data["inventors"][0]["nationality"])
        self.assertEqual(data["claims_pages_listed"], 3)
        self.assertTrue(data["is_ro101"])
        self.assertIn("category_of_applicant", data["_inferred"])

    @patch.object(_extract, "_api_key", return_value="test")
    @patch.object(_extract, "_ollama_extract", side_effect=TimeoutError())
    def test_timeout(self, model, key):
        result = _extract.extract_patent_data(biblio_text="Unusable source")
        self.assertEqual(result["_meta"]["status"], "empty")
        self.assertFalse(result["_meta"]["ollama"])

    @staticmethod
    def _pages(*texts):
        import pymupdf
        with pymupdf.open() as pdf:
            for text in texts:
                page = pdf.new_page()
                if text:
                    page.insert_text((60, 80), text)
            return [("application/pdf", pdf.tobytes(), "sample.pdf")]

    @patch.object(_extract, "_api_key", return_value="test")
    @patch("api._ro101.ocr_page")
    @patch.object(_extract, "_ollama_extract")
    def test_per_page_vision(self, model, ocr, key):
        model.side_effect = [
            {"title_of_invention": "Sensor", "inventors": [{"name": "Alex Wu", "address": "London"}]},
            TimeoutError(),
            {"inventors": [{"name": "WU, Alex", "address": "London", "nationality": "GB"},
                           {"name": "Lee", "address": "Rome"}]},
            {"page_has_fields": False},
        ]
        ocr.return_value = "PCT REQUEST\nTitle of Invention OTHER\nII Applicant\nIX Check list Number of sheets\nIX-2 Description 17"
        result = _extract.extract_patent_data(pdfs=self._pages("Support text", "", "", ""))
        self.assertEqual(model.call_count, 4)
        self.assertEqual([len(c.kwargs["pdf_images"]) for c in model.call_args_list], [1]*4)
        self.assertTrue(model.call_args_list[0].kwargs["pdf_text"].startswith("Support text\n"))
        self.assertIn("PCT REQUEST", model.call_args_list[1].kwargs["pdf_text"])
        self.assertEqual(ocr.call_count, 4)  # scanned roles are checked even on successful pages
        self.assertEqual(result["title_of_invention"], "Sensor")
        self.assertEqual(result["description_pages"], 17)
        self.assertEqual(len(result["inventors"]), 2)
        self.assertEqual(result["inventors"][0]["nationality"], "GB")
        self.assertEqual(result["_meta"]["status"], "partial")
        self.assertEqual(result["_meta"]["documents"][0]["pages"][1]["vision"], "timeout")
        self.assertTrue(result["_meta"]["ollama"])

    @patch.object(_extract, "_api_key", return_value=None)
    def test_bad_pdf(self, key):
        result = _extract.extract_patent_data(pdfs=[("application/pdf", b"")])
        self.assertEqual(result["_meta"]["status"], "empty")

    @patch.object(_extract, "_api_key", return_value="test")
    @patch("api._ro101.ocr_page")
    @patch.object(_extract, "_ollama_extract")
    def test_roles_checked_before_merging(self, model, ocr, key):
        dual = "PCT REQUEST\nThis person is Applicant and inventor\nName Chris Wu\nAddress Cambridge"
        partial = ("PCT REQUEST\nThis person is Inventor only\nName Lee\nAddress London\n"
                   "This person is unreadable\nName Kim\nAddress London")
        ocr.side_effect = [dual, partial]
        model.side_effect = [
            {"applicants": [{"name": "Chris Wu", "address": "Cambridge, UK"}]},
            {"applicants": [{"name": "Lee", "address": "London"}, {"name": "Kim", "address": "London"}]},
        ]
        data = _extract.extract_patent_data(pdfs=self._pages("", ""))
        self.assertEqual([a["name"] for a in data["applicants"]], ["Chris Wu", "Kim"])
        self.assertEqual([a["name"] for a in data["inventors"]], ["Chris Wu", "Lee"])
        self.assertEqual(data["applicants"][0]["address"], "Cambridge, UK")
        self.assertTrue(any("unclear" in s for s in data["_meta"]["notes"]))

    @patch.object(_extract, "_api_key", return_value="test")
    @patch("api._ro101.ocr_page")
    @patch.object(_extract, "_ollama_extract")
    def test_continuation_inventors_are_not_extra_applicants(self, model, ocr, key):
        def person(name):
            return dict(name=name, address="Address returned by vision")
        # Simulate vision double-listing all three inventors on the continuation sheet.
        extra = [person(n) for n in ("Alex Lane", "Sam Chen", "Robin Reed")]
        ocr.side_effect = [
            "PCT REQUEST\nII Applicant\nThis person is Applicant only\nName Example Limited\n"
            "State of nationality IN\nApplicant and/or inventor\nThis person is Inventor only\n"
            "Name (LAST, First) Wu, Chris",
            "PCT REQUEST\n" + "\n".join("Applicant and/or inventor\nThis person is Inventor only\nName "
                                       + p["name"] for p in extra),
            "PCT REQUEST\nCheck list Number of sheets\nDescription 18",
            "PCT REQUEST\nSignature of applicant, agent or representative\nName Signature only",
        ]
        model.side_effect = [
            {"applicants": [person("Example Ltd")], "inventors": [person("Wu, Chris")]},
            {"applicants": extra, "inventors": extra},
            {"page_has_fields": False},
            {"applicants": [person("Signature only")]},
        ]
        data = _extract.extract_patent_data(pdfs=self._pages("", "", "", ""))
        self.assertEqual(model.call_count, 4)
        self.assertEqual([a["name"] for a in data["applicants"]], ["Example Limited"])
        self.assertEqual(data["applicants"][0]["nationality"], "IN")
        self.assertEqual([i["name"] for i in data["inventors"]],
                         ["Chris Wu"] + [p["name"] for p in extra])
        self.assertTrue(data["_meta"]["documents"][0]["pages"][1]["role_correction"])
        self.assertTrue(data["_meta"]["documents"][0]["pages"][3]["role_correction"])

    @patch.object(_extract, "_api_key", return_value="test")
    @patch("api._ro101.ocr_page")
    @patch.object(_extract, "_ollama_extract")
    def test_selectable_text_survives_vision_failure(self, model, ocr, key):
        model.side_effect = [TimeoutError(), {"title_of_invention": "Sensor"}]
        result = _extract.extract_patent_data(pdfs=self._pages("Selectable text\n" * 10))
        self.assertEqual(model.call_count, 2)
        self.assertNotIn("pdf_images", model.call_args.kwargs)
        self.assertIn("Selectable text", model.call_args.kwargs["pdf_text"])
        self.assertEqual(result["title_of_invention"], "Sensor")
        ocr.assert_not_called()

    @patch.object(_extract, "_api_key", return_value="test")
    @patch("api._ro101.ocr_page")
    @patch.object(_extract, "_ollama_extract")
    def test_ocr_fills_missing_address_only(self, model, ocr, key):
        model.return_value = {"applicants": [{"name": "Example Limited", "nationality": "GB"}]}
        ocr.return_value = ("PCT REQUEST\nII-1 This person is Applicant only\n"
                            "II-4 Name Example Limited\nII-5 Address Example Street\n"
                            "II-6 State of nationality CA")
        result = _extract.extract_patent_data(pdfs=self._pages(""))
        ocr.assert_called_once()
        self.assertEqual(result["applicants"][0]["address"], "Example Street")
        self.assertEqual(result["applicants"][0]["nationality"], "GB")

    @patch.object(_extract, "_api_key", return_value="test")
    @patch("api._ro101.ocr_page")
    @patch.object(_extract, "_ollama_extract")
    def test_recorded_agent_failure_is_removed_and_compact_number_normalized(self, model, ocr, key):
        ocr.side_effect = [
            "PCT REQUEST\nInternational Application No. EP2025069885\nFiling Date (11.07.2025)\nRO/EP\n"
            "II Applicant\nThis person is Applicant only\nName Sample AB\nAddress Uppsala, Sweden\n"
            "State of nationality SE\nState of residence SE\n"
            "Applicant and/or inventor\nThis person is Inventor only\nName Inventor Example\nAddress Uppsala, Sweden",
            "PCT REQUEST\nIV-1 Agent or common representative\nName Example Patent AB\n"
            "Priority claim of earlier national application\nFiling date (11.07.2024)\nNumber 2430369-5\nCountry or Member of WTO SE",
            "PCT REQUEST\nCheck list Number of sheets\nDescription 14\nClaims 2\nAbstract 1",
            "PCT REQUEST\nFOR RECEIVING OFFICE USE ONLY",
        ]
        model.side_effect = [
            dict(title_of_invention="Example invention", international_application_no="EP2025069885",
                 applicants=[dict(name="Sample AB"),dict(name="Example Patent AB")]),
            dict(applicants=[dict(name="Example Patent AB")]),
            dict(page_has_fields=False),
            dict(applicants=[dict(name="Wrong signature name")]),
        ]
        result = _extract.extract_patent_data(pdfs=self._pages("","","",""))
        self.assertEqual(result["international_application_no"],"PCT/EP2025/069885")
        self.assertEqual([a["name"] for a in result["applicants"]],["Sample AB"])
        self.assertEqual([a["name"] for a in result["inventors"]],["Inventor Example"])
        self.assertEqual(result["priority_details"]["application_number"],"2430369-5")
        self.assertEqual(result["claims_pages_listed"],2)
        self.assertEqual(ocr.call_count,4)
        self.assertIn("EP2025069885",result["_inferred"]["international_application_no"])

    @patch.object(_extract, "_api_key", return_value="test")
    @patch("api._ro101.ocr_page")
    @patch.object(_extract, "_ollama_extract")
    def test_all_local_pages_are_read_before_cloud_exhausts_budget(self, model, ocr, key):
        clock=[0]
        ocr.side_effect=[
            "PCT REQUEST\nThis person is Applicant only\nName Sample AB",
            "PCT REQUEST\nAgent or common representative\nName Example Patent AB",
            "PCT REQUEST\nCheck list Number of sheets\nDescription 14\nClaims 2\nAbstract 1",
            "PCT REQUEST\nFOR RECEIVING OFFICE USE ONLY"]
        def slow_cloud(**kwargs):
            self.assertEqual(ocr.call_count,4)
            clock[0]=100
            return dict(title_of_invention="Example", applicants=[dict(name="Example Patent AB")])
        model.side_effect=slow_cloud
        with patch.object(_extract,"monotonic",side_effect=lambda:clock[0]):
            result=_extract.extract_patent_data(pdfs=self._pages("","","",""))
        self.assertEqual(ocr.call_count,4)
        self.assertEqual(model.call_count,1)
        self.assertEqual(result["description_pages"],14)
        self.assertEqual([a["name"] for a in result["applicants"]],["Sample AB"])

    @patch.dict("os.environ", {"OCR_TOTAL_TIMEOUT_SECONDS": "90", "OLLAMA_TOTAL_TIMEOUT_SECONDS": "120"})
    @patch.object(_extract, "_api_key", return_value="test")
    @patch("api._ro101.ocr_page")
    @patch.object(_extract, "_ollama_extract")
    def test_slow_ocr_across_files_does_not_consume_ai_budget(self, model, ocr, key):
        clock = [0.0]
        def slow_ocr(page):
            clock[0] += 25
            return "PCT REQUEST\nCheck list Number of sheets\nDescription 14\nClaims 2\nAbstract 1"
        def cloud(**kwargs):
            self.assertEqual(ocr.call_count, 4)  # both PDFs prepared before any AI
            self.assertEqual(kwargs["deadline"], 190)  # 100 + 120 minus translation reserve
            self.assertGreaterEqual(kwargs["deadline"] - clock[0], 30)
            clock[0] += 20  # useful responses slower than the removed 12s cap
            return dict(title_of_invention="Example", page_has_fields=True)
        ocr.side_effect = slow_ocr
        model.side_effect = cloud
        pdfs = self._pages("", "") + self._pages("", "")
        with patch.object(_extract, "monotonic", side_effect=lambda: clock[0]):
            data = _extract.extract_patent_data(pdfs=pdfs)
        self.assertEqual(model.call_count, 4)
        self.assertEqual(data["_meta"]["vision_pages"], 4)
        self.assertEqual(data["_meta"]["timing"]["preparation_seconds"], 100)
        self.assertEqual(data["_meta"]["timing"]["ai_seconds"], 80)
        self.assertEqual(data["description_pages"], 14)
        self.assertTrue(all(p["vision"] == "read" for d in data["_meta"]["documents"] for p in d["pages"]))

    @patch.dict("os.environ", {"OCR_TOTAL_TIMEOUT_SECONDS": "5", "OLLAMA_TOTAL_TIMEOUT_SECONDS": "120"})
    @patch.object(_extract, "_api_key", return_value="test")
    @patch("api._ro101.ocr_page")
    @patch.object(_extract, "_ollama_extract")
    def test_exhausted_ocr_budget_still_allows_cloud_and_translation(self, model, ocr, key):
        clock = [0.0]
        def slow_ocr(page):
            clock[0] = 80  # native OCR can overrun its between-page soft limit
            return "Unreadable role rows"
        def cloud(**kwargs):
            self.assertEqual(kwargs["deadline"], 170)
            return dict(title_of_invention="测试")
        def translate(data, text, deadline, notes):
            self.assertEqual(deadline, 200)  # full independent AI phase, not start+55
            data["title_of_invention"] = "Test"
            return False
        ocr.side_effect = slow_ocr
        model.side_effect = cloud
        with patch.object(_extract, "monotonic", side_effect=lambda: clock[0]), \
                patch.object(_extract, "_ensure_english", side_effect=translate):
            data = _extract.extract_patent_data(pdfs=self._pages("", ""))
        self.assertEqual(ocr.call_count, 1)
        self.assertEqual(model.call_count, 2)
        self.assertEqual(data["title_of_invention"], "Test")
        self.assertEqual(data["_meta"]["documents"][0]["pages"][1]["fallback"], "OCR time limit reached")

    @patch.object(_extract,"_api_key",return_value="test")
    @patch.object(_extract,"_ollama_json")
    def test_translation_is_rechecked_and_untranslated_values_cannot_enter_forms(self, chat, key):
        import time
        original="用于无线通信的方法和装置"
        for response, unresolved in [({"title_of_invention":"METHOD AND APPARATUS FOR WIRELESS COMMUNICATION"},False),
                                     ({"title_of_invention":original},True)]:
            chat.return_value=response
            result=dict(title_of_invention=original)
            notes=[]
            self.assertEqual(_extract._ensure_english(result,"",time.monotonic()+10,notes),unresolved)
            if unresolved:
                self.assertEqual(result["_translation_required"],["title_of_invention"])
                for form in ("1","2","3","5","18"):
                    self.assertRaisesRegex(ValueError,"English translation",fill_form,form,result)
            else:
                self.assertEqual(result["_translated"]["title_of_invention"],original)
                self.assertIn("METHOD AND APPARATUS",Document(BytesIO(fill_form("2",result))).tables[0].cell(1,0).text)
        chat.side_effect=TimeoutError()
        result=dict(title_of_invention=original)
        self.assertTrue(_extract._ensure_english(result,"",time.monotonic()+10,[]))

    def test_printed_english_is_not_labelled_a_translation(self):
        import time
        result=dict(applicants=[dict(name="EXAMPLE COMPANY LIMITED",_translated={"name":"示例公司"})])
        _extract._ensure_english(result,"Name EXAMPLE COMPANY LIMITED",time.monotonic()+1,[])
        self.assertNotIn("_translated",result["applicants"][0])

    def test_compact_number_requires_label_and_matching_receiving_office(self):
        for text in (
                "PCT REQUEST\nPriority claim of earlier national application\nNumber EP2025069885\nRO/EP",
                "PCT REQUEST\nInternational Application No. EP2025069885\nRO/US",
                "PCT REQUEST\nInternational Application No. WO2024116111\nRO/EP",
                "PCT REQUEST\nInternational Application No. EP2025069885"):
            result=parse_request([text])
            self.assertNotEqual(result.get("international_application_no"),"PCT/EP2025/069885")
            self.assertNotIn("international_application_no",result.get("_inferred",{}))

    def test_specification_format(self):
        doc = Document()
        doc.add_paragraph("A sensor")
        doc.add_paragraph("Technical field")
        p = doc.add_paragraph("[00")
        p.add_run("18] A probe.").font.color.rgb = RGBColor(0, 0, 255)
        doc.add_heading("Calibration routine", 2)
        doc.add_paragraph("The probe measures pH.")
        doc.add_paragraph("We claim:")
        doc.add_paragraph("1. A probe.")
        doc.add_paragraph("Abstract")
        doc.add_paragraph("A pH sensor.")
        src = BytesIO()
        doc.save(src)
        data = dict(title_of_invention="A sensor", specification=base64.b64encode(src.getvalue()).decode())
        result = Document(BytesIO(fill_form("2", data)))
        self.assertIn("A SENSOR", result.tables[0]._tbl.xml)
        paragraphs = result.paragraphs
        self.assertEqual([p.text for p in paragraphs], [
            "A sensor", "Technical field", "[0018] A probe.", "Calibration routine",
            "The probe measures pH.", "We Claim:", "1. A probe.", "ABSTRACT",
            "A pH sensor.",
        ])
        self.assertFalse(paragraphs[5].runs[0].underline)
        self.assertTrue(paragraphs[7].runs[0].underline)
        self.assertFalse(paragraphs[-1].runs[0].bold)
        self.assertFalse(paragraphs[-1].runs[0].font.all_caps)
        self.assertAlmostEqual(result.sections[-1].header_distance.cm, 1.25, places=2)
        self.assertAlmostEqual(result.sections[-1].footer_distance.cm, 1.25, places=2)
        for i in (0, 1, 3, 5, 7):
            for run in paragraphs[i].runs:
                self.assertTrue(run.bold)
                if i in (0, 7):
                    self.assertTrue(run.font.all_caps)
        for p in paragraphs:
            for run in p.runs:
                self.assertEqual(str(run.font.color.rgb), "000000")

    def test_form2(self):
        doc = Document()
        p = doc.add_paragraph("Sensor")
        p.paragraph_format.space_after = Pt(12)
        p.runs[0].bold = True
        p.runs[0].font.size = Pt(20)
        doc.add_table(1, 1).cell(0, 0).text = "Table text"
        img = BytesIO()
        Image.new("RGB", (25, 25), "blue").save(img, format="PNG")
        doc.add_picture(img)
        doc.add_section()
        doc.add_paragraph("Claims")
        doc.add_paragraph("A sensor.", style="List Number")
        src = BytesIO()
        doc.save(src)
        data = dict(specification=base64.b64encode(src.getvalue()).decode(),
                    applicants=[dict(name="First", address="Address A"), dict(name="Second", address="Address B")])
        archive = ZipFile(BytesIO(build_zip(["2", "5"], data)))
        for raw in [fill_form("2", data), archive.read("Form_2.docx")]:
            result = Document(BytesIO(raw))
            self.assertEqual(len(result.inline_shapes), 1)
            self.assertIn("Address B", result.tables[0]._tbl.xml)
            self.assertEqual(result.tables[1].cell(0, 0).text, "Table text")
            self.assertEqual(len(result.sections), 2)
            for section in result.sections:
                for attr, cm in [("top_margin", 4), ("left_margin", 4), ("right_margin", 3),
                                 ("bottom_margin", 3), ("page_width", 21), ("page_height", 29.7)]:
                    self.assertAlmostEqual(getattr(section, attr).cm, cm, places=2)
                self.assertIn('w:countBy="5"', section._sectPr.xml)
            para = result.paragraphs[0]
            self.assertTrue(para.paragraph_format.page_break_before)
            self.assertEqual(para.runs[0].font.name, "Times New Roman")
            self.assertEqual(para.runs[0].font.size, Pt(12))
            self.assertTrue(para.runs[0].bold)
            self.assertEqual(para.paragraph_format.space_after, Pt(0))
            self.assertEqual(para.paragraph_format.line_spacing, 1.5)
        self.assertNotIn("Sensor", Document(BytesIO(archive.read("Form_5.docx"))).element.xml)
        self.assertEqual(len(Document(BytesIO(fill_form("2", {}))).tables), 1)
        with self.assertRaises(ValueError):
            fill_form("2", {"specification": "invalid"})

    @unittest.skipUnless(Path("../file.pdf").exists(), "Optional local RO/101 scan unavailable")
    @patch.object(_extract, "_api_key", return_value=None)
    @patch.object(_extract, "_ollama_extract", side_effect=AssertionError("Unexpected cloud call"))
    def test_local_scan(self, model, key):
        data = _extract.extract_patent_data(pdfs=[("application/pdf", Path("../file.pdf").read_bytes())])
        model.assert_not_called()
        self.assertEqual(data["_meta"]["documents"][0]["ocr_pages"], 4)
        self.assertEqual(len(data["applicants"]), 1)
        self.assertEqual(len(data["inventors"]), 4)
        self.assertTrue(all(p["address"] for p in data["inventors"]))
        self.assertEqual(data["applicants"][0]["nationality"], "IN")
        self.assertEqual(data["priority_details"]["filing_date"], "30/11/2022")
        self.assertEqual(data["description_pages"], 18)
