# MISCO formal report validation (#636)

The 1.6.0 coverage resource has **19** mandatory clauses whose consumer includes
`validator`, including `cautions-citation` (Human/validator). The contract test
`tests/contracts/test_publication_mandatory_coverage.py` checks the actual IDs in
each shipped coverage resource. Profiles and their digests are unchanged.

The formal policy records `validator_requirements` in the build identity.
A scope describes the machine evidence available for a clause. It does not
certify the entire clause. An absent implementation has an empty scope and
produces `UNVERIFIED_MUST` in preview diagnostics. Final review also reports
an applicable unmapped clause even if the reviewer marked it passed.
Add the validator, scope, and a negative test together, then rebuild.
Rebuild older drafts before finalization or new approvals. Existing releases
and recovery records remain in place.

## Evidence map

Implementation names below refer to functions in the MISCO dialect and
Publication service. Test names are module stems under `tests/runtime`,
except the cover and TOC tests under `tests/unit/plugins/local_application`.

* D = `formal_report.inspect_formal`, tested by `test_issue456_formal_document`.
* M = `mandatory_checks.inspect`, invoked by the dialect on the assembled
  manuscript at preview and finalization, tested by `test_issue636_mandatory_checks`.
* R = `PublicationRenderMixin._render` and native DOCX verification,
  tested by `test_issue456_formal_rendering`.
* P = `publication_pdf.inspect_pdf` and `coverage_review`, tested by
  `test_issue456_formal_document` and `test_issue456_public_pdf`.
* F = PDF finalization and release binding, tested by `test_issue456_public_pdf`.

| Clause | Machine evidence and tests | Remaining review |
| --- | --- | --- |
| misco-structure | D/P section order, required strings, opening sides | Authenticity of roster and activity |
| misco-abstract | P two-page maximum | Management recommendation |
| misco-appendix-limit | P 50-page maximum | Confirm rendered boundary |
| misco-pdf | F actual PDF, receipt and review digests | Submission is separate |
| manual-page-layout | D/P page size, margins and grid | Actual Word line wrapping |
| manual-heading-breaks | D/M spacing and keep-with-next | Bottom-of-page orphans |
| manual-headings | R/M levels and labels in manuscript order | Heading meaning |
| manual-figures | R/M scope, sequence, references, adjacency and centering | Visual legibility and note-specific symbols |
| manual-footnotes | D/M identity, text, superscript and page restart | Rendered shoulder numbering |
| manual-bibliography | R/M resolved sources, full-width source marker | Bibliographic accuracy and justified omissions |
| manual-numbering | D/P restart and footer checks, also test_appendix_toc_profile | Copyright and distribution terms |
| fonts-heading-body | D/R font, size and indentation | Glyph fallback |
| fonts-front-matter | D title, author, TOC and cover | Final placement |
| fonts-formal-styles | D/R heading styles and body indents | Hanging indent appearance |
| fonts-exhibits | D/M caption and source typography | Actual line breaks |
| fonts-appendix-notes | D/M note and appendix styles | Superscript units and mixed scripts |
| template-structures | D/P sections, fields, grid and PDF text | Updated TOC entries |
| misco-cover-diagram | cover_profile.inspect_boxes, test_misco_cover_profile | Research-theme cover exceptions |
| cautions-citation | R citation identity resolution | Source fidelity, permissions and quotation scope |

## Exhibit conventions

Number tables and figures independently within a chapter and section. For
example, 表1-2-1 and 図1-2-1 may coexist. In a structured appendix titled
付録Ｂ with heading Ｂ－１, use 表Ｂ－１－１. Full-width digits and dashes are
normalized for comparison only. A reference may precede the exhibit.
A missing target or two-level reference is a defect. The validator never
renumbers manuscript text.

The native table sequence is caption, （出典）source, table and optional
note. A figure uses image, optional note, caption and （出典）source.
The existing structured appendix assembler accepts table caption, source_text
and explanatory_note fields. The public JSON input still accepts textual
appendices. It does not import arbitrary Word documents or embedded images.
Use the dialect's formal inspection entry point for manuscript validation.
The low-level layout inspector alone does not establish manuscript compliance.
