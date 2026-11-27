#!/usr/bin/env python3
"""CLI frontend for the reusable MMD2VRM backend."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from config_draft import build_draft

from mmd2vrm_backend import (
    DEFAULT_BLENDER,
    ConversionError,
    ConversionOptions,
    convert,
    export_fbx,
    inspect_model,
)

VERSION = "0.2.0"


def _progress(_stage: str, message: str) -> None:
    print(f"[mmd2vrm] {message}", file=sys.stderr, flush=True)


def _run_convert(args: argparse.Namespace) -> dict:
    return convert(ConversionOptions(args.input, args.output, args.config, args.blender,
                                     args.mmd_tools_path, use_cache=not args.no_cache,
                                     fbx_targets=tuple(args.fbx or ())), progress=_progress)


def _run_fbx(args: argparse.Namespace) -> dict:
    return export_fbx(args.input, args.target, args.blender, args.output, progress=_progress)


def _run_inspect(args: argparse.Namespace) -> dict:
    draft_output = args.draft_output.resolve() if args.draft_output else None
    if draft_output and (draft_output == args.output.resolve() or draft_output == args.input.resolve()):
        raise ConversionError("The draft path must differ from the inventory and model paths.")
    if draft_output and draft_output.exists():
        raise ConversionError(f"A conversion config already exists: {draft_output}")
    inventory = inspect_model(args.input, args.output, args.blender,
                              args.mmd_tools_path, progress=_progress)
    result = {"inventory": str(args.output.resolve()), "details": inventory}
    if draft_output:
        draft = build_draft(inventory, args.input)
        draft_output.parent.mkdir(parents=True, exist_ok=True)
        with draft_output.open("x", encoding="utf-8") as file:
            json.dump(draft, file, ensure_ascii=False, indent=2)
            file.write("\n")
        result["draft"] = str(draft_output)
    return result


def _run_draft(args: argparse.Namespace) -> dict:
    """Build a config draft from an existing inventory without starting Blender."""
    inventory = json.loads(args.inventory.read_text(encoding="utf-8"))
    if "armatures" not in inventory:
        raise ConversionError("This file is not a model inventory JSON.")
    source = args.source or Path(inventory.get("source") or args.inventory.with_suffix(".pmx"))
    draft = build_draft(inventory, source)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(draft, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {"draft": str(args.output.resolve()), "missing_required_bones": draft["draft_review"]["missing_required_bones"]}


def _run_batch(args: argparse.Namespace) -> dict:
    from mmd2vrm_batch import run_batch

    summary = run_batch(args.root, args.output, args.blender, args.mmd_tools_path, args.jobs, progress=_progress)
    return {"summary": str((args.output / "summary.json").resolve()),
            **{key: summary[key] for key in ("models", "ok", "skipped", "failed")}}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mmd2vrm",
        description="Convert PMX/PMD models to VRM 1.0. The backend can also be called from Python.",
    )
    parser.add_argument("--version", action="version", version=f"mmd2vrm {VERSION}")
    subparsers = parser.add_subparsers(dest="command", required=True)

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--blender", type=Path, default=DEFAULT_BLENDER,
                        help=f"Blender executable (default: {DEFAULT_BLENDER})")
    common.add_argument("--mmd-tools-path", type=Path,
                        help="Optional path to the unpacked MMD Tools addon folder")
    common.add_argument("--json", action="store_true", help="Print the result as JSON")

    convert_parser = subparsers.add_parser("convert", parents=[common], help="Convert one PMX/PMD model")
    convert_parser.add_argument("input", type=Path)
    convert_parser.add_argument("output", type=Path)
    convert_parser.add_argument("--config", type=Path, required=True)
    convert_parser.add_argument("--no-cache", action="store_true",
                                help="Always rerun Blender instead of reusing the cached Blender stage")
    convert_parser.add_argument("--fbx", nargs="+", choices=("unity", "unreal"),
                                help="Also export FBX for these engines (OUT.<target>.fbx plus a sidecar JSON)")
    convert_parser.set_defaults(handler=_run_convert)

    inspect_parser = subparsers.add_parser("inspect", parents=[common],
                                           help="List imported bones, morphs, and materials")
    inspect_parser.add_argument("input", type=Path)
    inspect_parser.add_argument("--output", type=Path, default=Path("model.inventory.json"))
    inspect_parser.add_argument("--draft-output", type=Path, help="Write a new conversion config draft")
    inspect_parser.set_defaults(handler=_run_inspect)

    draft_parser = subparsers.add_parser("draft", parents=[common],
                                         help="Write a config draft from an inventory JSON (no Blender)")
    draft_parser.add_argument("inventory", type=Path)
    draft_parser.add_argument("--output", type=Path, required=True)
    draft_parser.add_argument("--source", type=Path, help="Source model path recorded in the draft")
    draft_parser.set_defaults(handler=_run_draft)

    fbx_parser = subparsers.add_parser("fbx", parents=[common],
                                       help="Export a converted VRM as FBX for Unity or Unreal Engine")
    fbx_parser.add_argument("input", type=Path, help="VRM produced by mmd2vrm convert")
    fbx_parser.add_argument("--target", choices=("unity", "unreal"), required=True)
    fbx_parser.add_argument("--output", type=Path, help="FBX path (default: INPUT.<target>.fbx)")
    fbx_parser.set_defaults(handler=_run_fbx)

    batch_parser = subparsers.add_parser("batch", parents=[common],
                                         help="Convert every PMX/PMD under a folder with automatic drafts and check the results")
    batch_parser.add_argument("root", type=Path)
    batch_parser.add_argument("--output", type=Path, required=True)
    batch_parser.add_argument("--jobs", type=int, default=3, help="Parallel Blender processes (default: 3)")
    batch_parser.set_defaults(handler=_run_batch)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result = args.handler(args)
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        elif args.command == "convert":
            print(f"[mmd2vrm] Report: {result['report']}")
        elif args.command == "fbx":
            print(f"[mmd2vrm] FBX: {result['fbx']}  (sidecar: {result['sidecar']})")
        elif args.command == "draft":
            print(f"[mmd2vrm] Config draft: {result['draft']}")
        elif args.command == "batch":
            print(f"[mmd2vrm] {result['ok']} converted, {result['skipped']} skipped, {result['failed']} failed. "
                  f"Summary: {result['summary']}")
        else:
            print(f"[mmd2vrm] Model inventory: {result['inventory']}")
            if "draft" in result:
                print(f"[mmd2vrm] Config draft: {result['draft']}")
        return 0
    except (ConversionError, OSError, ValueError, KeyError, TypeError) as exc:
        print(f"[mmd2vrm] ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
