"""Minimal VRM 1.0 extension writer for GLB files, using only stdlib."""

from __future__ import annotations

import json
import io
import math
import struct
import unicodedata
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


def build_expressions(gltf, config, *, auto=False, groups=None, sides=None, extra=None):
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
    if auto:
        add_automatic_expressions(gltf, result, groups or {}, sides, extra)
    if not result["preset"] and not result["custom"]:
        return None
    return result


EXPRESSION_ALIASES = {
    "blink": ("まばたき", "瞬き", "blink", "眨眼"),
    "blinkLeft": ("左まばたき", "まばたき左", "blink_l", "blinkLeft"),
    "blinkRight": ("右まばたき", "まばたき右", "blink_r", "blinkRight"),
    "aa": ("あ", "aa", "a"), "ih": ("い", "ih", "i"), "ou": ("う", "ou", "u"),
    "ee": ("え", "ee", "e"), "oh": ("お", "oh", "o"),
    "happy": ("にこり", "にっこり", "笑い", "微笑み", "happy", "smile", "微笑"),
    "angry": ("怒り", "angry", "生气", "怒り目"),
    "sad": ("悲しみ", "困る", "sad", "悲伤", "悲しむ", "悲しい目"),
    "relaxed": ("なごみ", "relaxed"),
    "surprised": ("びっくり", "surprised", "惊讶"),
}


WINK_WORDS = ("ウィンク", "ウインク", "wink")
BIND_KINDS = ("morphTargetBinds", "materialColorBinds", "textureTransformBinds")


def _empty_binds():
    return {kind: [] for kind in BIND_KINDS}


def _combine(*entries):
    """Merge bind sets; a later material/texture bind replaces an earlier one on the same slot."""
    merged = _empty_binds()
    for entry in entries:
        merged["morphTargetBinds"].extend(entry["morphTargetBinds"])
        for kind, key in (("materialColorBinds", ("material", "type")), ("textureTransformBinds", ("material",))):
            for bind in entry[kind]:
                merged[kind] = [b for b in merged[kind] if tuple(b[k] for k in key) != tuple(bind[k] for k in key)]
                merged[kind].append(bind)
    return merged


def _scaled(entry, factor):
    """Apply a group-morph factor: morph weights scale, colours and UV shifts move part of the way."""
    return {
        "morphTargetBinds": [{**bind, "weight": bind["weight"] * factor} for bind in entry["morphTargetBinds"]],
        "materialColorBinds": [{**bind, "targetValue": [b + (t - b) * factor
                                                         for b, t in zip(bind["_base"], bind["targetValue"])]}
                               for bind in entry["materialColorBinds"]],
        "textureTransformBinds": [{**bind, "offset": [v * factor for v in bind["offset"]],
                                   "scale": [1 + (v - 1) * factor for v in bind["scale"]]}
                                  for bind in entry["textureTransformBinds"]],
    }


def _expression(entry):
    out = {}
    for kind in BIND_KINDS:
        binds = [{k: v for k, v in bind.items() if not k.startswith("_")} for bind in entry[kind]]
        if binds:
            out[kind] = binds
    return out


def material_morph_binds(gltf, material_morphs):
    """Turn PMX material morph colour offsets into VRM materialColorBinds per morph name."""
    materials = gltf.get("materials", [])
    by_name = {}
    for index, material in enumerate(materials):
        by_name.setdefault(material.get("name"), index)
    result, unresolved, alpha_enabled = {}, 0, set()
    for name, item in (material_morphs or {}).items():
        entry = _empty_binds()
        for bind in item["binds"]:
            index = by_name.get(bind["material"])
            if index is None:
                unresolved += 1
                continue
            pbr = materials[index].get("pbrMetallicRoughness", {})
            base = list(pbr.get("baseColorFactor", [1.0, 1.0, 1.0, 1.0]))
            if bind["op"] == "multiply":
                target = [b * d for b, d in zip(base, bind["diffuse"])]
            else:
                target = [b + d for b, d in zip(base, bind["diffuse"])]
            target = [max(0.0, min(1.0, v)) for v in target]
            entry["materialColorBinds"].append({"material": index, "type": "color", "targetValue": target, "_base": base})
            # Fading an opaque material needs an alpha mode that reads alpha.
            if target[3] < base[3] - .01 and materials[index].get("alphaMode", "OPAQUE") == "OPAQUE":
                if target[3] <= .01:
                    materials[index]["alphaMode"] = "MASK"
                    materials[index]["alphaCutoff"] = .5
                else:
                    materials[index]["alphaMode"] = "BLEND"
                alpha_enabled.add(materials[index].get("name"))
        if entry["materialColorBinds"]:
            result[name] = entry
    return result, unresolved, sorted(alpha_enabled)


def uv_morph_binds(gltf, uv_morphs):
    """Turn whole-material PMX UV shifts into VRM textureTransformBinds per morph name."""
    by_name = {}
    for index, material in enumerate(gltf.get("materials", [])):
        by_name.setdefault(material.get("name"), index)
    result = {}
    for name, item in (uv_morphs or {}).items():
        binds = [{"material": by_name[b["material"]], "scale": [1.0, 1.0], "offset": list(b["offset"])}
                 for b in item["binds"] if b["material"] in by_name]
        if binds and len(binds) == len(item["binds"]):
            result[name] = {**_empty_binds(), "textureTransformBinds": binds}
    return result


def add_side_winks(result, by_name, sides, normalized):
    """Map MMD wink morphs to blinkLeft/blinkRight using measured morph sides."""
    for preset, side in (("blinkLeft", "left"), ("blinkRight", "right")):
        if preset in result["preset"]:
            continue
        names = [name for name in by_name if sides.get(name) == side
                 and any(word in normalized(name) for word in WINK_WORDS)]
        # ウィンク２ is the plain eye closure; ウィンク is the smiling one.
        names.sort(key=lambda name: ("2" not in normalized(name), len(name)))
        if names:
            result["preset"][preset] = _expression(by_name[names[0]])


def add_automatic_expressions(gltf, result, groups, sides=None, extra=None):
    by_name = {}
    for node_index, node in enumerate(gltf.get("nodes", [])):
        if "mesh" not in node:
            continue
        mesh = gltf["meshes"][node["mesh"]]
        names = mesh.get("extras", {}).get("targetNames", [])
        count = min((len(p.get("targets", [])) for p in mesh["primitives"]), default=0)
        for index, name in enumerate(names[:count]):
            by_name.setdefault(name, _empty_binds())["morphTargetBinds"].append(
                {"node": node_index, "index": index, "weight": 1.0})
    for name, entry in (extra or {}).items():
        by_name[name] = _combine(by_name[name], entry) if name in by_name else entry
    for name, components in groups.items():
        if name in by_name:
            continue
        parts = [_scaled(by_name[target], weight) for target, weight in components.items() if target in by_name]
        if parts:
            by_name[name] = _combine(*parts)

    def normalized(name):
        return unicodedata.normalize("NFKC", name).strip().casefold()

    lookup = {}
    for name in by_name:
        lookup.setdefault(normalized(name), name)
    for preset, aliases in EXPRESSION_ALIASES.items():
        if preset in result["preset"]:
            continue
        for alias in aliases:
            name = lookup.get(normalized(alias))
            if name is not None:
                result["preset"][preset] = _expression(by_name[name])
                break
            # Some rigs only ship per-side variants (びっくり左 + びっくり右); bind both.
            halves = [lookup.get(normalized(alias + suffix)) for suffix in ("左", "右")]
            if preset not in ("blinkLeft", "blinkRight") and all(halves):
                result["preset"][preset] = _expression(_combine(by_name[halves[0]], by_name[halves[1]]))
                break
    add_side_winks(result, by_name, sides or {}, normalized)

    existing = set(map(normalized, result["custom"]))
    reserved = set(map(normalized, PRESET_EXPRESSIONS))
    for name, entry in by_name.items():
        if name in result["custom"]:
            continue
        key = name.strip() or "MMD morph"
        if normalized(key) in reserved or normalized(key) in existing:
            key = "MMD: " + key
        while normalized(key) in existing:
            key += "_"
        existing.add(normalized(key))
        result["custom"][key] = _expression(entry)


def append_generated_tips(gltf, tips):
    nodes = gltf["nodes"]
    by_name = {node.get("name"): index for index, node in enumerate(nodes)}
    for tip in tips:
        parent = nodes[by_name[tip["parent"]]]
        parent.setdefault("children", []).append(len(nodes))
        nodes.append({"name": tip["name"], "translation": tip["translation"]})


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


COMPONENT_FORMATS = {5120: "b", 5121: "B", 5122: "h", 5123: "H", 5125: "I", 5126: "f"}
TYPE_SIZES = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT4": 16}


def read_accessor(gltf, binary, index):
    """Return accessor elements as tuples (dense accessors; sparse data is applied)."""
    accessor = gltf["accessors"][index]
    fmt = COMPONENT_FORMATS[accessor["componentType"]]
    width = TYPE_SIZES[accessor["type"]]
    count = accessor["count"]
    item = struct.calcsize("<" + fmt)
    if "bufferView" in accessor:
        view = gltf["bufferViews"][accessor["bufferView"]]
        stride = view.get("byteStride") or item * width
        start = view.get("byteOffset", 0) + accessor.get("byteOffset", 0)
        unpack = struct.Struct("<" + fmt * width).unpack_from
        values = [unpack(binary, start + i * stride) for i in range(count)]
    else:
        values = [(0,) * width for _ in range(count)]
    sparse = accessor.get("sparse")
    if sparse:
        index_fmt = COMPONENT_FORMATS[sparse["indices"]["componentType"]]
        index_view = gltf["bufferViews"][sparse["indices"]["bufferView"]]
        index_start = index_view.get("byteOffset", 0) + sparse["indices"].get("byteOffset", 0)
        value_view = gltf["bufferViews"][sparse["values"]["bufferView"]]
        value_start = value_view.get("byteOffset", 0) + sparse["values"].get("byteOffset", 0)
        unpack = struct.Struct("<" + fmt * width).unpack_from
        index_size = struct.calcsize("<" + index_fmt)
        for k in range(sparse["count"]):
            (target,) = struct.unpack_from("<" + index_fmt, binary, index_start + k * index_size)
            values[target] = unpack(binary, value_start + k * item * width)
    if accessor.get("normalized") and fmt != "f":
        scale = float((1 << (8 * item - fmt.islower())) - 1)
        values = [tuple(max(c / scale, -1.0) for c in v) for v in values]
    return values


def material_uv_alpha(gltf, binary, image_loader):
    """Alpha histogram of each material's base texture, restricted to the UV area it uses.

    Atlases often share one texture between opaque skin and cut-out lashes, so
    statistics over the whole image make every material on that atlas translucent.
    """
    from PIL import ImageDraw, Image

    regions = {}
    for mesh in gltf.get("meshes", []):
        for primitive in mesh.get("primitives", []):
            material = primitive.get("material")
            if material is None or primitive.get("mode", 4) != 4:
                continue
            info = gltf["materials"][material].get("pbrMetallicRoughness", {}).get("baseColorTexture")
            if not info:
                continue
            uv_name = f"TEXCOORD_{info.get('texCoord', 0)}"
            if uv_name not in primitive.get("attributes", {}):
                continue
            regions.setdefault(material, []).append((primitive["attributes"][uv_name], primitive.get("indices")))
    stats = {}
    for material, parts in regions.items():
        texture = gltf["materials"][material]["pbrMetallicRoughness"]["baseColorTexture"]["index"]
        alpha = image_loader(texture)
        if alpha is None:
            continue
        width, height = alpha.size
        mask = Image.new("L", alpha.size, 0)
        draw = ImageDraw.Draw(mask)
        for uv_index, indices_index in parts:
            uvs = read_accessor(gltf, binary, uv_index)
            indices = [i for (i,) in read_accessor(gltf, binary, indices_index)] if indices_index is not None else list(range(len(uvs)))
            for k in range(0, len(indices) - 2, 3):
                triangle = [uvs[indices[k]], uvs[indices[k + 1]], uvs[indices[k + 2]]]
                du = math.floor(min(u for u, _ in triangle))
                dv = math.floor(min(v for _, v in triangle))
                draw.polygon([((u - du) * width, (v - dv) * height) for u, v in triangle], fill=255)
        histogram = alpha.histogram(mask=mask)
        covered = sum(histogram)
        if covered:
            stats[material] = {"covered": covered, "opaque": sum(histogram[250:]) / covered,
                               "clear": sum(histogram[:6]) / covered}
    return stats


def classify_alpha(stats):
    opaque, clear = stats["opaque"], stats["clear"]
    partial = 1.0 - opaque - clear
    # No fully clear pixels means nothing is cut out; the soft pixels are edge antialiasing.
    if opaque >= ALPHA_OPAQUE_SHARE or (clear <= 0.002 and opaque >= 0.95):
        return "OPAQUE"
    if partial <= ALPHA_MASK_PARTIAL_SHARE:
        return "MASK"
    return "BLEND"


ALPHA_OPAQUE_SHARE = 0.99
ALPHA_MASK_PARTIAL_SHARE = 0.03


def normalize_alpha_modes(gltf, chunks, config):
    """Choose each material's alpha mode; returns {material name: decision} or None without Pillow."""
    try:
        from PIL import Image
    except ImportError:
        return None
    binary = next((payload for kind, payload in chunks if kind == BIN_CHUNK), b"")
    views = gltf.get("bufferViews", [])
    images = gltf.get("images", [])
    textures = gltf.get("textures", [])
    alpha_images = {}

    def load_alpha(texture_index):
        if texture_index is None or not 0 <= texture_index < len(textures):
            return None
        image_index = textures[texture_index].get("source")
        if image_index is None or not 0 <= image_index < len(images):
            return None
        if image_index not in alpha_images:
            view_index = images[image_index].get("bufferView")
            if view_index is None or not 0 <= view_index < len(views):
                alpha_images[image_index] = None
            else:
                view = views[view_index]
                start = view.get("byteOffset", 0)
                encoded = binary[start:start + view["byteLength"]]
                alpha_images[image_index] = Image.open(io.BytesIO(encoded)).convert("RGBA").getchannel("A")
        return alpha_images[image_index]

    def whole_texture_mode(texture_info):
        alpha = load_alpha(texture_info.get("index"))
        if alpha is None:
            return "OPAQUE"
        histogram = alpha.histogram()
        total = sum(histogram)
        return classify_alpha({"opaque": sum(histogram[250:]) / total, "clear": sum(histogram[:6]) / total})

    region_stats = material_uv_alpha(gltf, binary, load_alpha)
    overrides = config.get("material_alpha_overrides", {})
    decisions = {}
    for material_index, material in enumerate(gltf.get("materials", [])):
        texture = material.get("pbrMetallicRoughness", {}).get("baseColorTexture")
        override = overrides.get(material.get("name"))
        mode = override.get("mode") if isinstance(override, dict) else override
        stats = region_stats.get(material_index)
        source = "override" if mode else "uv_area" if stats else "whole_texture" if texture else "no_texture"
        if not mode and texture:
            mode = classify_alpha(stats) if stats else whole_texture_mode(texture)
        mode = mode or "OPAQUE"
        decision = {"mode": mode, "source": source}
        if stats:
            decision.update(opaque=round(stats["opaque"], 4), clear=round(stats["clear"], 4))
        decisions[material.get("name")] = decision
        material["alphaMode"] = mode
        if mode == "MASK":
            cutoff = override.get("cutoff", 0.5) if isinstance(override, dict) else 0.5
            material["alphaCutoff"] = finite_number(cutoff, f"material {material.get('name')}.alphaCutoff", 0)
        else:
            material.pop("alphaCutoff", None)
    return decisions


def _qmul(a, b):
    ax, ay, az, aw = a
    bx, by, bz, bw = b
    return (aw * bx + ax * bw + ay * bz - az * by, aw * by - ax * bz + ay * bw + az * bx,
            aw * bz + ax * by - ay * bx + az * bw, aw * bw - ax * bx - ay * by - az * bz)


def _qconj(q):
    return (-q[0], -q[1], -q[2], q[3])


def _qrot(q, v):
    x, y, z, w = q
    tx, ty, tz = 2 * (y * v[2] - z * v[1]), 2 * (z * v[0] - x * v[2]), 2 * (x * v[1] - y * v[0])
    return (v[0] + w * tx + y * tz - z * ty, v[1] + w * ty + z * tx - x * tz, v[2] + w * tz + x * ty - y * tx)


def _unit(v):
    length = math.sqrt(sum(c * c for c in v))
    return tuple(c / length for c in v) if length > 1e-9 else None


def _arc(a, b):
    """Shortest rotation taking unit vector a onto unit vector b."""
    dot = sum(x * y for x, y in zip(a, b))
    if dot < -0.999999:
        axis = _unit((0.0, -a[2], a[1])) or _unit((-a[2], 0.0, a[0]))
        return (*axis, 0.0)
    cross = (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])
    q = (*cross, 1.0 + dot)
    norm = math.sqrt(sum(c * c for c in q))
    return tuple(c / norm for c in q)


def _world_transforms(nodes):
    """Model-space position and rotation of every node (TRS nodes, uniform scale)."""
    parents = {child: index for index, node in enumerate(nodes) for child in node.get("children", [])}
    cache = {}

    def resolve(index):
        if index not in cache:
            node = nodes[index]
            if "matrix" in node:
                raise ValueError(f"T-pose normalization needs TRS nodes; node {node.get('name')!r} uses a matrix")
            t = node.get("translation", [0.0, 0.0, 0.0])
            r = tuple(node.get("rotation", [0.0, 0.0, 0.0, 1.0]))
            s = node.get("scale", [1.0, 1.0, 1.0])[0]
            if index in parents:
                ppos, prot, pscale = resolve(parents[index])
                offset = _qrot(prot, tuple(c * pscale for c in t))
                cache[index] = (tuple(p + o for p, o in zip(ppos, offset)), _qmul(prot, r), pscale * s)
            else:
                cache[index] = (tuple(t), r, s)
        return cache[index]

    return resolve, parents


def normalize_tpose(gltf, human_bones, max_finger_degrees=60.0):
    """Rotate arm, hand, and finger nodes into the VRM T-pose.

    MMD models are authored in an A-pose. VRM 1.0 requires the rest pose to *look*
    like a T-pose, so only node rotations change; inverse bind matrices stay as
    authored and the skinned mesh follows the new rest pose.
    """
    nodes = gltf.get("nodes", [])
    bones = {name: entry["node"] for name, entry in human_bones.items()}
    adjustments = {}

    def align(bone, child, target, limit=None, horizontal=False):
        if bone not in bones or child not in bones:
            return
        resolve, parents = _world_transforms(nodes)
        position, rotation, _ = resolve(bones[bone])
        offset = [c - p for c, p in zip(resolve(bones[child])[0], position)]
        if horizontal:
            offset[1] = 0.0  # turn about the vertical axis only
        direction = _unit(tuple(offset))
        if direction is None:
            return
        angle = math.degrees(math.acos(max(-1.0, min(1.0, sum(d * t for d, t in zip(direction, target))))))
        if angle < 0.5 or (limit is not None and angle > limit):
            return
        parent = parents.get(bones[bone])
        parent_rotation = resolve(parent)[1] if parent is not None else (0.0, 0.0, 0.0, 1.0)
        local = _qmul(_qconj(parent_rotation), _qmul(_arc(direction, target), rotation))
        norm = math.sqrt(sum(c * c for c in local))
        nodes[bones[bone]]["rotation"] = [c / norm for c in local]
        adjustments[bone] = round(angle, 1)

    for side, sign in (("left", 1.0), ("right", -1.0)):
        along = (sign, 0.0, 0.0)
        align(f"{side}UpperArm", f"{side}LowerArm", along)
        align(f"{side}LowerArm", f"{side}Hand", along)
        tip = next((f"{side}{finger}Proximal" for finger in ("Middle", "Index", "Ring", "Little")
                    if f"{side}{finger}Proximal" in bones), None)
        if tip:
            align(f"{side}Hand", tip, along)
        for finger in ("Index", "Middle", "Ring", "Little"):
            align(f"{side}{finger}Proximal", f"{side}{finger}Intermediate", along, max_finger_degrees)
            align(f"{side}{finger}Intermediate", f"{side}{finger}Distal", along, max_finger_degrees)
        thumb = _unit((sign, 0.0, 1.0))
        align(f"{side}ThumbMetacarpal", f"{side}ThumbProximal", thumb, max_finger_degrees)
        align(f"{side}ThumbProximal", f"{side}ThumbDistal", thumb, max_finger_degrees)
        # Definition 1.2: toes point along +Z.
        align(f"{side}Foot", f"{side}Toes", (0.0, 0.0, 1.0), 45.0, horizontal=True)
    return adjustments


def ground_model(gltf, human_bones, tolerance=0.005):
    """VRM T-pose definition 1.3: the soles touch Y = 0. Returns the applied shift in metres."""
    nodes = gltf.get("nodes", [])
    lowest = None
    for node in nodes:
        if "skin" not in node or "mesh" not in node:
            continue
        for primitive in gltf["meshes"][node["mesh"]].get("primitives", []):
            accessor = gltf["accessors"][primitive["attributes"]["POSITION"]]
            if "min" in accessor:
                lowest = accessor["min"][1] if lowest is None else min(lowest, accessor["min"][1])
    if lowest is None or abs(lowest) <= tolerance or abs(lowest) > 0.5:
        return 0.0
    parents = {child: index for index, node in enumerate(nodes) for child in node.get("children", [])}
    root = human_bones["hips"]["node"]
    while root in parents:
        root = parents[root]
    if "matrix" in nodes[root]:
        return 0.0
    translation = list(nodes[root].get("translation", [0.0, 0.0, 0.0]))
    translation[1] -= lowest
    nodes[root]["translation"] = translation
    return round(-lowest, 4)


def build_first_person(gltf):
    """Let runtimes split head geometry for first-person views (VRM firstPerson "auto")."""
    annotations = [{"node": index, "type": "auto"} for index, node in enumerate(gltf.get("nodes", []))
                   if "mesh" in node and "skin" in node]
    return {"meshAnnotations": annotations} if annotations else None


def humanoid_bones_without_deformation(gltf, binary, human_bones):
    """Humanoid bones whose segment (down to the next humanoid bone) moves no vertex.

    MMD rigs often keep an unweighted IK bone (足) beside the weighted D bone (足D);
    mapping the IK bone produces a limb that rotates without moving the mesh.
    """
    nodes = gltf.get("nodes", [])
    weighted = set()
    for node in nodes:
        if "skin" not in node or "mesh" not in node:
            continue
        joints = gltf["skins"][node["skin"]]["joints"]
        for primitive in gltf["meshes"][node["mesh"]].get("primitives", []):
            attributes = primitive.get("attributes", {})
            for set_index in range(4):
                if f"JOINTS_{set_index}" not in attributes or f"WEIGHTS_{set_index}" not in attributes:
                    break
                pairs = zip(read_accessor(gltf, binary, attributes[f"JOINTS_{set_index}"]),
                            read_accessor(gltf, binary, attributes[f"WEIGHTS_{set_index}"]))
                for indices, weights in pairs:
                    weighted.update(joints[j] for j, w in zip(indices, weights) if w > 0)
    mapped = {entry["node"] for entry in human_bones.values()}
    dead = []
    for bone, entry in sorted(human_bones.items()):
        stack = [entry["node"]]
        while stack:
            current = stack.pop()
            if current in weighted:
                break
            stack.extend(child for child in nodes[current].get("children", []) if child not in mapped)
        else:
            if bone != "hips":
                dead.append(f"{bone}={nodes[entry['node']].get('name')}")
    return dead


def build_look_at(gltf, human_bones):
    """Bone-type lookAt for rigs with both eye bones mapped."""
    if not {"head", "leftEye", "rightEye"} <= human_bones.keys():
        return None
    resolve, _ = _world_transforms(gltf.get("nodes", []))
    head_position, head_rotation, head_scale = resolve(human_bones["head"]["node"])
    left, right = resolve(human_bones["leftEye"]["node"])[0], resolve(human_bones["rightEye"]["node"])[0]
    middle = tuple((a + b) * .5 - h for a, b, h in zip(left, right, head_position))
    offset = [c / head_scale for c in _qrot(_qconj(head_rotation), middle)]
    horizontal = {"inputMaxValue": 90.0, "outputScale": 10.0}
    vertical = {"inputMaxValue": 90.0, "outputScale": 10.0}
    return {"type": "bone", "offsetFromHeadBone": offset,
            "rangeMapHorizontalInner": dict(horizontal), "rangeMapHorizontalOuter": dict(horizontal),
            "rangeMapVerticalDown": dict(vertical), "rangeMapVerticalUp": dict(vertical)}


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


def build_auto_springs(gltf, graph, protected_names):
    """Assemble VRM spring chains from the Blender stage's physics graph.

    Runs in the VRM stage so that changing ``vrm.human_bones`` (the protected bones a
    chain may not cross) does not require a new Blender run. Call it before the
    T-pose rotation: the graph's tails are measured in the source rest pose.
    """
    nodes = gltf.get("nodes", [])
    resolve, parents = _world_transforms(nodes)
    skinned = [j for skin in gltf.get("skins", []) for j in skin["joints"]]
    name_counts = {}
    for index in set(skinned):
        name_counts[nodes[index].get("name")] = name_counts.get(nodes[index].get("name"), 0) + 1
    protected = set(protected_names)
    tail_targets = {int(k): v for k, v in graph.get("tail_targets", {}).items()}
    candidates = {int(k): v for k, v in graph.get("dynamic", {}).items() if v["name"] not in protected}
    skipped = sum(1 for entry in candidates.values() if not entry["deforms"])
    dynamic = {index: entry for index, entry in candidates.items() if entry["deforms"]}

    # Connect each node to the closest dynamic ancestor, preserving the source hierarchy.
    children, roots = {}, []
    for index in sorted(dynamic):
        parent = parents.get(index)
        while parent is not None and parent not in dynamic and nodes[parent].get("name") not in protected:
            parent = parents.get(parent)
        if parent in dynamic:
            children.setdefault(parent, []).append(index)
        else:
            roots.append(index)

    position = lambda index: resolve(index)[0]

    def continuation_rank(index, child):
        # Prefer the PMX tail target, then the child best aligned with the bone's own direction.
        origin, tail = position(index), dynamic[index].get("tail")
        alignment = 0.0
        if tail is not None:
            along = _unit(tuple(t - o for t, o in zip(tail, origin)))
            offset = _unit(tuple(c - o for c, o in zip(position(child), origin)))
            if along and offset:
                alignment = sum(a * b for a, b in zip(along, offset))
        return (tail_targets.get(index) != child, -alignment)

    def permits(a, b):
        return 0 <= b["group"] <= 15 and bool(a["mask"] & (1 << b["group"]))

    colliders = graph.get("colliders", [])
    springs, tips, groups, used = [], [], {}, set()
    occupied = {node.get("name") for node in nodes}
    while roots:
        path = [roots.pop(0)]
        while children.get(path[-1]):
            ordered = sorted(children[path[-1]], key=lambda child: continuation_rank(path[-1], child))
            path.append(ordered[0])
            roots.extend(ordered[1:])
        names = [nodes[index]["name"] for index in path]
        if any(name_counts.get(name, 0) != 1 for name in names):
            continue
        leaf = path[-1]
        leaf_position, leaf_rotation, leaf_scale = resolve(leaf)
        tip = dynamic[leaf].get("tail")
        if tip is None or math.dist(tip, leaf_position) < .001:
            direction = _unit(tuple(a - b for a, b in zip(leaf_position, position(parents[leaf])))) if leaf in parents else None
            direction = direction or (0.0, -1.0, 0.0)
            tip = [p + d * .035 for p, d in zip(leaf_position, direction)]
        tip_name = f"__MMD2VRM_SpringTip_{leaf}"
        while tip_name in occupied:
            tip_name += "_"
        occupied.add(tip_name)
        local = _qrot(_qconj(leaf_rotation), tuple(t - p for t, p in zip(tip, leaf_position)))
        tips.append({"name": tip_name, "parent": names[-1], "translation": [c / leaf_scale for c in local]})
        # A chain shares a collision group. Use only collisions allowed by every source body in it.
        allowed = tuple(item["name"] for item in colliders
                        if all(permits(dynamic[i], item) and permits(item, dynamic[i]) for i in path))
        refs = []
        if allowed:
            groups.setdefault(allowed, f"mmd_collision_{len(groups)}")
            refs.append(groups[allowed])
            used.update(allowed)
        springs.append({"name": names[0], "joints": names + [tip_name],
                        "joint_settings": [dynamic[i]["settings"] for i in path], "collider_groups": refs})

    stiffness = [joint["stiffness"] for spring in springs for joint in spring["joint_settings"]]
    config = {"springs": springs, "generated_tips": tips,
              "colliders": [{k: v for k, v in item.items() if k not in ("group", "mask")}
                            for item in colliders if item["name"] in used],
              "collider_groups": [{"name": name, "colliders": list(ids)} for ids, name in groups.items()]}
    stats = {"spring_driven_bones": sum(len(spring["joints"]) - 1 for spring in springs),
             "skipped_non_deforming_physics_bones": skipped,
             "stiffness_range": [min(stiffness), max(stiffness)] if stiffness else None}
    return config, stats


MORPH_TYPE_LABELS = {"2": "bone", "3": "uv", "4": "extra_uv1", "5": "extra_uv2", "6": "extra_uv3",
                     "7": "extra_uv4", "8": "material", "9": "flip", "10": "impulse"}
ESSENTIAL_PRESETS = ("aa", "ih", "ou", "ee", "oh", "blink", "blinkLeft", "blinkRight")


def build_warnings(report, alpha_decisions, source_data, unresolved_material_binds):
    """Problems a person should look at, as {code, message, items}; the GUI shows these."""
    warnings = []

    def add(code, message, items=()):
        warnings.append({"code": code, "message": message, "items": list(items)})

    if alpha_decisions is None:
        add("alpha_skipped", "Pillow is not installed for this Python, so material alpha modes were not "
            "checked and every material kept Blender's alpha mode. Install it with: pip install Pillow")
    if report["humanoid_bones_without_deformation"]:
        add("humanoid_no_deform", "These humanoid bones move no vertices; map the bones that carry the skin "
            "weights instead (for MMD legs this is usually the D bone chain).", report["humanoid_bones_without_deformation"])
    missing = source_data.get("missing_textures", [])
    if missing:
        add("missing_textures", "The source model references texture files that are not in its folder.",
            [f"{item['file']} <- {', '.join(item['used_by'][:3])}" for item in missing])
    if report["unsupported_source_morph_types"]:
        add("unsupported_morphs", "Some MMD morphs could not be converted and were left out.",
            [f"{label}: {count}" for label, count in report["unsupported_source_morph_types"].items()])
    partial = sorted(set(source_data.get("partial_morphs", [])) | set(report["partial_or_unsupported_group_morphs"]))
    if partial:
        add("partial_morphs", "These morphs were converted only in part.", partial)
    if unresolved_material_binds:
        add("material_morph_unresolved", f"{unresolved_material_binds} material morph bindings name a material "
            "that is not in the exported model.")
    if report["missing_essential_presets"]:
        add("missing_presets", "Lip-sync or blink presets have no matching morph.", report["missing_essential_presets"])
    return warnings


def inject_vrm(input_path: Path, output_path: Path, config: dict, *, source_data: dict | None = None) -> dict:
    vrm_config = config.get("vrm")
    if not isinstance(vrm_config, dict):
        raise ValueError("Config must contain a vrm object")
    gltf, chunks = read_glb(input_path)
    if not isinstance(gltf.get("asset"), dict) or gltf["asset"].get("version") != "2.0":
        raise ValueError("Input GLB is missing asset.version 2.0")
    binary = next((payload for kind, payload in chunks if kind == BIN_CHUNK), b"")
    set_skin_roots(gltf)
    alpha_decisions = normalize_alpha_modes(gltf, chunks, config)
    meta = validate_meta(vrm_config.get("meta"))
    humanoid = build_humanoid(gltf, vrm_config.get("human_bones", {}))
    source_data = source_data or {}
    # Springs read the source rest pose, so build them before the T-pose rotation.
    spring_config = vrm_config.get("spring_bone", {})
    auto_spring, spring_stats = False, {}
    if not spring_config.get("springs") and vrm_config.get("auto_spring_bones", True) and "physics_graph" in source_data:
        spring_config, spring_stats = build_auto_springs(gltf, source_data["physics_graph"],
                                                         vrm_config.get("human_bones", {}).values())
        auto_spring = True
    normalize = vrm_config.get("normalize_t_pose", True)
    tpose = normalize_tpose(gltf, humanoid["humanBones"]) if normalize else {}
    ground_shift = ground_model(gltf, humanoid["humanBones"]) if normalize else 0.0
    vrm_extension = {
        "specVersion": "1.0",
        "humanoid": humanoid,
        "meta": meta,
    }
    look_at = build_look_at(gltf, humanoid["humanBones"])
    if look_at:
        vrm_extension["lookAt"] = look_at
    first_person = build_first_person(gltf)
    if first_person:
        vrm_extension["firstPerson"] = first_person
    material_binds, unresolved_material_binds, alpha_enabled = material_morph_binds(gltf, source_data.get("material_morphs"))
    uv_binds = uv_morph_binds(gltf, source_data.get("uv_morphs"))
    for name in alpha_enabled:
        if alpha_decisions is not None and name in alpha_decisions:
            alpha_decisions[name] = {**alpha_decisions[name], "mode": next(
                m.get("alphaMode") for m in gltf["materials"] if m.get("name") == name), "source": "material_morph"}
    expressions = build_expressions(gltf, vrm_config.get("expressions", {}),
                                    auto=vrm_config.get("preserve_all_morphs", True),
                                    groups=source_data.get("group_morphs"),
                                    sides=source_data.get("morph_sides"),
                                    extra={**uv_binds, **material_binds})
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

    if auto_spring:
        append_generated_tips(gltf, spring_config.get("generated_tips", []))
    spring = build_spring_bone(gltf, spring_config)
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
    morph_types = source_data.get("morph_types", {})
    converted = source_data.get("converted_morph_types", {})
    presets = expressions["preset"] if expressions else {}
    report = {
        "output": str(output_path),
        "format": "VRM 1.0 (GLB 2.0)",
        "humanoid_bones": sorted(humanoid["humanBones"].keys()),
        "t_pose_adjustments_deg": tpose,
        "ground_shift_m": ground_shift,
        "reparented_bones": source_data.get("reparented_bones", []),
        "humanoid_bones_without_deformation": humanoid_bones_without_deformation(gltf, binary, humanoid["humanBones"]),
        "look_at": look_at["type"] if look_at else None,
        "first_person_annotations": len(first_person["meshAnnotations"]) if first_person else 0,
        "expression_count": sum(len(group) for group in expressions.values()) if expressions else 0,
        "preset_expression_count": len(presets),
        "custom_expression_count": len(expressions["custom"]) if expressions else 0,
        "preset_expressions": sorted(presets),
        "missing_essential_presets": [name for name in ESSENTIAL_PRESETS if name not in presets],
        "morph_target_count": sum(len(mesh.get("extras", {}).get("targetNames", [])) for mesh in checked.get("meshes", [])),
        "material_morph_expressions": len(material_binds),
        "uv_morph_expressions": len(uv_binds),
        "spring_count": len(spring["springs"]) if spring else 0,
        "spring_collider_count": len(spring["colliders"]) if spring else 0,
        "auto_spring_approximation": auto_spring and bool(spring and spring["springs"]),
        "source_physics": {**source_data.get("physics", {}), **spring_stats},
        "source_morph_types": morph_types,
        "converted_source_morph_types": {MORPH_TYPE_LABELS[k]: v for k, v in converted.items() if k in MORPH_TYPE_LABELS},
        "partial_or_unsupported_group_morphs": source_data.get("partial_or_unsupported_groups", []),
        "unsupported_source_morph_types": {
            label: morph_types[kind] - converted.get(kind, 0)
            for kind, label in MORPH_TYPE_LABELS.items()
            if morph_types.get(kind, 0) - converted.get(kind, 0) > 0
        },
        "missing_source_textures": source_data.get("missing_textures", []),
        "material_alpha": alpha_decisions,
        "mtoon_material_count": len(checked.get("materials", [])) if mtoon_added else 0,
        "unlit_material_count": len(checked.get("materials", [])) if unlit_added else 0,
        "extensions_used": checked.get("extensionsUsed", []),
    }
    report["warnings"] = build_warnings(report, alpha_decisions, source_data, unresolved_material_binds)
    return report
