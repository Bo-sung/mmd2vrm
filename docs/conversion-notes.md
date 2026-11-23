# Conversion notes

## What the converter guarantees

- A valid GLB 2.0 container is produced from Blender's GLB output.
- `VRMC_vrm` has the configured VRM 1.0 model metadata and explicit humanoid
  node references.
- Required humanoid bones are checked before writing the output.
- Optional SpringBone records reference nodes by exact exported node name.
- The input GLB binary chunk is preserved byte-for-byte while its JSON chunk is
  updated.

## What still needs model-specific work

- **Rig and rest pose:** MMD IK, append/local-axes bones, deform flags, and
  source bind pose do not map directly to a VRM humanoid. Inspect imported
  models in Blender and validate poses in a VRM viewer. This converter does
  not bake MMD pose-space behavior into a new rest pose.
- **Morphs:** shape keys are exported as glTF morph targets, but this version
  does not generate VRM expression presets. PMX group, flip, bone, UV, and
  material morphs need separate conversion logic.
- **Materials:** the optional MToon block only adds baseline settings. It does
  not translate PMX toon ramps, sphere maps, or every MMD material flag.
- **Physics:** SpringBone chains and collider groups are user-authored in the
  config. PMX rigid bodies/joints and their collision masks are not converted.
- **Licensing:** metadata is copied from the user config. The project does not
  fetch source pages or infer whether conversion or redistribution is allowed.

## SpringBone config shape

Spring chain nodes and collider nodes use exact names in the exported GLB.
`joint_settings` is positional and can be shorter than `joints`; omitted joint
settings use runtime defaults.

```json
{
  "spring_bone": {
    "colliders": [
      {"name": "body", "node": "下半身", "shape": {"sphere": {"offset": [0, 0, 0], "radius": 0.12}}}
    ],
    "collider_groups": [
      {"name": "body_collision", "colliders": ["body"]}
    ],
    "springs": [
      {
        "name": "hair_left",
        "joints": ["左髪1", "左髪2", "左髪3"],
        "collider_groups": ["body_collision"],
        "joint_settings": [
          {"stiffness": 1.0, "dragForce": 0.4, "gravityPower": 0.0, "gravityDir": [0, -1, 0], "hitRadius": 0.02}
        ]
      }
    ]
  }
}
```

Spring parameters are not inferred from PMX rigid-body values. Tune them in the
target runtime and verify that chain nodes are a parent/descendant sequence as
required by the VRM SpringBone specification.
