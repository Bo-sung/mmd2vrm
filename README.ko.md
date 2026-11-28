# MMD2VRM

[English](README.md) | **한국어**

MikuMikuDance 모델(PMX/PMD)을 VRM 1.0 아바타로 변환하고, 원하면 Unity와
Unreal Engine용 FBX로도 내보냅니다. CLI, Python 라이브러리, 그리고 변환 결과를
검토하고 고치는 Windows 데스크톱 앱(Unity + UniVRM)으로 쓸 수 있습니다.

이 변환기는 모델별 코드 없이 어떤 MMD 모델에도 동작하는 것을 목표로 합니다.
리그, 모프, 물리, 재질에 대한 판단은 모델 자체의 데이터에서 나옵니다. 스킨
웨이트, PMX 본 링크, 모프 형상, 텍스처 알파가 그 근거입니다. 본이나 재질 이름만으로
결정하는 것은 없습니다. 모델마다 다른 선택은 코드가 아니라 모델별 JSON 설정에
둡니다.

- [빠른 시작](#빠른-시작)
- [요구 사항](#요구-사항)
- [CLI 레퍼런스](#cli-레퍼런스)
- [FBX 내보내기 (Unity, Unreal)](#fbx-내보내기-unity-unreal)
- [설정 레퍼런스](#설정-레퍼런스)
- [리포트 레퍼런스](#리포트-레퍼런스)
- [변환기가 하는 일](#변환기가-하는-일)
- [Windows 데스크톱 앱](#windows-데스크톱-앱)
- [Python API](#python-api)
- [코드 지도와 확장 가이드](#코드-지도와-확장-가이드)
- [변경 사항 테스트](#변경-사항-테스트)
- [LLM 에이전트용 안내](#llm-에이전트용-안내)
- [문제 해결](#문제-해결)
- [원본 모델의 라이선스](#원본-모델의-라이선스)
- [라이선스](#라이선스)

## 빠른 시작

```powershell
python -m pip install -e .            # mmd2vrm 명령과 Pillow 설치

# 1. 모델을 조사하고 옆에 설정 초안을 만든다
mmd2vrm inspect .\Model.pmx --output .\Model.inventory.json --draft-output .\Model.config.json

# 2. Model.config.json 편집: vrm.meta.authors를 채우고 vrm.meta의 라이선스 항목을 확인한다

# 3. 변환
mmd2vrm convert .\Model.pmx .\Model.vrm --config .\Model.config.json

# 4. WARNING 줄과 Model.report.json의 "warnings"를 읽는다
```

초안은 휴머노이드 본을 자동으로 매핑합니다. `vrm.meta.authors`에 이름이 하나 이상
들어 있어야 변환이 실행됩니다. 모델을 누가 만들었는지는 변환기가 알 수 없으므로,
이 칸은 절대 자동으로 채우지 않습니다.

## 요구 사항

| 구성 요소 | 버전 | 비고 |
|---|---|---|
| Python | 3.10+ | **Pillow** 포함(`pip install Pillow` 또는 `pip install -e .`). Pillow가 없어도 변환은 끝나지만 재질 알파를 검사하지 않고, 리포트에 `alpha_skipped`가 남습니다. |
| Blender | 5.2 | 기본 경로 `C:\Program Files\Blender Foundation\Blender 5.2\blender.exe`. `--blender`로 바꿀 수 있습니다. 화면 없이(`--background --factory-startup`) 실행됩니다. |
| MMD Tools | Blender 확장 | 같은 Blender 사용자에 설치(`%APPDATA%\Blender Foundation\Blender\5.2\extensions\...\mmd_tools`)하거나, `--mmd-tools-path`로 애드온 폴더를 지정합니다. |
| Unity | 6000.6.8f1 | 데스크톱 앱을 다시 빌드할 때만 필요합니다. UniVRM 0.131.4는 Package Manager가 받아옵니다. |

모델 변환에는 네트워크 연결이나 LLM이 필요 없습니다.

### 의존성

각 부분에 무엇이 필요하고 어디서 오는지 정리했습니다. 아래 어떤 것도 이 저장소에
포함되어 있지 않습니다.

**Python (CLI, 라이브러리, 데스크톱 앱에 들어가는 스크립트)** — `pyproject.toml`에
선언되어 있습니다.

| 패키지 | 버전 | 필요 여부 | 용도 |
|---|---|---|---|
| Pillow | ≥ 10 | 권장 | 텍스처 알파 분류(`vrm_injector.material_uv_alpha`). 없으면 `alpha_skipped` 경고가 나고 변환은 계속됩니다 |
| setuptools | ≥ 68 | 설치할 때만 | `pip install -e .`의 빌드 백엔드 |
| tkinter | Python 표준 라이브러리 | 선택 | 예전 `mmd2vrm_gui.py`에서만 사용 |

나머지는 모두 표준 라이브러리입니다(`json`, `struct`, `subprocess`, `hashlib`,
`concurrent.futures` 등).

**Blender 쪽** — 스크립트는 Blender 내장 Python에서 실행되며, Blender에 들어 있는
것과 MMD Tools만 씁니다.

| 모듈 | 출처 | 사용하는 곳 | 용도 |
|---|---|---|---|
| `bpy`, `mathutils`, `addon_utils` | Blender 5.2 | `blender_import_export.py`, `blender_preserve.py`, `blender_fbx_export.py` | 씬, 아마추어, 메시, 셰이프 키 작업 |
| `numpy` | Blender에 포함 | `blender_fbx_export.py` | T-포즈를 굽는 동안 정점을 한꺼번에 읽고 쓰기 |
| MMD Tools (`mmd_tools`) | Blender 확장, 별도 설치 | `blender_import_export.py`, `blender_preserve.py` | PMX/PMD 가져오기, 물리와 모프를 위한 PMX 재읽기 |
| glTF 2.0 가져오기/내보내기 (`io_scene_gltf2`) | Blender 기본 기능 | Blender 단계, FBX 내보내기 | 중간 GLB 내보내기, FBX용 VRM 다시 가져오기 |
| FBX 내보내기 (`io_scene_fbx`) | Blender 기본 기능 | `blender_fbx_export.py` | FBX 출력(`fbx` / `convert --fbx`를 쓸 때만) |

**데스크톱 앱 (Unity 프로젝트 `UnityTool/`)** — `Packages/manifest.json` 기준이며,
버전은 `packages-lock.json`에서 실제로 쓰는 값입니다.

| 패키지 | 버전 | 용도 |
|---|---|---|
| `com.vrmc.vrm` (UniVRM VRM10) | 0.131.4 (git 태그) | 미리보기에서 변환된 VRM 불러오기 |
| `com.vrmc.gltf` (UniGLTF) | 0.131.4 (git 태그) | UniVRM이 쓰는 glTF 로딩 |
| `com.unity.nuget.newtonsoft-json` | 3.2.1 | 리포트, 인벤토리, 설정 읽기 |
| `com.unity.mathematics` | 1.4.0 | UniVRM 의존성 |
| `com.unity.timeline` | 6.6.0 | UniVRM 의존성 |
| `com.unity.test-framework` | 1.8.0 | 에디터 테스트(실행 시에는 쓰지 않음) |
| 내장 모듈: animation, imgui, imageconversion | 1.0.0 | 휴머노이드 포즈 테스트, IMGUI 창, 텍스처 로딩 |

UniVRM 패키지는 GitHub에서 받아오므로, Unity 프로젝트를 처음 열 때는 인터넷 연결이
필요합니다. 빌드된 앱을 실행하는 PC에는 Python, Blender, MMD Tools가 있어야 합니다.
앱에는 Python 스크립트만 들어 있고 프로그램 자체는 들어 있지 않습니다.

**다른 엔진에서 FBX 쓰기** — 함께 생성되는 `Editor/MMD2VRMFbxImporter.cs`에는
추가 Unity 패키지가 필요 없습니다. Unity 6000.6에서만 테스트했습니다. Unreal은
플러그인이 필요 없습니다(아직 테스트하지 않음, [FBX 내보내기](#fbx-내보내기-unity-unreal) 참고).

## CLI 레퍼런스

`python mmd2vrm.py <명령> ...`과 설치된 `mmd2vrm` 명령은 같습니다. 모든 명령이
다음 옵션을 받습니다.

| 옵션 | 의미 |
|---|---|
| `--blender PATH` | Blender 실행 파일 |
| `--mmd-tools-path DIR` | 압축을 푼 MMD Tools 애드온 폴더(`__init__.py`가 있는 폴더) |
| `--json` | 결과 객체를 JSON으로 stdout에 출력 |

진행 상황, 경고, Blender 출력은 stderr로, `--json` 출력은 stdout으로 나갑니다.
종료 코드: **0** 성공, **2** 오류(메시지가 `[mmd2vrm] ERROR:`로 시작).

### `inspect` — 본, 모프, 재질 목록

```powershell
mmd2vrm inspect MODEL.pmx --output MODEL.inventory.json [--draft-output MODEL.config.json]
```

Blender로 모델을 가져와 인벤토리 JSON을 씁니다.

- `armatures[].bone_details[]`: `name`, `parent`, `weight`(스킨 웨이트 합계, 0이면 아무것도 변형하지 않는 본), glTF 모델 공간의 `head`/`tail` 위치(데스크톱 앱은 변환 전에 이 값으로 골격을 그립니다)
- `morphs[]`: 셰이프 키 이름
- `materials[]`: 이름과 MMD 재질 설정

`--draft-output`을 주면 설정 초안도 씁니다. 이미 있는 파일은 덮어쓰지 않습니다.
인벤토리의 이름은 Blender/MMD Tools가 쓰는 정확한 이름이므로, 설정에도 그대로
씁니다.

### `draft` — 인벤토리로 설정 초안 만들기 (Blender 없음)

```powershell
mmd2vrm draft MODEL.inventory.json --output MODEL.config.json [--source MODEL.pmx]
```

`inspect --draft-output`과 같은 자동 매핑을, 이미 있는 인벤토리를 읽어서
실행합니다. **이 명령은 `--output`을 덮어씁니다.** 데스크톱 앱의 **자동 매핑으로
다시 채우기**가 이 명령을 씁니다.

### `convert` — VRM 만들기

```powershell
mmd2vrm convert MODEL.pmx OUT.vrm --config MODEL.config.json
```

`OUT.vrm`과 `OUT.report.json`을 쓰고, 리포트 경고마다
`[mmd2vrm] WARNING [code] ...` 줄을 하나씩 출력합니다.

**빠른 재변환.** Blender 단계(10~40초)는 원본 모델마다
`%LOCALAPPDATA%\mmd2vrm\cache`에 캐시됩니다. 다음이 모두 그대로일 때만 캐시를
다시 씁니다: 원본 파일, `import`, `rig`, `vrm.bake_bone_morphs`,
`vrm.preserve_all_morphs`(그리고 이 값이 `false`일 때의 `vrm.expressions`),
Blender와 MMD Tools 경로, Blender 단계 스크립트. 본 매핑, 메타데이터, 재질
오버라이드, T-포즈, 스프링을 포함한 나머지는 모두 VRM 단계에서 처리하므로, 이런
수정은 1초 정도면 다시 변환됩니다. 모델 텍스처를 그 자리에서 고친 경우처럼
Blender를 새로 돌려야 할 때는 `--no-cache`를 씁니다. 캐시를 썼는지는 리포트의
`blender_stage`에 나옵니다.

### `fbx` — 변환된 VRM을 FBX로 내보내기

```powershell
mmd2vrm fbx MODEL.vrm --target unity|unreal [--output OUT.fbx]
mmd2vrm convert MODEL.pmx OUT.vrm --config MODEL.config.json --fbx unity unreal   # 한 번에 둘 다
```

VRM 옆에 `MODEL.<target>.fbx`, `MODEL.<target>.sidecar.json`, 텍스처 폴더
`MODEL.textures/`를 씁니다. Unity용과 Unreal용 FBX는 텍스처 폴더를 함께 씁니다.
`unity`일 때는 `Editor/MMD2VRMFbxImporter.cs`도 씁니다. `convert --fbx`로 실행하면
리포트의 `fbx` 항목에 만든 파일이 나열됩니다.
[FBX 내보내기](#fbx-내보내기-unity-unreal)를 참고하세요.

### `batch` — 폴더 전체 변환과 결과 점검

```powershell
mmd2vrm batch ROOT_FOLDER --output OUT_FOLDER [--jobs 3]
```

`ROOT_FOLDER` 아래의 모든 PMX/PMD에 대해 inspect, 자동 초안, convert를 차례로
실행합니다. **모델별 조정은 전혀 하지 않습니다.** 초안에서 바꾸는 것은 임시 작성자
이름뿐입니다. 그런 다음 각 VRM을 측정합니다. 초안이 필수 본을 매핑하지 못한
모델(예: 무기나 소품)은 `skipped`로 표시됩니다.

`OUT_FOLDER/<모델 경로를 __로 이은 이름>/`에는 `inventory.json`, `config.json`,
`model.vrm`, `model.report.json`, `blender.log`가 들어갑니다.
`OUT_FOLDER/summary.json`과 `summary.md`에는 모델마다 한 줄씩 기록됩니다.

| 열 | 의미 |
|---|---|
| `status` | `ok`, `skipped`, `failed`(오류 포함) |
| `head_height_m` | 발에서 머리까지의 높이. 스케일이 크게 틀리면 여기에 나타납니다 |
| `arm_drop_deg` | 노드 기준으로 위팔이 수평에서 내려간 각도. 0이어야 합니다(T-포즈) |
| `skinned_hand_drop_deg` | 같은 각도를 스키닝된 손 정점, 즉 실제 렌더링되는 메시로 잰 값. ±2° 안이어야 합니다 |
| `humanoid_bones` | 매핑된 휴머노이드 본 |
| `missing_essential_presets` | 빠진 립싱크·눈 깜빡임 프리셋 |
| `springs`, `short_springs`, `springs_without_colliders` | 물리 요약 |
| `blend_materials` | BLEND 모드로 남은 재질 |
| `warnings` | 리포트 경고 코드 |

변환기를 바꿨을 때는 `batch`를 회귀 테스트로 씁니다([변경 사항 테스트](#변경-사항-테스트) 참고).

## FBX 내보내기 (Unity, Unreal)

FBX는 완성된 VRM에서 만들기 때문에 VRM 단계가 한 일을 그대로 물려받습니다.
T-포즈, 바닥 맞춤, 본 계층 수정, 미리 계산된 본 모프가 그렇습니다.

**FBX에 들어가는 것:** 메시, 스킨과 전체 골격, 모든 셰이프 키(Unity에서는 블렌드셰이프,
Unreal에서는 모프 타깃), 그리고 VRM 재질마다 기본색 텍스처가 연결된 재질 하나씩.
이 밖에 다음과 같이 처리합니다.

- **텍스처는 외부 파일입니다.** `MODEL.textures/`에 저장되고, FBX는 상대 경로로
  이 파일들을 가리킵니다. FBX 옆에 폴더를 함께 두세요. FBX 안에 텍스처를 넣는
  방식은 Unity에서 동작하지 않습니다. Unity는 **Extract Textures**를 누르기 전까지
  FBX 안의 텍스처를 무시해서, 재질에 텍스처가 붙지 않은 채로 나왔습니다.
- **재질은 기본 PBR로 다시 만듭니다**(Principled BSDF: 기본색 텍스처, 거칠기 1,
  금속성 0). VRM은 MMD 재질을 unlit으로 표시하는데, Blender FBX 내보내기는
  Principled BSDF 재질만 씁니다. 이렇게 하지 않으면 FBX에 재질 이름만 있고 텍스처는
  없었습니다. FBX에는 unlit이나 툰 셰이딩이 없으므로 엔진의 기본 셰이더가 쓰이고,
  조명을 받습니다.
- **바인드 포즈 = T-포즈.** VRM의 T-포즈를 메시와 골격의 기본 자세에 구워 넣습니다.
  셰이프 키는 그대로 유지되며, 변위 길이가 VRM과 0.1% 이내로 일치합니다.
- **표준 휴머노이드 본 이름.** `mixamorig:` 접두사가 없는 Mixamo 방식입니다:
  `Hips`, `Spine`, `Spine1`(chest), `Spine2`(upper chest), `Neck`, `Head`,
  `LeftShoulder`, `LeftArm`, `LeftForeArm`, `LeftHand`, `LeftUpLeg`, `LeftLeg`,
  `LeftFoot`, `LeftToeBase`, `LeftHandThumb1–3`, `LeftHandIndex1–3`, …,
  `LeftHandPinky1–3`, `LeftEye`, 그리고 `Right…` 쪽. Unity와 Unreal의 IK Rig 모두
  이 이름을 인식합니다. 다른 본(머리카락, 치마, 비틀림 본)은 MMD 이름을 그대로
  씁니다.

**FBX에 담을 수 없는 것**은 `<name>.<target>.sidecar.json`에 들어갑니다. 이름은
FBX의 본, 메시, 블렌드셰이프 이름을 그대로 씁니다. 휴머노이드 매핑(VRM 이름과
Unity 이름), 블렌드셰이프 가중치와 재질 색·UV 연결이 담긴 표정 프리셋, 스프링과
콜라이더, 재질의 알파 모드와 색 값(`materials`, Unity 임포터용 `unityMaterials`),
`lookAt`, 라이선스 메타데이터가 여기에 들어갑니다.

| 대상 | 설정 | 상태 |
|---|---|---|
| `unity` | Y-up, 축 변환을 구워 넣음, 미터 단위 | Unity 6000.6에서 Sextans, WatsonAmelia, Aemeath(본 987개)로 확인: 유효한 휴머노이드 아바타, 팔·손가락·눈 매핑 정확, 블렌드셰이프 전부, T-포즈, 루트 회전 없는 메시. OuroKronii: 재질 27개 모두 텍스처 연결, 알파 모드가 VRM과 일치(MASK → Cutout, BLEND → Fade) |
| `unreal` | 아마추어를 `root` 본으로 내보냄, 루트 본 ×100 스케일을 피하려고 "FBX All" 스케일 | 알려진 Blender→Unreal 설정으로 만들었고 **아직 Unreal에서 가져와 보지 않았습니다.** Import Morph Targets를 켜고 Skeletal Mesh로 가져온 뒤 스케일을 확인하세요 |

**Unity.** 출력 폴더(FBX, 사이드카, `MODEL.textures/`, `Editor/`)를 프로젝트의
`Assets`에 통째로 복사합니다. `Editor/MMD2VRMFbxImporter.cs`가 사이드카를 읽어
변환기의 정확한 매핑으로 휴머노이드를 설정합니다. Unity 자동 매핑은 MMD의
비틀림 본 `腕捩`을 위팔로 고르기 때문에 쓰지 않습니다. 블렌드셰이프 가져오기와
축 변환 굽기도 켭니다. FBX에는 알파 모드가 없어서 Unity는 모든 재질을 불투명으로
가져옵니다. 이 스크립트가 VRM의 MASK 재질을 Cutout으로, BLEND 재질을 Fade로
바꿉니다(Built-in Standard 셰이더와 URP Lit 지원). 스크립트는 프로젝트에 하나만
있으면 됩니다.

### FBX에서의 표정

FBX는 정점을 움직이는 블렌드셰이프만 담을 수 있습니다. VRM 표정의 나머지는
사이드카에 들어갑니다.

| MMD 모프 | VRM에서 | FBX에서 |
|---|---|---|
| 정점 모프(`まばたき`, `あ` 등) | 모프 타깃 | **블렌드셰이프**, MMD 이름 그대로 |
| 본 모프 | 셰이프 키로 미리 계산 | **블렌드셰이프**(본이 아니라 정점 변형으로) |
| 그룹 모프 | 여러 모프를 섞는 표정 | 사이드카에만: 어떤 블렌드셰이프를 어떤 가중치로 쓰는지 |
| 재질 모프(색, 알파) | `materialColorBinds` | 사이드카에만: 재질 이름과 목표 색 |
| UV 모프(재질 전체) | `textureTransformBinds` | 사이드카에만: 재질 이름, scale, offset |
| 플립, 임펄스 등 | 변환하지 않음 | — |

VRM 프리셋 이름(`blink`, `aa`, `happy` 등)도 사이드카에 있습니다.

```json
"blink":   { "blendShapes": [ { "mesh": "Model_mesh", "blendShape": "まばたき", "weight": 1.0 } ] },
"時計消し": { "materialColors": [ { "material": "Metal", "type": "color", "targetValue": [1, 1, 1, 0] } ] }
```

블렌드셰이프는 가져오자마자 Unity(`SkinnedMeshRenderer`)와 Unreal(모프 타깃)에서
쓸 수 있습니다. 프리셋 이름, 그룹 모프, 재질·UV 표정은 사이드카를 읽는 코드가
있어야 합니다. Unity 임포터는 아직 이것들을 설정해 주지 않습니다.

**Unreal.** `MODEL.textures/`를 옆에 둔 채로 FBX를 가져오면, Unreal이 상대 경로로
텍스처를 찾습니다. 반투명 재질은 사이드카의 `materials`를 보고 직접 설정해야
합니다(아직 자동화되지 않음).

**Mixamo**는 아직 대상이 아닙니다. 업로드하려면 휴머노이드 본만 남긴 더 작은
골격과, 용량 제한 안의 텍스처가 필요합니다.

## 설정 레퍼런스

설정은 JSON이며, `config.example.json`을 출발점으로 쓸 수 있습니다. 모델별 설정은
모델 옆에 `Model.config.json`으로 두세요. 앱도 그 위치에서 찾습니다. 모델별 설정은
제3자 모델을 설명하는 파일이라 저장소에는 하나도 들어 있지 않습니다(`models/`는
로컬용으로 git-ignore되어 있습니다). `vrm.meta`와 `vrm.human_bones`를 빼면 모든
키가 선택 사항입니다.

```jsonc
{
  "import": { "scale": 0.08 },                  // MMD Tools 가져오기 연산자에 전달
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

이 키들은 `bpy.ops.mmd_tools.import_model`에 전달됩니다. 설치된 MMD Tools가 모르는
키는 조용히 버려집니다. 자주 쓰는 키:

| 키 | 초안 값 | 비고 |
|---|---|---|
| `scale` | `0.08` | MMD 1단위는 약 8cm이며, 모델 키가 1.2~1.6m로 나옵니다 |
| `fix_bone_order` | `true` | |
| `import_adduv2_as_vertex_colors` | `false` | |

### `rig.hierarchy_fixes`

`[{ "child": BONE, "parent": BONE }]`는 내보내기 전에 본의 부모를 바꾸며, 기본 자세의
위치는 유지합니다. MMD 리그에서는 보통 `上半身`(상반신)과 `下半身`(하반신)이 형제
관계입니다. VRM에서는 `hips`가 `spine`의 조상이어야 하므로, 두 본의 부모가 같으면
초안이 `上半身 → 下半身`을 추가합니다.

### `rig.attach_to_append_followers`

기본값 `true`. MMD 다리 리그는 웨이트가 없는 IK 체인(`足`, `ひざ`, `足首`)을
움직이고, 웨이트가 있는 D본(`足D`, `ひざD`, `足首D`)이 PMX 부여(付与)로 그 회전을
복사합니다. 일부 모델은 웨이트가 있는 본을 IK 체인 자체에 달아 둡니다. `足首` 밑의
발가락 본이나, `足` 밑의 홀스터·엉덩이 천 본이 그런 예입니다. VRM에는 부여 관계가
없고 매핑된 D본만 움직이므로, 다리가 움직일 때 이 부분이 제자리에 남습니다.
Blender 단계는 이런 자식 본을 부모를 복사하는 본 밑으로 옮깁니다. 그 본이 회전을
영향도 1로 그대로 복사하고(위치는 복사하지 않음), 기본 자세 위치가 같고, 부모
체인도 대응할 때만 옮깁니다. 옮긴 본은 리포트의 `reparented_bones`에 모두
기록됩니다. 원본 계층을 그대로 두려면 `false`로 설정하세요.

### `vrm.meta`

VRM 1.0 메타 항목입니다. `name`, `authors`(빈 문자열이 아닌 항목이 하나 이상 있는
목록), `licenseUrl`은 필수입니다. 허용되는 값:

| 항목 | 값 |
|---|---|
| `avatarPermission` | `onlyAuthor`, `onlySeparatelyLicensedPerson`, `everyone` |
| `commercialUsage` | `personalNonProfit`, `personalProfit`, `corporation` |
| `creditNotation` | `required`, `unnecessary` |
| `modification` | `prohibited`, `allowModification`, `allowModificationRedistribution` |

그 밖에 허용되는 항목은 `version`, `copyrightInformation`, `contactInformation`,
`references`, `thirdPartyLicenses`, `thumbnailImage`,
`allowExcessivelyViolentUsage`, `allowExcessivelySexualUsage`,
`allowPoliticalOrReligiousUsage`, `allowAntisocialOrHateUsage`,
`allowRedistribution`, `otherLicenseUrl`, `extensions`, `extras`입니다. 모르는
항목은 거부됩니다. 조건은 원본 모델의 readme에서 옮겨 적으세요. 변환기는 권한을
추측하지 않습니다.

### `vrm.human_bones`

VRM 1.0 휴머노이드 본 이름(`hips`, `leftUpperArm`, `leftThumbMetacarpal` 등)을
내보낸 본 이름에 연결합니다. 필수 본은 `hips`, `spine`, `head`, 그리고 양쪽의
위팔, 아래팔, 손, 허벅지, 종아리, 발입니다. 몸통과 손가락 체인을 포함해
부모→자식 순서를 검사합니다.

VRM 1.0의 엄지는 `Metacarpal → Proximal → Distal`입니다. MMD의 `親指０/１/２`가 이
순서로 매핑됩니다. `親指０`이 없는 리그는 엄지가 `Proximal`부터 시작합니다.

> **MMD 다리 함정.** 많은 리그에 웨이트가 없는 IK 다리 체인(`足/ひざ/足首`)과
> 웨이트가 있는 `D` 체인(`足D/ひざD/足首D`)이 나란히 있습니다. `D`본은 IK 본의
> 자식이 아니라 형제입니다. IK 본을 매핑하면 다리는 회전하는데 메시는 움직이지
> 않습니다. 초안은 스킨 웨이트가 가장 많은 체인을 고릅니다. 리포트의
> `humanoid_no_deform` 경고와 앱의 매핑 탭이 이 실수를 잡아 줍니다.

### 그 밖의 `vrm` 키

| 키 | 기본값 | 효과 |
|---|---|---|
| `unlit_materials` | `false` (초안: `true`) | 모든 재질에 `KHR_materials_unlit` 추가 |
| `mtoon` | 꺼짐 | `{ "enabled": true, "shading_toony_factor": 0.9, "outline_width_mode": "none", "outline_width_factor": 0 }`로 기본 MToon 추가. `unlit_materials`가 켜져 있으면 무시 |
| `normalize_t_pose` | `true` | 팔, 손, 손가락, 발을 VRM T-포즈로 돌리고 발바닥을 Y = 0에 맞춤 |
| `preserve_all_morphs` | `true` | 모든 모프를 VRM 표정으로 남기고 프리셋을 자동 매핑. `false`면 `vrm.expressions`만 남김 |
| `bake_bone_morphs` | `true` | PMX 본 모프를 셰이프 키로 미리 계산 |
| `auto_spring_bones` | `true` | PMX 강체로 스프링과 콜라이더를 만듦(`spring_bone.springs`가 있으면 무시) |
| `expressions` | `{}` | 직접 지정한 표정. 자동 표정보다 우선 |
| `spring_bone` | `{}` | 직접 지정한 스프링. 자동 스프링을 대체 |

`vrm.expressions` 형식. `node`는 메시 노드 이름, `morph`는 셰이프 키 이름이며 둘 다
인벤토리에서 가져옵니다.

```json
{ "preset": { "happy": [ { "node": "Model_mesh", "morph": "笑い", "weight": 1.0 } ] },
  "custom": { "wink smile": [ { "node": "Model_mesh", "morph": "ウィンク", "weight": 1.0 } ] } }
```

프리셋 이름: `happy angry sad relaxed surprised aa ih ou ee oh blink blinkLeft
blinkRight lookUp lookDown lookLeft lookRight neutral`.

`vrm.spring_bone` 형식. 조인트 이름은 부모→자손 경로를 이뤄야 하며,
`joint_settings`는 `joints`보다 짧아도 됩니다.

```json
{ "colliders": [ { "name": "body", "node": "下半身", "shape": { "sphere": { "offset": [0, 0, 0], "radius": 0.12 } } } ],
  "collider_groups": [ { "name": "body_collision", "colliders": ["body"] } ],
  "springs": [ { "name": "hair_left", "joints": ["左髪1", "左髪2", "左髪3"], "collider_groups": ["body_collision"],
                 "joint_settings": [ { "stiffness": 1.0, "dragForce": 0.4, "gravityPower": 0.0,
                                       "gravityDir": [0, -1, 0], "hitRadius": 0.02 } ] } ] }
```

### `material_alpha_overrides`

`{ 재질_이름: "OPAQUE" | "MASK" | "BLEND" | { "mode": "MASK", "cutoff": 0.5 } }`.
오버라이드는 항상 자동 선택보다 우선합니다. 정렬 문제를 피하려고 부드러운 볼터치
오버레이를 OPAQUE로 고정하는 것처럼, 연출상의 선택에 쓰세요. 여러 재질이 함께 쓰는
아틀라스는 자동 선택이 이미 처리합니다(아래 참고).

### `draft_review`

초안에는 `missing_required_bones`와 메모가 담긴 `draft_review`가 붙습니다. 참고용
정보입니다. 이 항목이 있는 동안은 Blender를 시작하기 전에 필수 본을 검사하므로,
빠진 본이 있으면 바로 실패합니다. 어차피 나중에도 필수입니다. 설정을 검토한
뒤에는 이 항목을 지워도 됩니다.

## 리포트 레퍼런스

`OUT.report.json`의 키:

| 키 | 의미 |
|---|---|
| `warnings` | `[{ code, message, items }]`, 조치가 필요한 항목(아래 표) |
| `blender_stage` | `cached`(Blender 단계 재사용 여부), `seconds`, `vrm_stage_seconds` |
| `fbx` | `convert --fbx`일 때: 대상마다 `fbx`, `sidecar`, `textures`(폴더), `unity_importer`, `bones`, `shape_keys`, `images`(저장한 텍스처 파일 수) |
| `humanoid_bones` | 매핑된 VRM 본 |
| `humanoid_bones_without_deformation` | 매핑됐지만 그 구간이 정점을 하나도 움직이지 않는 본 |
| `t_pose_adjustments_deg` | T-포즈로 만들려고 각 본을 돌린 각도 |
| `ground_shift_m` | 발바닥을 Y = 0에 맞추려고 옮긴 높이 |
| `reparented_bones` | IK 체인 본에서 그것을 복사하는 D본 밑으로 옮긴 웨이트 본(`bone`, `from`, `to`). [`rig.attach_to_append_followers`](#rigattach_to_append_followers) 참고 |
| `look_at`, `first_person_annotations` | 눈 제어와 1인칭 설정 |
| `preset_expressions`, `missing_essential_presets` | 매핑된 프리셋, 빠진 립싱크·눈 깜빡임 프리셋 |
| `expression_count`, `custom_expression_count`, `morph_target_count` | 모프 개수 |
| `material_morph_expressions`, `uv_morph_expressions` | 재질 모프와 UV 모프로 만든 표정 |
| `source_morph_types`, `converted_source_morph_types`, `unsupported_source_morph_types` | PMX 모프 종류(0 그룹, 1 정점, 2 본, 3 UV, 8 재질 등), 변환된 것, 빠진 것 |
| `partial_or_unsupported_group_morphs` | 일부만 표현할 수 있었던 그룹 모프 |
| `spring_count`, `spring_collider_count`, `source_physics` | 물리. `skipped_non_deforming_physics_bones`와 `stiffness_range` 포함 |
| `missing_source_textures` | PMX가 참조하지만 폴더에 없는 텍스처 파일과 그것을 쓰는 재질 |
| `material_alpha` | 재질마다 `mode`, `source`(`override`, `uv_area`, `whole_texture`, `material_morph`, `no_texture`), `opaque`/`clear` 픽셀 비율 |

### 경고 코드와 대처 방법

| 코드 | 의미 | 조치 |
|---|---|---|
| `alpha_skipped` | Pillow가 없음 | `python -m pip install Pillow` 후 다시 변환 |
| `humanoid_no_deform` | 매핑된 본이 정점을 움직이지 않음 | 웨이트가 있는 본으로 다시 매핑. MMD 다리는 보통 `D`본. 인벤토리의 `bone_details[].weight` 확인 |
| `missing_textures` | 원본 폴더에 참조된 텍스처가 없음 | 변환기 문제가 아닙니다. 파일을 넣거나 텍스처 없는 재질로 둡니다 |
| `unsupported_morphs` | 일부 모프를 변환하지 못함 | 보통 재질 일부만 움직이는 UV 모프. 빠집니다 |
| `partial_morphs` | 일부만 변환된 모프 | 변환할 수 없는 부분이 섞인 그룹 모프, 또는 VRM이 표현할 수 없는 스펙큘러·엣지·텍스처 오프셋이 있는 재질 모프 |
| `material_morph_unresolved` | 재질 모프가 내보낸 결과에 없는 재질을 가리킴 | 재질 이름 충돌 확인 |
| `missing_presets` | 립싱크·눈 깜빡임 프리셋에 맞는 모프가 없음 | 인벤토리의 모프 이름으로 `vrm.expressions.preset`에 직접 연결 |

## 변환기가 하는 일

변환은 세 단계입니다.

1. **Blender 단계** (`blender_import_export.py`, Blender에서 실행)
   1. MMD Tools로 모델을 가져옵니다.
   2. `rig.hierarchy_fixes`를 적용한 뒤, IK 체인 본에 달린 웨이트 자식 본을 부여로 따라가는 본 밑으로 옮깁니다(`attach_to_append_followers`).
   3. 본 모프를 셰이프 키로 미리 계산합니다.
   4. MMD 재질을 Principled BSDF로 바꿉니다.
   5. 중간 GLB를 내보냅니다.
   6. PMX를 다시 읽고(`blender_preserve.py`) `intermediate.mmd-data.json`에 씁니다: 물리 그래프(강체, 조인트, 꼬리 링크, 콜라이더), 그룹·재질·UV 모프, 모프의 좌우, 빠진 텍스처. 모두 본 매핑과 무관합니다.
2. **VRM 단계** (`vrm_injector.py`, 순수 Python): 휴머노이드, 스프링(`build_auto_springs`, 현재 매핑 사용), 표정, 재질을 만듭니다. GLB의 JSON 청크만 다시 쓰고 바이너리 청크는 바이트 단위로 그대로 둡니다. 1단계 결과는 캐시됩니다([`convert`](#convert--vrm-만들기) 참고).
3. **리포트**: VRM 옆에 `OUT.report.json`을 씁니다.

VRM 단계가 무엇을 어떤 데이터로 정하는지:

| 영역 | 동작 | 근거 |
|---|---|---|
| T-포즈 | MMD 모델은 A-포즈로 만들어집니다. VRM 1.0은 기본 자세가 T-포즈로 *보여야* 합니다: 팔과 손가락은 ±X 방향, 엄지는 +Z 쪽으로 45°, 발끝은 +Z, 발바닥은 Y = 0. 노드 회전만 바꾸고 역바인드 행렬은 그대로 두므로, 스키닝된 메시가 따라옵니다. | 본 위치 |
| 몸통 매핑(초안) | 리그마다 번호를 다르게 붙이므로(`上半身2`, `上半身3→2`, `上半身2→1`), chest와 upperChest는 spine과 neck 사이의 본으로 정합니다. | 본 계층 |
| 팔다리, 손가락, 눈, 발끝 매핑(초안) | 이름 후보 중 스킨 웨이트가 가장 많은 체인을 고릅니다. 아무것도 변형하지 않는 본은 매핑하지 않습니다. | 스킨 웨이트 |
| 윙크 | `blinkLeft`/`blinkRight`는 변위가 그쪽에 있는 윙크 모프를 씁니다. 반대로 이름 붙이는 제작자도 있어서 이름은 쓰지 않습니다. | 모프 형상 |
| 프리셋 | 흔한 MMD/영어/중국어 이름(`あ い う え お まばたき 笑い 怒り 困る びっくり ...`). 좌우로 나뉜 버전만 있으면 `X左`+`X右`를 합칩니다. | 모프 이름(별칭) |
| 본 모프 | 모프마다 포즈를 잡고 변형된 메시를 계산해, 차이를 셰이프 키로 저장합니다. | 아마추어 계산 |
| 재질 모프 | 디퓨즈·알파 오프셋이 `materialColorBinds`가 됩니다. OPAQUE 재질을 흐리게 하는 모프가 있으면 그 재질을 MASK나 BLEND로 바꿉니다. | PMX 모프 데이터 |
| UV 모프 | 재질의 모든 정점을 같은 양만큼 옮길 때만 `textureTransformBinds`로 바꿉니다. | PMX 모프 데이터 |
| 스프링 | 동적 강체가 체인이 됩니다. 갈림길에서는 PMX 꼬리 링크를 따릅니다. 아래에 스킨 웨이트가 없는 본은 건너뜁니다. 강성은 조인트의 회전 제한에서, 중력은 강체 감쇠에서 나옵니다. 콜라이더는 양쪽 충돌 마스크가 허용하는, 본을 따라가는 강체에서 만듭니다. | PMX 물리 |
| 알파 모드 | 재질마다 UV 삼각형 안의 텍셀로 판단합니다: 99% 이상 불투명(또는 투명 픽셀 없음) → OPAQUE, 반투명 픽셀 3% 이하 → MASK, 나머지 → BLEND. | 텍스처 알파 |
| lookAt / firstPerson | 양쪽 눈이 매핑되면 본 lookAt, 스키닝된 메시에는 `auto` 1인칭 설정. | 매핑 |

알려진 한계: MMD IK와 부여(付与) 변환 자체는 변환하지 않습니다. VRM은 매핑된
D본을 직접 움직이고, IK 체인에 달린 웨이트 본은 D본 밑으로 옮깁니다
([`rig.attach_to_append_followers`](#rigattach_to_append_followers) 참고). SDEF,
스피어·툰 텍스처, 재질 일부만 움직이는 UV 모프, 플립·임펄스 모프는 변환하지
않습니다. 스프링 동작은 MMD 강체 시뮬레이션의 근사입니다.

## Windows 데스크톱 앱

`UnityTool/Build/Windows/MMD2VRM.exe`(`Windows` 폴더 전체를 함께 두세요). 앱은
`MMD2VRM_Data/StreamingAssets/CLI`에 CLI 스크립트를 담고 있고, 설정된 Python과
Blender로 실행합니다. Python 파일을 바꾼 뒤에는 앱을 다시 빌드하세요(아래 참고).

창은 세 열입니다: **모델 목록 | 작업 패널 | 미리보기**.

**모델 목록 (왼쪽)**

- **폴더**를 눌러 모델이 있는 폴더를 고릅니다. 그 아래의 모든 PMX/PMD가 최상위 폴더별로 나열됩니다.
- 색 점이 모델 상태를 보여 줍니다: 회색 = 조사 전, 파랑 = 조사함, 초록 = 변환함, 노랑 = 경고와 함께 변환함.
- 이름이 `_`로 시작하는 폴더(예: `_vrm_batch`)와 `zips` 폴더는 건너뜁니다.
- 모델을 누르면 PMX, 옆의 `Model.config.json`, 출력 경로가 채워집니다. VRM이 있으면 그것도 엽니다.
- 탐색기에서 PMX/PMD, VRM, 설정 JSON, 폴더를 창으로 끌어다 놓을 수 있습니다.
- **◀**로 목록을 접습니다.

**작업 패널 (가운데)** 에는 탭이 네 개 있습니다.

| 탭 | 용도 |
|---|---|
| **작업** | 번호가 붙은 다섯 단계: ① 원본 모델, ② **모델 조사**(초안이 없으면 만듦), ③ 설정(작성자, 매핑 상태, 주요 스위치, 불러오기/저장/예시), ④ **VRM 변환**(출력 경로, **빠른 재변환** 스위치, **FBX도 함께**: 안 함/Unity/Unreal/둘 다), ⑤ 결과 요약, 경고, 소요 시간, FBX 파일, 바로 가기. 단계마다 대기, 진행할 차례, 완료, 확인 필요 중 하나로 표시됩니다. 아래쪽 **환경 설정**은 Python, Pillow, Blender를 점검하며, 빠진 것이 있으면 저절로 열립니다 |
| **본 매핑** | 접을 수 있는 그룹(몸통, 눈, 팔, 다리, 손가락)별 휴머노이드 본과 매핑/전체 개수. 각 줄에 본 이름, 상태 점(초록: 정상, 노랑: 정점을 움직이지 않음, 빨강: 없음 또는 필수), 미리보기에서 그 본을 강조하는 **◎**가 있습니다. **문제 있는 칸만 보기**는 확인이 필요한 줄만 보여 줍니다. **자동 매핑으로 다시 채우기**는 `human_bones`와 초안의 계층 수정만 바꿉니다. 본 검색은 웨이트와 부모를 보여 주고, 웨이트 없는 본은 흐리게 표시하며, 누른 본을 강조합니다 |
| **재질** | 재질별 알파 오버라이드. 변환 뒤에는 재질마다 "자동"이 무엇을 왜 골랐는지 보여 줍니다 |
| **고급** | 설정 JSON 직접 편집(**편집 내용 적용**으로 반영), 결과 파일 경로, 전체 작업 로그 |

**미리보기 (오른쪽)**

- 변환된 VRM을 UniVRM으로 보여 줍니다.
- 변환 전에는 조사한 **골격**을 매핑 상태별 색으로 보여 줍니다. Blender를 기다리지 않고 매핑을 확인할 수 있습니다.
- 드래그로 회전, 스크롤로 확대합니다. **흔들림**은 모델을 움직여 스프링을 확인합니다.
- **자세**(포즈 테스트)는 무릎 굽히기, 팔 내리기, 팔꿈치 굽히기, 손가락 말기, 고개 돌리고 끄덕이기, 허리를 앞으로 숙이며 비틀기를 강도 슬라이더와 함께 보여 줍니다. 포즈를 따라오지 않는 메시는 매핑이 틀렸다는 뜻입니다. 포즈는 Unity 휴머노이드 머슬 값으로 잡습니다. 머슬 이름은 최소-최대 순서("Front-Back", "Down-Up")라서, -1이 앞 단어(앞으로, 아래로)입니다.
- **표정**에는 검색 가능한 목록이 있고, **본 목록**은 스키닝된 본을 보여 줍니다.

머리글에는 실행 중인 작업과 경과 시간(초)이 나옵니다. 인벤토리는 원본 옆에
`Model.inventory.json`으로, 리포트는 VRM 옆에 저장됩니다. 모델 폴더와 마지막
경로는 다시 시작할 때 복원됩니다.

명령줄 옵션: `-mmd2vrm-library <folder>`, `-mmd2vrm-model <pmx>`,
`-mmd2vrm-tab <0-3>`, `-mmd2vrm-preview <vrm>`.

`mmd2vrm_gui.py`는 예전 Tk 편집기이며, Unity 앱이 이를 대체합니다.

**다시 빌드:** Unity 6000.6.8f1에서 `UnityTool/`을 열고 **MMD2VRM → Build Windows
App**을 고르거나, 다음을 실행합니다.

```powershell
& "C:\Program Files\Unity\Hub\Editor\6000.6.8f1\Editor\Unity.exe" -batchmode -quit `
  -projectPath .\UnityTool -executeMethod BuildConverter.Windows -logFile build.log
```

`BuildConverter.cs`는 `foreach`에 나열된 Python 파일을 빌드에 복사합니다. 새 모듈은
이 목록에 추가하세요.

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
                                   log_path=Path("blender.log")),        # 선택: Blender 출력을 콘솔에서 분리
                 progress=lambda stage, message: print(stage, message))
print(result["details"]["warnings"])

summary = run_batch(Path("assets"), Path("assets/_vrm_batch"), jobs=3)
print(check_vrm(Path("Model.vrm")))
```

`convert()`는 `{output, report, details}`를 돌려주며, `details`는 리포트 딕셔너리입니다.
오류가 나면 조치 방법이 담긴 메시지와 함께 `ConversionError`를 던집니다. 함수들은
UI 상태를 갖지 않으므로 작업 스레드에서 호출해도 됩니다.

## 코드 지도와 확장 가이드

| 파일 | 내용 |
|---|---|
| `mmd2vrm.py` | CLI (argparse) |
| `mmd2vrm_backend.py` | `convert`, `inspect_model`, Blender 하위 프로세스, Blender 단계 캐시(`_blender_stage_key`), 설정 검증, 경고 출력 |
| `blender_import_export.py` | Blender 안에서 실행: 가져오기, 계층 수정, `attach_to_append_followers`, `bake_bone_morphs`, 재질 변환, GLB 내보내기, 인벤토리 |
| `blender_preserve.py` | Blender 안에서 실행: VRM 단계용 PMX 데이터. `physics_graph`(`_joint_stiffness`, `_gravity_power` 포함), `morph_sides`, `material_morph_data`, `uv_morph_data`, `missing_textures` |
| `vrm_injector.py` | VRM 단계: `build_humanoid`, `normalize_tpose`, `ground_model`, `build_look_at`, `build_first_person`, `build_auto_springs`, 표정(`EXPRESSION_ALIASES`, `add_automatic_expressions`, `material_morph_binds`, `uv_morph_binds`), `build_spring_bone`, 알파(`material_uv_alpha`, `classify_alpha`), `humanoid_bones_without_deformation`, `build_warnings`, `inject_vrm` |
| `config_draft.py` | `build_draft`: 인벤토리로 휴머노이드 자동 매핑 |
| `mmd2vrm_batch.py` | `run_batch`, `check_vrm` |
| `mmd2vrm_fbx.py` | FBX 내보내기: `STANDARD_NAMES`(휴머노이드 본 이름 변경), `PRESETS`(엔진별 내보내기 설정), `material_specs`, `texture_folder`, `sidecar`, `export_fbx` |
| `blender_fbx_export.py` | Blender 안에서 실행: VRM 가져오기, 본 이름 변경, T-포즈를 바인드 포즈에 굽기(셰이프 키 포함), 재질을 Principled BSDF로 다시 만들기(`principled_materials`), 텍스처 저장(`write_textures`), FBX 내보내기 |
| `UnityTool/Assets/Editor/MMD2VRMFbxImporter.cs` | Unity FBX 출력과 함께 배포되는 `AssetPostprocessor`. 사이드카의 휴머노이드 매핑과 알파 모드를 적용 |
| `UnityTool/Assets/Editor/FbxImportCheck.cs` | FBX를 텍스처 폴더와 함께 휴머노이드로 가져와 매핑, 텍스처가 붙은 재질, 렌더 모드를 보고하는 배치 모드 검사 |
| `UnityTool/Assets/Runtime/ConverterApp.cs` | 데스크톱 앱 로직(IMGUI): 조사/변환, 설정 처리, 미리보기 로딩. `BoneInfo`는 매핑 검사, `warningTitles`는 한국어 경고 문구, `BuildTestPoses`는 포즈 테스트 정의 |
| `UnityTool/Assets/Runtime/ConverterApp.Layout.cs` | 데스크톱 앱 레이아웃: 모델 목록, 작업 단계, 그룹으로 묶인 매핑 탭(`MappingGroups`), 고급 탭, 골격을 그리는 미리보기, 환경 점검 |
| `UnityTool/Assets/Runtime/WindowFileDrop.cs` | 탐색기에서 끌어다 놓기(Win32 `WM_DROPFILES` 후킹) |
| `UnityTool/Assets/Editor/BuildConverter.cs` | 빌드 스크립트와 앱에 넣을 Python 파일 목록 |
| `docs/conversion-notes.md` | 각 휴리스틱이 왜 그렇게 동작하는지 |

자주 하는 변경의 위치:

| 목표 | 위치 |
|---|---|
| 새 프리셋 이름 별칭 | `vrm_injector.py`의 `EXPRESSION_ALIASES` |
| 초안용 새 본 이름 별칭 | `config_draft.py`의 `find(...)` 호출, `side_names`, `fingers` 표 |
| 알파 기준값 | `ALPHA_OPAQUE_SHARE`, `ALPHA_MASK_PARTIAL_SHARE`, `classify_alpha` |
| 스프링 느낌 | `_joint_stiffness`, `_gravity_power`, `physics_graph`의 `dragForce`/`hitRadius` 줄, 체인 조립은 `build_auto_springs` |
| Blender가 새로 계산해야 하는 것 | Blender 단계에 추가하고, 그것이 읽는 설정을 `_blender_stage_key`가 포함하는지 확인하세요. 그렇지 않으면 캐시된 결과가 낡은 채로 남습니다 |
| 새 PMX 모프 종류 | `blender_preserve.py`에서 추출(`representable`과 `converted`에 추가), `vrm_injector.py`에서 바인드로 변환, `inject_vrm`의 `extra=`로 전달 |
| 새 경고 | `build_warnings`, 그리고 `ConverterApp.cs`의 `warningTitles`에 한국어 제목, 위 경고 표에 한 줄 |
| 새 리포트 항목 | `inject_vrm`의 `report` 딕셔너리, 그리고 위 리포트 표 |
| 새 Python 모듈 | `pyproject.toml`의 `py-modules`와 `BuildConverter.cs` 파일 목록에 추가 |

변경 규칙:

- **모델별 코드 금지.** 한 모델에만 도움이 되는 수정은 그 모델의 설정에 둡니다. 이름 일치보다 스킨 웨이트, 계층, PMX 링크, 형상 같은 근거를 우선하세요. 이름은 후보로만 쓰고 데이터로 확인합니다.
- **좌표.** 모델 공간은 glTF입니다: Y가 위, 모델은 +Z를 바라보고, 캐릭터의 왼쪽이 +X. `import.scale` 0.08이 MMD 단위를 미터로 바꿉니다.
- **VRM 단계는 순수 JSON으로 유지합니다.** Blender가 필요하면 안 되고, GLB 바이너리 청크를 건드리면 안 됩니다. 데이터는 `read_accessor`로 읽습니다.
- 리포트, 경고, README 표, 앱의 `warningTitles`를 맞춰 둡니다. `README.ko.md`는 `README.md`의 한국어판이므로 둘을 함께 고칩니다.

## 변경 사항 테스트

아직 단위 테스트는 없습니다. 회귀 테스트는 다양한 모델을 배치로 돌려서, 변경 전후의
`summary.md`를 비교하는 것입니다.

```powershell
mmd2vrm batch "D:\MMD test models" --output "D:\MMD test models\_vrm_batch" --jobs 3
```

정상 빌드에서 기대하는 결과: `failed` 줄이 없음, `arm_drop_deg`가 0이고
`skinned_hand_drop_deg`가 ±2° 이내, 머리 높이 1.1~1.6m, `humanoid_no_deform`,
`alpha_skipped`, `missing_presets` 경고 없음. 소품은 `skipped`로 나옵니다. 남는
`missing_textures`, `unsupported_morphs`, `partial_morphs` 경고는 원본 데이터에서
옵니다. 새로 생기거나 바뀐 경고는 설명할 수 있어야 변경을 받아들이세요.

FBX 결과는 명령줄에서 Unity로 확인할 수 있습니다. 이 스크립트는 파일을
`MODEL.textures/` 폴더와 함께 `MMD2VRMFbxImporter`로 가져와서, 아바타 유효성, 매핑된
본, 블렌드셰이프 개수, 팔 각도, 루트 변환, 텍스처가 붙은 재질 수, 재질별 렌더 모드를
씁니다.

```powershell
& "C:\Program Files\Unity\Hub\Editor\6000.6.8f1\Editor\Unity.exe" -batchmode -quit -projectPath .\UnityTool `
  -executeMethod FbxImportCheck.Run -fbxCheck D:\out\Model.unity.fbx -fbxCheckOut D:\out\check.json
```

이 검사들은 구조만 봅니다. 눈에 보이는 변경을 끝냈다고 하기 전에, 데스크톱 앱(포즈
테스트, 표정, 흔들림)이나 다른 VRM 뷰어로 결과 몇 개를 직접 열어 보세요.

## LLM 에이전트용 안내

모델을 변환하거나, 사용법을 설명하거나, 도구를 확장하는 AI 어시스턴트를 위한
절입니다.

**사용자를 위해 모델을 변환할 때:**

1. `mmd2vrm inspect MODEL.pmx --output MODEL.inventory.json --draft-output MODEL.config.json`을 실행하고 초안을 엽니다. `draft_review.missing_required_bones`가 비어 있지 않으면 소품 파일이거나 리그가 특이한 이름을 쓰는 것입니다. 그럴 때는 인벤토리의 `armatures[].bone_details`를 읽고 본을 직접 매핑합니다.
2. 원작자와 라이선스 조건을 사용자에게 묻거나 모델의 readme에서 읽어 `vrm.meta`를 채웁니다. 작성자나 권한을 지어내면 안 됩니다.
3. `mmd2vrm convert MODEL.pmx MODEL.vrm --config MODEL.config.json --json`을 실행합니다. 결과의 `details.warnings`에 확인할 것이 나옵니다.
4. [경고 표](#경고-코드와-대처-방법)를 보고 경고를 하나씩 해결합니다. 매핑 문제는 인벤토리의 `weight`가 0보다 큰 본으로 `vrm.human_bones`에서 고칩니다. `convert`를 다시 실행해 경고가 사라졌는지 확인합니다.
5. 남은 경고가 무엇인지, 그리고 구조만 확인했지 모델이 어떻게 보이는지는 확인하지 않았다는 점을 사용자에게 분명히 알립니다.

**"어떻게 하나요"에 답할 때:** 위의 CLI와 설정 절을 인용합니다. 설정 키와 기본값은
그곳에 모두 나와 있습니다. 나와 있지 않은 키를 추측하지 마세요. 모르는 `vrm.meta`
항목은 거부됩니다.

**변환기를 확장할 때:**

1. [코드 지도](#코드-지도와-확장-가이드)와 변경 규칙을 읽습니다.
2. 변경 전에 `batch`를 돌리고 `summary.md`를 저장합니다.
3. 한 모델의 이름이 아니라 모델 데이터에 기대는 일반적인 수정을 합니다.
4. `batch`를 다시 돌리고 두 요약을 줄 단위로 비교합니다.
5. Python이나 C# 파일을 바꿨다면 데스크톱 앱을 다시 빌드합니다.

**조용히 깨지는 것들:**

- 모델 폴더 안의 텍스처 파일 이름을 바꾸면 모델이 깨집니다. PMX는 텍스처를 상대 경로로 참조하기 때문입니다. PMX 파일이나 그 폴더의 이름을 바꾸는 것은 괜찮습니다.
- Pillow가 없는 Python은 알파 검사를 건너뜁니다(`alpha_skipped`).
- 데스크톱 앱은 *앱에 들어 있는* 스크립트 사본을 실행하므로, Python을 바꿔도 앱을 다시 빌드하기 전까지는 앱에 반영되지 않습니다.
- Windows `tar.exe`는 중국어가 아닌 로캘에서 중국어 이름이 든 RAR이나 ZIP 항목을 풀지 못합니다. 이런 파일은 Python `zipfile`로(이름을 cp932나 gbk로 디코드) 풀거나, RAR은 탐색기의 `Shell.Application`으로 풉니다.

## 문제 해결

| 증상 | 원인과 해결 |
|---|---|
| `MMD Tools is not installed for this Blender user` | Blender 5.2에 MMD Tools 확장을 설치하거나 `--mmd-tools-path`를 지정 |
| `Map these required bones before converting` | 초안이 필수 본을 찾지 못함. 인벤토리의 이름으로 `vrm.human_bones`에 매핑 |
| `vrm.meta.authors must be a non-empty array` | 원작자를 채움 |
| `Humanoid hierarchy is invalid: hips must be an ancestor of spine` | `rig.hierarchy_fixes`에 `{ "child": "上半身", "parent": "下半身" }` 추가(두 본의 부모가 같으면 초안이 자동으로 추가) |
| 다리나 팔은 회전하는데 메시가 그대로 | `humanoid_no_deform`: 웨이트가 있는 `D`본 대신 IK 본이 매핑됨 |
| 얼굴이나 머리카락이 비쳐 보이거나 정렬이 이상함 | 리포트의 `material_alpha`를 확인하고 `material_alpha_overrides`를 설정 |
| 윙크가 반대쪽 눈을 감음 | 제보해 주세요. 좌우는 형상으로 정하므로 `morph_sides`의 버그입니다 |
| 다리를 움직이면 발가락이나 엉덩이 장식이 제자리에 남음 | 리포트의 `reparented_bones`를 확인. 비어 있으면 그 본이 부여 조건을 만족하지 않는 것이니, 원본 리그를 확인하거나 `rig.hierarchy_fixes`로 직접 옮김 |
| FBX를 Unity로 가져왔는데 텍스처가 없음 | `MODEL.textures/` 폴더를 FBX와 같은 위치에 함께 넣었는지 확인 |
| 앱이 예전 동작을 함 | 다시 빌드. 앱은 들어 있는 스크립트 사본을 실행합니다 |

## 원본 모델의 라이선스

MMD 모델에는 보통 readme에 자체 이용 조건이 있습니다. 재배포나 상업적 이용을
금지하는 경우가 많고, MMD에서만 쓰도록 허용하는 경우도 있습니다. 변환기는
`vrm.meta`에 넣은 내용을 그대로 옮길 뿐 권한을 확인하지 않습니다. 변환하기 전, 그리고
결과를 공유하기 전에 원본의 조건을 읽으세요.

## 라이선스

MMD2VRM은 [Apache License 2.0](LICENSE)으로 배포됩니다. [NOTICE](NOTICE)도
참고하세요. 라이선스와 고지 파일을 유지하고 바꾼 파일을 표시하면, 상업적 용도를
포함해 사용, 수정, 재배포할 수 있습니다. **어떠한 보증도 없으며**, 사용으로 인한
손해에 대해 저작자는 **책임지지 않습니다**(라이선스 7조와 8조). 법적 효력은 영어
원문 [LICENSE](LICENSE)를 따릅니다.

함께 쓰는 제3자 소프트웨어는 각자의 라이선스를 따릅니다.

| 소프트웨어 | 라이선스 | MMD2VRM이 쓰는 방식 |
|---|---|---|
| Blender | GPL-3.0-or-later | Blender 단계 스크립트를 실행. 포함하지 않음 |
| MMD Tools | GPL-3.0-or-later | 실행 중에 Blender 안에서 불러옴. 포함하지 않음 |
| UniVRM / UniGLTF | MIT | 데스크톱 앱용으로 Unity Package Manager가 받아옴. 이 저장소에 포함하지 않음 |
| Pillow | MIT-CMU (HPND) | Python 의존성 |

Apache-2.0은 GPLv3와 호환되므로, Blender 단계 스크립트를 GPL 소프트웨어와 함께
실행할 수 있습니다. Blender나 MMD Tools를 포함한 묶음을 배포하는 사람은 그 부분에
대해 GPL도 따라야 합니다.
