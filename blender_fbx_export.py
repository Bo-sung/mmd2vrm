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
5. rebuilds the materials as Principled BSDF (the FBX exporter ignores the unlit
   node setup) and writes the textures beside the FBX;
6. exports FBX with the target's axis and scale settings.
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


def write_textures(folder):
    """Write packed images to files beside the FBX, which references them by relative path.

    Images from the glTF importer are packed and have no file path. Embedding them
    does not help: Unity ignores textures embedded in an FBX until someone presses
    "Extract Textures", so the materials arrive untextured. External files are found
    by both Unity and Unreal on import.
    """
    folder.mkdir(parents=True, exist_ok=True)
    extensions = {"PNG": ".png", "JPEG": ".jpg", "BMP": ".bmp", "TARGA": ".tga", "WEBP": ".webp"}
    used = set()
    for index, image in enumerate(bpy.data.images):
        if image.packed_file is None or image.size[0] == 0:
            continue
        stem = "".join(c if c.isascii() and (c.isalnum() or c in "-_") else "_" for c in image.name).strip("_")
        name = (stem or f"texture_{index}") + extensions.get(image.file_format, ".png")
        if name.lower() in used:
            name = f"{index}_{name}"
        used.add(name.lower())
        path = folder / name
        path.write_bytes(image.packed_file.data)
        image.filepath = str(path)


def principled_materials(meshes, specs):
    """Rebuild each material as a plain Principled BSDF the FBX exporter can read.

    The FBX exporter only understands Principled BSDF node trees. The converted VRM
    marks MMD materials unlit (KHR_materials_unlit), which Blender's glTF importer
    builds from emission and light-path nodes, so the exporter would write the
    materials without their textures. ``specs`` comes from the VRM JSON: base colour
    image, colour factor, alpha mode, and double-sidedness per material name.
    """
    materials = {slot.material for obj in meshes for slot in obj.material_slots if slot.material}
    textured = 0
    for material in materials:
        spec = specs.get(material.name) or specs.get(material.name.rsplit(".", 1)[0])
        if spec is None:
            continue
        material.use_nodes = True
        tree = material.node_tree
        tree.nodes.clear()
        output = tree.nodes.new("ShaderNodeOutputMaterial")
        shader = tree.nodes.new("ShaderNodeBsdfPrincipled")
        tree.links.new(shader.outputs["BSDF"], output.inputs["Surface"])
        factor = spec.get("factor") or [1.0, 1.0, 1.0, 1.0]
        shader.inputs["Base Color"].default_value = factor
        shader.inputs["Metallic"].default_value = 0.0
        shader.inputs["Roughness"].default_value = 1.0
        shader.inputs["Alpha"].default_value = factor[3]
        image = bpy.data.images.get(spec["image"]) if spec.get("image") else None
        alpha_mode = spec.get("alphaMode", "OPAQUE")
        if image is not None:
            texture = tree.nodes.new("ShaderNodeTexImage")
            texture.image = image
            tree.links.new(texture.outputs["Color"], shader.inputs["Base Color"])
            if alpha_mode != "OPAQUE":
                tree.links.new(texture.outputs["Alpha"], shader.inputs["Alpha"])
            textured += 1
        material.use_backface_culling = not spec.get("doubleSided", False)
        if hasattr(material, "surface_render_method"):
            material.surface_render_method = "BLENDED" if alpha_mode == "BLEND" else "DITHERED"
        if hasattr(material, "blend_method"):
            material.blend_method = {"BLEND": "BLEND", "MASK": "CLIP"}.get(alpha_mode, "OPAQUE")
    return textured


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
    textured = principled_materials(meshes, options.get("materials", {}))
    write_textures(Path(options.get("texture_folder") or output.with_suffix(".textures")))
    bpy.ops.export_scene.fbx(
        filepath=str(output), use_selection=False, object_types={"ARMATURE", "MESH"},
        add_leaf_bones=False, bake_anim=False, path_mode="RELATIVE", embed_textures=False,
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
        "textured_materials": textured,
        "texture_files": len({node.image.name for obj in meshes for slot in obj.material_slots
                                if slot.material and slot.material.use_nodes
                                for node in slot.material.node_tree.nodes
                                if node.type == "TEX_IMAGE" and node.image}),
    }
    result_path.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")


try:
    main()
except Exception:
    traceback.print_exc()
    raise
