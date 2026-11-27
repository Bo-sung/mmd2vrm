"""Blender-side FBX export of a converted VRM. Invoked by mmd2vrm_backend.export_fbx.

Arguments after "--": <input.glb> <output.fbx> <options.json> <result.json>

The input is the converted VRM with its required-extension list removed (Blender's glTF
importer refuses files that require VRMC_vrm). The script:

1. imports it, which gives an armature whose rest pose is the source bind pose (the MMD
   A-pose) and whose current pose is the VRM T-pose;
2. drops helper nodes (spring tips);
3. renames humanoid bones to the standard names Unity and Unreal recognise;
4. bakes the T-pose into the meshes, shape keys included, and makes it the rest pose, so
   the bind pose is a T-pose too;
5. exports FBX with the target's axis and scale settings, textures embedded.
"""

import json
import sys
import traceback
from pathlib import Path

import bpy


def arguments():
    args = sys.argv[sys.argv.index("--") + 1:]
    if len(args) < 4:
        raise RuntimeError("Expected input.glb output.fbx options.json result.json after --")
    return Path(args[0]), Path(args[1]), json.loads(Path(args[2]).read_text(encoding="utf-8")), Path(args[3])


def clear_scene():
    for obj in list(bpy.data.objects):
        bpy.data.objects.remove(obj, do_unlink=True)


def remove_helper_bones(armature, prefix):
    bpy.context.view_layer.objects.active = armature
    bpy.ops.object.mode_set(mode="EDIT")
    removed = 0
    for bone in list(armature.data.edit_bones):
        if bone.name.startswith(prefix):
            armature.data.edit_bones.remove(bone)
            removed += 1
    bpy.ops.object.mode_set(mode="OBJECT")
    for obj in list(bpy.data.objects):
        if obj.name.startswith(prefix):
            bpy.data.objects.remove(obj, do_unlink=True)
    return removed


def rename_bones(armature, renames):
    """Rename bones; Blender updates the vertex groups of meshes using this armature."""
    bones = armature.data.bones
    applied = {}
    # Move any existing bone that already uses a target name out of the way first.
    for target in set(renames.values()):
        if target in bones and target not in renames:
            bones[target].name = target + "_source"
            applied[target] = target + "_source"
    for source, target in renames.items():
        if source in bones:
            bones[source].name = target
            applied[source] = target
    return applied


def bake_pose_into_rest(armature, meshes):
    """Make the current pose the rest pose without breaking shape keys.

    Blender cannot apply an Armature modifier to a mesh with shape keys, so each key is
    evaluated through the posed armature and written back as absolute coordinates.
    Custom normals are stored relative to faces, so they follow the moved geometry.
    """
    import numpy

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

    for obj in meshes:
        keys = obj.data.shape_keys.key_blocks if obj.data.shape_keys else []
        saved = [(key.value, key.mute) for key in keys]
        pinned = obj.show_only_shape_key
        obj.show_only_shape_key = False
        for key in keys:
            key.value = 0.0
            key.mute = False
        bpy.context.view_layer.update()
        posed_basis = evaluated(obj)
        if len(posed_basis) != len(obj.data.vertices) * 3:
            raise RuntimeError(f"Mesh {obj.name} changes topology when evaluated; cannot bake its pose")
        posed_keys = []
        for index, key in enumerate(keys):
            if index == 0:
                posed_keys.append(posed_basis)
                continue
            key.value = 1.0
            bpy.context.view_layer.update()
            posed_keys.append(evaluated(obj))
            key.value = 0.0
        obj.data.vertices.foreach_set("co", posed_basis)
        for key, coordinates in zip(keys, posed_keys):
            key.data.foreach_set("co", coordinates)
        for key, (value, mute) in zip(keys, saved):
            key.value, key.mute = value, mute
        obj.show_only_shape_key = pinned
        obj.data.update()

    # The meshes now hold the posed shape; make that pose the new rest pose.
    for modifier_owner in meshes:
        for modifier in modifier_owner.modifiers:
            if modifier.type == "ARMATURE":
                modifier.show_viewport = False
    bpy.context.view_layer.objects.active = armature
    armature.select_set(True)
    bpy.ops.object.mode_set(mode="POSE")
    bpy.ops.pose.select_all(action="SELECT")
    bpy.ops.pose.armature_apply(selected=False)
    bpy.ops.object.mode_set(mode="OBJECT")
    for modifier_owner in meshes:
        for modifier in modifier_owner.modifiers:
            if modifier.type == "ARMATURE":
                modifier.show_viewport = True


def main():
    source, output, options, result_path = arguments()
    clear_scene()
    bpy.ops.import_scene.gltf(filepath=str(source))
    armatures = [obj for obj in bpy.data.objects if obj.type == "ARMATURE"]
    if len(armatures) != 1:
        raise RuntimeError(f"Expected one armature in the converted model, found {len(armatures)}")
    armature = armatures[0]
    meshes = [obj for obj in bpy.data.objects if obj.type == "MESH" and obj.find_armature() == armature]

    # The glTF importer adds display-only objects (e.g. an "Icosphere" bone shape); export only
    # the armature and the meshes it deforms.
    for obj in list(bpy.data.objects):
        if obj is not armature and obj not in meshes:
            bpy.data.objects.remove(obj, do_unlink=True)
    removed = remove_helper_bones(armature, options.get("helper_prefix", "__MMD2VRM"))
    renamed = rename_bones(armature, options.get("bone_renames", {}))
    if options.get("bake_rest_pose", True):
        bake_pose_into_rest(armature, meshes)
    armature.name = options.get("armature_name", "Armature")
    armature.data.name = armature.name

    output.parent.mkdir(parents=True, exist_ok=True)
    export = options["fbx"]
    bpy.ops.export_scene.fbx(
        filepath=str(output), use_selection=False, object_types={"ARMATURE", "MESH"},
        add_leaf_bones=False, bake_anim=False, path_mode="COPY", embed_textures=True,
        mesh_smooth_type="OFF", use_tspace=False,
        axis_forward=export.get("axis_forward", "-Z"), axis_up=export.get("axis_up", "Y"),
        global_scale=export.get("global_scale", 1.0), apply_unit_scale=export.get("apply_unit_scale", True),
        apply_scale_options=export.get("apply_scale_options", "FBX_SCALE_ALL"),
        bake_space_transform=export.get("bake_space_transform", False),
        primary_bone_axis=export.get("primary_bone_axis", "Y"),
        secondary_bone_axis=export.get("secondary_bone_axis", "X"),
    )
    result = {
        "bones": len(armature.data.bones), "meshes": len(meshes),
        "shape_keys": sum(len(m.data.shape_keys.key_blocks) - 1 for m in meshes if m.data.shape_keys),
        "mesh_names": [m.name for m in meshes], "removed_helper_bones": removed, "renamed": renamed,
        "images": len([i for i in bpy.data.images if i.size[0] > 0]),
    }
    result_path.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")


try:
    main()
except Exception:
    traceback.print_exc()
    raise
