"""FBX export of a converted VRM for Unity and Unreal Engine.

FBX carries the mesh, skin, shape keys (blend shapes / morph targets), embedded textures,
and the skeleton. It has no place for VRM's humanoid map, expression presets, springs,
material alpha modes, eye control, or licence metadata. The exporter therefore:

- renames humanoid bones to the Mixamo-style standard names that Unity's Humanoid
  auto-mapping and Unreal's IK Rig auto-characterisation both recognise;
- bakes the VRM T-pose into the bind pose;
- writes a sidecar JSON with everything FBX cannot hold, keyed by the FBX bone and
  blend shape names.
"""

from __future__ import annotations

import json
import shutil
import struct
import tempfile
from pathlib import Path

TARGETS = ("unity", "unreal")

# VRM 1.0 humanoid bone -> standard name (Mixamo naming without the "mixamorig:" prefix).
STANDARD_NAMES = {
    "hips": "Hips", "spine": "Spine", "chest": "Spine1", "upperChest": "Spine2",
    "neck": "Neck", "head": "Head", "jaw": "Jaw", "leftEye": "LeftEye", "rightEye": "RightEye",
}
for _side, _Side in (("left", "Left"), ("right", "Right")):
    STANDARD_NAMES.update({
        f"{_side}Shoulder": f"{_Side}Shoulder", f"{_side}UpperArm": f"{_Side}Arm",
        f"{_side}LowerArm": f"{_Side}ForeArm", f"{_side}Hand": f"{_Side}Hand",
        f"{_side}UpperLeg": f"{_Side}UpLeg", f"{_side}LowerLeg": f"{_Side}Leg",
        f"{_side}Foot": f"{_Side}Foot", f"{_side}Toes": f"{_Side}ToeBase",
    })
    for _finger, _Finger in (("Thumb", "Thumb"), ("Index", "Index"), ("Middle", "Middle"),
                             ("Ring", "Ring"), ("Little", "Pinky")):
        segments = ("Metacarpal", "Proximal", "Distal") if _finger == "Thumb" else ("Proximal", "Intermediate", "Distal")
        for _number, _segment in enumerate(segments, start=1):
            STANDARD_NAMES[f"{_side}{_finger}{_segment}"] = f"{_Side}Hand{_Finger}{_number}"

# Exporter settings per target. Unity: bake the axis conversion so the root has no
# -90 degree rotation. Unreal: FBX All scaling avoids the x100 root bone scale, and the
# armature becomes the "root" bone that Unreal skeletons expect.
PRESETS = {
    "unity": {"armature_name": "Armature",
              "fbx": {"axis_forward": "-Z", "axis_up": "Y", "apply_scale_options": "FBX_SCALE_ALL",
                      "bake_space_transform": True}},
    "unreal": {"armature_name": "root",
               "fbx": {"axis_forward": "-Z", "axis_up": "Y", "apply_scale_options": "FBX_SCALE_ALL",
                       "bake_space_transform": False}},
}


def unity_human_name(vrm_bone: str) -> str | None:
    """VRM humanoid bone -> Unity HumanTrait.BoneName (Unity's thumb starts one segment later)."""
    for side, Side in (("left", "Left"), ("right", "Right")):
        if vrm_bone.startswith(side) and any(f in vrm_bone for f in ("Thumb", "Index", "Middle", "Ring", "Little")):
            rest = vrm_bone[len(side):]
            for finger in ("Thumb", "Index", "Middle", "Ring", "Little"):
                if rest.startswith(finger):
                    segment = rest[len(finger):]
                    if finger == "Thumb":
                        segment = {"Metacarpal": "Proximal", "Proximal": "Intermediate", "Distal": "Distal"}[segment]
                    return f"{Side} {finger} {segment}"
    return vrm_bone[0].upper() + vrm_bone[1:]


def read_vrm(path: Path) -> tuple[dict, bytes]:
    data = path.read_bytes()
    if data[:4] != b"glTF":
        raise ValueError(f"Not a VRM/GLB file: {path}")
    length = struct.unpack_from("<I", data, 12)[0]
    return json.loads(data[20:20 + length]), data[20 + length:]


def importable_glb(gltf: dict, binary_chunks: bytes, path: Path) -> None:
    """Write a copy Blender's glTF importer accepts (VRM extensions become optional)."""
    copy = dict(gltf)
    copy.pop("extensionsRequired", None)
    payload = json.dumps(copy, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    payload += b" " * (-len(payload) % 4)
    total = 12 + 8 + len(payload) + len(binary_chunks)
    path.write_bytes(b"glTF" + struct.pack("<II", 2, total) + struct.pack("<II", len(payload), 0x4E4F534A)
                     + payload + binary_chunks)


def bone_renames(gltf: dict) -> dict[str, str]:
    nodes = gltf["nodes"]
    human = gltf["extensions"]["VRMC_vrm"]["humanoid"]["humanBones"]
    return {nodes[entry["node"]]["name"]: STANDARD_NAMES[bone]
            for bone, entry in human.items() if bone in STANDARD_NAMES}


def sidecar(gltf: dict, renames: dict[str, str], target: str, fbx_path: Path) -> dict:
    """What FBX cannot carry, expressed with the FBX's own bone, mesh, and blend shape names."""
    nodes, meshes, materials = gltf["nodes"], gltf.get("meshes", []), gltf.get("materials", [])
    vrm = gltf["extensions"]["VRMC_vrm"]
    bone_name = lambda index: renames.get(nodes[index].get("name"), nodes[index].get("name"))

    def blend_shape(bind):
        node = nodes[bind["node"]]
        mesh = meshes[node["mesh"]]
        names = mesh.get("extras", {}).get("targetNames", [])
        return {"mesh": node.get("name"), "blendShape": names[bind["index"]] if bind["index"] < len(names) else bind["index"],
                "weight": bind.get("weight", 1.0)}

    def expression(entry):
        return {
            "blendShapes": [blend_shape(b) for b in entry.get("morphTargetBinds", [])],
            "materialColors": [{"material": materials[b["material"]].get("name"), "type": b["type"],
                                "targetValue": b["targetValue"]} for b in entry.get("materialColorBinds", [])],
            "textureTransforms": [{"material": materials[b["material"]].get("name"), "scale": b.get("scale"),
                                   "offset": b.get("offset")} for b in entry.get("textureTransformBinds", [])],
        }

    expressions = vrm.get("expressions", {})
    springs = gltf.get("extensions", {}).get("VRMC_springBone", {})
    colliders = springs.get("colliders", [])
    return {
        "format": "mmd2vrm-fbx-sidecar/1",
        "fbx": fbx_path.name,
        "target": target,
        "note": "FBX has no place for these. Bone, mesh, and blend shape names match the FBX.",
        "humanoid": {bone: bone_name(entry["node"]) for bone, entry in vrm["humanoid"]["humanBones"].items()},
        # Read by MMD2VRMFbxImporter.cs (Unity) so the avatar does not depend on auto-mapping,
        # which tends to pick MMD twist bones (腕捩) as the upper arm.
        "unityHumanoid": [{"humanName": unity_human_name(bone), "boneName": bone_name(entry["node"])}
                          for bone, entry in vrm["humanoid"]["humanBones"].items()],
        "boneRenames": renames,
        "expressions": {
            "preset": {name: expression(entry) for name, entry in expressions.get("preset", {}).items()},
            "custom": {name: expression(entry) for name, entry in expressions.get("custom", {}).items()},
        },
        "springs": [
            {"name": spring.get("name"),
             "joints": [{"bone": bone_name(j["node"]), **{k: v for k, v in j.items() if k != "node"}}
                        for j in spring["joints"] if not nodes[j["node"]].get("name", "").startswith("__MMD2VRM")],
             "colliderGroups": spring.get("colliderGroups", [])}
            for spring in springs.get("springs", [])
        ],
        "colliders": [{"bone": bone_name(c["node"]), "shape": c["shape"]} for c in colliders],
        "colliderGroups": springs.get("colliderGroups", []),
        "materials": {m.get("name"): {"alphaMode": m.get("alphaMode", "OPAQUE"), "alphaCutoff": m.get("alphaCutoff"),
                                      "unlit": "KHR_materials_unlit" in m.get("extensions", {})} for m in materials},
        "lookAt": vrm.get("lookAt"),
        "meta": vrm.get("meta"),
    }


def unity_importer_source() -> Path | None:
    """MMD2VRMFbxImporter.cs from the repository or from the desktop app's bundled CLI folder."""
    here = Path(__file__).resolve().parent
    for candidate in (here / "UnityTool" / "Assets" / "Editor" / "MMD2VRMFbxImporter.cs", here / "MMD2VRMFbxImporter.cs"):
        if candidate.is_file():
            return candidate
    return None


def fbx_paths(vrm_path: Path, target: str) -> tuple[Path, Path]:
    stem = vrm_path.with_suffix("")
    return Path(f"{stem}.{target}.fbx"), Path(f"{stem}.{target}.sidecar.json")


def export_fbx(vrm_path: Path, target: str, run_blender, output: Path | None = None) -> dict:
    """Export one target. ``run_blender(script, args)`` runs a Blender script and raises on failure."""
    if target not in TARGETS:
        raise ValueError(f"FBX target must be one of: {', '.join(TARGETS)}")
    gltf, chunks = read_vrm(vrm_path)
    if "VRMC_vrm" not in gltf.get("extensions", {}):
        raise ValueError("FBX export needs a VRM 1.0 file produced by mmd2vrm convert")
    fbx_path, sidecar_path = fbx_paths(vrm_path, target)
    if output is not None:
        fbx_path, sidecar_path = output, output.with_suffix(".sidecar.json")
    renames = bone_renames(gltf)
    with tempfile.TemporaryDirectory(prefix="mmd2vrm-fbx-") as folder:
        folder = Path(folder)
        glb = folder / "model.glb"
        importable_glb(gltf, chunks, glb)
        options = folder / "options.json"
        options.write_text(json.dumps({**PRESETS[target], "bone_renames": renames, "bake_rest_pose": True},
                                      ensure_ascii=False), encoding="utf-8")
        result_file = folder / "result.json"
        run_blender(Path(__file__).with_name("blender_fbx_export.py"), [str(glb), str(fbx_path), str(options), str(result_file)])
        result = json.loads(result_file.read_text(encoding="utf-8"))
    sidecar_path.write_text(json.dumps(sidecar(gltf, renames, target, fbx_path), ensure_ascii=False, indent=2) + "\n",
                            encoding="utf-8")
    importer = None
    if target == "unity":
        # Dropping the output folder into a Unity project then applies the exact mapping.
        source = unity_importer_source()
        if source is not None:
            importer = fbx_path.parent / "Editor" / source.name
            importer.parent.mkdir(exist_ok=True)
            shutil.copyfile(source, importer)
    return {"target": target, "fbx": str(fbx_path), "sidecar": str(sidecar_path),
            "unity_importer": str(importer) if importer else None,
            "bones": result["bones"], "shape_keys": result["shape_keys"], "images": result["images"],
            "renamed_bones": len(result["renamed"])}
