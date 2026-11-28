# MMD2VRM

**English** | [한국어](README.ko.md)

Converts MikuMikuDance models (PMX/PMD) to VRM 1.0 avatars, and optionally to FBX
for Unity and Unreal Engine. It works as a CLI,
a Python library, and a Windows desktop app (Unity + UniVRM) for reviewing and
fixing a conversion.

The converter is meant to work on any MMD model without per-model code. Rig,
morph, physics, and material decisions come from the model's own data: skin
weights, PMX bone links, morph geometry, and texture alpha. Bone or material
names decide nothing on their own. Model-specific choices go in a per-model
JSON config, never in the code.

- [Quick start](#quick-start)
- [Requirements](#requirements)
- [CLI reference](#cli-reference)
- [FBX export (Unity, Unreal)](#fbx-export-unity-unreal)
- [Config reference](#config-reference)
- [Report reference](#report-reference)
- [What the converter does](#what-the-converter-does)
- [Windows desktop app](#windows-desktop-app)
- [Python API](#python-api)
- [Code map and extension guide](#code-map-and-extension-guide)
- [Testing changes](#testing-changes)
- [For LLM agents](#for-llm-agents)
- [Troubleshooting](#troubleshooting)
- [Licensing of source models](#licensing-of-source-models)
- [License](#license)

## Quick start

```powershell
python -m pip install -e .            # installs the mmd2vrm command and Pillow

# 1. Inspect the model and write a config draft beside it
mmd2vrm inspect .\Model.pmx --output .\Model.inventory.json --draft-output .\Model.config.json

# 2. Edit Model.config.json: fill vrm.meta.authors and check vrm.meta's licence fields

# 3. Convert
mmd2vrm convert .\Model.pmx .\Model.vrm --config .\Model.config.json

# 4. Read the WARNING lines and Model.report.json ("warnings")
```

The draft maps the humanoid bones automatically. Conversion refuses to run
until `vrm.meta.authors` holds at least one name. The converter cannot know
who made a model, so it never fills this in.

## Requirements

| Component | Version | Notes |
|---|---|---|
| Python | 3.10+ | With **Pillow** (`pip install Pillow`, or `pip install -e .`). Without Pillow the conversion still finishes, but material alpha is not checked and the report says `alpha_skipped`. |
| Blender | 5.2 | Default path `C:\Program Files\Blender Foundation\Blender 5.2\blender.exe`; override with `--blender`. Runs headless (`--background --factory-startup`). |
| MMD Tools | Blender extension | Installed for the same Blender user (`%APPDATA%\Blender Foundation\Blender\5.2\extensions\...\mmd_tools`), or point `--mmd-tools-path` at the addon folder. |
| Unity | 6000.6.8f1 | Only for rebuilding the desktop app. UniVRM 0.131.4 is resolved by Package Manager. |

No network connection or LLM is needed to convert a model.

### Dependencies

What each part needs, and where it comes from. Nothing below is vendored into
this repository.

**Python (CLI, library, and the desktop app's bundled scripts)** — declared in
`pyproject.toml`:

| Package | Version | Required | Used for |
|---|---|---|---|
| Pillow | ≥ 10 | Recommended | Texture alpha classification (`vrm_injector.material_uv_alpha`). Missing → `alpha_skipped` warning, conversion continues |
| setuptools | ≥ 68 | Install only | Build backend for `pip install -e .` |
| tkinter | Python standard library | Optional | Only for the legacy `mmd2vrm_gui.py` |

Everything else is the standard library (`json`, `struct`, `subprocess`,
`hashlib`, `concurrent.futures`, …).

**Blender side** — scripts run inside Blender's own Python and use only what
Blender ships, plus MMD Tools:

| Module | Source | Used by | Used for |
|---|---|---|---|
| `bpy`, `mathutils`, `addon_utils` | Blender 5.2 | `blender_import_export.py`, `blender_preserve.py`, `blender_fbx_export.py` | Scene, armature, mesh, and shape-key work |
| `numpy` | Bundled with Blender | `blender_fbx_export.py` | Bulk vertex reads/writes while baking the T-pose |
| MMD Tools (`mmd_tools`) | Blender extension, installed separately | `blender_import_export.py`, `blender_preserve.py` | PMX/PMD import, PMX re-read for physics and morphs |
| glTF 2.0 importer/exporter (`io_scene_gltf2`) | Built into Blender | Blender stage, FBX export | Intermediate GLB export; VRM re-import for FBX |
| FBX exporter (`io_scene_fbx`) | Built into Blender | `blender_fbx_export.py` | FBX output (only with `fbx` / `convert --fbx`) |

**Desktop app (Unity project `UnityTool/`)** — from `Packages/manifest.json`,
versions as resolved in `packages-lock.json`:

| Package | Version | Used for |
|---|---|---|
| `com.vrmc.vrm` (UniVRM VRM10) | 0.131.4 (git tag) | Loading the converted VRM in the preview |
| `com.vrmc.gltf` (UniGLTF) | 0.131.4 (git tag) | glTF loading under UniVRM |
| `com.unity.nuget.newtonsoft-json` | 3.2.1 | Reading reports, inventories, and configs |
| `com.unity.mathematics` | 1.4.0 | UniVRM dependency |
| `com.unity.timeline` | 6.6.0 | UniVRM dependency |
| `com.unity.test-framework` | 1.8.0 | Editor tests (not used at run time) |
| Built-in modules: animation, imgui, imageconversion | 1.0.0 | Humanoid pose tests, the IMGUI window, texture loading |

The UniVRM packages are fetched from GitHub, so the first Unity import needs
network access. The built app needs Python, Blender, and MMD Tools on the
machine that runs it. It ships only the Python scripts, not the programs.

**FBX output in other engines** — for the generated `Editor/MMD2VRMFbxImporter.cs`,
no extra Unity packages; it has been tested only on Unity 6000.6. Unreal needs no plug-in
(not yet tested, see [FBX export](#fbx-export-unity-unreal)).

## CLI reference

`python mmd2vrm.py <command> ...` and the installed `mmd2vrm` command are the same.
All commands accept these options:

| Option | Meaning |
|---|---|
| `--blender PATH` | Blender executable |
| `--mmd-tools-path DIR` | Unpacked MMD Tools addon folder (the folder with `__init__.py`) |
| `--json` | Print the result object as JSON to stdout |

Progress, warnings, and Blender output go to stderr; `--json` output goes to
stdout. Exit codes: **0** success, **2** error (the message starts with
`[mmd2vrm] ERROR:`).

### `inspect` — list bones, morphs, and materials

```powershell
mmd2vrm inspect MODEL.pmx --output MODEL.inventory.json [--draft-output MODEL.config.json]
```

Imports the model in Blender and writes an inventory JSON:

- `armatures[].bone_details[]`: `name`, `parent`, `weight` (the summed skin weight; 0 means the bone deforms nothing), and `head`/`tail` positions in glTF model space (the desktop app draws the skeleton from these before any conversion)
- `morphs[]`: shape key names
- `materials[]`: names and MMD material settings

`--draft-output` also writes a config draft. It refuses to overwrite an
existing file. Names in the inventory are the exact Blender/MMD Tools names;
use them as they are in the config.

### `draft` — config draft from an inventory (no Blender)

```powershell
mmd2vrm draft MODEL.inventory.json --output MODEL.config.json [--source MODEL.pmx]
```

Runs the same automatic mapping as `inspect --draft-output`, reading an inventory
that already exists. **This command overwrites `--output`.** The desktop app uses
it for **자동 매핑으로 다시 채우기**.

### `convert` — build the VRM

```powershell
mmd2vrm convert MODEL.pmx OUT.vrm --config MODEL.config.json
```

Writes `OUT.vrm` and `OUT.report.json`, and prints one
`[mmd2vrm] WARNING [code] ...` line per report warning.

**Fast re-conversion.** The Blender stage (10–40 s) is cached per source model
in `%LOCALAPPDATA%\mmd2vrm\cache`. It is reused only when all of these are
unchanged: the source file, `import`, `rig`, `vrm.bake_bone_morphs`,
`vrm.preserve_all_morphs` (and `vrm.expressions` while that is `false`), the
Blender and MMD Tools paths, and the Blender-stage scripts. Everything else
runs in the VRM stage, including the bone mapping, metadata, material
overrides, T-pose, and springs, so such edits convert in about a second.
`--no-cache` forces a fresh Blender run, for example after editing the model's
textures in place. The report's `blender_stage` says whether the cache was
used.

### `fbx` — export a converted VRM as FBX

```powershell
mmd2vrm fbx MODEL.vrm --target unity|unreal [--output OUT.fbx]
mmd2vrm convert MODEL.pmx OUT.vrm --config MODEL.config.json --fbx unity unreal   # both in one go
```

Writes `MODEL.<target>.fbx`, `MODEL.<target>.sidecar.json`, and the texture
folder `MODEL.textures/` beside the VRM. The Unity and Unreal exports share the
texture folder. For `unity` it also writes `Editor/MMD2VRMFbxImporter.cs`. A
`convert --fbx` run lists the files under the report's `fbx` key. See
[FBX export](#fbx-export-unity-unreal).

### `batch` — convert a whole folder and check every result

```powershell
mmd2vrm batch ROOT_FOLDER --output OUT_FOLDER [--jobs 3]
```

For every PMX/PMD under `ROOT_FOLDER`, `batch` runs inspect, then the automatic
draft, then convert. It applies **no per-model tuning**; the only change to each
draft is a placeholder author. Then it measures each VRM. A model whose draft
cannot map the required bones (a weapon or prop, for example) is reported as
`skipped`.

`OUT_FOLDER/<model path with __ separators>/` holds `inventory.json`,
`config.json`, `model.vrm`, `model.report.json`, and `blender.log`.
`OUT_FOLDER/summary.json` and `summary.md` hold one row per model:

| Column | Meaning |
|---|---|
| `status` | `ok`, `skipped`, or `failed` (with error) |
| `head_height_m` | Head height above the feet; a large scale error shows here |
| `arm_drop_deg` | Upper-arm angle below horizontal from the nodes; should be 0 (T-pose) |
| `skinned_hand_drop_deg` | The same angle measured on a skinned hand vertex, i.e. the mesh as it renders; should be within about ±2° |
| `humanoid_bones` | Mapped humanoid bones |
| `missing_essential_presets` | Missing lip-sync or blink presets |
| `springs`, `short_springs`, `springs_without_colliders` | Physics summary |
| `blend_materials` | Materials left in BLEND mode |
| `warnings` | Report warning codes |

Use `batch` as the regression test for converter changes (see
[Testing changes](#testing-changes)).

## FBX export (Unity, Unreal)

The FBX is built from the finished VRM, so it inherits everything the VRM stage
does: the T-pose, grounding, the bone-hierarchy fixes, and baked bone morphs.

**What the FBX carries:** the mesh, the skin and full skeleton, every shape key
(blend shapes in Unity, morph targets in Unreal), and one material per VRM
material with its base-colour texture. In addition:

- **Textures are external files** in `MODEL.textures/`, referenced from the FBX
  by relative path. Keep the folder next to the FBX. Embedding does not work for
  Unity: it ignores textures embedded in an FBX until you press **Extract
  Textures**, so the materials came out untextured.
- **Materials are rebuilt as plain PBR** (Principled BSDF: base-colour texture,
  roughness 1, metallic 0). The VRM marks MMD materials unlit, and Blender's FBX
  exporter writes only Principled BSDF materials. Without this, the FBX had the
  material names but no textures. FBX has no unlit or toon shading, so the
  engine's default lit shader is used.
- **Bind pose = T-pose.** The VRM T-pose is baked into the meshes and the
  skeleton's rest pose. Shape keys are kept exactly: their displacement lengths
  match the VRM to within 0.1%.
- **Standard humanoid bone names**, Mixamo style without the `mixamorig:`
  prefix: `Hips`, `Spine`, `Spine1` (chest), `Spine2` (upper chest), `Neck`,
  `Head`, `LeftShoulder`, `LeftArm`, `LeftForeArm`, `LeftHand`, `LeftUpLeg`,
  `LeftLeg`, `LeftFoot`, `LeftToeBase`, `LeftHandThumb1–3`, `LeftHandIndex1–3`,
  …, `LeftHandPinky1–3`, `LeftEye`, and the `Right…` counterparts. Unity and
  Unreal's IK Rig both recognise these names. Other bones (hair, skirt, twist
  bones) keep their MMD names.

**What FBX cannot carry** goes into `<name>.<target>.sidecar.json`, using the
FBX's own bone, mesh, and blend-shape names: the humanoid map (VRM names and
Unity names), expression presets with their blend-shape weights and
material-colour/UV binds, springs and colliders, material alpha modes and
colour factors (`materials`, and `unityMaterials` for the Unity importer),
`lookAt`, and the licence metadata.

| Target | Settings | Status |
|---|---|---|
| `unity` | Y-up, axis conversion baked, metres | Checked in Unity 6000.6 on Sextans, WatsonAmelia, and Aemeath (987 bones): valid Humanoid avatar, correct arm/finger/eye mapping, all blend shapes, T-pose, mesh without root rotation. On OuroKronii: textures on all 27 materials, and alpha modes match the VRM (MASK → Cutout, BLEND → Fade) |
| `unreal` | Armature exported as the `root` bone, "FBX All" scaling to avoid the ×100 root-bone scale | Built from the known Blender-to-Unreal settings; **not yet imported into Unreal**. Import as a Skeletal Mesh with Import Morph Targets on, and check the scale |

**Unity.** Copy the output folder (FBX, sidecar, `MODEL.textures/`, and
`Editor/`) into your project's `Assets`. `Editor/MMD2VRMFbxImporter.cs` reads
the sidecar and sets the model up as a Humanoid with the converter's exact
mapping. It does not rely on Unity's automatic mapping, which picks the MMD
twist bone `腕捩` as the upper arm. It also turns on blend-shape import and
axis-conversion baking. FBX has no alpha mode, so Unity imports every material
as opaque; the script switches the VRM's MASK materials to Cutout and BLEND
materials to Fade, for the Built-in Standard shader and URP Lit. One copy of the
script per project is enough.

### Expressions in FBX

FBX can hold only blend shapes, which move vertices. Everything else from the
VRM expressions goes into the sidecar:

| MMD morph | In the VRM | In the FBX |
|---|---|---|
| Vertex morph (`まばたき`, `あ`, …) | Morph target | **Blend shape** with the MMD name |
| Bone morph | Baked into a shape key | **Blend shape** (as vertex motion, not bones) |
| Group morph | Expression mixing several morphs | Sidecar only: which blend shapes, at what weight |
| Material morph (colour, alpha) | `materialColorBinds` | Sidecar only: material name and target colour |
| UV morph (whole material) | `textureTransformBinds` | Sidecar only: material name, scale, offset |
| Flip, impulse, and others | Not converted | — |

The VRM preset names (`blink`, `aa`, `happy`, …) live in the sidecar too:

```json
"blink":   { "blendShapes": [ { "mesh": "Model_mesh", "blendShape": "まばたき", "weight": 1.0 } ] },
"時計消し": { "materialColors": [ { "material": "Metal", "type": "color", "targetValue": [1, 1, 1, 0] } ] }
```

Blend shapes work in Unity (`SkinnedMeshRenderer`) and Unreal (morph targets)
right after import. Preset names, group morphs, and material or UV expressions
need code that reads the sidecar. The Unity importer does not set them up yet.

**Unreal.** Import the FBX with `MODEL.textures/` beside it; Unreal finds the
textures through the relative paths. Set translucent materials by hand from the
sidecar's `materials` (not yet automated).

**Mixamo** is not a target yet. Uploads need a smaller, humanoid-only skeleton
and textures under the size limit.

## Config reference

A config is JSON; `config.example.json` is a starting point. Keep per-model
configs beside their model as `Model.config.json`, which is where the app looks
for them. They describe third-party models, so the repository does not contain
any (`models/` is git-ignored for local use). Every key except `vrm.meta` and
`vrm.human_bones` is optional.

```jsonc
{
  "import": { "scale": 0.08 },                  // passed to MMD Tools' import operator
  "rig": { "hierarchy_fixes": [ { "child": "上半身", "parent": "下半身" } ] },
  "vrm": {
    "meta": { "name": "...", "authors": ["..."], "licenseUrl": "..." },
    "human_bones": { "hips": "下半身", "spine": "上半身", "...": "..." },
    "unlit_materials": true
  },
  "material_alpha_overrides": { "Face": "OPAQUE", "Lashes": { "mode": "MASK", "cutoff": 0.4 } }
}
```

### `import`

These keys go to `bpy.ops.mmd_tools.import_model`. Keys the installed MMD Tools
does not know are dropped quietly. Common keys:

| Key | Draft value | Notes |
|---|---|---|
| `scale` | `0.08` | One MMD unit is about 8 cm; models come out 1.2–1.6 m tall |
| `fix_bone_order` | `true` | |
| `import_adduv2_as_vertex_colors` | `false` | |

### `rig.hierarchy_fixes`

`[{ "child": BONE, "parent": BONE }]` reparents bones before export and keeps
their rest positions. MMD rigs usually keep `上半身` (upper body) and `下半身`
(lower body) as siblings. VRM needs `hips` to be an ancestor of `spine`, so the
draft adds `上半身 → 下半身` when both bones share a parent.

### `rig.attach_to_append_followers`

Default `true`. MMD leg rigs drive an unweighted IK chain (`足`, `ひざ`, `足首`)
and let the weighted D bones (`足D`, `ひざD`, `足首D`) copy its rotation through
PMX append (付与). Some models hang weighted bones off the IK chain itself:
individual toe bones under `足首`, or holster and hip-cloth bones under `足`.
VRM has no append relation and moves only the mapped D bones, so those parts
would stay behind when a leg moves. The Blender stage moves such children onto
the bone that copies their parent. It does this only when that bone copies the
full rotation (influence 1, no location) and sits at the same rest position, on
an equivalent parent chain. The report lists every move under `reparented_bones`.
Set the key to `false` to keep the source hierarchy.

### `vrm.meta`

These are the VRM 1.0 meta fields. `name`, `authors` (a non-empty list of
non-empty strings), and `licenseUrl` are required. Allowed values:

| Field | Values |
|---|---|
| `avatarPermission` | `onlyAuthor`, `onlySeparatelyLicensedPerson`, `everyone` |
| `commercialUsage` | `personalNonProfit`, `personalProfit`, `corporation` |
| `creditNotation` | `required`, `unnecessary` |
| `modification` | `prohibited`, `allowModification`, `allowModificationRedistribution` |

The other allowed fields are `version`, `copyrightInformation`,
`contactInformation`, `references`, `thirdPartyLicenses`, `thumbnailImage`,
`allowExcessivelyViolentUsage`, `allowExcessivelySexualUsage`,
`allowPoliticalOrReligiousUsage`, `allowAntisocialOrHateUsage`,
`allowRedistribution`, `otherLicenseUrl`, `extensions`, and `extras`.
Unknown fields are rejected. Copy the terms from the source model's readme.
The converter does not infer permissions.

### `vrm.human_bones`

This maps VRM 1.0 humanoid bone names (`hips`, `leftUpperArm`,
`leftThumbMetacarpal`, ...) to exported bone names. Required bones: `hips`,
`spine`, `head`, and upper arm, lower arm, hand, upper leg, lower leg, and foot
on both sides. Parent-to-child order is validated, including the torso and
finger chains.

Thumbs in VRM 1.0 are `Metacarpal → Proximal → Distal`. MMD's `親指０/１/２`
map in that order. A rig without `親指０` starts its thumb at `Proximal`.

> **MMD leg pitfall.** Many rigs have an unweighted IK leg chain (`足/ひざ/足首`)
> next to a weighted `D` chain (`足D/ひざD/足首D`). The `D` bones are siblings
> of the IK bones, not their children. Mapping the IK bones gives legs that
> rotate without moving the mesh. The draft picks the chain with the most skin
> weight. The report's `humanoid_no_deform` warning and the app's mapping tab
> catch this mistake.

### Other `vrm` keys

| Key | Default | Effect |
|---|---|---|
| `unlit_materials` | `false` (draft: `true`) | Adds `KHR_materials_unlit` to every material |
| `mtoon` | off | `{ "enabled": true, "shading_toony_factor": 0.9, "outline_width_mode": "none", "outline_width_factor": 0 }` adds baseline MToon. Ignored when `unlit_materials` is on |
| `normalize_t_pose` | `true` | Rotates arms, hands, fingers, and feet into the VRM T-pose and grounds the soles at Y = 0 |
| `preserve_all_morphs` | `true` | Keeps every morph as a VRM expression and maps presets automatically. `false` keeps only `vrm.expressions` |
| `bake_bone_morphs` | `true` | Bakes PMX bone morphs into shape keys |
| `auto_spring_bones` | `true` | Builds springs and colliders from PMX rigid bodies (ignored if `spring_bone.springs` is given) |
| `expressions` | `{}` | Explicit expressions; these take priority over automatic ones |
| `spring_bone` | `{}` | Explicit springs; these replace the automatic ones |

`vrm.expressions` format. `node` is the mesh node name and `morph` is the shape
key name, both taken from the inventory:

```json
{ "preset": { "happy": [ { "node": "Model_mesh", "morph": "笑い", "weight": 1.0 } ] },
  "custom": { "wink smile": [ { "node": "Model_mesh", "morph": "ウィンク", "weight": 1.0 } ] } }
```

Preset names: `happy angry sad relaxed surprised aa ih ou ee oh blink blinkLeft
blinkRight lookUp lookDown lookLeft lookRight neutral`.

`vrm.spring_bone` format. Joint names must form a parent-to-descendant path, and
`joint_settings` may be shorter than `joints`:

```json
{ "colliders": [ { "name": "body", "node": "下半身", "shape": { "sphere": { "offset": [0, 0, 0], "radius": 0.12 } } } ],
  "collider_groups": [ { "name": "body_collision", "colliders": ["body"] } ],
  "springs": [ { "name": "hair_left", "joints": ["左髪1", "左髪2", "左髪3"], "collider_groups": ["body_collision"],
                 "joint_settings": [ { "stiffness": 1.0, "dragForce": 0.4, "gravityPower": 0.0,
                                       "gravityDir": [0, -1, 0], "hitRadius": 0.02 } ] } ] }
```

### `material_alpha_overrides`

`{ MATERIAL_NAME: "OPAQUE" | "MASK" | "BLEND" | { "mode": "MASK", "cutoff": 0.5 } }`.
An override always wins over the automatic choice. Use it for artistic choices,
such as forcing a soft blush overlay to OPAQUE to avoid sorting artefacts. The
automatic choice already handles shared atlases (see below).

### `draft_review`

Drafts carry `draft_review` with `missing_required_bones` and notes. It is
informational. While it is present, the backend checks the required bones
before it starts Blender, so a gap fails fast; they are required later in any
case. You can delete the section once the config has been reviewed.

## Report reference

`OUT.report.json` keys:

| Key | Meaning |
|---|---|
| `warnings` | `[{ code, message, items }]`, the things to act on (table below) |
| `blender_stage` | `cached` (the Blender stage was reused), `seconds`, `vrm_stage_seconds` |
| `fbx` | With `convert --fbx`: one entry per target with `fbx`, `sidecar`, `textures` (folder), `unity_importer`, `bones`, `shape_keys`, `images` (texture files written) |
| `humanoid_bones` | Mapped VRM bones |
| `humanoid_bones_without_deformation` | Mapped bones whose segment moves no vertex |
| `t_pose_adjustments_deg` | Degrees each bone was rotated to reach the T-pose |
| `ground_shift_m` | Vertical shift applied so the soles touch Y = 0 |
| `reparented_bones` | Weighted bones moved from an IK-chain bone onto the D bone that copies it (`bone`, `from`, `to`); see [`rig.attach_to_append_followers`](#rigattach_to_append_followers) |
| `look_at`, `first_person_annotations` | Eye control and first-person setup |
| `preset_expressions`, `missing_essential_presets` | Mapped presets; missing lip-sync or blink presets |
| `expression_count`, `custom_expression_count`, `morph_target_count` | Morph counts |
| `material_morph_expressions`, `uv_morph_expressions` | Expressions built from material and UV morphs |
| `source_morph_types`, `converted_source_morph_types`, `unsupported_source_morph_types` | PMX morph types (0 group, 1 vertex, 2 bone, 3 UV, 8 material, ...), what was converted, and what was left out |
| `partial_or_unsupported_group_morphs` | Group morphs that could be represented only in part |
| `spring_count`, `spring_collider_count`, `source_physics` | Physics, including `skipped_non_deforming_physics_bones` and `stiffness_range` |
| `missing_source_textures` | Texture files the PMX names but the folder lacks, with the materials that use them |
| `material_alpha` | Per material: `mode`, `source` (`override`, `uv_area`, `whole_texture`, `material_morph`, `no_texture`), and `opaque`/`clear` pixel shares |

### Warning codes and what to do

| Code | Meaning | Action |
|---|---|---|
| `alpha_skipped` | Pillow is missing | `python -m pip install Pillow`, then convert again |
| `humanoid_no_deform` | A mapped bone moves no vertices | Remap it to the weighted bone, usually the `D` bone for MMD legs. Check `bone_details[].weight` in the inventory |
| `missing_textures` | The source folder lacks a referenced texture | Not a converter problem. Supply the file or accept the untextured material |
| `unsupported_morphs` | Some morphs could not be converted | Usually UV morphs that move only part of a material. They are left out |
| `partial_morphs` | Morphs converted in part | Group morphs with unconvertible parts, or material morphs with specular/edge/texture offsets VRM cannot express |
| `material_morph_unresolved` | A material morph names a material missing from the export | Check for material name collisions |
| `missing_presets` | No morph matched a lip-sync or blink preset | Add the binding in `vrm.expressions.preset` using a morph name from the inventory |

## What the converter does

The conversion has three stages:

1. **Blender stage** (`blender_import_export.py`, run by Blender)
   1. Import the model through MMD Tools.
   2. Apply `rig.hierarchy_fixes`, then move weighted children of IK-chain bones onto their append followers (`attach_to_append_followers`).
   3. Bake bone morphs into shape keys.
   4. Convert MMD materials to Principled BSDF.
   5. Export an intermediate GLB.
   6. Read the PMX again (`blender_preserve.py`) and write to `intermediate.mmd-data.json`: the physics graph (rigid bodies, joints, tail links, colliders), group/material/UV morphs, morph sides, and missing textures. None of this depends on the bone mapping.
2. **VRM stage** (`vrm_injector.py`, plain Python): build the humanoid, springs (`build_auto_springs`, using the current mapping), expressions, and materials. It rewrites the GLB's JSON chunk and keeps the binary chunk byte for byte. Stage 1's output is cached (see [`convert`](#convert--build-the-vrm)).
3. **Report**: write `OUT.report.json` beside the VRM.

What the VRM stage decides, and from what data:

| Area | Behaviour | Based on |
|---|---|---|
| T-pose | MMD models are authored in an A-pose. VRM 1.0 requires the rest pose to *look* like a T-pose: arms and fingers along ±X, thumbs at 45° toward +Z, toes toward +Z, soles at Y = 0. Only node rotations change; inverse bind matrices stay, so the skinned mesh follows. | Bone positions |
| Torso mapping (draft) | chest and upperChest come from the bones between spine and neck, because rigs number these bones differently (`上半身2`, `上半身3→2`, `上半身2→1`). | Bone hierarchy |
| Limb, finger, eye, and toe mapping (draft) | Among the name candidates, the chain with the most skin weight wins. Bones that deform nothing are not mapped. | Skin weights |
| Winks | `blinkLeft`/`blinkRight` take the wink morph whose displacement lies on that side. Some authors name winks the other way round, so the name is not used. | Morph geometry |
| Presets | Common MMD/English/Chinese names (`あ い う え お まばたき 笑い 怒り 困る びっくり ...`), plus `X左`+`X右` pairs combined when only split versions exist. | Morph names (aliases) |
| Bone morphs | Each one is posed, the deformed mesh is evaluated, and the difference is stored as a shape key. | Armature evaluation |
| Material morphs | Diffuse/alpha offsets become `materialColorBinds`. A morph that fades an OPAQUE material switches it to MASK or BLEND. | PMX morph data |
| UV morphs | Converted to `textureTransformBinds` only when they shift every vertex of a material by the same amount. | PMX morph data |
| Springs | Dynamic rigid bodies become chains. At a branch the chain follows the PMX tail link. Bones with no skin weight below them are skipped. Stiffness comes from the joint's rotation limits, gravity from body damping. Colliders come from bone-following bodies allowed by both collision masks. | PMX physics |
| Alpha mode | Per material, from the texels inside its UV triangles: ≥99% opaque (or no clear pixels) → OPAQUE; ≤3% soft pixels → MASK; otherwise BLEND. | Texture alpha |
| lookAt / firstPerson | Bone lookAt when both eyes are mapped; `auto` first-person annotations for skinned meshes. | Mapping |

Known limits: MMD IK and append (付与) transforms are not converted as such.
VRM animates the mapped D bones directly, and weighted bones that hang off the
IK chain are moved onto the D bones (see
[`rig.attach_to_append_followers`](#rigattach_to_append_followers)). SDEF,
sphere and toon textures, partial-material UV morphs, and flip/impulse morphs
are not converted. Spring behaviour is an approximation of MMD's rigid-body
simulation.

## Windows desktop app

`UnityTool/Build/Windows/MMD2VRM.exe` (keep the whole `Windows` folder together).
The app bundles the CLI scripts in `MMD2VRM_Data/StreamingAssets/CLI` and runs
them with the configured Python and Blender. Rebuild it after changing any
Python file (see below).

The window has three columns: **model list | work panel | preview**.

**Model list (left)**

- Click **폴더** and pick the folder that holds your models. Every PMX/PMD below it is listed under its top folder.
- A coloured dot shows each model's state: grey = not inspected, blue = inspected, green = converted, yellow = converted with warnings.
- Folders whose name starts with `_` (such as `_vrm_batch`) and folders named `zips` are skipped.
- Clicking a model fills in its PMX, the `Model.config.json` beside it, and the output path. It also opens the model's VRM if one exists.
- You can drag a PMX/PMD, VRM, config JSON, or folder from Explorer onto the window.
- **◀** folds the list away.

**Work panel (middle)** has four tabs:

| Tab | Purpose |
|---|---|
| **작업** (Work) | Five numbered steps: ① source model; ② **모델 조사** (inspect; creates a draft if there is none); ③ settings (authors, mapping status, main switches, load/save/example); ④ **VRM 변환** (convert), with the output path, the **빠른 재변환** (fast re-conversion) switch, and **FBX도 함께** (also export FBX: none / Unity / Unreal / both); ⑤ result summary, warnings, timing, FBX files, and shortcuts. Each step is marked 대기 (waiting), 진행할 차례 (next), 완료 (done), or 확인 필요 (check). **환경 설정** at the bottom checks Python, Pillow, and Blender, and opens by itself when something is missing |
| **본 매핑** (Bone mapping) | Humanoid bones in folding groups (torso, eyes, arms, legs, fingers), each with a mapped/total count. Each row has the bone name, a status dot (green: fine; yellow: moves no vertices; red: missing or required), and **◎**, which highlights that bone in the preview. **문제 있는 칸만 보기** shows only the rows that need attention. **자동 매핑으로 다시 채우기** replaces only `human_bones` and the draft's hierarchy fixes. The bone search shows weight and parent, dims unweighted bones, and highlights the bone you click |
| **재질** (Materials) | Alpha override per material. After a conversion, each material shows what "자동" (automatic) chose and why |
| **고급** (Advanced) | Raw config JSON editor (**편집 내용 적용** to apply), result file paths, and the full work log |

**Preview (right)**

- Shows the converted VRM through UniVRM.
- Before a model is converted, it shows the inspected **skeleton**, coloured by mapping status. This lets you check the mapping without waiting for Blender.
- Drag to orbit and scroll to zoom. **흔들림** (sway) moves the model to check its springs.
- **자세** (pose test) bends the knees, lowers the arms, bends the elbows, curls the fingers, turns and nods the head, or bends the spine forward with a twist, with a strength slider. Mesh that does not follow a pose points to a wrong mapping. The poses set Unity humanoid muscles. A muscle name reads min-max ("Front-Back", "Down-Up"), so -1 is the first word: forward, down.
- **표정** (expressions) has a searchable list, and **본 목록** (bone list) shows the skinned bones.

The header shows the running task with elapsed seconds. The inventory is saved
beside the source as `Model.inventory.json`, and the report beside the VRM. The
model folder and last paths are restored on start.

Command-line options: `-mmd2vrm-library <folder>`, `-mmd2vrm-model <pmx>`,
`-mmd2vrm-tab <0-3>`, and `-mmd2vrm-preview <vrm>`.

`mmd2vrm_gui.py` is an older Tk editor; the Unity app replaces it.

**Rebuild:** open `UnityTool/` in Unity 6000.6.8f1 and choose **MMD2VRM → Build
Windows App**, or run:

```powershell
& "C:\Program Files\Unity\Hub\Editor\6000.6.8f1\Editor\Unity.exe" -batchmode -quit `
  -projectPath .\UnityTool -executeMethod BuildConverter.Windows -logFile build.log
```

`BuildConverter.cs` copies the Python files listed in its `foreach` into the
build. Add new modules to that list.

## Python API

```python
from pathlib import Path
from mmd2vrm_backend import ConversionOptions, convert, inspect_model
from config_draft import build_draft
from mmd2vrm_batch import run_batch, check_vrm

inventory = inspect_model(Path("Model.pmx"), Path("Model.inventory.json"))
config = build_draft(inventory, Path("Model.pmx"))
config["vrm"]["meta"]["authors"] = ["Original author"]
result = convert(ConversionOptions(Path("Model.pmx"), Path("Model.vrm"), config,
                                   log_path=Path("blender.log")),        # optional: keep Blender output out of the console
                 progress=lambda stage, message: print(stage, message))
print(result["details"]["warnings"])

summary = run_batch(Path("assets"), Path("assets/_vrm_batch"), jobs=3)
print(check_vrm(Path("Model.vrm")))
```

`convert()` returns `{output, report, details}`, where `details` is the report
dict. Errors raise `ConversionError` with an actionable message. The functions
own no UI state; you can call them from worker threads.

## Code map and extension guide

| File | Contents |
|---|---|
| `mmd2vrm.py` | CLI (argparse) |
| `mmd2vrm_backend.py` | `convert`, `inspect_model`, Blender subprocess, Blender-stage cache (`_blender_stage_key`), config validation, warning output |
| `blender_import_export.py` | Runs inside Blender: import, hierarchy fixes, `attach_to_append_followers`, `bake_bone_morphs`, material conversion, GLB export, inventory |
| `blender_preserve.py` | Runs inside Blender: PMX data for the VRM stage: `physics_graph` (with `_joint_stiffness`, `_gravity_power`), `morph_sides`, `material_morph_data`, `uv_morph_data`, `missing_textures` |
| `vrm_injector.py` | VRM stage: `build_humanoid`, `normalize_tpose`, `ground_model`, `build_look_at`, `build_first_person`, `build_auto_springs`, expressions (`EXPRESSION_ALIASES`, `add_automatic_expressions`, `material_morph_binds`, `uv_morph_binds`), `build_spring_bone`, alpha (`material_uv_alpha`, `classify_alpha`), `humanoid_bones_without_deformation`, `build_warnings`, `inject_vrm` |
| `config_draft.py` | `build_draft`: automatic humanoid mapping from an inventory |
| `mmd2vrm_batch.py` | `run_batch`, `check_vrm` |
| `mmd2vrm_fbx.py` | FBX export: `STANDARD_NAMES` (humanoid bone renames), `PRESETS` (per-engine exporter settings), `material_specs`, `texture_folder`, `sidecar`, `export_fbx` |
| `blender_fbx_export.py` | Runs inside Blender: imports the VRM, renames bones, bakes the T-pose into the bind pose (shape keys included), rebuilds materials as Principled BSDF (`principled_materials`), writes textures (`write_textures`), exports FBX |
| `UnityTool/Assets/Editor/MMD2VRMFbxImporter.cs` | Unity `AssetPostprocessor` shipped beside Unity FBX exports; applies the sidecar's humanoid map and alpha modes |
| `UnityTool/Assets/Editor/FbxImportCheck.cs` | Batch-mode check that imports an FBX (with its texture folder) as a Humanoid and reports the mapping, textured materials, and render modes |
| `UnityTool/Assets/Runtime/ConverterApp.cs` | Desktop app logic (IMGUI): inspect/convert, config handling, preview loading. `BoneInfo` does mapping checks, `warningTitles` holds Korean warning text, `BuildTestPoses` defines the pose tests |
| `UnityTool/Assets/Runtime/ConverterApp.Layout.cs` | Desktop app layout: model list, work steps, grouped mapping tab (`MappingGroups`), advanced tab, preview with skeleton drawing, environment check |
| `UnityTool/Assets/Runtime/WindowFileDrop.cs` | Drag and drop from Explorer (Win32 `WM_DROPFILES` hook) |
| `UnityTool/Assets/Editor/BuildConverter.cs` | Build script and the list of bundled Python files |
| `docs/conversion-notes.md` | Why each heuristic works the way it does |

Where to make common changes:

| Goal | Where |
|---|---|
| New preset name alias | `EXPRESSION_ALIASES` in `vrm_injector.py` |
| New bone name alias for the draft | `find(...)` calls, `side_names`, and the `fingers` table in `config_draft.py` |
| Alpha thresholds | `ALPHA_OPAQUE_SHARE`, `ALPHA_MASK_PARTIAL_SHARE`, and `classify_alpha` |
| Spring feel | `_joint_stiffness`, `_gravity_power`, and the `dragForce`/`hitRadius` lines in `physics_graph`; chain assembly in `build_auto_springs` |
| Something new that Blender must compute | Add it to the Blender stage, and make sure `_blender_stage_key` covers any config it reads; otherwise cached results go stale |
| New PMX morph kind | Extract it in `blender_preserve.py` (add it to `representable` and `converted`), turn it into binds in `vrm_injector.py`, pass it through `extra=` in `inject_vrm` |
| New warning | `build_warnings`, then add a Korean title to `warningTitles` in `ConverterApp.cs` and a row to the warning table above |
| New report field | `inject_vrm`'s `report` dict, plus the report table above |
| New Python module | Add it to `pyproject.toml` `py-modules` and to the `BuildConverter.cs` file list |

Rules for changes:

- **No model-specific code.** If a fix only helps one model, it belongs in that model's config. Prefer evidence from skin weights, hierarchy, PMX links, or geometry over name matching. Use names only as candidates, then confirm them with data.
- **Coordinates.** Model space is glTF: Y up, the model faces +Z, and the character's left is +X. `import.scale` 0.08 turns MMD units into metres.
- **The VRM stage stays pure JSON.** It must not need Blender, and it must leave the GLB binary chunk untouched; read data through `read_accessor`.
- Keep the report, warnings, README tables, and the app's `warningTitles` in sync. `README.ko.md` is the Korean translation of this file; update both together.

## Testing changes

There are no unit tests yet. The regression test is a batch run over a varied
set of models, comparing `summary.md` before and after the change:

```powershell
mmd2vrm batch "D:\MMD test models" --output "D:\MMD test models\_vrm_batch" --jobs 3
```

Expected for a healthy build: no `failed` rows; `arm_drop_deg` 0 and
`skinned_hand_drop_deg` within ±2°; head heights of 1.1–1.6 m; no
`humanoid_no_deform`, `alpha_skipped`, or `missing_presets` warnings. Props show
as `skipped`. Remaining `missing_textures`, `unsupported_morphs`, and
`partial_morphs` warnings come from the source data. Explain any new or changed
warning before you accept a change.

FBX exports can be checked in Unity from the command line. The script imports the
file (with its `MODEL.textures/` folder) through `MMD2VRMFbxImporter` and writes
the avatar's validity, the mapped bones, the blend-shape count, the arm angle,
the root transforms, the number of textured materials, and each material's
render mode:

```powershell
& "C:\Program Files\Unity\Hub\Editor\6000.6.8f1\Editor\Unity.exe" -batchmode -quit -projectPath .\UnityTool `
  -executeMethod FbxImportCheck.Run -fbxCheck D:\out\Model.unity.fbx -fbxCheckOut D:\out\check.json
```

These checks are structural. Before you call a visual change done, open a few
results in the desktop app (pose test, expressions, sway) or another VRM viewer.

## For LLM agents

This section is for an AI assistant that converts models, explains how to use
the tool, or extends it.

**To convert a model for a user:**

1. Run `mmd2vrm inspect MODEL.pmx --output MODEL.inventory.json --draft-output MODEL.config.json`. Open the draft. If `draft_review.missing_required_bones` is not empty, the file is probably a prop, or the rig uses unusual names. In that case read `armatures[].bone_details` in the inventory and map the bones by hand.
2. Ask the user for the original author and the licence terms, or read them from the model's readme, and fill `vrm.meta`. Never invent authors or permissions.
3. Run `mmd2vrm convert MODEL.pmx MODEL.vrm --config MODEL.config.json --json`. The result's `details.warnings` lists what needs attention.
4. Resolve each warning with the [warning table](#warning-codes-and-what-to-do). Fix mapping problems in `vrm.human_bones`, using bones whose inventory `weight` is above 0. Re-run `convert` and confirm the warning is gone.
5. Tell the user plainly which warnings remain, and that you checked the structure only, not how the model looks.

**To answer "how do I ...":** quote the CLI and config sections above.
Config keys and defaults are listed in full there. Do not guess keys that are
not listed; unknown `vrm.meta` fields are rejected.

**To extend the converter:**

1. Read the [code map](#code-map-and-extension-guide) and the rules for changes.
2. Run `batch` before the change and save `summary.md`.
3. Make a general fix that relies on model data, not on one model's names.
4. Run `batch` again and compare the two summaries row by row.
5. Rebuild the desktop app if you changed Python or C# files.

**Things that break silently:**

- Renaming texture files inside a model folder breaks the model. PMX files reference textures by relative path, while renaming the PMX file or its folder is safe.
- A Python without Pillow skips alpha checks (`alpha_skipped`).
- The desktop app runs its *bundled* copy of the scripts, so Python changes do nothing in the app until it is rebuilt.
- Windows `tar.exe` cannot extract RAR or ZIP entries with Chinese names under a non-Chinese locale. Extract those with Python `zipfile` (decode names as cp932 or gbk), or with Explorer's `Shell.Application` for RAR.

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `MMD Tools is not installed for this Blender user` | Install the MMD Tools extension in Blender 5.2, or pass `--mmd-tools-path` |
| `Map these required bones before converting` | The draft could not find a required bone. Map it in `vrm.human_bones` using names from the inventory |
| `vrm.meta.authors must be a non-empty array` | Fill in the original author |
| `Humanoid hierarchy is invalid: hips must be an ancestor of spine` | Add `rig.hierarchy_fixes` `{ "child": "上半身", "parent": "下半身" }` (the draft does this when both share a parent) |
| Legs or arms rotate but the mesh stays | `humanoid_no_deform`: the IK bone is mapped instead of the weighted `D` bone |
| Faces or hair look see-through or sort badly | Check `material_alpha` in the report and set `material_alpha_overrides` |
| Winks close the wrong eye | Report it: the side comes from geometry, so this points to a bug in `morph_sides` |
| Toes or hip parts stay behind when a leg moves | Check `reparented_bones` in the report. If it is empty, the bone does not meet the append conditions; check the source rig, or move it with `rig.hierarchy_fixes` |
| An FBX imported into Unity has no textures | Put the `MODEL.textures/` folder in the same place as the FBX |
| App shows old behaviour | Rebuild it; it runs the bundled scripts |

## Licensing of source models

MMD models come with their own terms, usually in a readme. Many forbid
redistribution or commercial use, and some allow use only in MMD. The converter
copies whatever you put in `vrm.meta` and does not check permissions. Read the
source terms before you convert, and before you share any result.

## License

MMD2VRM is released under the [Apache License 2.0](LICENSE); see also
[NOTICE](NOTICE). You may use, modify, and redistribute it, including
commercially, as long as you keep the licence and notice files and mark the
files you changed. It comes **without any warranty**, and the authors accept
**no liability** for any damage from its use (licence sections 7 and 8).

Third-party software it works with keeps its own licence:

| Software | Licence | How MMD2VRM uses it |
|---|---|---|
| Blender | GPL-3.0-or-later | Runs the Blender-stage scripts; not included |
| MMD Tools | GPL-3.0-or-later | Imported at run time inside Blender; not included |
| UniVRM / UniGLTF | MIT | Fetched by Unity Package Manager for the desktop app; not included in this repository |
| Pillow | MIT-CMU (HPND) | Python dependency |

Apache-2.0 is compatible with GPLv3, so the Blender-stage scripts can run with
GPL software. Anyone who distributes a bundle that includes Blender or MMD Tools
must also follow the GPL for those parts.
