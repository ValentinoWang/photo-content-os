"""Guard module import directions to prevent circular dependencies."""
from __future__ import annotations

import ast
from pathlib import Path

from studio.roughcut import cloud_transcriber, cut_plan

ROOT = Path(__file__).resolve().parent.parent

FORBIDDEN_TARGETS = (
    "studio.roughcut.application",
    "studio.roughcut.cut_plan",
    "studio.roughcut.desk_steps",
    "studio.routes",
)

GUARDED_FILES = (
    "studio/roughcut/cloud_transcriber.py",
    "studio/roughcut/export_ticket.py",
    "studio/direct/handoff_contract.py",
)

TRIP_TEXT_FORBIDDEN: dict[str, tuple[str, ...]] = {
    "scripts/intake/trip_text.py": (
        "scripts.intake.trip_text_send",
        "intake.trip_text_send",
        "trip_text_send",
        "scripts.intake.trip_text_jobs",
        "intake.trip_text_jobs",
        "trip_text_jobs",
        "scripts.intake.trip_text_board",
        "intake.trip_text_board",
        "trip_text_board",
    ),
    "scripts/intake/trip_text_send.py": (
        "scripts.intake.trip_text_jobs",
        "intake.trip_text_jobs",
        "trip_text_jobs",
        "scripts.intake.trip_text_board",
        "intake.trip_text_board",
        "trip_text_board",
    ),
    "scripts/intake/trip_text_jobs.py": (
        "scripts.intake.trip_text_board",
        "intake.trip_text_board",
        "trip_text_board",
    ),
}


def _resolve_import_from(module_name: str, node: ast.ImportFrom) -> list[str]:
    package_parts = module_name.split(".")[:-1]
    if node.level > 0:
        trim = node.level - 1
        base_parts = package_parts[: len(package_parts) - trim] if trim <= len(package_parts) else []
        if node.module:
            base = ".".join(base_parts + [node.module])
        else:
            base = ".".join(base_parts)
    else:
        base = node.module or ""

    resolved: list[str] = []
    if base:
        resolved.append(base)
    for alias in node.names:
        if alias.name == "*":
            continue
        resolved.append(f"{base}.{alias.name}" if base else alias.name)
    return resolved


def _is_forbidden(target: str, forbidden_targets: tuple[str, ...] = FORBIDDEN_TARGETS) -> bool:
    for forbidden in forbidden_targets:
        if target == forbidden or target.startswith(forbidden + "."):
            return True
    return False


def _find_forbidden_imports(
    rel_path: str,
    forbidden_targets: tuple[str, ...] = FORBIDDEN_TARGETS,
) -> list[tuple[int, str]]:
    source_path = ROOT / rel_path
    tree = ast.parse(source_path.read_text(encoding="utf-8"), filename=rel_path)
    module_name = rel_path[:-3].replace("/", ".")
    violations: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if _is_forbidden(alias.name, forbidden_targets):
                    violations.append((node.lineno, alias.name))
        elif isinstance(node, ast.ImportFrom):
            for resolved in _resolve_import_from(module_name, node):
                if _is_forbidden(resolved, forbidden_targets):
                    violations.append((node.lineno, resolved))
    return violations


def test_guarded_modules_do_not_import_higher_layers():
    all_violations: list[str] = []
    for rel_path in GUARDED_FILES:
        for lineno, target in _find_forbidden_imports(rel_path):
            all_violations.append(f"{rel_path}:{lineno} -> {target}")
    assert all_violations == [], "Forbidden reverse imports found:\n" + "\n".join(all_violations)


def test_trip_text_modules_import_one_way_only():
    all_violations: list[str] = []
    for rel_path, forbidden in TRIP_TEXT_FORBIDDEN.items():
        for lineno, target in _find_forbidden_imports(rel_path, forbidden):
            all_violations.append(f"{rel_path}:{lineno} -> {target}")
    assert all_violations == [], "Forbidden trip_text reverse imports found:\n" + "\n".join(all_violations)


def test_cut_plan_reexports_cloud_transcriber_symbols():
    assert cut_plan.CloudTranscriber is cloud_transcriber.CloudTranscriber
    assert cut_plan._build_take is cloud_transcriber._build_take
    assert cut_plan._receipts_dir is cloud_transcriber._receipts_dir
