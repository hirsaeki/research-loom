"""Issue #632: 正式Word組版の付録構造化・表見出し孤立防止・脚注・太字・改行のテスト。"""

from __future__ import annotations

import io
import json
import pathlib
import unittest
import zipfile
from xml.etree import ElementTree as ET

from plugins.local_application.misco import formal_report
from plugins.local_application.publication import publication_docx

CI_WINDOWS = True

REPO = pathlib.Path(__file__).resolve().parents[2]
SPEC_PATH = (
    REPO
    / "profiles"
    / "publication"
    / "misco"
    / "1.6.0"
    / "resources"
    / "publication-formal-spec.json"
)
W = publication_docx.W
NS = {"w": W}
PNG_1X1 = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
    b"\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
)


class TestIssue632FormalDocxImprovements(unittest.TestCase):
    """Issue #632 の7項目が本体モジュールで正しく動作することを検証する。"""

    def _layout(self) -> dict:
        spec = json.loads(SPEC_PATH.read_text(encoding="utf-8"))
        layout = dict(spec["formal_spec_profile"]["docx_layout"])
        layout["formal_document"] = True
        return layout

    def test_table_header_keep_next_and_inline_bold(self) -> None:
        # 2行以上の表では先頭行セル段落にkeepNextが付与され、本文行には不要に付かない
        tbl = ET.fromstring(
            f'<root xmlns:w="{W}">'
            + publication_docx.table_xml([["列A", "列B"], ["値1", "値2"]], inline_bold=True)
            + "</root>"
        )[0]
        rows = tbl.findall("w:tr", NS)
        self.assertEqual(len(rows), 2)
        for p in rows[0].findall(".//w:p", NS):
            self.assertIsNotNone(p.find("w:pPr/w:keepNext", NS))
        for p in rows[1].findall(".//w:p", NS):
            self.assertIsNone(p.find("w:pPr/w:keepNext", NS))

        # inline_bold=True で **...** が太字ランになり、False ではそのまま残る
        bold_p = ET.fromstring(
            f'<root xmlns:w="{W}">'
            + publication_docx.paragraph_xml("通常**太字**通常", "body", inline_bold=True)
            + "</root>"
        )[0]
        runs = bold_p.findall("w:r", NS)
        self.assertEqual(
            ["".join(t.text or "" for t in r.findall("w:t", NS)) for r in runs],
            ["通常", "太字", "通常"],
        )
        self.assertIsNone(runs[0].find("w:rPr/w:b", NS))
        self.assertIsNotNone(runs[1].find("w:rPr/w:b", NS))
        self.assertIsNone(runs[2].find("w:rPr/w:b", NS))

        plain_p = ET.fromstring(
            f'<root xmlns:w="{W}">'
            + publication_docx.paragraph_xml("通常**太字**通常", "body", inline_bold=False)
            + "</root>"
        )[0]
        self.assertEqual(
            "".join(t.text or "" for t in plain_p.iter(f"{{{W}}}t")),
            "通常**太字**通常",
        )

    def test_formal_report_structured_appendix_breaks_footnote_and_cover_title(self) -> None:
        layout = self._layout()
        body_docx = publication_docx.docx_bytes(
            [
                ("title", "AIの進化とMISCO企業への影響"),
                ("heading1", "第１章　はじめに"),
                ("body", "本文の記述です__FN1__。**重要な強調**を含みます。"),
            ],
            layout=layout,
        )
        report = {
            "title": "AIの進化とMISCO企業への影響",
            "cover_title": "AIの進化と\nMISCO企業への影響",
            "subtitle": "",
            "research_kind": "research_theme",
            "created_month": "2027-02",
            "report_number": "",
            "abstract": "要旨の段落です。",
            "appendices": [
                {
                    "title": "付録１　構造化付録テスト",
                    "blocks": [
                        {"kind": "heading2", "text": "付１－１　節見出し"},
                        {"kind": "heading3", "text": "設問：小見出し"},
                        {"kind": "paragraph", "text": "付録の**太字**段落。"},
                        {"kind": "table", "rows": [["項目", "内容"], ["A", "値"]]},
                        {
                            "kind": "image",
                            "data": PNG_1X1,
                            "width": 100,
                            "height": 80,
                            "caption": "図付１－１　構成図",
                            "source_text": "（出典）テスト作成。",
                        },
                    ],
                },
                {
                    "title": "付録２　プレーンテキスト互換テスト",
                    "content": "従来の文字列コンテンツもそのまま動作する。",
                },
            ],
            "activity_record": "活動記録。",
            "roster": "名簿。",
            "footnotes": [
                {"marker": "__FN1__", "text": "脚注テスト https://example.com/very-long-url"},
            ],
            "structure": [],
        }

        assembled = formal_report.assemble(body_docx, report, group="M", layout=layout)
        self.assertEqual(formal_report.inspect_formal(assembled, report, "M", layout), [])

        with zipfile.ZipFile(io.BytesIO(assembled)) as archive:
            doc = ET.fromstring(archive.read("word/document.xml"))
            styles = ET.fromstring(archive.read("word/styles.xml"))
            notes = ET.fromstring(archive.read("word/footnotes.xml"))
            rels = ET.fromstring(archive.read("word/_rels/document.xml.rels"))
            self.assertIn("word/media/appendix-image-1.png", archive.namelist())

        # 1. 付録見出しスタイルとFormalFootnote左揃えの確認
        fn_jc = styles.find('w:style[@w:styleId="FormalFootnote"]/w:pPr/w:jc', NS)
        self.assertIsNotNone(fn_jc)
        assert fn_jc is not None
        self.assertEqual(fn_jc.get(f"{{{W}}}val"), "left")
        for st_id in ("FormalAppendixHeading2", "FormalAppendixHeading3"):
            self.assertIsNotNone(styles.find(f'w:style[@w:styleId="{st_id}"]/w:pPr/w:keepNext', NS))

        # 2. 付録区切り（2件目以降のFormalAppendixTitle）にpageBreakBeforeが付いている
        app_titles = [
            p
            for p in doc.findall(".//w:body/w:p", NS)
            if (st := p.find("w:pPr/w:pStyle", NS)) is not None
            and st.get(f"{{{W}}}val") == "FormalAppendixTitle"
        ]
        self.assertEqual(len(app_titles), 4)  # 付録1, 付録2, 研究会活動記録, 研究会名簿
        self.assertIsNone(app_titles[0].find("w:pPr/w:pageBreakBefore", NS))
        for p in app_titles[1:]:
            self.assertIsNotNone(p.find("w:pPr/w:pageBreakBefore", NS))

        # 3. 構造化付録の見出し・表・図版が正しく出力されている
        h2_texts = [
            "".join(t.text or "" for t in p.iter(f"{{{W}}}t"))
            for p in doc.findall(".//w:body/w:p", NS)
            if (st := p.find("w:pPr/w:pStyle", NS)) is not None
            and st.get(f"{{{W}}}val") == "FormalAppendixHeading2"
        ]
        self.assertEqual(h2_texts, ["付１－１　節見出し"])
        self.assertEqual(len(doc.findall(".//w:body/w:tbl", NS)), 1)
        self.assertTrue(any(rel.get("Target") == "media/appendix-image-1.png" for rel in rels))

        # 4. 表紙タイトルの明示改行が2段落へ展開されている
        v_ns = "urn:schemas-microsoft-com:vml"
        theme_shape = next(
            s for s in doc.iter(f"{{{v_ns}}}shape") if s.get("id") == "MiscoCover_theme"
        )
        theme_lines = [
            "".join(t.text or "" for t in p.iter(f"{{{W}}}t"))
            for p in theme_shape.findall(".//w:p", NS)
        ]
        self.assertEqual(theme_lines, ["AIの進化と", "MISCO企業への影響"])

        # 5. ネイティブ脚注がfootnotes.xmlへ書き込まれている
        note_el = notes.find('w:footnote[@w:id="1"]', NS)
        self.assertIsNotNone(note_el)
        assert note_el is not None
        self.assertIn(
            "https://example.com/very-long-url",
            "".join(t.text or "" for t in note_el.iter(f"{{{W}}}t")),
        )

        # 6. MISCO 1.6.0既定レイアウトのままで本文・付録の**...**が太字ランとして反映されている
        bold_run_texts = [
            "".join(t.text or "" for t in r.findall("w:t", NS))
            for r in doc.findall(".//w:body//w:r", NS)
            if r.find("w:rPr/w:b", NS) is not None
        ]
        self.assertIn("重要な強調", bold_run_texts)
        self.assertIn("太字", bold_run_texts)


if __name__ == "__main__":
    unittest.main()
