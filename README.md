# MMD2VRM

PMX/PMD to VRM 1.0 conversion backend with a CLI and a Windows desktop app.
The app is built with Unity and uses UniVRM for model and skeleton previews.

## Requirements

- Python 3.10+ with Pillow (`python -m pip install Pillow`, or `pip install -e .`)
- Blender 5.2 (default: `C:\Program Files\Blender Foundation\Blender 5.2\blender.exe`)
- MMD Tools installed for that Blender user

The VRM packaging stage uses the Python standard library plus Pillow, which it
needs to read texture alpha. Without Pillow the conversion still finishes, but
material alpha modes are not checked and the report carries an `alpha_skipped`
warning. No LLM or network connection is needed to convert a model.

## Install and use

From this repository:

```powershell
python -m pip install -e .
mmd2vrm --version
mmd2vrm inspect .\model.pmx --output .\model.inventory.json
mmd2vrm convert .\model.pmx .\model.vrm --config .\model.config.json
```

Without installing the command, run `python .\mmd2vrm.py` in place. Create a
model config by copying `config.example.json` or one of the examples in
`models/`. Set accurate VRM metadata and humanoid bone names for the source
model. The converter does not infer artist permissions or invent missing bones.

Use `--blender` to select a different Blender executable, or
`--mmd-tools-path` to point at an unpacked addon folder (the folder containing
`__init__.py`). `--json` emits a machine-readable result object to stdout; stage
messages go to stderr. Successful conversion writes `<name>.report.json` beside
the VRM. CLI errors return exit code 2; success returns 0.

```powershell
mmd2vrm convert .\model.pmx .\model.vrm --config .\model.config.json `
  --blender "D:\Apps\Blender\blender.exe" --json
```

## Python API

The public backend accepts paths or an already loaded config dictionary and
supports an optional progress callback. GUI code can call the same operations
directly without parsing terminal output:

```python
from pathlib import Path
from mmd2vrm_backend import ConversionOptions, convert, inspect_model

inventory = inspect_model(Path("model.pmx"), Path("model.inventory.json"))
result = convert(ConversionOptions(
    input_path=Path("model.pmx"),
    output_path=Path("model.vrm"),
    config=Path("model.config.json"),
), progress=lambda stage, message: print(stage, message))
```

`convert()` returns output/report paths and the report data. `inspect_model()`
returns the inventory JSON data and also saves it to the requested output path.
`ConversionError` contains an actionable error message. The API does not own
GUI state; the caller can run it on a worker thread and marshal progress events
to its UI thread.

## Windows desktop app

Run `UnityTool/Build/Windows/MMD2VRM.exe`. Keep the entire `Windows` build
folder together when moving the app. The CLI scripts ship with the build.
Conversion uses the installed Python, Blender, and MMD Tools. Set Python or
Blender paths in the app if the defaults do not match your installation.

In **변환**, select a PMX/PMD and load its config JSON. Run **원본의 본 · 모프 · 재질 조사**
to populate material controls and the source bone search. Use **본 매핑** to enter
bone names and **재질** to set OPAQUE, MASK, or BLEND. For settings such as rig
reparenting, edit them in **설정 JSON** and click **편집 내용 적용**. Conversion uses
the current in-memory config. Click **설정 저장** to persist it separately.

**본 매핑** checks every mapped bone against the inventory's skin weights and
flags bones that are missing or move no vertices (for example an MMD IK leg bone
mapped instead of its weighted D bone). The bone search shows each bone's weight
and parent; unweighted bones are dimmed. **자동 매핑으로 다시 채우기** replaces only
`human_bones` and the draft's hierarchy fixes with the automatic draft, keeping
metadata and material settings. After a conversion, **재질** shows what "자동"
chose for each material and why.

Conversion opens its result automatically. You can also open an existing VRM
from the preview toolbar. Drag to orbit, scroll to zoom, and use **자세 테스트**
(knees, arms down, elbows, fingers, head, spine) with its strength slider to see
whether the mesh follows each mapped joint. **결과** summarizes the report and lists
its warnings.

The **결과** tab shows the full paths of the latest inventory, converted VRM,
and conversion report, with shortcuts to open or reveal each file. The inventory
is saved beside its source PMX/PMD as `Model.inventory.json`. The report is
saved beside the chosen VRM output as `Model.report.json`.
The latest results are available when you reopen the app.

To rebuild, open `UnityTool/` with Unity `6000.6.8f1` and Windows Build Support.
Choose **MMD2VRM → Build Windows App**, or pass
`-executeMethod BuildConverter.Windows` in Unity batch mode. Package Manager
resolves UniVRM 0.131.4 from the official repository on first import.

## Pipeline

1. Blender imports PMX/PMD through MMD Tools and exports an intermediate GLB.
2. The Python backend adds VRM 1.0 extensions and validates the GLB container.
3. A JSON report is written beside the VRM output.

By default the exporter keeps the imported vertex morphs and exposes them as
custom VRM expressions. It also maps common expression names to VRM presets and
exports group morphs where their vertex components can be represented. Explicit
expression bindings take priority. Set `vrm.preserve_all_morphs` to `false` to
use only the configured expressions.

The exporter builds approximate VRM Spring Bone chains and colliders from MMD
rigid bodies. Explicit `vrm.spring_bone.springs` take priority. Set
`vrm.auto_spring_bones` to `false` to disable automatic physics conversion.
The standalone app can preview expression weights and shake the model to check
Spring Bone motion.

Physics-only helper bones with no skin weight anywhere below them (for example
MMD `錘` counterweights) are left out of the springs. At branching bones the
chain follows the PMX tail connection.

The converter rotates arm, hand, and finger nodes into the VRM T-pose that
VRM 1.0 requires; MMD models are authored in an A-pose. Inverse bind matrices
are left unchanged, so the skinned mesh follows the new rest pose. Set
`vrm.normalize_t_pose` to `false` to keep the source pose.

Wink morphs are assigned to `blinkLeft`/`blinkRight` by measuring which eye
each morph moves, because rigs disagree about which side `ウィンク` names.
When both eye bones are mapped, a bone-type `lookAt` is written.

Material alpha modes are chosen from the texture pixels inside each material's
UV area, not from the whole atlas, so opaque skin on an atlas shared with
cut-out lashes stays opaque. `material_alpha_overrides` still wins.

`inspect --draft-output` maps the torso from the actual spine-to-neck bone
path, and also maps shoulders, fingers, eyes, and toes when they deform the mesh.

The report lists unsupported MMD morph types and group morphs that could only be
partly represented or had to be skipped. MMD bone, UV, and material morphs, IK,
and rigid-body joint behavior require separate conversion work. Bone maps and
skinning may still need model-specific adjustment. See
`docs/conversion-notes.md` and the model config examples.
