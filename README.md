# MMD2VRM

PMX/PMD to VRM 1.0 conversion prototype. Blender imports the source model with
MMD Tools and exports an intermediate GLB. The Python post-processor adds the
VRM 1.0 extensions while preserving the GLB binary payload.

## Requirements

- Blender 5.2 (default path: `C:\Program Files\Blender Foundation\Blender 5.2\blender.exe`)
- MMD Tools installed in that Blender installation. Install the official
  Blender extension named **MMD Tools** from Blender Preferences → Get
  Extensions, or use `--mmd-tools-path` to point to an unpacked addon folder.
- Python 3.10 or newer for the command line. The injector uses only Python's
  standard library.

## Quick start

1. Copy `config.example.json` to `config.json`.
2. Edit `vrm.meta` and `vrm.human_bones`. Use the exact PMX/Blender bone names
   for each configured VRM humanoid bone. Required bones are listed in the
   example. The converter fails with a useful error if a required mapping is
   absent or cannot be found in the exported GLB.
3. Run:

```powershell
python .\mmd2vrm.py convert .\model.pmx .\model.vrm --config .\config.json
```

Launch the desktop editor to inspect a model, edit material alpha modes and VRM
Humanoid bone assignments, save the model config, and convert it:

```powershell
python .\mmd2vrm_gui.py
```

In the editor, select the PMX/PMD and a model config, then choose **재질·본
불러오기**. Double-click a material to cycle through automatic, OPAQUE, MASK,
and BLEND modes. Double-click a Humanoid bone name to reassign it. Save the
config before converting.

To list exact imported bone and morph names before editing the map:

```powershell
python .\mmd2vrm.py inspect .\model.pmx --output .\model.inventory.json
```

To point at a different Blender executable:

```powershell
python .\mmd2vrm.py convert .\model.pmx .\model.vrm --config .\config.json `
  --blender "C:\Program Files\Blender Foundation\Blender 5.2\blender.exe"
```

If MMD Tools is installed outside Blender's normal extension path, pass its
folder (the folder containing `__init__.py`):

```powershell
python .\mmd2vrm.py convert .\model.pmx .\model.vrm --config .\config.json `
  --mmd-tools-path C:\tools\blender_mmd_tools\mmd_tools
```

The generated report is written next to the output as `<name>.report.json`.
The converter does not guess artist permissions or invent missing humanoid
bones. The license metadata in the config must reflect the source model's
actual terms.

## Supported in this first version

- PMX and PMD import via MMD Tools.
- Blender GLB export with skinning, shape keys, textures, and materials.
- VRM 1.0 `VRMC_vrm` metadata and humanoid references.
- Optional explicitly configured `VRMC_springBone` chains and sphere/capsule
  colliders.
- Optional baseline `VRMC_materials_mtoon` extension on exported materials.
- GLB container validation and JSON chunk update without rewriting BIN data.

This is a conversion foundation, not a lossless PMX implementation. PMX bone
morphs, group/flip morph semantics, material morph behavior, MMD rigid-body
simulation, toon/sphere map appearance, and rest-pose/IK behavior need source-
specific review. The first version preserves exported shape keys but does not
automatically map MMD morphs into VRM expressions or translate PMX physics.
See `docs/conversion-notes.md`.
