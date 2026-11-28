"""Blender-side PMX/PMD import and GLB export. Invoked by mmd2vrm.py."""

import json
import importlib
import os
import pathlib
import sys
import traceback

import bpy
import addon_utils


def script_arguments():
    args = sys.argv[sys.argv.index("--") + 1:]
    if len(args) < 4:
        raise RuntimeError("Expected mode, source, output, and config after --")
    mode, source, output = args[:3]
    if args[3] == "--config-file":
        if len(args) < 5:
            raise RuntimeError("Missing path after --config-file")
        config = json.loads(pathlib.Path(args[4]).read_text(encoding="utf-8-sig"))
        options = args[5:]
    else:
        config = json.loads(args[3])
        options = args[4:]
    addon_path = None
    if "--mmd-tools-path" in options:
        index = options.index("--mmd-tools-path")
        addon_path = options[index + 1]
    return mode, source, output, config, addon_path


def enable_mmd_tools(addon_path):
    if addon_path:
        addon_root = os.path.dirname(addon_path) if os.path.basename(addon_path) == "mmd_tools" else addon_path
        if addon_root not in sys.path:
            sys.path.insert(0, addon_root)
    else:
        # Blender 4.2+ installs extensions under repository-specific folders.
        # Add package parents so extension and legacy addon layouts both work.
        for root in bpy.utils.script_paths():
            root_path = pathlib.Path(root)
            candidates = [
                root_path / "mmd_tools",
                root_path / "addons" / "mmd_tools",
                root_path / "extensions" / "mmd_tools",
                *root_path.glob("addons/*/mmd_tools"),
                *root_path.glob("extensions/*/mmd_tools"),
                *root_path.glob("extensions/*/*/mmd_tools"),
            ]
            for candidate in candidates:
                if (candidate / "__init__.py").is_file() and str(candidate.parent) not in sys.path:
                    sys.path.insert(0, str(candidate.parent))
    modules = [module for module in addon_utils.modules() if module.__name__.split(".")[-1] == "mmd_tools"]
    if modules:
        addon_name = modules[0].__name__
        addon_utils.enable(addon_name, default_set=False, persistent=False)
    else:
        try:
            module = importlib.import_module("mmd_tools")
        except ImportError as exc:
            raise RuntimeError(
                "MMD Tools is not installed for this Blender user. Install the official MMD Tools "
                "extension in Blender 5.2, or pass --mmd-tools-path to its addon folder."
            ) from exc
        module.register()
        addon_name = module.__name__
    if not hasattr(bpy.ops, "mmd_tools") or not hasattr(bpy.ops.mmd_tools, "import_model"):
        raise RuntimeError("MMD Tools loaded but its mmd_tools.import_model operator is unavailable")
    return addon_name


def filter_operator_args(operator, requested):
    properties = operator.get_rna_type().properties
    valid = {prop.identifier for prop in properties}
    return {key: value for key, value in requested.items() if key in valid}


def import_model(source, config, *, include_physics):
    options = dict(config.get("import", {}))
    options["filepath"] = source
    # MMD Tools v4.x splits import features into these flags.
    options["types"] = {"MESH", "ARMATURE", "DISPLAY", "MORPHS"}
    if include_physics:
        options["types"].add("PHYSICS")
    operator = bpy.ops.mmd_tools.import_model
    options = filter_operator_args(operator, options)
    result = operator(**options)
    if "FINISHED" not in result:
        raise RuntimeError(f"MMD Tools import returned {result}")
    if not any(obj.type == "MESH" for obj in bpy.data.objects):
        raise RuntimeError("MMD Tools completed without importing any mesh objects")


def apply_hierarchy_fixes(config):
    """Reparent selected MMD bones while keeping their rest-space positions."""
    fixes = config.get("rig", {}).get("hierarchy_fixes", [])
    if not fixes:
        return
    armatures = [obj for obj in bpy.context.scene.objects if obj.type == "ARMATURE"]
    if len(armatures) != 1:
        raise RuntimeError(f"Hierarchy fixes require exactly one armature, found {len(armatures)}")

    armature = armatures[0]
    bpy.ops.object.mode_set(mode="OBJECT") if bpy.context.object and bpy.context.object.mode != "OBJECT" else None
    bpy.ops.object.select_all(action="DESELECT")
    armature.select_set(True)
    bpy.context.view_layer.objects.active = armature
    bpy.ops.object.mode_set(mode="EDIT")
    try:
        bones = armature.data.edit_bones
        for fix in fixes:
            child_name = fix.get("child")
            parent_name = fix.get("parent")
            child = bones.get(child_name)
            parent = bones.get(parent_name)
            if child is None or parent is None:
                raise RuntimeError(
                    f"Could not apply hierarchy fix {child_name!r} -> {parent_name!r}; "
                    "check the imported PMX bone names"
                )
            if child == parent:
                raise RuntimeError(f"Hierarchy fix cannot parent bone {child_name!r} to itself")
            child.use_connect = False
            child.parent = parent
        bpy.context.view_layer.update()
    finally:
        bpy.ops.object.mode_set(mode="OBJECT")


def attach_to_append_followers(tolerance=1e-4):
    """Move deforming children of IK-chain bones onto the bones that copy them.

    MMD leg rigs drive a weightless IK chain (足, ひざ, 足首) and let deforming D bones
    (足D, ひざD, 足首D) copy its rotation through PMX "append" (付与). Bones that hang
    off the IK chain itself, such as toe bones under 足首, move in MMD because the IK
    chain moves. VRM keeps no append relations and animates only the mapped D bones,
    so those children would stay behind. When a bone copies another's full rotation
    and both sit on equivalent parent chains, they share one world transform, so the
    children can move to the follower without changing their motion in MMD terms.
    """
    armatures = [obj for obj in bpy.context.scene.objects if obj.type == "ARMATURE"]
    if len(armatures) != 1:
        return []
    armature = armatures[0]
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
    from blender_preserve import _weighted_bone_names
    weighted = _weighted_bone_names(armatures)
    bones = armature.data.bones

    # follower[source] = bone that copies source's rotation at full influence.
    follower = {}
    for pose_bone in armature.pose.bones:
        mmd = getattr(pose_bone, "mmd_bone", None)
        if mmd is None or not mmd.has_additional_rotation or mmd.has_additional_location:
            continue
        source = mmd.additional_transform_bone
        if source in bones and source != pose_bone.name and abs(mmd.additional_transform_influence - 1.0) < 1e-6:
            follower.setdefault(source, pose_bone.name)

    def same_transform(source, target, depth=0):
        """True if source and target move identically: same rest head and equivalent parents."""
        a, b = bones[source], bones[target]
        if (a.head_local - b.head_local).length > tolerance or depth > 64:
            return False
        pa, pb = a.parent, b.parent
        if pa is None or pb is None:
            return pa is pb
        return pa == pb or (follower.get(pa.name) == pb.name and same_transform(pa.name, pb.name, depth + 1))

    def deforms(bone):
        return bone.name in weighted or any(deforms(child) for child in bone.children)

    moves = []
    for source, target in follower.items():
        if source in weighted or not same_transform(source, target):
            continue
        for child in bones[source].children:
            # Children that are IK-chain bones themselves are handled at their own level.
            if child.name != target and child.name not in follower and deforms(child):
                moves.append((child.name, source, target))
    if not moves:
        return []

    bpy.ops.object.select_all(action="DESELECT")
    armature.select_set(True)
    bpy.context.view_layer.objects.active = armature
    bpy.ops.object.mode_set(mode="EDIT")
    try:
        edit_bones = armature.data.edit_bones
        for child, _source, target in moves:
            edit_bones[child].use_connect = False
            edit_bones[child].parent = edit_bones[target]
    finally:
        bpy.ops.object.mode_set(mode="OBJECT")
    for child, source, target in moves:
        print(f"[mmd2vrm] Reparented {child}: {source} -> {target} (follows {source} by append rotation)")
    return [{"bone": child, "from": source, "to": target} for child, source, target in moves]


def clear_startup_scene():
    # --factory-startup includes a default Cube, Camera, and Light. They must
    # not leak into the exported avatar scene or add unrelated mesh/materials.
    for obj in list(bpy.data.objects):
        bpy.data.objects.remove(obj, do_unlink=True)
    for collection in list(bpy.data.collections):
        if collection.name != "Collection" and collection.users == 0:
            bpy.data.collections.remove(collection)


def bake_bone_morphs(config):
    """Turn PMX bone morphs into shape keys so VRM expressions can drive them.

    VRM expressions cannot move bones. Each bone morph is posed the way MMD Tools'
    "View Bone Morph" does, the armature-deformed mesh is evaluated, and the
    difference from the rest pose is stored as a shape key with the morph's name.
    """
    if not config.get("vrm", {}).get("bake_bone_morphs", True):
        return []
    import numpy
    from mathutils import Quaternion

    roots = [obj for obj in bpy.context.scene.objects if getattr(obj, "mmd_type", "") == "ROOT"]
    if len(roots) != 1:
        return []
    root = roots[0]
    armature = next((obj for obj in root.children_recursive if obj.type == "ARMATURE"), None)
    morphs = list(root.mmd_root.bone_morphs) if armature else []
    meshes = [obj for obj in bpy.context.scene.objects if obj.type == "MESH" and obj.find_armature() == armature]
    if not morphs or not meshes:
        return []
    rest = {bone.name: bone.matrix_basis.copy() for bone in armature.pose.bones}
    # A pinned shape key would show the newest key at full strength and leak into every later bake.
    pinned = {obj.name: (obj.show_only_shape_key, obj.active_shape_key_index) for obj in meshes}
    for obj in meshes:
        obj.show_only_shape_key = False

    def evaluated(obj):
        depsgraph = bpy.context.evaluated_depsgraph_get()
        source = obj.evaluated_get(depsgraph)
        mesh = source.to_mesh()
        try:
            coordinates = numpy.empty(len(mesh.vertices) * 3, dtype=numpy.float32)
            mesh.vertices.foreach_get("co", coordinates)
            return coordinates
        finally:
            source.to_mesh_clear()

    bpy.context.view_layer.update()
    base = {obj.name: evaluated(obj) for obj in meshes}
    baked = []
    for morph in morphs:
        if any(obj.data.shape_keys and morph.name in obj.data.shape_keys.key_blocks for obj in meshes):
            continue
        for data in morph.data:
            bone = armature.pose.bones.get(data.bone)
            if bone is None:
                continue
            matrix = (bone.matrix_basis.to_3x3() @ Quaternion(*data.rotation.to_axis_angle()).to_matrix()).to_4x4()
            matrix.translation = bone.location + data.location
            bone.matrix_basis = matrix
        bpy.context.view_layer.update()
        moved = False
        for obj in meshes:
            delta = evaluated(obj) - base[obj.name]
            if len(delta) != len(obj.data.vertices) * 3 or not len(delta) or float(numpy.abs(delta).max()) < 1e-6:
                continue
            if obj.data.shape_keys is None:
                obj.shape_key_add(name="Basis", from_mix=False)
            basis = numpy.empty(len(delta), dtype=numpy.float32)
            obj.data.vertices.foreach_get("co", basis)
            key = obj.shape_key_add(name=morph.name, from_mix=False)
            key.data.foreach_set("co", basis + delta)
            key.value = 0.0
            moved = True
        for bone in armature.pose.bones:
            bone.matrix_basis = rest[bone.name]
        if moved:
            baked.append(morph.name)
    for obj in meshes:
        obj.show_only_shape_key, obj.active_shape_key_index = pinned[obj.name]
    bpy.context.view_layer.update()
    return baked


def export_glb(output, config):
    expressions = config.get("vrm", {}).get("expressions", {})
    keep_morphs = {
        bind.get("morph")
        for group in expressions.values() if isinstance(group, dict)
        for binds in group.values() if isinstance(binds, list)
        for bind in binds if isinstance(bind, dict) and isinstance(bind.get("morph"), str)
    }
    if not config.get("vrm", {}).get("preserve_all_morphs", True):
        for obj in bpy.context.scene.objects:
            if obj.type != "MESH" or not obj.data.shape_keys:
                continue
            for key in list(obj.data.shape_keys.key_blocks)[1:]:
                if key.name not in keep_morphs:
                    obj.shape_key_remove(key)
    meshes = [obj for obj in bpy.context.scene.objects if obj.type == "MESH"]
    if hasattr(bpy.ops.mmd_tools, "convert_materials") and meshes:
        bpy.ops.object.select_all(action="DESELECT")
        for obj in meshes:
            obj.select_set(True)
        bpy.context.view_layer.objects.active = meshes[0]
        # The MMD shader node group is not exported by glTF. Convert it to
        # Principled BSDF first so base-color images and alpha remain connected.
        bpy.ops.mmd_tools.convert_materials(use_principled=True, clean_nodes=True, subsurface=0.0)
    operator = bpy.ops.export_scene.gltf
    options = {
        "filepath": output,
        "export_format": "GLB",
        "export_skins": True,
        "export_morph": True,
        "export_morph_normal": False,
        "export_try_sparse_sk": True,
        "export_animations": False,
        "export_apply": False,
        "export_yup": True,
        "export_materials": "EXPORT",
    }
    options = filter_operator_args(operator, options)
    result = operator(**options)
    if "FINISHED" not in result:
        raise RuntimeError(f"glTF export returned {result}")


def write_inventory(output, source):
    armatures = []
    morphs = []
    materials = {}
    weights_by_armature = {}
    for obj in bpy.data.objects:
        if obj.type != "MESH":
            continue
        armature = obj.find_armature()
        if armature is None:
            continue
        weights = weights_by_armature.setdefault(armature.name, {})
        groups = [group.name for group in obj.vertex_groups]
        for vertex in obj.data.vertices:
            for group in vertex.groups:
                name = groups[group.group]
                weights[name] = weights.get(name, 0) + group.weight
    for obj in bpy.data.objects:
        if obj.type == "ARMATURE":
            weights = weights_by_armature.get(obj.name, {})

            def gltf_point(local, matrix=obj.matrix_world):
                # Blender Z-up to glTF Y-up, the space the converted model uses.
                point = matrix @ local
                return [round(point.x, 5), round(point.z, 5), round(-point.y, 5)]

            armatures.append({
                "object": obj.name,
                "bones": [bone.name for bone in obj.data.bones],
                "bone_details": [
                    {"name": bone.name, "parent": bone.parent.name if bone.parent else None,
                     "weight": round(weights.get(bone.name, 0), 4),
                     "head": gltf_point(bone.head_local), "tail": gltf_point(bone.tail_local)}
                    for bone in obj.data.bones
                ],
            })
        if obj.type == "MESH":
            if obj.data.shape_keys:
                morphs.extend({"mesh": obj.name, "name": key.name} for key in obj.data.shape_keys.key_blocks if key.name != "Basis")
            for material in obj.data.materials:
                if not material:
                    continue
                entry = materials.setdefault(material.name, {"name": material.name, "nodes": []})
                if material.use_nodes and material.node_tree:
                    entry["nodes"] = [
                        {
                            "name": node.name,
                            "type": node.bl_idname,
                            "image": node.image.name if getattr(node, "image", None) else None,
                            "outputs": [socket.name for socket in node.outputs],
                            "inputs": [socket.name for socket in node.inputs],
                        }
                        for node in material.node_tree.nodes
                    ]
                if hasattr(material, "mmd_material"):
                    mmd = material.mmd_material
                    entry["mmd"] = {
                        "diffuse_color": list(mmd.diffuse_color),
                        "alpha": mmd.alpha,
                        "ambient_color": list(mmd.ambient_color),
                        "specular_color": list(mmd.specular_color),
                        "shininess": mmd.shininess,
                        "is_double_sided": mmd.is_double_sided,
                        "enabled_toon_edge": mmd.enabled_toon_edge,
                    }
    inventory = {
        "source": source,
        "armatures": armatures,
        "morphs": morphs,
        "materials": sorted(materials.values(), key=lambda item: item["name"]),
        "notes": ["Names are exact Blender/MMD Tools names. Review before copying into config human_bones."],
    }
    with open(output, "w", encoding="utf-8") as file:
        json.dump(inventory, file, ensure_ascii=False, indent=2)
        file.write("\n")


def main():
    mode, source, output, config, addon_path = script_arguments()
    clear_startup_scene()
    addon = enable_mmd_tools(addon_path)
    # MMD Tools creates display meshes for rigid bodies. Exporting those puts
    # visible collider shapes in the avatar. VRM springs use the JSON config.
    import_model(source, config, include_physics=(mode == "inspect"))
    reparented = []
    if mode == "convert":
        apply_hierarchy_fixes(config)
        if config.get("rig", {}).get("attach_to_append_followers", True):
            reparented = attach_to_append_followers()
    if mode == "inspect":
        write_inventory(output, source)
        print(f"[mmd2vrm] Blender wrote inventory {output}")
    elif mode == "convert":
        baked = bake_bone_morphs(config)
        export_glb(output, config)
        sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
        from blender_preserve import write_source_data
        armatures = [obj for obj in bpy.context.scene.objects if obj.type == "ARMATURE"]
        write_source_data(addon, source, output, config, armatures, baked_bone_morphs=baked,
                          reparented_bones=reparented)
        print(f"[mmd2vrm] Blender exported {output}")
    else:
        raise RuntimeError(f"Unknown mode: {mode}")


try:
    main()
except Exception:
    traceback.print_exc()
    raise
