"""Reusable conversion API for the MMD2VRM command line and future GUI clients.

This module deliberately contains no UI or argparse code. Call :func:`convert`
or :func:`inspect_model` from Python, or use ``mmd2vrm.py`` as a subprocess.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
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
    use_cache: bool = True  # reuse the Blender stage when only VRM-stage settings changed
    fbx_targets: tuple[str, ...] = ()  # also export FBX for these targets ("unity", "unreal")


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
                # Keep stdout clean for --json: Blender's chatter goes to stderr.
                result = subprocess.run(command, check=False, stdout=sys.stderr, stderr=subprocess.STDOUT)
        except OSError as exc:
            raise ConversionError(f"Could not start Blender: {exc}") from exc
    if result.returncode:
        raise ConversionError(f"Blender {mode} stage failed with exit code {result.returncode}")
    if not target.is_file():
        raise ConversionError(f"Blender completed without creating {target.name}")


def run_blender_script(script: Path, arguments: list[str], blender: Path,
                       progress: ProgressCallback | None = None, log_path: Path | None = None,
                       label: str = "Blender") -> None:
    """Run a standalone Blender script (no MMD Tools needed) and raise ConversionError on failure."""
    command = [str(blender), "--background", "--factory-startup", "--python-exit-code", "1",
               "--python", str(script), "--", *arguments]
    if progress:
        progress("blender", label)
    try:
        if log_path:
            with open(log_path, "a", encoding="utf-8", errors="replace") as log:
                result = subprocess.run(command, check=False, stdout=log, stderr=subprocess.STDOUT)
        else:
            result = subprocess.run(command, check=False, stdout=sys.stderr, stderr=subprocess.STDOUT)
    except OSError as exc:
        raise ConversionError(f"Could not start Blender: {exc}") from exc
    if result.returncode:
        raise ConversionError(f"{label} failed with exit code {result.returncode}")


def export_fbx(vrm_path: Path, target: str, blender_path: Path = DEFAULT_BLENDER, output: Path | None = None,
               progress: ProgressCallback | None = None, log_path: Path | None = None) -> dict:
    """Export a converted VRM as FBX for "unity" or "unreal", with a sidecar JSON."""
    from mmd2vrm_fbx import export_fbx as export

    vrm_path = vrm_path.expanduser().resolve()
    blender = blender_path.expanduser().resolve()
    if not vrm_path.is_file():
        raise ConversionError(f"VRM file does not exist: {vrm_path}")
    if not blender.is_file():
        raise ConversionError(f"Blender executable not found: {blender}")
    try:
        return export(vrm_path, target, lambda script, args: run_blender_script(
            script, args, blender, progress, log_path, f"Blender FBX export ({target}): {vrm_path.name}"), output)
    except ConversionError:
        raise
    except Exception as exc:
        raise ConversionError(f"FBX export failed: {exc}") from exc


# Config that changes what Blender exports. Everything else (bone mapping, metadata,
# materials, expressions while all morphs are kept, springs) is applied in the VRM
# stage, so editing it reuses the cached Blender output.
def _blender_stage_key(source: Path, config: dict, blender: Path, addon: Path | None) -> str:
    vrm = config.get("vrm", {})
    preserve = vrm.get("preserve_all_morphs", True)
    stat = source.stat()
    code = hashlib.sha256()
    for name in ("blender_import_export.py", "blender_preserve.py"):
        code.update(Path(__file__).with_name(name).read_bytes())
    payload = {
        "source": str(source), "size": stat.st_size, "mtime": stat.st_mtime_ns,
        "import": config.get("import"), "rig": config.get("rig"),
        "bake_bone_morphs": vrm.get("bake_bone_morphs", True), "preserve_all_morphs": preserve,
        "expressions": None if preserve else vrm.get("expressions"),
        "blender": str(blender), "addon": str(addon) if addon else None, "code": code.hexdigest(),
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def cache_root() -> Path:
    base = os.environ.get("LOCALAPPDATA") or os.path.join(Path.home(), ".cache")
    return Path(base) / "mmd2vrm" / "cache"


def _cached_blender_stage(source: Path, config: dict, blender: Path, addon: Path | None, use_cache: bool,
                          progress: ProgressCallback | None, log_path: Path | None) -> tuple[Path, bool, float]:
    """Run the Blender stage, or reuse its last output for this model when nothing it depends on changed."""
    folder = cache_root() / hashlib.sha1(str(source).lower().encode("utf-8")).hexdigest()[:16]
    intermediate = folder / "intermediate.glb"
    data = intermediate.with_suffix(".mmd-data.json")
    key_file = folder / "key.txt"
    key = _blender_stage_key(source, config, blender, addon)
    fresh = intermediate.is_file() and data.is_file() and key_file.is_file()
    if use_cache and fresh and key_file.read_text(encoding="utf-8") == key:
        if progress:
            progress("blender", f"Reusing the cached Blender stage for {source.name}")
        return intermediate, True, 0.0
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True, exist_ok=True)
    started = time.time()
    _blender_stage("convert", source, intermediate, config, blender, addon, progress, log_path)
    key_file.write_text(key, encoding="utf-8")
    return intermediate, False, round(time.time() - started, 1)


def convert(options: ConversionOptions, progress: ProgressCallback | None = None) -> dict:
    """Convert one PMX/PMD file and return the generated conversion report."""
    source, blender, addon = _validated_paths(options.input_path, options.blender_path, options.mmd_tools_path)
    output = options.output_path.expanduser().resolve()
    config = load_config(options.config)
    _validate_conversion_config(config)
    if source == output:
        raise ConversionError("Output path must differ from the input model")
    output.parent.mkdir(parents=True, exist_ok=True)
    intermediate, cached, blender_seconds = _cached_blender_stage(
        source, config, blender, addon, options.use_cache, progress, options.log_path)
    if progress:
        progress("vrm", f"Building VRM: {output.name}")
    started = time.time()
    try:
        source_data = json.loads(intermediate.with_suffix(".mmd-data.json").read_text(encoding="utf-8"))
        report = inject_vrm(intermediate, output, config, source_data=source_data)
    except Exception as exc:
        raise ConversionError(f"VRM packaging failed: {exc}") from exc
    report["blender_stage"] = {"cached": cached, "seconds": blender_seconds,
                               "vrm_stage_seconds": round(time.time() - started, 1)}
    if options.fbx_targets:
        report["fbx"] = [export_fbx(output, target, blender, progress=progress, log_path=options.log_path)
                         for target in options.fbx_targets]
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
