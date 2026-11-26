"""Read MMD data and project supported physics onto the exported glTF hierarchy."""

import importlib
import json
import logging
import math
import struct
from collections import Counter, defaultdict
from pathlib import Path

from mathutils import Euler, Matrix, Quaternion, Vector


def load_source(addon, source):
    level = logging.root.manager.disable
    logging.disable(logging.INFO)
    try:
        if Path(source).suffix.lower() == ".pmd":
            return importlib.import_module(f"{addon}.core.pmd.importer").import_pmd_to_pmx(source)
        return importlib.import_module(f"{addon}.core.pmx").load(source)
    finally:
        logging.disable(level)


def _gltf_header(path):
    with open(path, "rb") as file:
        file.seek(12)
        length, kind = struct.unpack("<II", file.read(8))
        if kind != 0x4E4F534A:
            raise ValueError("Blender GLB has no leading JSON chunk")
        return json.loads(file.read(length))


def _world_matrices(nodes, parents):
    world = {}

    def resolve(index):
        if index in world:
            return world[index]
        node = nodes[index]
        if "matrix" in node:
            values = node["matrix"]
            local = Matrix(tuple(tuple(values[4 * column + row] for column in range(4)) for row in range(4)))
        else:
            x, y, z, w = node.get("rotation", (0, 0, 0, 1))
            local = Matrix.LocRotScale(Vector(node.get("translation", (0, 0, 0))),
                                        Quaternion((w, x, y, z)), Vector(node.get("scale", (1, 1, 1))))
        world[index] = resolve(parents[index]) @ local if index in parents else local
        return world[index]

    for index in range(len(nodes)):
        resolve(index)
    return world


def _gltf_vector(vector):
    return Vector((vector.x, vector.z, -vector.y))


def _body_shape(body, scale, inverse):
    size = tuple(abs(v) * scale for v in body.size)
    if not all(math.isfinite(v) for v in (*size, *body.location, *body.rotation)):
        return None
    center = Vector(body.location).xzy * scale
    rotation = Euler(tuple(Vector(body.rotation).xzy * -1)).to_matrix()
    local_scale = max(inverse.to_3x3().col[i].length for i in range(3))

    def offset(point):
        return list(inverse @ _gltf_vector(point))

    if body.type == 0:
        return {"sphere": {"offset": offset(center), "radius": size[0] * local_scale}} if size[0] > 0 else None
    if body.type == 2:
        radius, length = size[:2]
        axis = Vector((0, 0, 1))
    elif body.type == 1:
        dimensions = (size[0], size[2], size[1])
        major = max(range(3), key=lambda i: dimensions[i])
        radius = min(dimensions[i] for i in range(3) if i != major)
        length = max(0, dimensions[major] - radius) * 2
        axis = Vector(tuple(float(i == major) for i in range(3)))
    else:
        return None
    if radius <= 0:
        return None
    if length <= 1e-6:
        return {"sphere": {"offset": offset(center), "radius": radius * local_scale}}
    delta = (rotation @ axis) * (length * .5)
    return {"capsule": {"offset": offset(center - delta), "tail": offset(center + delta), "radius": radius * local_scale}}


def approximate_springs(model, output, armatures, config):
    gltf = _gltf_header(output)
    nodes = gltf["nodes"]
    parents = {child: index for index, node in enumerate(nodes) for child in node.get("children", [])}
    world = _world_matrices(nodes, parents)
    skin_joints = set().union(*(skin["joints"] for skin in gltf.get("skins", [])))
    exported = defaultdict(list)
    for index in skin_joints:
        exported[nodes[index].get("name")].append(index)
    imported = defaultdict(set)
    tails = {}
    for armature in armatures:
        for pose_bone in armature.pose.bones:
            bone = pose_bone.bone
            imported[bone.name].add(bone.name)
            original = getattr(getattr(pose_bone, "mmd_bone", None), "name_j", "")
            if original:
                imported[original].add(bone.name)
            tails[bone.name] = _gltf_vector(armature.matrix_world @ bone.tail_local)

    def resolve_bone(bone_index):
        if not isinstance(bone_index, int) or not 0 <= bone_index < len(model.bones):
            return None
        original = model.bones[bone_index].name
        matches = set(index for name in imported[original] for index in exported.get(name, []))
        return next(iter(matches)) if len(matches) == 1 else None

    def resolve(body):
        return resolve_bone(body.bone)

    # PMX bones record which bone their tail connects to. At a branch, that bone is the
    # chain's continuation; glTF child order is arbitrary and must not decide it.
    tail_targets = {}
    for bone_index, source_bone in enumerate(model.bones):
        node = resolve_bone(bone_index)
        target = resolve_bone(source_bone.displayConnection)
        if node is not None and target is not None:
            tail_targets[node] = target

    fixed = []
    dynamic = {}
    rigid_index = {}
    body_nodes = {}
    protected = set(config["vrm"]["human_bones"].values())
    for index, body in enumerate(model.rigids):
        node = resolve(body)
        if node is None:
            continue
        body_nodes[index] = node
        if body.mode == 0:
            fixed.append((index, body, node))
        elif body.mode in (1, 2) and nodes[node]["name"] not in protected:
            dynamic.setdefault(node, body)
            rigid_index.setdefault(node, index)
    # The joint that attaches a body to its parent describes how freely that body swings.
    parent_joint = {}
    for joint in model.joints:
        if isinstance(joint.dest_rigid, int) and joint.dest_rigid >= 0:
            parent_joint.setdefault(joint.dest_rigid, joint)
    # Physics-only helper bones (e.g. 錘 counterweights) carry no skin weight anywhere
    # below them. glTF has no constraints, so simulating them cannot move the mesh.
    weighted = _weighted_bone_names(armatures)
    node_children = defaultdict(list)
    for child, parent in parents.items():
        node_children[parent].append(child)

    def deforms(index):
        stack = [index]
        while stack:
            current = stack.pop()
            if nodes[current].get("name") in weighted:
                return True
            stack.extend(node_children[current])
        return False

    pruned_helpers = [nodes[index]["name"] for index in dynamic if not deforms(index)]
    dynamic = {index: body for index, body in dynamic.items() if deforms(index)}
    # Connect each node to the closest dynamic ancestor, preserving the source hierarchy.
    children = defaultdict(list)
    roots = []
    for index in sorted(dynamic):
        parent = parents.get(index)
        while parent is not None and parent not in dynamic and nodes[parent].get("name") not in protected:
            parent = parents.get(parent)
        if parent not in dynamic:
            roots.append(index)
        else:
            children[parent].append(index)

    scale = float(config.get("import", {}).get("scale", .2))
    colliders = []
    for index, body, node in fixed:
        shape = _body_shape(body, scale, world[node].inverted_safe())
        if shape:
            colliders.append((body, {"name": f"mmd_body_{index}", "node": nodes[node]["name"], "shape": shape}))

    def continuation_rank(index, child):
        # Prefer the PMX tail target, then the child best aligned with the bone's own direction.
        origin = world[index].translation
        tail = tails.get(nodes[index].get("name"))
        alignment = 0.0
        if tail is not None and (tail - origin).length > 1e-6:
            offset = world[child].translation - origin
            if offset.length > 1e-6:
                alignment = (tail - origin).normalized().dot(offset.normalized())
        return (tail_targets.get(index) != child, -alignment)

    springs, tips = [], []
    groups = {}
    used_colliders = set()
    occupied = set(exported)
    while roots:
        root = roots.pop(0)
        path = [root]
        while children[path[-1]]:
            descendants = sorted(children[path[-1]], key=lambda child: continuation_rank(path[-1], child))
            path.append(descendants[0])
            roots.extend(descendants[1:])
        names = [nodes[index]["name"] for index in path]
        if any(len(exported[name]) != 1 for name in names):
            continue
        leaf = path[-1]
        position = world[leaf].translation
        tip = tails.get(names[-1])
        if tip is None or (tip - position).length < .001:
            direction = (position - world[parents[leaf]].translation) if leaf in parents else Vector((0, -1, 0))
            tip = position + (direction.normalized() if direction.length > .001 else Vector((0, -1, 0))) * .035
        tip_name = f"__MMD2VRM_SpringTip_{leaf}"
        while tip_name in occupied:
            tip_name += "_"
        occupied.add(tip_name)
        tips.append({"name": tip_name, "parent": names[-1], "translation": list(world[leaf].inverted_safe() @ tip)})
        settings = []
        for index in path:
            body = dynamic[index]
            damping = body.rotation_attenuation if math.isfinite(body.rotation_attenuation) else .5
            radius = body.size[0] if body.type in (0, 2) else min(body.size)
            radius = abs(radius) * scale if math.isfinite(radius) else .01
            settings.append({"stiffness": _joint_stiffness(parent_joint.get(rigid_index[index])),
                             "dragForce": min(.75, .25 + max(0, damping) * .45),
                             "gravityPower": _gravity_power(body), "gravityDir": [0, -1, 0],
                             "hitRadius": max(.001, min(.035, radius * .5))})
        # A chain shares a collision group. Use only collisions allowed by every source body in it.
        def permits(a, b):
            return 0 <= b.collision_group_number <= 15 and bool(a.collision_group_mask & (1 << b.collision_group_number))

        allowed = tuple(item["name"] for body, item in colliders
                        if all(permits(dynamic[index], body) and permits(body, dynamic[index]) for index in path))
        group_refs = []
        if allowed:
            groups.setdefault(allowed, f"mmd_collision_{len(groups)}")
            group_refs.append(groups[allowed])
            used_colliders.update(allowed)
        springs.append({"name": names[0], "joints": names + [tip_name], "joint_settings": settings,
                        "collider_groups": group_refs})

    stiffness = [joint["stiffness"] for spring in springs for joint in spring["joint_settings"]]
    return {"springs": springs, "generated_tips": tips,
            "colliders": [item for _, item in colliders if item["name"] in used_colliders],
            "collider_groups": [{"name": name, "colliders": list(ids)} for ids, name in groups.items()]}, {
        "rigid_bodies": len(model.rigids),
        "rigid_body_joints": len(model.joints),
        "spring_driven_bones": sum(len(item["joints"]) - 1 for item in springs),
        "skipped_non_deforming_physics_bones": len(pruned_helpers),
        "stiffness_range": [min(stiffness), max(stiffness)] if stiffness else None,
    }


def _finite(values):
    values = list(values) if isinstance(values, (list, tuple)) else [values]
    return all(isinstance(v, (int, float)) and math.isfinite(v) for v in values) and bool(values)


def _joint_stiffness(joint):
    """Map a PMX joint's rotation limits and springs to a VRM spring stiffness.

    A joint that barely lets its body rotate behaves like a stiff spring; one with
    wide limits swings freely. Range: 0.5 (free) to 3.3 (locked); typical MMD hair
    and skirt joints land near the previous fixed value of 2.5.
    """
    if joint is None or not (_finite(joint.minimum_rotation) and _finite(joint.maximum_rotation)):
        return 2.0
    ranges = [max(0.0, min(math.pi, high - low)) for low, high in zip(joint.minimum_rotation, joint.maximum_rotation)]
    freedom = sum(ranges) / (math.pi * max(1, len(ranges)))
    spring = sum(abs(v) for v in joint.spring_rotation_constant) / 3 if _finite(joint.spring_rotation_constant) else 0
    return round(0.5 + 2.5 * (1 - freedom) + min(0.3, spring / 300), 3)


def _gravity_power(body):
    """Bodies with little linear damping sag and swing more under MMD gravity."""
    damping = body.velocity_attenuation if _finite(body.velocity_attenuation) else .5
    return round(.015 + .03 * (1 - max(0.0, min(1.0, damping))), 4)


def _material_vertices(model):
    """PMX vertex indices used by each material; faces are stored per material in order."""
    result, cursor = [], 0
    for material in model.materials:
        count = material.vertex_count // 3
        used = set()
        for face in model.faces[cursor:cursor + count]:
            used.update(face)
        cursor += count
        result.append(used)
    return result


def material_morph_data(model):
    """Diffuse/alpha parts of PMX material morphs, for VRM materialColorBinds.

    Specular, ambient, edge, and texture-factor offsets have no VRM equivalent and
    mark the morph as partial.
    """
    result = {}
    for morph in model.morphs:
        if morph.type_index() != 8:
            continue
        binds, partial = [], False
        for offset in morph.offsets:
            identity = 1.0 if offset.offset_type == 0 else 0.0
            others = []
            for field in ("specular_offset", "shininess_offset", "ambient_offset", "edge_color_offset",
                          "edge_size_offset", "texture_factor", "sphere_texture_factor", "toon_texture_factor"):
                value = getattr(offset, field, [])
                others.extend(value if isinstance(value, (list, tuple)) else [value])
            if any(abs(v - identity) > 1e-4 for v in others if isinstance(v, (int, float))):
                partial = True
            diffuse = list(offset.diffuse_offset)
            if not _finite(diffuse) or all(abs(v - identity) <= 1e-4 for v in diffuse):
                continue
            if offset.index < 0:
                targets = range(len(model.materials))
            elif offset.index < len(model.materials):
                targets = [offset.index]
            else:
                partial = True
                continue
            for index in targets:
                binds.append({"material": model.materials[index].name,
                              "op": "multiply" if offset.offset_type == 0 else "add", "diffuse": diffuse})
        if binds:
            result[morph.name] = {"binds": binds, "partial": partial}
    return result


def uv_morph_data(model):
    """PMX UV morphs that shift whole materials uniformly, for VRM textureTransformBinds."""
    material_vertices = _material_vertices(model)
    owners = defaultdict(set)
    for material, vertices in enumerate(material_vertices):
        for vertex in vertices:
            owners[vertex].add(material)
    result = {}
    for morph in model.morphs:
        if morph.type_index() != 3:
            continue
        moved = {o.index: (o.offset[0], o.offset[1]) for o in morph.offsets
                 if 0 <= o.index < len(model.vertices) and (abs(o.offset[0]) > 1e-6 or abs(o.offset[1]) > 1e-6)}
        if not moved:
            continue
        binds = []
        for material in sorted(set().union(*(owners[v] for v in moved))):
            shifts = [moved.get(v) for v in material_vertices[material]]
            if any(s is None for s in shifts):
                binds = None
                break
            first = shifts[0]
            if any(abs(s[0] - first[0]) > 1e-4 or abs(s[1] - first[1]) > 1e-4 for s in shifts):
                binds = None
                break
            binds.append({"material": model.materials[material].name, "offset": [first[0], first[1]]})
        result[morph.name] = {"binds": binds or [], "partial": binds is None}
    return result


def missing_textures(model, source):
    """Texture files the PMX references but the source folder does not contain."""
    base = Path(source).parent
    uses = defaultdict(list)
    for material in model.materials:
        roles = [("main", material.texture), ("sphere", material.sphere_texture)]
        if not material.is_shared_toon_texture:
            roles.append(("toon", material.toon_texture))
        for role, index in roles:
            if isinstance(index, int) and 0 <= index < len(model.textures):
                uses[index].append(f"{material.name} ({role})")
    missing = []
    for index, used_by in sorted(uses.items()):
        path = Path(model.textures[index].path.replace("\\", "/"))
        if not path.is_absolute():
            path = base / path
        if path.is_dir() or path.is_file():
            continue  # a folder path means the author left the slot empty
        if path.parent.is_dir() and path.name.lower() in (item.name.lower() for item in path.parent.iterdir()):
            continue
        missing.append({"file": path.name, "used_by": used_by})
    return missing


def _weighted_bone_names(armatures):
    import bpy

    names = set()
    targets = set(armatures)
    for obj in bpy.data.objects:
        if obj.type != "MESH" or obj.find_armature() not in targets:
            continue
        groups = {group.index: group.name for group in obj.vertex_groups}
        for vertex in obj.data.vertices:
            for element in vertex.groups:
                if element.weight > 0 and element.group in groups:
                    names.add(groups[element.group])
    return names


def morph_sides(model):
    """Classify vertex morphs as left/right/both by where their displacement lies.

    Wink morph names do not say reliably which eye they close, so compare the
    displacement centroid with the model's own 左/右 bones instead of trusting names.
    """
    left = [bone.location[0] for bone in model.bones if bone.name.startswith("左")]
    right = [bone.location[0] for bone in model.bones if bone.name.startswith("右")]
    if not left or not right:
        return {}
    left_sign = 1 if sum(left) / len(left) > sum(right) / len(right) else -1
    sides = {}
    for morph in model.morphs:
        if morph.type_index() != 1 or not morph.offsets:
            continue
        weighted = total = 0.0
        for offset in morph.offsets:
            if not 0 <= offset.index < len(model.vertices):
                continue
            magnitude = math.sqrt(sum(v * v for v in offset.offset))
            weighted += model.vertices[offset.index].co[0] * magnitude
            total += magnitude
        if total <= 0:
            continue
        centroid = weighted / total
        spread = max(abs(model.vertices[o.index].co[0]) for o in morph.offsets if 0 <= o.index < len(model.vertices))
        if abs(centroid) < spread * .25:
            sides[morph.name] = "both"
        else:
            sides[morph.name] = "left" if centroid * left_sign > 0 else "right"
    return sides


def write_source_data(addon, source, output, config, armatures, baked_bone_morphs=()):
    model = load_source(addon, source)
    morph_types = Counter(morph.type_index() for morph in model.morphs)
    groups = {}
    morphs = model.morphs
    material_morphs = material_morph_data(model)
    uv_morphs = uv_morph_data(model)
    baked = set(baked_bone_morphs)
    # Morph names that end up as something VRM expressions can drive.
    representable = {1: None, 2: baked, 3: {name for name, item in uv_morphs.items() if item["binds"]},
                     8: set(material_morphs)}

    def flatten(index, factor, stack, targets):
        if index is None or not 0 <= index < len(morphs) or index in stack or not math.isfinite(factor):
            return False
        morph = morphs[index]
        kind = morph.type_index()
        if kind in representable and (representable[kind] is None or morph.name in representable[kind]):
            targets[morph.name] = targets.get(morph.name, 0) + factor
            return True
        if morph.type_index() != 0:
            return False
        complete = True
        for offset in morph.offsets:
            complete = flatten(offset.morph, factor * offset.factor, stack | {index}, targets) and complete
        return complete

    partial = []
    for index, morph in enumerate(morphs):
        if morph.type_index() != 0:
            continue
        targets = {}
        complete = flatten(index, 1, set(), targets)
        usable = {name: weight for name, weight in targets.items() if 0 < weight <= 1}
        if usable:
            groups[morph.name] = usable
        if not complete or any(weight < 0 or weight > 1 for weight in targets.values()) or not usable:
            partial.append(morph.name)

    converted = Counter()
    for morph in morphs:
        kind = morph.type_index()
        if kind == 2 and morph.name in baked or kind == 3 and morph.name in representable[3] \
                or kind == 8 and morph.name in material_morphs:
            converted[kind] += 1
    record = {"group_morphs": groups, "partial_or_unsupported_groups": partial, "morph_sides": morph_sides(model),
              "material_morphs": material_morphs, "uv_morphs": uv_morphs,
              "converted_morph_types": {str(k): v for k, v in converted.items()},
              "partial_morphs": sorted([name for name, item in material_morphs.items() if item["partial"]]
                                       + [name for name, item in uv_morphs.items() if item["partial"]]),
              "missing_textures": missing_textures(model, source),
              "morph_types": dict(morph_types), "physics": {"rigid_bodies": len(model.rigids),
                                                             "rigid_body_joints": len(model.joints)}}
    vrm = config["vrm"]
    if vrm.get("auto_spring_bones", True) and not vrm.get("spring_bone", {}).get("springs"):
        record["spring_bone"], record["physics"] = approximate_springs(model, output, armatures, config)
    Path(output).with_suffix(".mmd-data.json").write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
