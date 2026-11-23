#!/usr/bin/env python3
"""Convert a PMX/PMD model to a VRM 1.0 GLB container."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from vrm_injector import inject_vrm


DEFAULT_BLENDER = Path(r"C:\Program Files\Blender Foundation\Blender 5.2\blender.exe")


def load_config(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Cannot read config {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("Config root must be a JSON object")
    return data


def run_convert(args: argparse.Namespace) -> int:
    source = args.input.resolve()
    output = args.output.resolve()
    config_path = args.config.resolve()
    blender = (args.blender or DEFAULT_BLENDER).resolve()
    addon_path = args.mmd_tools_path.resolve() if args.mmd_tools_path else None

    if not source.is_file():
        raise ValueError(f"Input model does not exist: {source}")
    if source.suffix.lower() not in {".pmx", ".pmd"}:
        raise ValueError("Input extension must be .pmx or .pmd")
    if not config_path.is_file():
        raise ValueError(f"Config does not exist: {config_path}")
    if not blender.is_file():
        raise ValueError(f"Blender executable not found: {blender}")
    if addon_path and not addon_path.is_dir():
        raise ValueError(f"MMD Tools folder not found: {addon_path}")

    config = load_config(config_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="mmd2vrm-") as work_dir:
        intermediate = Path(work_dir) / "intermediate.glb"
        stage_script = Path(__file__).with_name("blender_import_export.py")
        command = [
            str(blender), "--background", "--factory-startup", "--python", str(stage_script),
            "--", "convert", str(source), str(intermediate), json.dumps(config, ensure_ascii=False),
        ]
        if addon_path:
            command.extend(["--mmd-tools-path", str(addon_path)])
        print(f"[mmd2vrm] Importing {source.name} with Blender 5.2…", flush=True)
        completed = subprocess.run(command, check=False)
        if completed.returncode != 0:
            raise RuntimeError(f"Blender conversion stage failed with exit code {completed.returncode}")
        if not intermediate.is_file():
            raise RuntimeError("Blender exited successfully but did not create the intermediate GLB")
        report = inject_vrm(intermediate, output, config)

    report_path = output.with_suffix(".report.json")
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"[mmd2vrm] Created {output}")
    print(f"[mmd2vrm] Report: {report_path}")
    return 0


def run_inspect(args: argparse.Namespace) -> int:
    source = args.input.resolve()
    blender = (args.blender or DEFAULT_BLENDER).resolve()
    addon_path = args.mmd_tools_path.resolve() if args.mmd_tools_path else None
    if not source.is_file() or source.suffix.lower() not in {".pmx", ".pmd"}:
        raise ValueError("Inspect input must be an existing .pmx or .pmd file")
    if not blender.is_file():
        raise ValueError(f"Blender executable not found: {blender}")
    if addon_path and not addon_path.is_dir():
        raise ValueError(f"MMD Tools folder not found: {addon_path}")
    output = args.output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    stage_script = Path(__file__).with_name("blender_import_export.py")
    command = [
        str(blender), "--background", "--factory-startup", "--python", str(stage_script),
        "--", "inspect", str(source), str(output), "{}",
    ]
    if addon_path:
        command.extend(["--mmd-tools-path", str(addon_path)])
    completed = subprocess.run(command, check=False)
    if completed.returncode != 0 or not output.is_file():
        raise RuntimeError(f"Blender inspect stage failed with exit code {completed.returncode}")
    print(f"[mmd2vrm] Model inventory: {output}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="mmd2vrm", description="Convert PMX/PMD models to VRM 1.0")
    subparsers = parser.add_subparsers(dest="command", required=True)
    convert = subparsers.add_parser("convert", help="Convert one PMX/PMD model")
    convert.add_argument("input", type=Path)
    convert.add_argument("output", type=Path)
    convert.add_argument("--config", type=Path, required=True)
    convert.add_argument("--blender", type=Path, help="Blender executable (defaults to the supplied Blender 5.2 path)")
    convert.add_argument("--mmd-tools-path", type=Path, help="Optional path to the unpacked MMD Tools addon")
    convert.set_defaults(handler=run_convert)
    inspect = subparsers.add_parser("inspect", help="Import a model and list bones, morphs, and materials")
    inspect.add_argument("input", type=Path)
    inspect.add_argument("--output", type=Path, default=Path("model.inventory.json"))
    inspect.add_argument("--blender", type=Path, help="Blender executable (defaults to the supplied Blender 5.2 path)")
    inspect.add_argument("--mmd-tools-path", type=Path, help="Optional path to the unpacked MMD Tools addon")
    inspect.set_defaults(handler=run_inspect)
    return parser


def main() -> int:
    args = build_parser().parse_args()
    try:
        return args.handler(args)
    except (ValueError, RuntimeError, KeyError, TypeError) as exc:
        print(f"[mmd2vrm] ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
