from __future__ import annotations

import base64
import hashlib
import mimetypes
from collections.abc import Callable, Mapping
from copy import deepcopy
from pathlib import Path
from typing import Any

from core.runtime.ports import StaleHeadError
from plugins.application_errors import LocalApplicationError
from plugins.local_execution_store import (
    LocalExecutionStoreError,
    bind_controlled_import_root,
    read_controlled_file,
)
from plugins.local_project_input_store import (
    LocalProjectInputStore,
    LocalProjectInputStoreError,
)
from plugins.sqlite_state_store.exhibit_guard import guard_research_state_head

_ROLES = {
    "theme",
    "expectations",
    "project_brief",
    "scope",
    "methodology",
    "publication_brief",
    "other",
}
_MAX_BYTES = 8 * 1024 * 1024
_TEXTUAL_MEDIA_TYPES = {
    "application/json",
    "application/ld+json",
    "application/xml",
    "application/yaml",
    "application/x-yaml",
}


def submit_action_stage(
    facade,
    proceed: Callable[..., Any],
    draft_input: Mapping[str, Any],
    *,
    view: str | None = None,
) -> Mapping[str, Any]:
    if (
        isinstance(draft_input, Mapping)
        and draft_input.get("action_type") == "research_question.review"
    ):
        payload = draft_input.get("payload")
        review_inputs = payload.get("review_inputs") if isinstance(payload, Mapping) else None
        ids = (
            review_inputs.get("project_input_ids", []) if isinstance(review_inputs, Mapping) else []
        )
        if ids:
            if not isinstance(ids, list) or any(not isinstance(item, str) for item in ids):
                raise LocalApplicationError(
                    "APPLICATION-PROJECT-INPUT-001", "project_input_ids must be an array of IDs"
                )
            registry = facade._registry()
            resolved: dict[str, Mapping[str, Any]] = {}
            missing: list[str] = []
            try:
                for item in ids:
                    document = registry.verify_content(item, facade._project_id)
                    if document is None:
                        missing.append(item)
                        continue
                    resolved[item] = document
            except LocalProjectInputStoreError as exc:
                raise LocalApplicationError(exc.code, exc.message) from exc
            if missing:
                raise LocalApplicationError(
                    "APPLICATION-PROJECT-INPUT-404",
                    "Question Review references unknown project inputs: " + ", ".join(missing),
                )
            lineage, _snapshot_id, _snapshot_digest = facade._current_binding()
            foreign_lineage = [
                item for item, value in resolved.items() if value["lineage_ref"] != lineage
            ]
            if foreign_lineage:
                raise LocalApplicationError(
                    "APPLICATION-PROJECT-INPUT-STALE-001",
                    "Question Review references project inputs from a different Research Lineage: "
                    + ", ".join(foreign_lineage),
                )
    return proceed(draft_input)


def close_stage(facade, proceed: Callable[..., Any]) -> None:
    if facade._project_input_store is not None:
        facade._project_input_store.close()
        facade._project_input_store = None
    proceed()


class ProjectInputMixin:
    """Same-workspace immutable project-input registration and Question Review linkage."""

    _STAGES = {
        "submit_action": submit_action_stage,
        "close": close_stage,
    }

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._project_input_store = None
        if self._workspace_root is not None:
            bind_controlled_import_root(self._application.execution_store, self._workspace_root)

    def _registry(self) -> LocalProjectInputStore:
        if self._workspace_root is None:
            raise LocalApplicationError(
                "APPLICATION-PROJECT-INPUT-001",
                "project input registration requires an opened workspace",
            )
        try:
            if self._project_input_store is None:
                self._project_input_store = LocalProjectInputStore(
                    self._workspace_root, create=False
                )
            from plugins.local_durable_store import require_optional_available

            require_optional_available(self._project_input_store.root, LocalProjectInputStoreError)
            return self._project_input_store
        except LocalProjectInputStoreError as exc:
            if self._project_input_store is not None:
                self._project_input_store.close()
            raise LocalApplicationError(exc.code, exc.message) from exc

    def _current_binding(self) -> tuple[str, str, str]:
        repo = self._application.state_repository
        lineage = repo.load_active_lineage_ref(self._project_id)
        state = repo.load_state_view(self._project_id, lineage)
        return (
            str(lineage),
            str(state.current_snapshot["id"]),
            str(state.current_snapshot["content_digest"]),
        )

    def scan_project_inputs(self) -> Mapping[str, Any]:
        from plugins.local_application.workspace.user_layout import (
            check_path,
            legacy_destination,
        )

        root = self._workspace_root
        intake = root / "intake"
        _, snapshot_id, snapshot_digest = self._current_binding()
        known = {}
        cursor = None
        while True:
            page = self.list_project_inputs(cursor=cursor)
            known.update(
                {item["content_digest"]: item["input_id"] for item in page["project_inputs"]}
            )
            cursor = page["next_cursor"]
            if not cursor:
                break

        registered, reused, issues = [], [], []

        def record_error(error: OSError) -> None:
            issues.append({"code": "APPLICATION-INTAKE-001", "message": str(error)})

        try:
            check_path(intake, directory=True)
            for parent, dirs, files in intake.walk(on_error=record_error):
                for name in list(dirs):
                    if parent == intake and (
                        legacy_destination(name) or name.casefold() in {"chat", "material-sources"}
                    ):
                        dirs.remove(name)
                        continue
                    check_path(parent / name, directory=True)
                for name in sorted(files):
                    path = parent / name
                    relative = path.relative_to(root).as_posix()
                    try:
                        content = read_controlled_file(
                            self._application.execution_store, path, max_bytes=_MAX_BYTES
                        )
                        digest = "sha256:" + hashlib.sha256(content).hexdigest()
                        if digest in known:
                            self.show_project_input(known[digest], format="base64")
                            reused.append({"file": relative, "input_id": known[digest]})
                            continue
                        item = self.register_project_input(
                            {
                                "file": relative,
                                "role": "other",
                                "provenance": {"source": "intake_drop"},
                                "expected_snapshot_id": snapshot_id,
                                "expected_snapshot_digest": snapshot_digest,
                            }
                        )["project_input"]
                        registered.append(item)
                        known[item["content_digest"]] = item["input_id"]
                    except (
                        OSError,
                        ValueError,
                        LocalApplicationError,
                        LocalExecutionStoreError,
                    ) as exc:
                        issues.append(
                            {
                                "code": getattr(exc, "code", "APPLICATION-INTAKE-001"),
                                "message": f"{relative}: {exc}",
                            }
                        )
        except (OSError, ValueError) as exc:
            issues.append({"code": "APPLICATION-INTAKE-001", "message": str(exc)})
        return {
            "status": "ERROR" if issues else "OK",
            "registered": registered,
            "reused": reused,
            "issues": issues,
        }

    def register_project_input(self, value: Mapping[str, Any]) -> Mapping[str, Any]:
        allowed = {
            "file",
            "role",
            "media_type",
            "provenance",
            "expected_snapshot_id",
            "expected_snapshot_digest",
        }
        if not isinstance(value, Mapping) or set(value) - allowed:
            raise LocalApplicationError(
                "APPLICATION-PROJECT-INPUT-001",
                "project input registration contains unknown fields",
            )
        path = value.get("file")
        role = value.get("role")
        if not isinstance(path, str) or not path.strip():
            raise LocalApplicationError("APPLICATION-PROJECT-INPUT-001", "file is required")
        if role not in _ROLES:
            raise LocalApplicationError(
                "APPLICATION-PROJECT-INPUT-001", "role is not an allowed project-input role"
            )
        provenance = value.get("provenance", {})
        if not isinstance(provenance, Mapping):
            raise LocalApplicationError(
                "APPLICATION-PROJECT-INPUT-001", "provenance must be an object"
            )
        lineage, snapshot_id, snapshot_digest = self._current_binding()
        if (
            value.get("expected_snapshot_id") != snapshot_id
            or value.get("expected_snapshot_digest") != snapshot_digest
        ):
            raise LocalApplicationError(
                "APPLICATION-PROJECT-INPUT-STALE-001",
                "project input registration is not bound to the exact current Snapshot",
            )
        source = Path(path)
        if not source.is_absolute():
            if self._workspace_root is None:
                raise LocalApplicationError(
                    "APPLICATION-PROJECT-INPUT-FILE-001",
                    "relative project input files require an opened workspace",
                )
            source = self._workspace_root / source
        try:
            content = read_controlled_file(
                self._application.execution_store, source, max_bytes=_MAX_BYTES
            )
        except (OSError, PermissionError, ValueError, LocalExecutionStoreError) as exc:
            raise LocalApplicationError(
                "APPLICATION-PROJECT-INPUT-FILE-001",
                "project input file is not an allowed regular workspace file",
            ) from exc
        media_type = value.get("media_type")
        if media_type is None:
            media_type = mimetypes.guess_type(path)[0] or "application/octet-stream"
        if not isinstance(media_type, str) or not media_type.strip():
            raise LocalApplicationError(
                "APPLICATION-PROJECT-INPUT-001", "media_type must be a non-empty string"
            )
        try:
            with guard_research_state_head(
                self._application.state_repository,
                self._project_id,
                lineage_ref=lineage,
                snapshot_ref=snapshot_id,
                snapshot_digest=snapshot_digest,
            ):
                document = self._registry().register(
                    project_id=self._project_id,
                    role=str(role),
                    media_type=media_type,
                    content=content,
                    source_path=str(Path(path)),
                    provenance=deepcopy(dict(provenance)),
                    lineage_ref=lineage,
                    snapshot_id=snapshot_id,
                    snapshot_digest=snapshot_digest,
                )
                # Registration is complete only when the managed copy resolves
                # independently of the caller's disposable source file.
                self._registry().verify_content(str(document["input_id"]), self._project_id)
        except StaleHeadError as exc:
            raise LocalApplicationError(
                "APPLICATION-PROJECT-INPUT-STALE-001",
                "Research State changed before project input persistence",
            ) from exc
        except LocalProjectInputStoreError as exc:
            raise LocalApplicationError(exc.code, exc.message) from exc
        return {
            "status": "REGISTERED",
            "project_input": document,
            "research_state_mutation_performed": False,
        }

    def list_project_inputs(
        self, *, limit: int = 100, cursor: str | None = None
    ) -> Mapping[str, Any]:
        try:
            page = self._registry().list_page(self._project_id, limit=limit, cursor=cursor)
        except LocalProjectInputStoreError as exc:
            raise LocalApplicationError(exc.code, exc.message) from exc
        return {
            "status": "OK",
            "project_id": self._project_id,
            "project_inputs": page["items"],
            "limit": page["limit"],
            "truncated": page["truncated"],
            "next_cursor": page["next_cursor"],
        }

    def recover_project_input(self, input_id: str, source_file: str | Path) -> Mapping[str, Any]:
        registry = self._registry()
        staged = None
        result = None
        try:
            source = Path(source_file)
            if not source.is_absolute():
                source = self._workspace_root / source
            managed = self._workspace_root / ".research-loom"
            if source.resolve(strict=False).is_relative_to(managed.resolve(strict=False)):
                raise LocalApplicationError(
                    "APPLICATION-PROJECT-INPUT-RECOVERY-001",
                    "repair source must be an operator-controlled workspace file",
                )
            if registry.get(str(input_id), self._project_id) is None:
                raise LocalApplicationError(
                    "APPLICATION-PROJECT-INPUT-404", "project input does not exist in this project"
                )
            staged, _, _ = self._application.execution_store._stage_controlled_original(
                source, max_bytes=_MAX_BYTES
            )
            result = registry.restore_content(str(input_id), self._project_id, staged)
            return result
        except LocalProjectInputStoreError as exc:
            raise LocalApplicationError(exc.code, exc.message) from exc
        except (OSError, ValueError, LocalExecutionStoreError) as exc:
            raise LocalApplicationError(
                "APPLICATION-PROJECT-INPUT-RECOVERY-001",
                "project input could not be restored from the exact workspace file",
            ) from exc
        finally:
            if staged is not None:
                try:
                    staged.unlink(missing_ok=True)
                except OSError:
                    if result is not None:
                        result["staging_cleanup_warning"] = (
                            "verified payload retained; remove abandoned staging after restoring access"
                        )

    def show_project_input(self, input_id: str, *, format: str = "metadata") -> Mapping[str, Any]:
        if format not in {"metadata", "text", "base64"}:
            raise LocalApplicationError(
                "APPLICATION-PROJECT-INPUT-FORMAT-001",
                "format must be one of metadata, text, or base64",
            )
        registry = self._registry()
        if format == "metadata":
            item = registry.get(str(input_id), self._project_id)
            if item is None:
                raise LocalApplicationError(
                    "APPLICATION-PROJECT-INPUT-404",
                    "project input does not exist in this project",
                )
            return {
                "status": "OK",
                "project_input": item,
                "content": None,
                "payload_health": registry.diagnose_content(str(input_id), self._project_id),
                "available_content_formats": self._content_formats(str(item["media_type"])),
            }
        try:
            resolved = registry.read_content(str(input_id), self._project_id)
        except LocalProjectInputStoreError as exc:
            raise LocalApplicationError(exc.code, exc.message) from exc
        if resolved is None:
            raise LocalApplicationError(
                "APPLICATION-PROJECT-INPUT-404",
                "project input does not exist in this project",
            )
        item, content = resolved
        available = self._content_formats(str(item["media_type"]))
        if format not in available:
            raise LocalApplicationError(
                "APPLICATION-PROJECT-INPUT-FORMAT-001",
                f"{format} retrieval is not supported for media type {item['media_type']}",
            )
        if format == "text":
            try:
                value = content.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise LocalApplicationError(
                    "APPLICATION-PROJECT-INPUT-INTEGRITY-001",
                    "stored textual project input is not valid UTF-8",
                ) from exc
            content_projection = {
                "format": "text",
                "encoding": "UTF-8",
                "media_type": item["media_type"],
                "byte_length": item["byte_length"],
                "content_digest": item["content_digest"],
                "value": value,
            }
        else:
            content_projection = {
                "format": "base64",
                "encoding": "base64",
                "media_type": item["media_type"],
                "byte_length": item["byte_length"],
                "content_digest": item["content_digest"],
                "value": base64.b64encode(content).decode("ascii"),
            }
        return {
            "status": "OK",
            "project_input": item,
            "content": content_projection,
            "available_content_formats": available,
        }

    @staticmethod
    def _content_formats(media_type: str) -> list[str]:
        formats = ["metadata", "base64"]
        normalized = media_type.split(";", 1)[0].strip().lower()
        if normalized.startswith("text/") or normalized in _TEXTUAL_MEDIA_TYPES:
            formats.insert(1, "text")
        return formats

    def _research_package_service(self):
        from ..research_package.research_package_service import ResearchPackageService

        return ResearchPackageService(self)

    def build_research_package(self, value: Mapping[str, Any]) -> Mapping[str, Any]:
        return self._research_package_service().build(value)

    def list_research_packages(
        self, *, limit: int = 100, cursor: str | None = None
    ) -> Mapping[str, Any]:
        return self._research_package_service().list(limit=limit, cursor=cursor)

    def show_research_package(self, package_id: str) -> Mapping[str, Any]:
        return self._research_package_service().show(package_id)

    def export_research_package(self, package_id: str, output_dir: str | Path) -> Mapping[str, Any]:
        return self._research_package_service().export(package_id, output_dir)

    def _writer_composition_service(self):
        from ..writer.writer_composition_history_service import WriterCompositionHistoryService

        return WriterCompositionHistoryService(self)

    def capture_writer_composition(
        self, package_id: str, value: Mapping[str, Any]
    ) -> Mapping[str, Any]:
        return self._writer_composition_service().capture(package_id, value)

    def list_writer_compositions(
        self, *, limit: int = 64, cursor: str | None = None
    ) -> Mapping[str, Any]:
        return self._writer_composition_service().list(limit=limit, cursor=cursor)

    def show_writer_composition(self, composition_id: str, version: int) -> Mapping[str, Any]:
        return self._writer_composition_service().show(composition_id, version)

    def diff_writer_composition(
        self, composition_id: str, from_version: int, to_version: int
    ) -> Mapping[str, Any]:
        return self._writer_composition_service().diff(composition_id, from_version, to_version)

    def export_writer_composition(
        self, composition_id: str, version: int, output: str | Path
    ) -> Mapping[str, Any]:
        return self._writer_composition_service().export(composition_id, version, output)

    def select_writer_composition(
        self, composition_id: str, version: int, digest: str
    ) -> Mapping[str, Any]:
        return self._writer_composition_service().select(composition_id, version, digest)

    def export_writer_section_input(
        self, composition_id: str, section_id: str, output: str | Path
    ) -> Mapping[str, Any]:
        return self._writer_composition_service().export_section_input(
            composition_id, section_id, output
        )

    def _writer_round_trip_service(self):
        from ..writer.writer_round_trip_service import WriterRoundTripService

        return WriterRoundTripService(self)

    def export_writer_round_trip_input(
        self, composition_id: str, section_ids: list[str], output: str | Path
    ) -> Mapping[str, Any]:
        return self._writer_round_trip_service().export_input(composition_id, section_ids, output)

    def import_writer_response(self, value: Mapping[str, Any]) -> Mapping[str, Any]:
        return self._writer_round_trip_service().import_response(value)

    def prepare_writer_document_review(self, value: Mapping[str, Any]) -> Mapping[str, Any]:
        return self._writer_round_trip_service().prepare_document_review(value)

    def inspect_writer_round_trip(
        self, composition_id: str, revision_id: str | None = None
    ) -> Mapping[str, Any]:
        return self._writer_round_trip_service().inspect(composition_id, revision_id)
