"""Minimal VRM 1.0 extension writer for GLB files, using only stdlib."""

from __future__ import annotations

import json
import io
import math
import struct
import zlib
from pathlib import Path


MAGIC = b"glTF"
JSON_CHUNK = 0x4E4F534A
BIN_CHUNK = 0x004E4942
REQUIRED_HUMAN_BONES = {
    "hips", "spine", "head",
    "leftUpperArm", "leftLowerArm", "leftHand",
    "rightUpperArm", "rightLowerArm", "rightHand",
    "leftUpperLeg", "leftLowerLeg", "leftFoot",
    "rightUpperLeg", "rightLowerLeg", "rightFoot",
}
ALLOWED_META = {
    "name", "version", "authors", "copyrightInformation", "contactInformation",
    "references", "thirdPartyLicenses", "thumbnailImage", "licenseUrl", "avatarPermission",
    "allowExcessivelyViolentUsage", "allowExcessivelySexualUsage", "commercialUsage",
    "allowPoliticalOrReligiousUsage", "allowAntisocialOrHateUsage", "creditNotation",
    "allowRedistribution", "modification", "otherLicenseUrl", "extensions", "extras",
}
META_ENUMS = {
    "avatarPermission": {"onlyAuthor", "onlySeparatelyLicensedPerson", "everyone"},
    "commercialUsage": {"personalNonProfit", "personalProfit", "corporation"},
    "creditNotation": {"required", "unnecessary"},
    "modification": {"prohibited", "allowModification", "allowModificationRedistribution"},
}
REQUIRED_META = {"name", "authors", "licenseUrl"}
PRESET_EXPRESSIONS = {
    "happy", "angry", "sad", "relaxed", "surprised", "aa", "ih", "ou", "ee", "oh",
    "blink", "blinkLeft", "blinkRight", "lookUp", "lookDown", "lookLeft", "lookRight",
    "neutral",
}


def read_glb(path: Path):
    data = path.read_bytes()
    if len(data) < 12 or data[:4] != MAGIC:
        raise ValueError(f"Not a GLB file: {path}")
    version, declared_length = struct.unpack_from("<II", data, 4)
    if version != 2:
        raise ValueError(f"GLB version 2 is required, got {version}")
    if declared_length != len(data):
        raise ValueError(f"Invalid GLB length header ({declared_length}) for {len(data)} bytes")
    chunks = []
    offset = 12
    while offset < len(data):
        if offset + 8 > len(data):
            raise ValueError("Truncated GLB chunk header")
        length, kind = struct.unpack_from("<II", data, offset)
        offset += 8
        end = offset + length
        if end > len(data):
            raise ValueError("Truncated GLB chunk payload")
        chunks.append((kind, data[offset:end]))
        offset = end
    if not chunks or chunks[0][0] != JSON_CHUNK:
        raise ValueError("GLB must start with a JSON chunk")
    try:
        gltf = json.loads(chunks[0][1].decode("utf-8").rstrip(" \t\r\n\0"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"Invalid GLB JSON chunk: {exc}") from exc
    return gltf, chunks


def write_glb(path: Path, gltf: dict, chunks):
    json_bytes = json.dumps(gltf, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    json_bytes += b" " * ((-len(json_bytes)) % 4)
    output_chunks = [(JSON_CHUNK, json_bytes), *chunks[1:]]
    parts = []
    total_length = 12
    for kind, payload in output_chunks:
        if len(payload) % 4:
            raise ValueError(f"GLB chunk {kind:#x} is not 4-byte aligned")
        parts.append(struct.pack("<II", len(payload), kind) + payload)
        total_length += 8 + len(payload)
    path.write_bytes(MAGIC + struct.pack("<II", 2, total_length) + b"".join(parts))


def validate_meta(meta):
    if not isinstance(meta, dict):
        raise ValueError("vrm.meta must be a JSON object")
    missing = REQUIRED_META - meta.keys()
    if missing:
        raise ValueError("vrm.meta is missing required fields: " + ", ".join(sorted(missing)))
    unknown = meta.keys() - ALLOWED_META
    if unknown:
        raise ValueError("Unknown VRM meta fields: " + ", ".join(sorted(unknown)))
    if not isinstance(meta["name"], str) or not meta["name"].strip():
        raise ValueError("vrm.meta.name must be a non-empty string")
    if not isinstance(meta["authors"], list) or not meta["authors"] or not all(isinstance(x, str) and x.strip() for x in meta["authors"]):
        raise ValueError("vrm.meta.authors must be a non-empty array of non-empty strings")
    if not isinstance(meta["licenseUrl"], str) or not meta["licenseUrl"].strip():
        raise ValueError("vrm.meta.licenseUrl must be a non-empty string")
    for field, allowed in META_ENUMS.items():
        if field in meta and meta[field] not in allowed:
            raise ValueError(f"vrm.meta.{field} must be one of: {', '.join(sorted(allowed))}")
    return dict(meta)


def build_humanoid(gltf, mappings):
    if not isinstance(mappings, dict):
        raise ValueError("vrm.human_bones must map VRM bone names to exported GLTF node names")
    missing = REQUIRED_HUMAN_BONES - mappings.keys()
    if missing:
        raise ValueError("vrm.human_bones is missing required VRM bones: " + ", ".join(sorted(missing)))
    node_names = {}
    for index, node in enumerate(gltf.get("nodes", [])):
        name = node.get("name")
        if name:
            node_names.setdefault(name, []).append(index)
    resolved = {}
    for vrm_bone, source_name in mappings.items():
        if not isinstance(source_name, str) or not source_name:
            raise ValueError(f"human_bones.{vrm_bone} must be a non-empty node name")
        matches = node_names.get(source_name, [])
        if not matches:
            raise ValueError(f"Could not find GLB node {source_name!r} for VRM bone {vrm_bone!r}")
        if len(matches) > 1:
            raise ValueError(f"GLB node name {source_name!r} is ambiguous; use unique bone node names")
        resolved[vrm_bone] = {"node": matches[0]}
    if len({item["node"] for item in resolved.values()}) != len(resolved):
        raise ValueError("Each mapped VRM humanoid bone must use a unique GLB node")
    parents = {}
    for parent_index, node in enumerate(gltf.get("nodes", [])):
        for child_index in node.get("children", []):
            parents[child_index] = parent_index

    def is_ancestor(ancestor_name, descendant_name):
        ancestor = resolved[ancestor_name]["node"]
        descendant = resolved[descendant_name]["node"]
        while descendant in parents:
            descendant = parents[descendant]
            if descendant == ancestor:
                return True
        return False

    hierarchy_rules = [
        ("hips", "spine"), ("hips", "leftUpperLeg"), ("hips", "rightUpperLeg"),
        ("spine", "head"),
        ("leftUpperArm", "leftLowerArm"), ("leftLowerArm", "leftHand"),
        ("rightUpperArm", "rightLowerArm"), ("rightLowerArm", "rightHand"),
        ("leftUpperLeg", "leftLowerLeg"), ("leftLowerLeg", "leftFoot"),
        ("rightUpperLeg", "rightLowerLeg"), ("rightLowerLeg", "rightFoot"),
    ]
    for parent_bone, child_bone in hierarchy_rules:
        if parent_bone in resolved and child_bone in resolved and not is_ancestor(parent_bone, child_bone):
            raise ValueError(
                f"Humanoid hierarchy is invalid: {parent_bone} node {mappings[parent_bone]!r} "
                f"must be an ancestor of {child_bone} node {mappings[child_bone]!r}. "
                "For MMD rigs with sibling lower-body and upper-body bones, map hips to their common ancestor."
            )

    # Validate the optional torso chain when those bones are mapped.
    torso_chain = [name for name in ("hips", "spine", "chest", "upperChest", "neck", "head") if name in resolved]
    for parent_bone, child_bone in zip(torso_chain, torso_chain[1:]):
        if not is_ancestor(parent_bone, child_bone):
            raise ValueError(
                f"Humanoid torso hierarchy is invalid: {parent_bone} must be an ancestor of {child_bone}"
            )

    finger_chains = (
        ("Thumb", ("Metacarpal", "Proximal", "Distal")),
        ("Index", ("Proximal", "Intermediate", "Distal")),
        ("Middle", ("Proximal", "Intermediate", "Distal")),
        ("Ring", ("Proximal", "Intermediate", "Distal")),
        ("Little", ("Proximal", "Intermediate", "Distal")),
    )
    for side in ("left", "right"):
        for finger, segments in finger_chains:
            chain = [f"{side}{finger}{segment}" for segment in segments]
            chain = [name for name in chain if name in resolved]
            if chain and f"{side}Hand" in resolved and not is_ancestor(f"{side}Hand", chain[0]):
                raise ValueError(f"Humanoid hierarchy is invalid: {side}Hand must be an ancestor of {chain[0]}")
            for parent_bone, child_bone in zip(chain, chain[1:]):
                if not is_ancestor(parent_bone, child_bone):
                    raise ValueError(f"Humanoid finger hierarchy is invalid: {parent_bone} must be an ancestor of {child_bone}")
    return {"humanBones": resolved}


def build_expressions(gltf, config):
    if not config:
        return None
    node_names = {}
    for index, node in enumerate(gltf.get("nodes", [])):
        if node.get("name"):
            node_names.setdefault(node["name"], []).append((index, node))

    def build_bind(bind, label):
        node_name = bind.get("node")
        matches = node_names.get(node_name, [])
        if not matches:
            raise ValueError(f"Expression {label} references missing node {node_name!r}")
        if len(matches) != 1:
            raise ValueError(f"Expression node name {node_name!r} is ambiguous")
        node_index, node = matches[0]
        if "mesh" not in node:
            raise ValueError(f"Expression node {node_name!r} does not reference a mesh")
        morph_name = bind.get("morph")
        mesh = gltf.get("meshes", [])[node["mesh"]]
        target_names = mesh.get("extras", {}).get("targetNames", [])
        if morph_name not in target_names:
            raise ValueError(
                f"Expression {label} could not find morph {morph_name!r} on node {node_name!r}; "
                "check that Blender exported shape key names in mesh.extras.targetNames"
            )
        index = target_names.index(morph_name)
        primitive_counts = {len(primitive.get("targets", [])) for primitive in mesh.get("primitives", [])}
        if primitive_counts and (len(primitive_counts) != 1 or index >= next(iter(primitive_counts))):
            raise ValueError(f"Morph target index mismatch for {morph_name!r} on mesh {mesh.get('name', '')!r}")
        weight = finite_number(bind.get("weight", 1.0), f"expression {label}.weight", 0)
        if weight > 1:
            raise ValueError(f"Expression {label}.weight must be between 0 and 1")
        return {"node": node_index, "index": index, "weight": weight}

    result = {"preset": {}, "custom": {}}
    for kind in ("preset", "custom"):
        entries = config.get(kind, {})
        if not isinstance(entries, dict):
            raise ValueError(f"expressions.{kind} must be an object")
        for name, binds in entries.items():
            if kind == "preset" and name not in PRESET_EXPRESSIONS:
                raise ValueError(f"Unknown VRM preset expression {name!r}")
            if not isinstance(binds, list) or not binds:
                raise ValueError(f"expressions.{kind}.{name} must be a non-empty array of morph binds")
            result[kind][name] = {"morphTargetBinds": [build_bind(bind, f"{kind}.{name}") for bind in binds]}
    # Retain the keys as empty objects only if the expression config actually
    # adds entries; this avoids emitting a redundant extension.
    if not result["preset"] and not result["custom"]:
        return None
    return result


def finite_number(value, name, minimum=None):
    if not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{name} must be a finite number")
    if minimum is not None and value < minimum:
        raise ValueError(f"{name} must be >= {minimum}")
    return value


def build_spring_bone(gltf, config):
    if not config:
        return None
    nodes = gltf.get("nodes", [])
    node_names = {}
    for index, node in enumerate(nodes):
        if node.get("name"):
            node_names.setdefault(node["name"], []).append(index)

    def node_index(name, label):
        matches = node_names.get(name, [])
        if not matches:
            raise ValueError(f"SpringBone {label} references missing GLB node {name!r}")
        if len(matches) != 1:
            raise ValueError(f"SpringBone {label} node {name!r} is ambiguous")
        return matches[0]

    colliders = []
    collider_names = set()
    for collider in config.get("colliders", []):
        name = collider.get("name")
        if not name or name in collider_names:
            raise ValueError("SpringBone collider names must be unique and non-empty")
        collider_names.add(name)
        entry = {"node": node_index(collider["node"], f"collider {name}")}
        shape = collider.get("shape")
        if not isinstance(shape, dict) or len(shape) != 1 or next(iter(shape)) not in {"sphere", "capsule"}:
            raise ValueError(f"Collider {name!r} shape must contain exactly one of sphere or capsule")
        shape_type, shape_data = next(iter(shape.items()))
        shape_data = dict(shape_data)
        shape_data.setdefault("offset", [0.0, 0.0, 0.0])
        shape_data["radius"] = finite_number(shape_data.get("radius"), f"collider {name}.radius", 0)
        for vector_name in ("offset", "tail"):
            if vector_name in shape_data:
                vector = shape_data[vector_name]
                if not isinstance(vector, list) or len(vector) != 3 or not all(isinstance(v, (int, float)) and math.isfinite(v) for v in vector):
                    raise ValueError(f"collider {name}.{vector_name} must be a finite 3-number array")
        if shape_type == "capsule" and "tail" not in shape_data:
            raise ValueError(f"Capsule collider {name!r} requires tail")
        entry["shape"] = {shape_type: shape_data}
        colliders.append(entry)

    groups = []
    group_indices = {}
    for group in config.get("collider_groups", []):
        name = group.get("name")
        if not name or name in group_indices:
            raise ValueError("SpringBone collider group names must be unique and non-empty")
        group_indices[name] = len(groups)
        refs = group.get("colliders", [])
        unknown = set(refs) - collider_names
        if unknown:
            raise ValueError(f"Collider group {name!r} references unknown colliders: {', '.join(sorted(unknown))}")
        collider_index = {item.get("name"): i for i, item in enumerate(config.get("colliders", []))}
        groups.append({"name": name, "colliders": [collider_index[x] for x in refs]})

    springs = []
    parents = {}
    for parent_index, node in enumerate(nodes):
        for child_index in node.get("children", []):
            parents[child_index] = parent_index

    def is_ancestor(ancestor, descendant):
        current = descendant
        while current in parents:
            current = parents[current]
            if current == ancestor:
                return True
        return False

    for spring in config.get("springs", []):
        name = spring.get("name") or f"spring_{len(springs)}"
        joint_names = spring.get("joints", [])
        if not joint_names:
            raise ValueError(f"Spring {name!r} must contain at least one joint node name")
        joints_config = spring.get("joint_settings", [])
        joints = []
        for index, joint_name in enumerate(joint_names):
            source = joints_config[index] if index < len(joints_config) else {}
            joint = {"node": node_index(joint_name, f"spring {name}")}
            for field in ("hitRadius", "stiffness", "gravityPower", "dragForce"):
                if field in source:
                    joint[field] = finite_number(source[field], f"spring {name}.{field}", 0)
            if "dragForce" in joint and joint["dragForce"] > 1:
                raise ValueError(f"spring {name}.dragForce must be between 0 and 1")
            if "gravityDir" in source:
                vector = source["gravityDir"]
                if not isinstance(vector, list) or len(vector) != 3 or not all(isinstance(v, (int, float)) and math.isfinite(v) for v in vector):
                    raise ValueError(f"spring {name}.gravityDir must be a finite 3-number array")
                joint["gravityDir"] = vector
            joints.append(joint)
        for previous, following in zip(joints, joints[1:]):
            if not is_ancestor(previous["node"], following["node"]):
                raise ValueError(
                    f"Spring {name!r} joints must follow a parent-to-descendant path; "
                    f"{joint_names[joints.index(previous)]!r} is not an ancestor of "
                    f"{joint_names[joints.index(following)]!r}"
                )
        spring_entry = {"name": name, "joints": joints}
        group_refs = spring.get("collider_groups", [])
        unknown = set(group_refs) - group_indices.keys()
        if unknown:
            raise ValueError(f"Spring {name!r} references unknown collider groups: {', '.join(sorted(unknown))}")
        if group_refs:
            spring_entry["colliderGroups"] = [group_indices[x] for x in group_refs]
        if spring.get("center"):
            center = node_index(spring["center"], f"spring {name} center")
            if not is_ancestor(center, joints[0]["node"]) and center != joints[0]["node"]:
                raise ValueError(f"Spring {name!r} center must be the first joint or one of its ancestors")
            spring_entry["center"] = center
        springs.append(spring_entry)
    if not springs and (colliders or groups):
        raise ValueError("SpringBone colliders/groups were configured without any springs")
    return {"specVersion": "1.0", "colliders": colliders, "colliderGroups": groups, "springs": springs}


def apply_mtoon(gltf, config):
    settings = config or {}
    if not settings or not settings.get("enabled", False):
        return False
    toony = finite_number(settings.get("shading_toony_factor", 0.9), "mtoon.shading_toony_factor", 0)
    if toony > 1:
        raise ValueError("mtoon.shading_toony_factor must be between 0 and 1")
    outline_mode = settings.get("outline_width_mode", "none")
    if outline_mode not in {"none", "worldCoordinates", "screenCoordinates"}:
        raise ValueError("mtoon.outline_width_mode must be none, worldCoordinates, or screenCoordinates")
    for material in gltf.get("materials", []):
        material.setdefault("extensions", {})["VRMC_materials_mtoon"] = {
            "specVersion": "1.0",
            "shadingToonyFactor": toony,
            "outlineWidthMode": outline_mode,
            "outlineWidthFactor": finite_number(settings.get("outline_width_factor", 0.0), "mtoon.outline_width_factor", 0),
        }
    return bool(gltf.get("materials"))


def apply_unlit(gltf, enabled):
    if not enabled:
        return False
    for material in gltf.get("materials", []):
        extensions = material.setdefault("extensions", {})
        extensions.pop("VRMC_materials_mtoon", None)
        extensions["KHR_materials_unlit"] = {}
    return bool(gltf.get("materials"))


def normalize_alpha_modes(gltf, chunks, config):
    """Remove accidental BLEND modes and retain transparency only where texture alpha needs it."""
    try:
        from PIL import Image
    except ImportError:
        return
    binary = next((payload for kind, payload in chunks if kind == BIN_CHUNK), b"")
    views = gltf.get("bufferViews", [])
    images = gltf.get("images", [])
    textures = gltf.get("textures", [])
    alpha_cache = {}

    def alpha_mode(texture_info):
        texture_index = texture_info.get("index")
        if texture_index is None or not 0 <= texture_index < len(textures):
            return "OPAQUE"
        image_index = textures[texture_index].get("source")
        if image_index is None or not 0 <= image_index < len(images):
            return "OPAQUE"
        if image_index not in alpha_cache:
            view_index = images[image_index].get("bufferView")
            if view_index is None or not 0 <= view_index < len(views):
                alpha_cache[image_index] = "OPAQUE"
            else:
                view = views[view_index]
                start = view.get("byteOffset", 0)
                encoded = binary[start:start + view["byteLength"]]
                image = Image.open(io.BytesIO(encoded)).convert("RGBA")
                alpha = image.getchannel("A")
                extrema = alpha.getextrema()
                if extrema == (255, 255):
                    mode = "OPAQUE"
                else:
                    values = set(alpha.getdata())
                    mode = "MASK" if values.issubset({0, 255}) else "BLEND"
                alpha_cache[image_index] = mode
        return alpha_cache[image_index]

    overrides = config.get("material_alpha_overrides", {})
    for material in gltf.get("materials", []):
        texture = material.get("pbrMetallicRoughness", {}).get("baseColorTexture")
        override = overrides.get(material.get("name"))
        mode = override.get("mode") if isinstance(override, dict) else override
        mode = mode or (alpha_mode(texture) if texture else "OPAQUE")
        material["alphaMode"] = mode
        if mode == "MASK":
            cutoff = override.get("cutoff", 0.5) if isinstance(override, dict) else 0.5
            material["alphaCutoff"] = finite_number(cutoff, f"material {material.get('name')}.alphaCutoff", 0)
        else:
            material.pop("alphaCutoff", None)


def set_skin_roots(gltf):
    """Give UniVRM an explicit rootBone for each imported skinned renderer."""
    nodes = gltf.get("nodes", [])
    parents = {child: i for i, node in enumerate(nodes) for child in node.get("children", [])}

    def ancestry(index):
        path = []
        seen = set()
        while index is not None:
            if not 0 <= index < len(nodes) or index in seen:
                raise ValueError("Invalid node hierarchy in skin")
            seen.add(index)
            path.append(index)
            index = parents.get(index)
        return path

    for skin in gltf.get("skins", []):
        joints = skin["joints"]
        if not joints:
            raise ValueError("Skin contains no joints")
        path = ancestry(joints[0])
        common = set(path)
        for joint in joints[1:]:
            common.intersection_update(ancestry(joint))
        if not common:
            raise ValueError("Skin joints do not share a skeleton root")
        root = skin.setdefault("skeleton", next(i for i in path if i in common))
        if root not in common:
            raise ValueError("Skin skeleton is not an ancestor of all joints")


def inject_vrm(input_path: Path, output_path: Path, config: dict) -> dict:
    vrm_config = config.get("vrm")
    if not isinstance(vrm_config, dict):
        raise ValueError("Config must contain a vrm object")
    gltf, chunks = read_glb(input_path)
    if not isinstance(gltf.get("asset"), dict) or gltf["asset"].get("version") != "2.0":
        raise ValueError("Input GLB is missing asset.version 2.0")
    set_skin_roots(gltf)
    normalize_alpha_modes(gltf, chunks, config)
    meta = validate_meta(vrm_config.get("meta"))
    humanoid = build_humanoid(gltf, vrm_config.get("human_bones", {}))
    vrm_extension = {
        "specVersion": "1.0",
        "humanoid": humanoid,
        "meta": meta,
    }
    expressions = build_expressions(gltf, vrm_config.get("expressions", {}))
    if expressions is not None:
        vrm_extension["expressions"] = expressions
    extensions = gltf.setdefault("extensions", {})
    extensions["VRMC_vrm"] = vrm_extension
    used = set(gltf.get("extensionsUsed", []))
    used.add("VRMC_vrm")
    gltf["extensionsUsed"] = sorted(used)
    required = set(gltf.get("extensionsRequired", []))
    required.add("VRMC_vrm")
    gltf["extensionsRequired"] = sorted(required)

    spring = build_spring_bone(gltf, vrm_config.get("spring_bone", {}))
    if spring is not None and spring["springs"]:
        extensions["VRMC_springBone"] = spring
        gltf["extensionsUsed"] = sorted(set(gltf["extensionsUsed"]) | {"VRMC_springBone"})

    unlit_added = apply_unlit(gltf, vrm_config.get("unlit_materials", False))
    mtoon_added = False if unlit_added else apply_mtoon(gltf, vrm_config.get("mtoon", {}))
    if mtoon_added:
        gltf["extensionsUsed"] = sorted(set(gltf["extensionsUsed"]) | {"VRMC_materials_mtoon"})
    if unlit_added:
        gltf["extensionsUsed"] = sorted(set(gltf["extensionsUsed"]) | {"KHR_materials_unlit"})

    gltf["asset"].setdefault("generator", "MMD2VRM")
    write_glb(output_path, gltf, chunks)
    # Re-read the output to catch container and JSON serialization errors early.
    checked, _ = read_glb(output_path)
    report = {
        "output": str(output_path),
        "format": "VRM 1.0 (GLB 2.0)",
        "humanoid_bones": sorted(humanoid["humanBones"].keys()),
        "expression_count": sum(len(group) for group in expressions.values()) if expressions else 0,
        "spring_count": len(spring["springs"]) if spring else 0,
        "mtoon_material_count": len(checked.get("materials", [])) if mtoon_added else 0,
        "unlit_material_count": len(checked.get("materials", [])) if unlit_added else 0,
        "extensions_used": checked.get("extensionsUsed", []),
    }
    return report
