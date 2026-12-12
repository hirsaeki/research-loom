from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping
from copy import deepcopy
from pathlib import Path
from typing import Any

from core.conversation import ConversationRuntimeError
from core.decision import HumanDecisionError
from plugins.local_application import LocalApplicationError, LocalApplicationFacade
from plugins.local_application.workspace.application import ATTENTION_STORE_NAME
from plugins.local_application.workspace.workspace import LocalWorkspaceError
from plugins.local_attention_store import LocalAttentionStoreError, validate_attention_store_schema
from plugins.local_delphi_store import LocalDelphiStoreError
from plugins.local_durable_store import OptionalDurableStoreError


def _emit(value: Mapping[str, Any]) -> None:
    sys.stdout.write(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
    )


def _terminal_safe(value: Any) -> str:
    return "".join(
        character if character.isprintable() else f"\\u{ord(character):04x}"
        for character in str(value)
    )


def _emit_external_materials_human(value: Mapping[str, Any]) -> None:
    materials = value.get("materials", [])
    sys.stdout.write(f"Captured external materials: {len(materials)}\n")
    for index, material in enumerate(materials, start=1):
        locators = material.get("source_locators") or []
        original = material.get("original") or {}
        label = _terminal_safe(
            locators[0]
            if locators
            else original.get("artifact_id", material.get("material_id", "material"))
        )
        runs = ", ".join(_terminal_safe(item) for item in material.get("run_ids") or [])
        renditions = material.get("renditions") or []
        rendition_ids = ", ".join(_terminal_safe(item.get("artifact_id")) for item in renditions)
        sys.stdout.write(f"\n{index}. {label}\n")
        sys.stdout.write(f"   Digest: {_terminal_safe(material.get('original_digest'))}\n")
        sys.stdout.write(f"   Runs: {runs}\n")
        sys.stdout.write(
            "   Original: "
            f"{_terminal_safe(original.get('artifact_id'))} "
            f"({_terminal_safe(original.get('media_type'))}, "
            f"{_terminal_safe(original.get('size_bytes'))} bytes)\n"
        )
        sys.stdout.write(f"   Rendition: {rendition_ids}\n")
    if value.get("truncated"):
        sys.stdout.write(
            f"\nMore materials available. Next cursor: {_terminal_safe(value.get('next_cursor'))}\n"
        )


def _read_input(source: str | None) -> dict[str, Any]:
    source = source or "-"
    try:
        raw = sys.stdin.read() if source == "-" else Path(source).read_text(encoding="utf-8")
        value = json.loads(raw)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise LocalApplicationError("CLI-INPUT-001", "input is not readable JSON") from exc
    if not isinstance(value, dict):
        raise LocalApplicationError("CLI-INPUT-001", "input JSON must be an object")
    return value


def _add_workspace(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--workspace", required=True)


def _add_output_json(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--json", action="store_true", help="machine-readable JSON output (always enabled)"
    )


def _add_view(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--view",
        choices=("conversation", "detail"),
        help="select the public result view; omitted preserves the existing detail contract",
    )


def _add_input_json(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--json",
        dest="json_input",
        nargs="?",
        const="-",
        default="-",
        metavar="FILE|-",
        help="read JSON input from FILE or stdin (-)",
    )


def _add_external_input(parser: argparse.ArgumentParser) -> None:
    _add_workspace(parser)
    parser.add_argument("--run-id", required=True)
    _add_input_json(parser)


class _JsonArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise LocalApplicationError("CLI-COMMAND-001", message)


def build_parser() -> argparse.ArgumentParser:
    parser = _JsonArgumentParser(prog="research-loom")
    sub = parser.add_subparsers(dest="command", required=True)

    init = sub.add_parser("init")
    _add_workspace(init)
    init.add_argument("--project-config", required=True)
    init.add_argument("--effective-profile-set", required=True)
    _add_output_json(init)

    migrate = sub.add_parser("migrate-layout")
    _add_workspace(migrate)
    mode = migrate.add_mutually_exclusive_group()
    mode.add_argument(
        "--apply", action="store_true", help="Copy legacy files while all writers are stopped"
    )
    mode.add_argument("--dry-run", action="store_true", help="Preview only (default)")
    _add_output_json(migrate)

    init_finish = sub.add_parser("init-finish")
    _add_workspace(init_finish)
    init_finish.add_argument("--expected-binding-digest", required=True)
    _add_output_json(init_finish)

    status = sub.add_parser("status")
    _add_workspace(status)
    _add_view(status)
    _add_output_json(status)

    resume = sub.add_parser("resume")
    _add_workspace(resume)
    _add_view(resume)
    _add_output_json(resume)

    doctor = sub.add_parser("doctor")
    _add_workspace(doctor)
    doctor.add_argument(
        "--deep",
        action="store_true",
        help="also run full integrity checks over every SQLite store (read-only)",
    )
    _add_output_json(doctor)

    profile = sub.add_parser("profile")
    profile_sub = profile.add_subparsers(dest="profile_command", required=True)
    profile_resolve = profile_sub.add_parser("resolve")
    _add_workspace(profile_resolve)
    profile_resolve.add_argument("--output", required=True)
    _add_input_json(profile_resolve)
    profile_advance = profile_sub.add_parser("advance")
    _add_workspace(profile_advance)
    _add_input_json(profile_advance)
    profile_history = profile_sub.add_parser("history")
    _add_workspace(profile_history)
    _add_output_json(profile_history)

    actions = sub.add_parser("actions")
    _add_workspace(actions)
    _add_output_json(actions)

    synthesis_candidate = sub.add_parser("synthesis-candidate")
    synthesis_candidate_sub = synthesis_candidate.add_subparsers(
        dest="synthesis_candidate_command", required=True
    )
    synthesis_candidate_list = synthesis_candidate_sub.add_parser("list")
    _add_workspace(synthesis_candidate_list)
    synthesis_candidate_list.add_argument("--kind", choices=("recommendation", "argument"))
    synthesis_candidate_list.add_argument("--limit", type=int, default=20)
    synthesis_candidate_list.add_argument("--cursor")
    _add_view(synthesis_candidate_list)
    _add_output_json(synthesis_candidate_list)
    synthesis_candidate_show = synthesis_candidate_sub.add_parser("show")
    _add_workspace(synthesis_candidate_show)
    synthesis_candidate_show.add_argument("--candidate-id", required=True)
    _add_view(synthesis_candidate_show)
    _add_output_json(synthesis_candidate_show)

    candidate = sub.add_parser("candidate")
    candidate_sub = candidate.add_subparsers(dest="candidate_command", required=True)
    candidate_show = candidate_sub.add_parser("show")
    _add_workspace(candidate_show)
    candidate_show.add_argument("--candidate-id", required=True)
    _add_output_json(candidate_show)

    run = sub.add_parser("run")
    run_sub = run.add_subparsers(dest="run_command", required=True)
    run_show = run_sub.add_parser("show")
    _add_workspace(run_show)
    run_show.add_argument("--run-id", required=True)
    _add_view(run_show)
    _add_output_json(run_show)
    run_replay = run_sub.add_parser("replay")
    _add_workspace(run_replay)
    run_replay.add_argument("--run-id", required=True)
    _add_view(run_replay)
    _add_output_json(run_replay)

    research_input = sub.add_parser("research-input")
    research_input_sub = research_input.add_subparsers(dest="research_input_command", required=True)
    scan = research_input_sub.add_parser("scan", help="Register new intake originals in place")
    _add_workspace(scan)
    _add_output_json(scan)
    research_input_register = research_input_sub.add_parser("register")
    _add_workspace(research_input_register)
    _add_input_json(research_input_register)
    research_input_list = research_input_sub.add_parser("list")
    _add_workspace(research_input_list)
    research_input_list.add_argument("--limit", type=int, default=100)
    research_input_list.add_argument("--cursor")
    _add_output_json(research_input_list)
    research_input_show = research_input_sub.add_parser("show")
    _add_workspace(research_input_show)
    research_input_show.add_argument("--input-id", required=True)
    research_input_show.add_argument(
        "--format",
        choices=("metadata", "text", "base64"),
        default="metadata",
    )
    _add_output_json(research_input_show)
    research_input_recover = research_input_sub.add_parser("recover")
    _add_workspace(research_input_recover)
    research_input_recover.add_argument("--input-id", required=True)
    research_input_recover.add_argument("--source-file", required=True)
    _add_output_json(research_input_recover)

    exhibit = sub.add_parser("exhibit")
    exhibit_sub = exhibit.add_subparsers(dest="exhibit_command", required=True)

    exhibit_capture = exhibit_sub.add_parser("capture")
    _add_workspace(exhibit_capture)
    _add_input_json(exhibit_capture)

    exhibit_chart = exhibit_sub.add_parser("chart")
    _add_workspace(exhibit_chart)
    _add_input_json(exhibit_chart)
    for operation in ("explanation", "review-visual", "visual-need", "resume-visual"):
        exhibit_operation = exhibit_sub.add_parser(operation)
        _add_workspace(exhibit_operation)
        _add_input_json(exhibit_operation)

    exhibit_list = exhibit_sub.add_parser("list")
    _add_workspace(exhibit_list)
    exhibit_list.add_argument("--rq-id")
    exhibit_list.add_argument("--limit", type=int, default=100)
    exhibit_list.add_argument("--cursor")
    _add_output_json(exhibit_list)

    exhibit_show = exhibit_sub.add_parser("show")
    _add_workspace(exhibit_show)
    exhibit_show.add_argument("--exhibit-id", required=True)
    _add_output_json(exhibit_show)

    research_quality = sub.add_parser("research-quality")
    research_quality_sub = research_quality.add_subparsers(
        dest="research_quality_command", required=True
    )
    research_quality_evaluate = research_quality_sub.add_parser("evaluate")
    _add_workspace(research_quality_evaluate)
    _add_input_json(research_quality_evaluate)

    research_package = sub.add_parser("research-package")
    research_package_sub = research_package.add_subparsers(
        dest="research_package_command", required=True
    )
    research_package_build = research_package_sub.add_parser("build")
    _add_workspace(research_package_build)
    _add_input_json(research_package_build)
    research_package_list = research_package_sub.add_parser("list")
    _add_workspace(research_package_list)
    research_package_list.add_argument("--limit", type=int, default=100)
    research_package_list.add_argument("--cursor")
    _add_output_json(research_package_list)
    research_package_show = research_package_sub.add_parser("show")
    _add_workspace(research_package_show)
    research_package_show.add_argument("--package-id", required=True)
    _add_output_json(research_package_show)
    research_package_export = research_package_sub.add_parser("export")
    _add_workspace(research_package_export)
    research_package_export.add_argument("--package-id", required=True)
    research_package_export.add_argument("--output", required=True)
    _add_output_json(research_package_export)
    research_package_verify = research_package_sub.add_parser("verify")
    research_package_verify.add_argument("--input", required=True)
    _add_output_json(research_package_verify)

    writer_composition = sub.add_parser("writer-composition")
    writer_composition_sub = writer_composition.add_subparsers(
        dest="writer_composition_command", required=True
    )
    wc_capture = writer_composition_sub.add_parser("capture")
    _add_workspace(wc_capture)
    wc_capture.add_argument("--package-id", required=True)
    _add_input_json(wc_capture)
    wc_list = writer_composition_sub.add_parser("list")
    _add_workspace(wc_list)
    wc_list.add_argument("--limit", type=int, default=64)
    wc_list.add_argument("--cursor")
    _add_output_json(wc_list)
    wc_show = writer_composition_sub.add_parser("show")
    _add_workspace(wc_show)
    wc_show.add_argument("--composition-id", required=True)
    wc_show.add_argument("--version", type=int, required=True)
    _add_output_json(wc_show)
    wc_diff = writer_composition_sub.add_parser("diff")
    _add_workspace(wc_diff)
    wc_diff.add_argument("--composition-id", required=True)
    wc_diff.add_argument("--from-version", type=int, required=True)
    wc_diff.add_argument("--to-version", type=int, required=True)
    _add_output_json(wc_diff)
    wc_export = writer_composition_sub.add_parser("export")
    _add_workspace(wc_export)
    wc_export.add_argument("--composition-id", required=True)
    wc_export.add_argument("--version", type=int, required=True)
    wc_export.add_argument("--output", required=True)
    _add_output_json(wc_export)
    wc_select = writer_composition_sub.add_parser("select")
    _add_workspace(wc_select)
    wc_select.add_argument("--composition-id", required=True)
    wc_select.add_argument("--version", type=int, required=True)
    wc_select.add_argument("--digest", required=True)
    _add_output_json(wc_select)
    wc_section = writer_composition_sub.add_parser("section-input")
    _add_workspace(wc_section)
    wc_section.add_argument("--composition-id", required=True)
    wc_section.add_argument("--section-id", required=True)
    wc_section.add_argument("--output", required=True)
    _add_output_json(wc_section)

    writer_round_trip = sub.add_parser("writer-round-trip")
    writer_round_trip_sub = writer_round_trip.add_subparsers(
        dest="writer_round_trip_command", required=True
    )
    wrt_export = writer_round_trip_sub.add_parser("export-input")
    _add_workspace(wrt_export)
    wrt_export.add_argument("--composition-id", required=True)
    wrt_export.add_argument("--section-id", action="append", required=True)
    wrt_export.add_argument("--output", required=True)
    _add_output_json(wrt_export)
    wrt_import = writer_round_trip_sub.add_parser("import-response")
    _add_workspace(wrt_import)
    _add_input_json(wrt_import)
    wrt_review = writer_round_trip_sub.add_parser("prepare-review")
    _add_workspace(wrt_review)
    _add_input_json(wrt_review)
    wrt_inspect = writer_round_trip_sub.add_parser("inspect")
    _add_workspace(wrt_inspect)
    wrt_inspect.add_argument("--composition-id", required=True)
    wrt_inspect.add_argument("--revision-id")
    _add_output_json(wrt_inspect)

    publication = sub.add_parser("publication")
    publication_sub = publication.add_subparsers(dest="publication_command", required=True)
    publication_preview = publication_sub.add_parser("preview")
    _add_workspace(publication_preview)
    publication_preview.add_argument("--composition-id", required=True)
    publication_preview.add_argument("--revision-id")
    publication_preview.add_argument(
        "--publication-input",
        help="JSON Publication inputs, including document mode and explicit review",
    )
    _add_output_json(publication_preview)
    publication_show = publication_sub.add_parser("show")
    _add_workspace(publication_show)
    publication_show.add_argument("--build-id", required=True)
    _add_output_json(publication_show)
    publication_finalize = publication_sub.add_parser("finalize-pdf")
    _add_workspace(publication_finalize)
    publication_finalize.add_argument("--build-id", required=True)
    _add_input_json(publication_finalize)
    publication_release_request = publication_sub.add_parser("release-request")
    _add_workspace(publication_release_request)
    publication_release_request.add_argument("--build-id", required=True)
    publication_release_request.add_argument("--actor-id", required=True)
    publication_release_request.add_argument(
        "--renewal-of", help="Old request ID for an explicit new approval"
    )
    _add_output_json(publication_release_request)
    publication_release = publication_sub.add_parser("release")
    _add_workspace(publication_release)
    publication_release.add_argument("--build-id", required=True)
    _add_input_json(publication_release)

    survey = sub.add_parser("survey")
    survey_sub = survey.add_subparsers(dest="survey_command", required=True)

    survey_design = survey_sub.add_parser("design")
    survey_design_sub = survey_design.add_subparsers(dest="survey_design_command", required=True)
    survey_design_capture = survey_design_sub.add_parser("capture")
    _add_workspace(survey_design_capture)
    _add_input_json(survey_design_capture)
    survey_design_show = survey_design_sub.add_parser("show")
    _add_workspace(survey_design_show)
    survey_design_show.add_argument("--survey-design-id", required=True)
    survey_design_show.add_argument("--version", required=True)
    _add_output_json(survey_design_show)

    survey_instrument = survey_sub.add_parser("instrument")
    survey_instrument_sub = survey_instrument.add_subparsers(
        dest="survey_instrument_command", required=True
    )
    survey_instrument_capture = survey_instrument_sub.add_parser("capture")
    _add_workspace(survey_instrument_capture)
    _add_input_json(survey_instrument_capture)
    survey_instrument_show = survey_instrument_sub.add_parser("show")
    _add_workspace(survey_instrument_show)
    survey_instrument_show.add_argument("--instrument-id", required=True)
    survey_instrument_show.add_argument("--version", required=True)
    _add_output_json(survey_instrument_show)
    survey_instrument_export = survey_instrument_sub.add_parser("export")
    _add_workspace(survey_instrument_export)
    survey_instrument_export.add_argument("--instrument-id", required=True)
    survey_instrument_export.add_argument("--version", required=True)
    survey_instrument_export.add_argument("--format", required=True, choices=("json", "markdown"))
    _add_output_json(survey_instrument_export)

    delphi = sub.add_parser("delphi")
    delphi_sub = delphi.add_subparsers(dest="delphi_command", required=True)

    delphi_design = delphi_sub.add_parser("design")
    delphi_design_sub = delphi_design.add_subparsers(dest="delphi_design_command", required=True)
    delphi_design_capture = delphi_design_sub.add_parser("capture")
    _add_workspace(delphi_design_capture)
    _add_input_json(delphi_design_capture)
    delphi_design_show = delphi_design_sub.add_parser("show")
    _add_workspace(delphi_design_show)
    delphi_design_show.add_argument("--delphi-design-id", required=True)
    delphi_design_show.add_argument("--version", required=True)
    _add_output_json(delphi_design_show)

    delphi_instrument = delphi_sub.add_parser("instrument")
    delphi_instrument_sub = delphi_instrument.add_subparsers(
        dest="delphi_instrument_command", required=True
    )
    delphi_instrument_capture = delphi_instrument_sub.add_parser("capture")
    _add_workspace(delphi_instrument_capture)
    _add_input_json(delphi_instrument_capture)
    for command in ("approval-request", "approval-resolve"):
        approval_parser = delphi_instrument_sub.add_parser(command)
        _add_workspace(approval_parser)
        _add_input_json(approval_parser)
    delphi_approval_show = delphi_instrument_sub.add_parser("approval-show")
    _add_workspace(delphi_approval_show)
    delphi_approval_show.add_argument("--request-id", required=True)
    _add_output_json(delphi_approval_show)
    delphi_instrument_show = delphi_instrument_sub.add_parser("show")
    _add_workspace(delphi_instrument_show)
    delphi_instrument_show.add_argument("--instrument-id", required=True)
    delphi_instrument_show.add_argument("--version", required=True)
    _add_output_json(delphi_instrument_show)

    delphi_round = delphi_sub.add_parser("round")
    delphi_round_sub = delphi_round.add_subparsers(dest="delphi_round_command", required=True)
    delphi_round_capture = delphi_round_sub.add_parser("capture")
    _add_workspace(delphi_round_capture)
    _add_input_json(delphi_round_capture)
    delphi_round_show = delphi_round_sub.add_parser("show")
    _add_workspace(delphi_round_show)
    delphi_round_show.add_argument("--round-result-id", required=True)
    delphi_round_show.add_argument("--version", default="1")
    _add_output_json(delphi_round_show)

    delphi_round_recalculate = delphi_round_sub.add_parser("recalculate")
    _add_workspace(delphi_round_recalculate)
    delphi_round_recalculate.add_argument("--round-result-id", required=True)
    delphi_round_recalculate.add_argument("--version", default="1")
    _add_output_json(delphi_round_recalculate)

    delphi_feedback = delphi_sub.add_parser("feedback")
    delphi_feedback_sub = delphi_feedback.add_subparsers(
        dest="delphi_feedback_command", required=True
    )
    delphi_feedback_build = delphi_feedback_sub.add_parser("build")
    _add_workspace(delphi_feedback_build)
    delphi_feedback_build.add_argument("--round-result-id", required=True)
    delphi_feedback_build.add_argument("--version", default="1")
    _add_output_json(delphi_feedback_build)
    delphi_feedback_show = delphi_feedback_sub.add_parser("show")
    _add_workspace(delphi_feedback_show)
    delphi_feedback_show.add_argument("--feedback-id", required=True)
    _add_output_json(delphi_feedback_show)

    delphi_inspect = delphi_sub.add_parser("inspect")
    _add_workspace(delphi_inspect)
    delphi_inspect.add_argument("--panel-id", required=True)
    delphi_inspect.add_argument("--limit", type=int, default=25)
    delphi_inspect.add_argument("--offset", type=int, default=0)
    _add_output_json(delphi_inspect)

    delphi_stopping = delphi_sub.add_parser("stopping")
    delphi_stopping_sub = delphi_stopping.add_subparsers(
        dest="delphi_stopping_command", required=True
    )
    delphi_stopping_build = delphi_stopping_sub.add_parser("build")
    _add_workspace(delphi_stopping_build)
    delphi_stopping_build.add_argument("--panel-id", required=True)
    delphi_stopping_build.add_argument("--round-result-id")
    delphi_stopping_build.add_argument("--version")
    _add_output_json(delphi_stopping_build)
    delphi_stopping_show = delphi_stopping_sub.add_parser("show")
    _add_workspace(delphi_stopping_show)
    delphi_stopping_show.add_argument("--stopping-candidate-id", required=True)
    _add_output_json(delphi_stopping_show)

    action = sub.add_parser("action")
    action_sub = action.add_subparsers(dest="action_command", required=True)
    submit = action_sub.add_parser("submit")
    _add_workspace(submit)
    _add_view(submit)
    _add_input_json(submit)

    confirmation = sub.add_parser("confirmation")
    confirmation_sub = confirmation.add_subparsers(dest="confirmation_command", required=True)
    confirm = confirmation_sub.add_parser("submit")
    _add_workspace(confirm)
    _add_view(confirm)
    _add_input_json(confirm)

    decision = sub.add_parser("decision")
    decision_sub = decision.add_subparsers(dest="decision_command", required=True)
    decision_show = decision_sub.add_parser("show")
    _add_workspace(decision_show)
    decision_show.add_argument("--request-id", required=True)
    _add_output_json(decision_show)
    resolve = decision_sub.add_parser("resolve")
    _add_workspace(resolve)
    _add_view(resolve)
    _add_input_json(resolve)

    external = sub.add_parser("external")
    external_sub = external.add_subparsers(dest="external_command", required=True)

    attempt = external_sub.add_parser("attempt")
    attempt_sub = attempt.add_subparsers(dest="attempt_command", required=True)
    attempt_start = attempt_sub.add_parser("start")
    _add_external_input(attempt_start)
    attempt_complete = attempt_sub.add_parser("complete")
    _add_external_input(attempt_complete)

    capture = external_sub.add_parser("capture")
    _add_external_input(capture)

    collect = external_sub.add_parser("collect")
    _add_external_input(collect)
    _add_view(collect)

    materials = external_sub.add_parser("materials")
    materials_sub = materials.add_subparsers(dest="materials_command", required=True)
    materials_stage = materials_sub.add_parser("stage")
    _add_workspace(materials_stage)
    materials_stage.add_argument("--source", required=True)
    _add_output_json(materials_stage)

    materials_import = materials_sub.add_parser("import")
    _add_workspace(materials_import)
    materials_import.add_argument("--stage-id", required=True)
    materials_import.add_argument("--source-run-id", required=True)
    materials_import.add_argument("--capture-id", required=True)
    materials_import.add_argument("--destination-run-id", required=True)
    _add_output_json(materials_import)

    materials_list = materials_sub.add_parser("list")
    _add_workspace(materials_list)
    materials_list.add_argument(
        "--limit",
        type=int,
        default=100,
        help="materials per page (1-100)",
    )
    materials_list.add_argument(
        "--cursor",
        help="opaque next_cursor from a previous materials list response",
    )
    _add_output_json(materials_list)

    materials_show = materials_sub.add_parser("show")
    _add_workspace(materials_show)
    materials_show.add_argument("--run-id", required=True)
    materials_show.add_argument("--capture-id", required=True)
    materials_show.add_argument(
        "--max-text-bytes",
        type=int,
        default=64 * 1024,
        help="maximum UTF-8 rendition bytes to display (1-1048576)",
    )
    _add_output_json(materials_show)

    materials_export = materials_sub.add_parser("export")
    _add_workspace(materials_export)
    materials_export.add_argument("--run-id", required=True)
    materials_export.add_argument("--capture-id", required=True)
    materials_export.add_argument("--kind", choices=("original", "rendition"), required=True)
    materials_export.add_argument(
        "--output", required=True, help="new output file; existing paths are never overwritten"
    )
    _add_output_json(materials_export)

    return parser


def _doctor_with_optional_attention(
    workspace: str | Path, *, deep: bool = False
) -> Mapping[str, Any]:
    result = deepcopy(dict(LocalApplicationFacade.doctor_workspace(workspace, deep=deep)))
    if result.get("status") != "OK":
        return result
    attention_path = (
        Path(workspace).expanduser().resolve(strict=False) / ".research-loom" / ATTENTION_STORE_NAME
    )
    if not attention_path.exists():
        result.setdefault("checks", []).append(
            {
                "check": "attention_store",
                "status": "OK",
                "mode": "baseline_only",
            }
        )
        return result
    try:
        validate_attention_store_schema(attention_path)
    except LocalAttentionStoreError as exc:
        result["status"] = "ERROR"
        result.setdefault("issues", []).append({"code": exc.code, "message": exc.message})
        return result
    result.setdefault("checks", []).append({"check": "attention_store", "status": "OK"})
    return result


def _run(args: argparse.Namespace) -> Mapping[str, Any]:
    if args.command == "migrate-layout":
        from .workspace.user_layout import migrate_layout

        return migrate_layout(args.workspace, apply=args.apply)

    if args.command == "init":
        return LocalApplicationFacade.initialize_workspace(
            args.workspace,
            args.project_config,
            args.effective_profile_set,
        )

    if args.command == "init-finish":
        from .workspace.workspace_initialization import finish_initialization

        return finish_initialization(args.workspace, args.expected_binding_digest)

    if args.command == "doctor":
        return _doctor_with_optional_attention(args.workspace, deep=args.deep)

    if args.command == "research-package" and args.research_package_command == "verify":
        from plugins.local_application.research_package.research_package_service import (
            verify_export_root,
        )

        return verify_export_root(args.input)

    if args.command == "profile":
        if args.profile_command == "resolve":
            return LocalApplicationFacade.resolve_profile_generation(
                args.workspace, _read_input(args.json_input), args.output
            )
        if args.profile_command == "advance":
            return LocalApplicationFacade.advance_profile_generation(
                args.workspace, _read_input(args.json_input)
            )
        if args.profile_command == "history":
            return LocalApplicationFacade.profile_generation_history(args.workspace)

    with LocalApplicationFacade.open_workspace(args.workspace) as facade:
        if args.command == "status":
            return facade.status(**({"view": args.view} if args.view is not None else {}))
        if args.command == "resume":
            return facade.resume_context(**({"view": args.view} if args.view is not None else {}))
        if args.command == "actions":
            return facade.list_actions()
        if args.command == "synthesis-candidate":
            if args.synthesis_candidate_command == "list":
                return facade.list_synthesis_candidates(
                    kind=args.kind,
                    limit=args.limit,
                    cursor=args.cursor,
                    **({"view": args.view} if args.view is not None else {}),
                )
            if args.synthesis_candidate_command == "show":
                return facade.show_synthesis_candidate(
                    args.candidate_id, **({"view": args.view} if args.view is not None else {})
                )
        if args.command == "candidate" and args.candidate_command == "show":
            return facade.show_candidate(args.candidate_id)
        if args.command == "run" and args.run_command == "show":
            return facade.show_run(
                args.run_id, **({"view": args.view} if args.view is not None else {})
            )
        if args.command == "run" and args.run_command == "replay":
            return facade.replay_completed_desktop_research_run(
                args.run_id, **({"view": args.view} if args.view is not None else {})
            )
        if args.command == "research-package":
            if args.research_package_command == "build":
                return facade.build_research_package(_read_input(args.json_input))
            if args.research_package_command == "list":
                return facade.list_research_packages(limit=args.limit, cursor=args.cursor)
            if args.research_package_command == "show":
                return facade.show_research_package(args.package_id)
            if args.research_package_command == "export":
                return facade.export_research_package(args.package_id, args.output)
        if args.command == "writer-composition":
            if args.writer_composition_command == "capture":
                return facade.capture_writer_composition(
                    args.package_id, _read_input(args.json_input)
                )
            if args.writer_composition_command == "list":
                return facade.list_writer_compositions(limit=args.limit, cursor=args.cursor)
            if args.writer_composition_command == "show":
                return facade.show_writer_composition(args.composition_id, args.version)
            if args.writer_composition_command == "diff":
                return facade.diff_writer_composition(
                    args.composition_id, args.from_version, args.to_version
                )
            if args.writer_composition_command == "export":
                return facade.export_writer_composition(
                    args.composition_id, args.version, args.output
                )
            if args.writer_composition_command == "select":
                return facade.select_writer_composition(
                    args.composition_id, args.version, args.digest
                )
            if args.writer_composition_command == "section-input":
                return facade.export_writer_section_input(
                    args.composition_id, args.section_id, args.output
                )
        if args.command == "writer-round-trip":
            if args.writer_round_trip_command == "export-input":
                return facade.export_writer_round_trip_input(
                    args.composition_id, args.section_id, args.output
                )
            if args.writer_round_trip_command == "import-response":
                return facade.import_writer_response(_read_input(args.json_input))
            if args.writer_round_trip_command == "prepare-review":
                return facade.prepare_writer_document_review(_read_input(args.json_input))
            if args.writer_round_trip_command == "inspect":
                return facade.inspect_writer_round_trip(args.composition_id, args.revision_id)
        if args.command == "exhibit":
            if args.exhibit_command == "visual-need":
                return facade.capture_visual_need(_read_input(args.json_input))
            if args.exhibit_command == "resume-visual":
                return facade.resume_visual_need(_read_input(args.json_input))
            if args.exhibit_command == "explanation":
                return facade.capture_explanation_exhibit(_read_input(args.json_input))
            if args.exhibit_command == "review-visual":
                return facade.capture_visual_review(_read_input(args.json_input))
            if args.exhibit_command == "chart":
                return facade.capture_chart_exhibit(_read_input(args.json_input))
            if args.exhibit_command == "capture":
                return facade.capture_exhibit(_read_input(args.json_input))
            if args.exhibit_command == "list":
                return facade.list_exhibits(rq_id=args.rq_id, limit=args.limit, cursor=args.cursor)
            if args.exhibit_command == "show":
                return facade.show_exhibit(args.exhibit_id)
        if args.command == "research-quality" and args.research_quality_command == "evaluate":
            return facade.evaluate_research_quality(_read_input(args.json_input))
        if args.command == "publication":
            if args.publication_command == "preview":
                return facade.build_publication_preview(
                    args.composition_id,
                    args.revision_id,
                    _read_input(args.publication_input) if args.publication_input else None,
                )
            if args.publication_command == "show":
                return facade.show_publication_preview(args.build_id)
            if args.publication_command == "finalize-pdf":
                return facade.finalize_publication_pdf(args.build_id, _read_input(args.json_input))
            if args.publication_command == "release-request":
                return facade.request_publication_release(
                    args.build_id, args.actor_id, renewal_of=args.renewal_of
                )
            if args.publication_command == "release":
                return facade.release_publication(args.build_id, _read_input(args.json_input))
        if args.command == "delphi":
            if args.delphi_command == "design":
                if args.delphi_design_command == "capture":
                    return facade.capture_delphi_design(_read_input(args.json_input))
                if args.delphi_design_command == "show":
                    return facade.show_delphi_design(args.delphi_design_id, args.version)
            if args.delphi_command == "instrument":
                if args.delphi_instrument_command == "approval-request":
                    return facade.request_delphi_instrument_approval(_read_input(args.json_input))
                if args.delphi_instrument_command == "approval-resolve":
                    return facade.resolve_delphi_instrument_approval(_read_input(args.json_input))
                if args.delphi_instrument_command == "approval-show":
                    return facade.show_delphi_instrument_approval(args.request_id)
                if args.delphi_instrument_command == "capture":
                    return facade.capture_delphi_instrument(_read_input(args.json_input))
                if args.delphi_instrument_command == "show":
                    return facade.show_delphi_instrument(args.instrument_id, args.version)
            if args.delphi_command == "round":
                if args.delphi_round_command == "capture":
                    return facade.capture_delphi_round(_read_input(args.json_input))
                if args.delphi_round_command == "show":
                    return facade.show_delphi_round(args.round_result_id, args.version)
                if args.delphi_round_command == "recalculate":
                    return facade.recalculate_delphi_round(args.round_result_id, args.version)
            if args.delphi_command == "feedback":
                if args.delphi_feedback_command == "build":
                    return facade.build_delphi_feedback(args.round_result_id, args.version)
                if args.delphi_feedback_command == "show":
                    return facade.show_delphi_feedback(args.feedback_id)
            if args.delphi_command == "inspect":
                return facade.inspect_delphi_panel(
                    args.panel_id, limit=args.limit, offset=args.offset
                )
            if args.delphi_command == "stopping":
                if args.delphi_stopping_command == "build":
                    return facade.build_delphi_stopping_candidate(
                        args.panel_id, round_result_id=args.round_result_id, version=args.version
                    )
                if args.delphi_stopping_command == "show":
                    return facade.show_delphi_stopping_candidate(args.stopping_candidate_id)
        if args.command == "survey":
            if args.survey_command == "design":
                if args.survey_design_command == "capture":
                    return facade.capture_survey_design(_read_input(args.json_input))
                if args.survey_design_command == "show":
                    return facade.show_survey_design(args.survey_design_id, args.version)
            if args.survey_command == "instrument":
                if args.survey_instrument_command == "capture":
                    return facade.capture_survey_instrument(_read_input(args.json_input))
                if args.survey_instrument_command == "show":
                    return facade.show_survey_instrument(args.instrument_id, args.version)
                if args.survey_instrument_command == "export":
                    return facade.export_survey_instrument(
                        args.instrument_id,
                        args.version,
                        format=args.format,
                    )
        if args.command == "research-input":
            if args.research_input_command == "scan":
                return facade.scan_project_inputs()
            if args.research_input_command == "register":
                return facade.register_project_input(_read_input(args.json_input))
            if args.research_input_command == "list":
                return facade.list_project_inputs(limit=args.limit, cursor=args.cursor)
            if args.research_input_command == "show":
                return facade.show_project_input(args.input_id, format=args.format)
            if args.research_input_command == "recover":
                return facade.recover_project_input(args.input_id, args.source_file)
        if args.command == "action" and args.action_command == "submit":
            return facade.submit_action(
                _read_input(args.json_input),
                **({"view": args.view} if args.view is not None else {}),
            )
        if args.command == "confirmation" and args.confirmation_command == "submit":
            return facade.submit_confirmation(
                _read_input(args.json_input),
                **({"view": args.view} if args.view is not None else {}),
            )
        if args.command == "decision" and args.decision_command == "resolve":
            return facade.resolve_human_decision(
                _read_input(args.json_input),
                **({"view": args.view} if args.view is not None else {}),
            )
        if args.command == "decision" and args.decision_command == "show":
            return facade.show_human_decision_request(args.request_id)
        if args.command == "external":
            if args.external_command == "attempt" and args.attempt_command == "start":
                return facade.start_external_retrieval_attempt(
                    args.run_id,
                    _read_input(args.json_input),
                )
            if args.external_command == "attempt" and args.attempt_command == "complete":
                return facade.complete_external_retrieval_attempt(
                    args.run_id,
                    _read_input(args.json_input),
                )
            if args.external_command == "capture":
                return facade.capture_external_source(
                    args.run_id,
                    _read_input(args.json_input),
                )
            if args.external_command == "collect":
                return facade.collect_external(
                    args.run_id,
                    _read_input(args.json_input),
                    **({"view": args.view} if args.view is not None else {}),
                )
            if args.external_command == "materials" and args.materials_command == "stage":
                return facade.stage_external_material_source(args.source)
            if args.external_command == "materials" and args.materials_command == "import":
                return facade.import_staged_external_material(
                    args.stage_id,
                    source_run_id=args.source_run_id,
                    source_capture_id=args.capture_id,
                    destination_run_id=args.destination_run_id,
                )
            if args.external_command == "materials" and args.materials_command == "list":
                return facade.list_external_materials(
                    limit=args.limit,
                    cursor=args.cursor,
                )
            if args.external_command == "materials" and args.materials_command == "show":
                return facade.show_external_material(
                    args.run_id,
                    args.capture_id,
                    max_text_bytes=args.max_text_bytes,
                )
            if args.external_command == "materials" and args.materials_command == "export":
                return facade.export_external_material(
                    args.run_id,
                    args.capture_id,
                    kind=args.kind,
                    output_file=args.output,
                )
    raise LocalApplicationError("CLI-COMMAND-001", "unsupported command")


def main(argv: list[str] | None = None) -> int:
    try:
        args = build_parser().parse_args(argv)
        result = _run(args)
        human_materials = (
            args.command == "external"
            and args.external_command == "materials"
            and args.materials_command == "list"
            and not args.json
        )
        if human_materials:
            _emit_external_materials_human(result)
        else:
            _emit(result)
        return 1 if result.get("status") == "ERROR" else 0
    except (
        LocalWorkspaceError,
        LocalApplicationError,
        ConversationRuntimeError,
        HumanDecisionError,
        OptionalDurableStoreError,
        LocalDelphiStoreError,
    ) as exc:
        _emit(
            {
                "status": "ERROR",
                "issues": [{"code": str(exc.code), "message": str(exc.message)}],
            }
        )
        return 2
    except Exception as exc:
        _emit(
            {
                "status": "ERROR",
                "issues": [{"code": "APPLICATION-UNEXPECTED-001", "message": str(exc)}],
            }
        )
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
