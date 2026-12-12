"""Context, numbering and mandatory validator coverage for formal reports."""

import io
import unittest
import zipfile
from xml.etree import ElementTree as ET

from plugins.local_application.misco.publication_dialect import (
    MISCO_PUBLICATION_DIALECT,
    PUBLICATION_DIALECTS,
)
from plugins.local_application.publication.publication_pdf import coverage_review
from plugins.local_application.publication.publication_release_service import (
    PublicationReleaseService,
)
from tests.runtime.test_issue456_formal_rendering import representative_inspection


class MandatoryChecksTests(unittest.TestCase):
    def setUp(self):
        self.inspection = representative_inspection()
        self.policy = self.inspection["publication_policy"]
        self.service = PublicationReleaseService.__new__(PublicationReleaseService)
        self.service.dialects = PUBLICATION_DIALECTS

    def test_unknown_requirement_cannot_be_cleared_by_reviewer(self):
        coverage = self.policy["coverage"]
        coverage["items"].append(
            dict(
                coverage["items"][0],
                id="future-rule",
                force="must",
                consumer="validator",
                when="report",
            )
        )
        markdown, _, issues, checks = self.service._render(self.inspection)
        self.assertIn(b"UNVERIFIED_MUST: future-rule", markdown)
        self.assertTrue(any(i["code"] == "UNVERIFIED_MUST" and i["blocking"] for i in issues))
        self.assertEqual(checks["formal_specification"], "failed")
        digest = "sha256:" + "a" * 64
        review = {
            "pdf_digest": digest,
            "reviewer_id": "reviewer",
            "reviewed_at": "2026-12-12T00:00:00Z",
            "pages": [{"page": 1, "status": "passed", "rationale": "Synthetic"}],
            "checks": [{"check_id": "future-rule", "status": "passed", "rationale": "Synthetic"}],
        }
        result = coverage_review(
            coverage, self.policy, review, digest, 1, dialect=MISCO_PUBLICATION_DIALECT
        )
        self.assertIn("UNVERIFIED_MUST:future-rule", result["problems"])
        coverage["items"][-1]["when"] = "commissioned"
        self.assertEqual(self.service._render(self.inspection)[2], [])

    def test_mutated_formal_document(self):
        report = self.policy["formal_report"]
        report["appendices"] = [
            {
                "title": "付録Ｂ　調査",
                "blocks": [
                    {"kind": "heading2", "text": "Ｂ－１　集計"},
                    {"kind": "paragraph", "text": "表Ｂ－１－１を参照。"},
                    {
                        "kind": "table",
                        "caption": "表Ｂ－１－１　調査結果",
                        "source_text": "（出典）調査票",
                        "rows": [["回答"], ["有"]],
                        "explanatory_note": "注：集計値",
                    },
                ],
            }
        ]
        self.inspection["revision"]["sections"][1]["content"] += "図1-1-1を参照。"
        _, data, issues, _ = self.service._render(self.inspection)
        self.assertFalse(issues)
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            files = {n: archive.read(n) for n in archive.namelist()}
        xml = ET.tostring(ET.fromstring(files["word/document.xml"]), encoding="unicode")
        for old, new, expected in [
            ("表1-1-1", "表1-1", "manual-figures:number"),
            ("図1-1-1　値の比較", "図1-1-3　値の比較", "manual-figures:sequence"),
            ("表2-1-1", "表1-1-1", "manual-figures:duplicate"),
            ("表Ｂ－１－１　調査結果", "表Ｂ－１　調査結果", "manual-figures:number"),
            ("表Ｂ－１－１　調査結果", "表Ｃ－１－１　調査結果", "manual-figures:scope"),
            ("図1-1-1を参照", "図1-1-9を参照", "manual-figures:reference"),
            ("（出典）調査票", "調査票", "manual-bibliography:source"),
            ("表Ｂ－１－１　調査結果", "図Ｂ－１－１　調査結果", "manual-figures:order"),
            ('"superscript"', '"baseline"', "manual-footnotes:marker"),
            ('"eachPage"', '"continuous"', "footnote"),
            ("１－１　検証事項", "１－３　検証事項", "manual-headings:label"),
        ]:
            with self.subTest(new=new):
                self.assertTrue(old in xml, old)
                output = io.BytesIO()
                with zipfile.ZipFile(output, "w") as archive:
                    for name, raw in files.items():
                        archive.writestr(
                            name, xml.replace(old, new) if name == "word/document.xml" else raw
                        )
                problems = MISCO_PUBLICATION_DIALECT.inspect_formal_report(
                    output.getvalue(),
                    report,
                    "G",
                    self.policy["formal_spec_profile"]["docx_layout"],
                )
                self.assertTrue(any(p.startswith(expected) for p in problems), problems)
