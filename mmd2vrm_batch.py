"""Batch conversion and structural checks, for testing the converter across many models.

``run_batch`` converts every PMX/PMD under a folder with the automatic config
draft and no per-model tuning, then ``check_vrm`` measures each result. Models
whose draft cannot map the required humanoid bones (props, weapons) are skipped.
"""

from __future__ import annotations

import json
import math
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from config_draft import build_draft
from mmd2vrm_backend import DEFAULT_BLENDER, ConversionOptions, convert, inspect_model
import vrm_injector as vi

ESSENTIAL_PRESETS = vi.ESSENTIAL_PRESETS


def _matrix(position, rotation, scale):
    x, y, z, w = rotation
    r = [[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
         [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
         [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]]
    return [[r[i][0] * scale, r[i][1] * scale, r[i][2] * scale, position[i]] for i in range(3)] + [[0, 0, 0, 1]]


def _mul(a, b):
    return [[sum(a[i][k] * b[k][j] for k in range(4)) for j in range(4)] for i in range(4)]


def _apply(m, v):
    return tuple(m[i][0] * v[0] + m[i][1] * v[1] + m[i][2] * v[2] + m[i][3] for i in range(3))


def _skinned_hand_angles(gltf, binary, bones, resolve):
    """Skin one vertex owned by each hand with the rest pose; report its drop below the shoulder."""
    nodes = gltf["nodes"]
    result = {}
    for side in ("left", "right"):
        hand = bones.get(side + "Hand")
        found = None
        for node in nodes:
            if found or "skin" not in node or "mesh" not in node:
                continue
            skin = gltf["skins"][node["skin"]]
            if hand not in skin["joints"]:
                continue
            slot = skin["joints"].index(hand)
            for primitive in gltf["meshes"][node["mesh"]]["primitives"]:
                attributes = primitive["attributes"]
                if "JOINTS_0" not in attributes:
                    continue
                joints = vi.read_accessor(gltf, binary, attributes["JOINTS_0"])
                weights = vi.read_accessor(gltf, binary, attributes["WEIGHTS_0"])
                for vertex, (js, ws) in enumerate(zip(joints, weights)):
                    if any(j == slot and w > .99 for j, w in zip(js, ws)):
                        found = (skin, primitive, vertex, js, ws)
                        break
                if found:
                    break
        if not found:
            result[side] = None
            continue
        skin, primitive, vertex, js, ws = found
        position = vi.read_accessor(gltf, binary, primitive["attributes"]["POSITION"])[vertex]
        inverse_binds = vi.read_accessor(gltf, binary, skin["inverseBindMatrices"])
        skinned = [0.0, 0.0, 0.0]
        for joint, weight in zip(js, ws):
            if weight <= 0:
                continue
            m = inverse_binds[joint]
            inverse = [[m[c * 4 + r] for c in range(4)] for r in range(4)]
            point = _apply(_mul(_matrix(*resolve(skin["joints"][joint])), inverse), position)
            skinned = [a + weight * b for a, b in zip(skinned, point)]
        shoulder = resolve(bones[side + "UpperArm"])[0]
        direction = vi._unit(tuple(b - a for a, b in zip(shoulder, skinned)))
        result[side] = round(math.degrees(math.atan2(-direction[1], math.hypot(direction[0], direction[2]))), 1)
    return result


def check_vrm(path: Path) -> dict:
    """Structural checks of a converted VRM: orientation, T-pose, scale, expressions, physics, materials."""
    gltf, chunks = vi.read_glb(Path(path))
    binary = next((payload for kind, payload in chunks if kind == vi.BIN_CHUNK), b"")
    vrm = gltf["extensions"]["VRMC_vrm"]
    bones = {name: entry["node"] for name, entry in vrm["humanoid"]["humanBones"].items()}
    resolve, _ = vi._world_transforms(gltf["nodes"])
    position = lambda bone: resolve(bones[bone])[0]

    def arm_drop(side):
        a, b = position(side + "UpperArm"), position(side + "LowerArm")
        v = [q - p for p, q in zip(a, b)]
        return round(math.degrees(math.atan2(-v[1], math.hypot(v[0], v[2]))), 1)

    presets = vrm.get("expressions", {}).get("preset", {})
    springs = gltf["extensions"].get("VRMC_springBone", {}).get("springs", [])
    materials = gltf.get("materials", [])
    return {
        "faces_plus_z": position("leftUpperArm")[0] > 0 > position("rightUpperArm")[0],
        "head_height_m": round(position("head")[1] - min(position("leftFoot")[1], position("rightFoot")[1]) + .08, 2),
        "arm_drop_deg": [arm_drop("left"), arm_drop("right")],
        "skinned_hand_drop_deg": _skinned_hand_angles(gltf, binary, bones, resolve),
        "humanoid_bones": len(bones),
        "missing_essential_presets": [name for name in ESSENTIAL_PRESETS if name not in presets],
        "look_at": "lookAt" in vrm,
        "first_person": "firstPerson" in vrm,
        "springs": len(springs),
        "short_springs": sum(1 for s in springs if len(s["joints"]) <= 2),
        "springs_without_colliders": sum(1 for s in springs if not s.get("colliderGroups")),
        "materials": len(materials),
        "blend_materials": sum(1 for m in materials if m.get("alphaMode") == "BLEND"),
    }


def _job(source: Path, root: Path, output: Path, blender: Path, addon: Path | None) -> dict:
    relative = source.relative_to(root)
    tag = "__".join(relative.with_suffix("").parts)
    folder = output / tag
    folder.mkdir(parents=True, exist_ok=True)
    log = folder / "blender.log"
    log.write_text("", encoding="utf-8")
    result = {"model": str(relative), "folder": str(folder)}
    started = time.time()
    try:
        inventory = inspect_model(source, folder / "inventory.json", blender, addon, log_path=log)
        draft = build_draft(inventory, source)
        missing = draft["draft_review"]["missing_required_bones"]
        (folder / "config.json").write_text(json.dumps(draft, ensure_ascii=False, indent=2), encoding="utf-8")
        if missing:
            result.update(status="skipped", reason="draft could not map required bones: " + ", ".join(missing))
        else:
            draft["vrm"]["meta"]["authors"] = draft["vrm"]["meta"]["authors"] or ["batch test (see source readme)"]
            converted = convert(ConversionOptions(source, folder / "model.vrm", draft, blender, addon, log_path=log))
            report = converted["details"]
            result.update(status="ok", report=str(folder / "model.report.json"),
                          warnings=[w["code"] for w in report.get("warnings", [])],
                          check=check_vrm(folder / "model.vrm"))
    except Exception as exc:  # one broken model must not stop the batch
        result.update(status="failed", error=f"{type(exc).__name__}: {exc}")
        with open(log, "a", encoding="utf-8") as file:
            file.write(traceback.format_exc())
    result["seconds"] = round(time.time() - started)
    return result


def _markdown(results: list[dict]) -> str:
    lines = ["| model | status | height m | arm° | hand° (skinned) | bones | missing presets | springs | BLEND | warnings |",
             "|---|---|---|---|---|---|---|---|---|---|"]
    for r in results:
        c = r.get("check", {})
        hand = c.get("skinned_hand_drop_deg") or {}
        lines.append("| {} | {} | {} | {} | {} | {} | {} | {} | {} | {} |".format(
            r["model"], r["status"] if r["status"] != "failed" else "failed: " + r.get("error", "")[:80],
            c.get("head_height_m", ""), c.get("arm_drop_deg", ""), f"{hand.get('left')}/{hand.get('right')}" if hand else "",
            c.get("humanoid_bones", ""), ", ".join(c.get("missing_essential_presets", [])),
            c.get("springs", ""), c.get("blend_materials", ""), ", ".join(r.get("warnings", []))))
    return "\n".join(lines) + "\n"


def run_batch(root: Path, output: Path, blender: Path = DEFAULT_BLENDER, addon: Path | None = None,
              jobs: int = 3, progress=None) -> dict:
    root, output = Path(root).resolve(), Path(output).resolve()
    sources = sorted(p for p in root.rglob("*") if p.suffix.lower() in (".pmx", ".pmd")
                     and output not in p.parents and p.is_file())
    output.mkdir(parents=True, exist_ok=True)

    def work(source):
        result = _job(source, root, output, blender, addon)
        if progress:
            progress("batch", f"{result['status']:8s} {result['model']} ({result['seconds']} s)")
        return result

    with ThreadPoolExecutor(max(1, jobs)) as pool:
        results = list(pool.map(work, sources))
    summary = {"root": str(root), "models": len(results),
               "ok": sum(r["status"] == "ok" for r in results),
               "skipped": sum(r["status"] == "skipped" for r in results),
               "failed": sum(r["status"] == "failed" for r in results), "results": results}
    (output / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    (output / "summary.md").write_text(_markdown(results), encoding="utf-8")
    return summary
