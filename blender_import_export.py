"""Blender-side PMX/PMD import and GLB export. Invoked by mmd2vrm.py."""

import json
import importlib
import os
import pathlib
import sys
import traceback

import bpy
import addon_utils
import bmesh


def script_arguments():
    args = sys.argv[sys.argv.index("--") + 1:]
    if len(args) < 4:
        raise RuntimeError("Expected mode, source, output, and JSON config after --")
    mode, source, output, config_json = args[:4]
    addon_path = None
    if "--mmd-tools-path" in args[4:]:
        index = args.index("--mmd-tools-path", 4)
        addon_path = args[index + 1]
    return mode, source, output, json.loads(config_json), addon_path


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
        addon_utils.enable(modules[0].__name__, default_set=False, persistent=False)
    else:
        try:
            module = importlib.import_module("mmd_tools")
        except ImportError as exc:
            raise RuntimeError(
                "MMD Tools is not installed for this Blender user. Install the official MMD Tools "
                "extension in Blender 5.2, or pass --mmd-tools-path to its addon folder."
            ) from exc
        module.register()
    if not hasattr(bpy.ops, "mmd_tools") or not hasattr(bpy.ops.mmd_tools, "import_model"):
        raise RuntimeError("MMD Tools loaded but its mmd_tools.import_model operator is unavailable")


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


def clear_startup_scene():
    # --factory-startup includes a default Cube, Camera, and Light. They must
    # not leak into the exported avatar scene or add unrelated mesh/materials.
    for obj in list(bpy.data.objects):
        bpy.data.objects.remove(obj, do_unlink=True)
    for collection in list(bpy.data.collections):
        if collection.name != "Collection" and collection.users == 0:
            bpy.data.collections.remove(collection)


def export_glb(output, config):
    if config.get("rig", {}).get("recalculate_normals", False):
        for obj in bpy.context.scene.objects:
            if obj.type != "MESH":
                continue
            mesh = obj.data
            bm = bmesh.new()
            try:
                bm.from_mesh(mesh)
                bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
                bm.to_mesh(mesh)
                mesh.update()
            finally:
                bm.free()
    expressions = config.get("vrm", {}).get("expressions", {})
    keep_morphs = {
        bind.get("morph")
        for group in expressions.values() if isinstance(group, dict)
        for binds in group.values() if isinstance(binds, list)
        for bind in binds if isinstance(bind, dict) and isinstance(bind.get("morph"), str)
    }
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
    for obj in bpy.data.objects:
        if obj.type == "ARMATURE":
            armatures.append({
                "object": obj.name,
                "bones": [bone.name for bone in obj.data.bones],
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
    enable_mmd_tools(addon_path)
    # MMD Tools creates display meshes for rigid bodies. Exporting those puts
    # visible collider shapes in the avatar. VRM springs use the JSON config.
    import_model(source, config, include_physics=(mode == "inspect"))
    if mode == "convert":
        apply_hierarchy_fixes(config)
    if mode == "inspect":
        write_inventory(output, source)
        print(f"[mmd2vrm] Blender wrote inventory {output}")
    elif mode == "convert":
        export_glb(output, config)
        print(f"[mmd2vrm] Blender exported {output}")
    else:
        raise RuntimeError(f"Unknown mode: {mode}")


try:
    main()
except Exception:
    traceback.print_exc()
    raise
