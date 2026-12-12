# Workspace layout (#637)

New workspaces have four directories. Only `.research-loom/` is managed internal
state. Never hand-edit it. The other directories are optional on open. Classify
files by purpose and mutability regardless of which skill produced them.

* `intake/` is the single human drop box. Keep received originals, questionnaires,
  revised DOCX files, imported research reports and official snapshots unchanged.
* `work/` holds editable chapter drafts, review notes, figures and conversions.
  Use `work/research/` for notes and comparisons. Accept direct edits as changes.
* `deliverables/` holds sharing copies, including chapter exports and memos.
  Publication release writes a digest-verified copy named by release ID here.
  A conflicting copy or write failure produces a warning. Preserve the conflict
  and retry the same approved release. The managed artifact and decision remain
  authoritative. Preview and chapter exports confer no release approval.
  `scripts/export_chapter_docx.py --input PATH` finds the nearest enclosing
  workspace or accepts `--workspace DIR`. Explicit `--output PATH` wins.

## Intake

The host runs `research-loom research-input scan --workspace DIR --json` on
session entry and after drops. It recursively registers new originals in place
with role `other` against the current snapshot, reuses verified registered
digests and reports individual failures. Successful registrations persist on
partial failure. Fix access or size issues and retry. The existing 8 MiB Project
Input bound applies. Use typed registration first for known roles. Legacy trees
below and reserved `chat/` and `material-sources/` staging are excluded.
Opening a workspace, resume and doctor never trigger registration.

For research and writing attachments the host reuses identical intake content
by SHA-256 or exclusively copies the original basename, adding a sequence on
collision. Verify bytes and register with host provenance. Leave one-off
diagnostics in the host. Project Input records provenance only. Research sources
still require Desktop Research capture and collection for evidence candidates.

## Offline migration and rollback

1. Stop all writers and close open handles. Record which top-level directories
   already exist. Run `research-loom doctor --workspace DIR --json`. Missing
   optional directories and mixed legacy paths only produce layout warnings.
   Resolve integrity errors separately.
2. Run `research-loom migrate-layout --workspace DIR --dry-run --json` (the
   default). Review every source, destination and SHA-256. Allow space for
   the copies. The operation rejects links, special files and existing target
   bundles. Leave legacy layouts untouched if the mapping is inappropriate.
3. Repeat with `--apply` instead of `--dry-run`. This creates missing role
   directories and copies files from `intake/working/` and `intake/chapters*/`
   under `work/legacy-intake/`, and `intake/publication/` under
   `deliverables/legacy-intake/`. Review old outputs before sharing.
   Each bundle includes `provenance.json` with the planned mapping. Only a
   successful command confirms verification of every source and copy.
4. Run doctor again. Original paths can occur inside pinned inputs and immutable
   history, so no originals move and no ledger, snapshot, binding or managed
   digest changes. Warnings about retained trees may persist. Use the copies
   for new work. Existing explicit paths remain usable.
5. To roll back or recover after interruption, stop writers and move only the
   newly created `legacy-intake/` bundles to a fresh archive outside the
   workspace, keeping any subsequent edits. Remove only newly created empty
   role directories. Run doctor and resume using the originals. No database
   restore or manifest-driven deletion is needed.
