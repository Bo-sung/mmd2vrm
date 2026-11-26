"""Reusable conversion API for the MMD2VRM command line and future GUI clients.

This module deliberately contains no UI or argparse code. Call :func:`convert`
or :func:`inspect_model` from Python, or use ``mmd2vrm.py`` as a subprocess.
"""

from __future__ import annotations

import json
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from vrm_injector import REQUIRED_HUMAN_BONES, inject_vrm, validate_meta

DEFAULT_BLENDER = Path(r"C:\Program Files\Blender Foundation\Blender 5.2\blender.exe")
ProgressCallback = Callable[[str, str], None]


class ConversionError(RuntimeError):
    """A conversion stage failed with a user-actionable message."""


@dataclass(frozen=True)
class ConversionOptions:
    input_path: Path
    output_path: Path
    config: dict | Path
    blender_path: Path = DEFAULT_BLENDER
    mmd_tools_path: Path | None = None
    log_path: Path | None = None  # send Blender output here instead of the console


def load_config(source: dict | Path | str) -> dict:
    if isinstance(source, dict):
        return source
    path = Path(source)
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConversionError(f"Cannot read config {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConversionError("Config root must be a JSON object")
    return data


def _validate_conversion_config(config: dict) -> None:
    vrm = config.get("vrm")
    if not isinstance(vrm, dict):
        if "armatures" in config and "materials" in config:
            raise ConversionError("This is a model inventory JSON. Use a conversion config JSON with a 'vrm' section.")
        raise ConversionError("Conversion config is missing the 'vrm' object.")
    for field in ("meta", "human_bones"):
        if not isinstance(vrm.get(field), dict):
            raise ConversionError(f"Conversion config is missing the 'vrm.{field}' object.")
    try:
        validate_meta(vrm["meta"])
    except ValueError as exc:
        raise ConversionError(f"Invalid conversion metadata: {exc}") from exc
    if "draft_review" in config:
        missing = sorted(role for role in REQUIRED_HUMAN_BONES
                         if not isinstance(vrm["human_bones"].get(role), str) or not vrm["human_bones"][role].strip())
        if missing:
            raise ConversionError("Map these required bones before converting: " + ", ".join(missing))


def _validated_paths(source: Path, blender: Path, addon: Path | None) -> tuple[Path, Path, Path | None]:
    source, blender = source.expanduser().resolve(), blender.expanduser().resolve()
    addon = addon.expanduser().resolve() if addon else None
    if not source.is_file():
        raise ConversionError(f"Input model does not exist: {source}")
    if source.suffix.lower() not in {".pmx", ".pmd"}:
        raise ConversionError("Input extension must be .pmx or .pmd")
    if not blender.is_file():
        raise ConversionError(f"Blender executable not found: {blender}")
    if addon and not addon.is_dir():
        raise ConversionError(f"MMD Tools folder not found: {addon}")
    return source, blender, addon


def _blender_stage(mode: str, source: Path, target: Path, config: dict,
                   blender: Path, addon: Path | None, progress: ProgressCallback | None,
                   log_path: Path | None = None) -> None:
    stage_script = Path(__file__).with_name("blender_import_export.py")
    # Windows limits the command line, even when individual file paths are short.
    with tempfile.TemporaryDirectory(prefix="mmd2vrm-config-") as folder:
        settings_path = Path(folder) / "settings.json"
        settings_path.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
        command = [str(blender), "--background", "--factory-startup", "--python-exit-code", "1", "--python", str(stage_script),
                   "--", mode, str(source), str(target), "--config-file", str(settings_path)]
        if addon:
            command.extend(["--mmd-tools-path", str(addon)])
        if progress:
            progress("blender", f"Blender {mode}: {source.name}")
        try:
            if log_path:
                with open(log_path, "a", encoding="utf-8", errors="replace") as log:
                    result = subprocess.run(command, check=False, stdout=log, stderr=subprocess.STDOUT)
            else:
                result = subprocess.run(command, check=False)
        except OSError as exc:
            raise ConversionError(f"Could not start Blender: {exc}") from exc
    if result.returncode:
        raise ConversionError(f"Blender {mode} stage failed with exit code {result.returncode}")
    if not target.is_file():
        raise ConversionError(f"Blender completed without creating {target.name}")


def convert(options: ConversionOptions, progress: ProgressCallback | None = None) -> dict:
    """Convert one PMX/PMD file and return the generated conversion report."""
    source, blender, addon = _validated_paths(options.input_path, options.blender_path, options.mmd_tools_path)
    output = options.output_path.expanduser().resolve()
    config = load_config(options.config)
    _validate_conversion_config(config)
    if source == output:
        raise ConversionError("Output path must differ from the input model")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="mmd2vrm-") as work_dir:
        intermediate = Path(work_dir) / "intermediate.glb"
        _blender_stage("convert", source, intermediate, config, blender, addon, progress, options.log_path)
        if progress:
            progress("vrm", f"Building VRM: {output.name}")
        try:
            source_data = json.loads(intermediate.with_suffix(".mmd-data.json").read_text(encoding="utf-8"))
            report = inject_vrm(intermediate, output, config, source_data=source_data)
        except Exception as exc:
            raise ConversionError(f"VRM packaging failed: {exc}") from exc
    report_path = output.with_suffix(".report.json")
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if progress:
        for warning in report.get("warnings", []):
            items = warning.get("items", [])
            detail = (": " + ", ".join(items[:8]) + (" ..." if len(items) > 8 else "")) if items else ""
            progress("warning", f"WARNING [{warning['code']}] {warning['message']}{detail}")
    if progress:
        progress("complete", f"Created {output}")
    return {"output": str(output), "report": str(report_path), "details": report}


def inspect_model(input_path: Path, output_path: Path, blender_path: Path = DEFAULT_BLENDER,
                  mmd_tools_path: Path | None = None,
                  progress: ProgressCallback | None = None, log_path: Path | None = None) -> dict:
    """Import a source model in Blender and return its inventory as JSON data."""
    source, blender, addon = _validated_paths(input_path, blender_path, mmd_tools_path)
    output = output_path.expanduser().resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    _blender_stage("inspect", source, output, {}, blender, addon, progress, log_path)
    try:
        return json.loads(output.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConversionError(f"Blender created an unreadable inventory: {exc}") from exc
