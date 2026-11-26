using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Text;
using System.Threading;
using Newtonsoft.Json.Linq;
using UniVRM10;
using UnityEngine;

public sealed class ConverterApp : MonoBehaviour
{
    private string python = "python";
    private string blender = @"C:\Program Files\Blender Foundation\Blender 5.2\blender.exe";
    private string addon = "", source = "", configPath = "", output = "", vrmPath = "";
    private string status = "원본 파일 경로를 입력하거나 기존 VRM을 열어보세요.";
    private string log = "", filter = "", json = "";
    private string conversionFeedback = "";
    private string cli;
    private readonly PathPicker picker = new();
    private int tab;
    private float formWidth;
    private Vector2 scroll, boneScroll;
    private Font font;
    private GUIStyle pathInputStyle;
    private JObject config, inventory;
    private string loadedConfigPath;
    private string authorInput = "";
    private static readonly string[] requiredBones = {
        "hips", "spine", "head", "leftUpperArm", "leftLowerArm", "leftHand",
        "rightUpperArm", "rightLowerArm", "rightHand", "leftUpperLeg", "leftLowerLeg",
        "leftFoot", "rightUpperLeg", "rightLowerLeg", "rightFoot"
    };
    private string inventorySource, inventoryPath, generatedVrm, reportPath;
    private string selectedModel;
    private Process worker;
    private bool workerConverts;
    private string workerError;
    private int repeatedSamplerWarnings;
    private Action onSuccess;
    private string temporaryFile;
    private readonly ConcurrentQueue<string> messages = new();
    private readonly CancellationTokenSource lifetime = new();
    private Camera viewCamera;
    private RenderTexture view;
    private Material rigOverlay;
    private Vrm10Instance model;
    private ExpressionKey[] previewExpressions = Array.Empty<ExpressionKey>();
    private int expressionIndex;
    private float expressionWeight;
    private bool swayPreview;
    private Quaternion modelRestRotation;
    private bool loading, showRig = true, showMesh = true, orbiting;
    private List<Transform> bones = new();
    private readonly Dictionary<Transform, string> roles = new();
    private Transform selectedBone;
    private HumanPoseHandler poseHandler;
    private HumanPose restPose;
    private readonly List<(Transform bone, Vector3 position, Quaternion rotation)> restTransforms = new();
    private int poseIndex;
    private float poseAmount;
    private static readonly string[] poseLabels = { "무릎", "팔 내리기", "팔꿈치", "손가락", "고개", "허리" };
    private static readonly (string muscle, float target)[][] poseMuscles = BuildTestPoses();

    /// <summary>Humanoid muscle targets per test pose. A bone mapped to the wrong joint shows up as mesh that does not follow.</summary>
    private static (string muscle, float target)[][] BuildTestPoses()
    {
        var sides = new[] { "Left", "Right" };
        var fingers = new[] { "Thumb", "Index", "Middle", "Ring", "Little" };
        return new[]
        {
            sides.SelectMany(s => new[] { ($"{s} Upper Leg Front-Back", 1f), ($"{s} Lower Leg Stretch", -1f) }).ToArray(),
            sides.Select(s => ($"{s} Arm Down-Up", -1f)).ToArray(),
            sides.Select(s => ($"{s} Forearm Stretch", -1f)).ToArray(),
            sides.SelectMany(s => fingers.SelectMany(f => Enumerable.Range(1, 3).Select(i => ($"{s} {f} {i} Stretched", -1f)))).ToArray(),
            new[] { ("Head Turn Left-Right", 1f), ("Neck Turn Left-Right", 1f), ("Head Nod Down-Up", -1f) },
            new[] { ("Spine Front-Back", 1f), ("Chest Front-Back", 1f), ("UpperChest Front-Back", 1f), ("Spine Twist Left-Right", 1f) },
        };
    }

    private void ApplyTestPose()
    {
        foreach (var (bone, position, rotation) in restTransforms)
            if (bone != null) bone.SetLocalPositionAndRotation(position, rotation);
        if (poseHandler == null || poseAmount <= 0) return;
        var pose = restPose;
        pose.muscles = (float[])restPose.muscles.Clone();
        foreach (var (muscle, target) in poseMuscles[poseIndex])
        {
            int index = Array.IndexOf(HumanTrait.MuscleName, muscle);
            if (index >= 0) pose.muscles[index] = Mathf.Lerp(restPose.muscles[index], target, poseAmount);
        }
        poseHandler.SetHumanPose(ref pose);
    }
    private Bounds previewBounds;
    private float yaw = 180, pitch = 8, zoom = 1;

    private void Start()
    {
        Application.targetFrameRate = 60;
        var bundled = Path.Combine(Application.streamingAssetsPath, "CLI", "mmd2vrm.py");
        cli = File.Exists(bundled) ? bundled : Path.GetFullPath(Path.Combine(Application.dataPath, "../../mmd2vrm.py"));
        font = Font.CreateDynamicFontFromOSFont(new[] { "Malgun Gothic", "Segoe UI" }, 15);
        viewCamera = new GameObject("Preview camera").AddComponent<Camera>();
        viewCamera.enabled = false;
        viewCamera.clearFlags = CameraClearFlags.SolidColor;
        viewCamera.backgroundColor = new Color32(18, 24, 34, 255);
        viewCamera.fieldOfView = 32;
        rigOverlay = new Material(Resources.Load<Shader>("RigOverlay"));
        RenderSettings.ambientLight = new Color(.62f, .65f, .72f);
        var light = new GameObject("Preview light").AddComponent<Light>();
        light.type = LightType.Directional;
        light.intensity = 1;
        light.transform.rotation = Quaternion.Euler(30, 155, 0);
        RestoreResults();
        if (File.Exists(CleanPath(source))) selectedModel = Path.GetFullPath(CleanPath(source));
        var arguments = Environment.GetCommandLineArgs();
        int previewArgument = Array.IndexOf(arguments, "-mmd2vrm-preview");
        if (previewArgument >= 0 && previewArgument + 1 < arguments.Length)
        {
            vrmPath = arguments[previewArgument + 1];
            LoadPreview(vrmPath);
        }
        else if (generatedVrm != null) LoadPreview(generatedVrm);
        int browseArgument = Array.IndexOf(arguments, "-mmd2vrm-browse");
        if (browseArgument >= 0)
        {
            int pathArgument = browseArgument + 1;
            bool pickFolder = pathArgument < arguments.Length && arguments[pathArgument] == "--addon-folder";
            if (pickFolder) pathArgument++;
            string field = pickFolder ? "MMD Tools 폴더 (선택)" : "원본 PMX / PMD";
            picker.Open(field, field, pickFolder ? null : "*.pmx;*.pmd",
                pathArgument < arguments.Length ? arguments[pathArgument] : "");
        }
    }

    private void Update()
    {
        if (swayPreview && model != null)
        {
            float time = Time.unscaledTime;
            model.transform.rotation = modelRestRotation * Quaternion.Euler(0, Mathf.Sin(time * 2.5f) * 22f, 0);
        }
        picker.Poll(message => status = message);
        var saveConfigPath = picker.Take("save-config");
        if (saveConfigPath != null) RunUi(() => SaveConfig(saveConfigPath));
        DrainWorkerOutput();
        if (worker == null || !worker.HasExited) return;
        worker.WaitForExit();
        DrainWorkerOutput();
        int exitCode = worker.ExitCode;
        worker.Dispose();
        worker = null;
        try
        {
            if (exitCode != 0)
            {
                status = workerError ?? $"CLI 종료 코드 {exitCode}. 작업 로그를 확인하세요.";
                if (workerConverts) conversionFeedback = status;
            }
            else onSuccess?.Invoke();
        }
        catch (Exception ex)
        {
            status = ex.Message;
            if (workerConverts) conversionFeedback = status;
        }
        finally { onSuccess = null; ClearTemporaryFile(); }
    }

    private void DrainWorkerOutput()
    {
        const string samplerWarning = "More than one shader node tex image used for a texture.";
        const string errorPrefix = "[mmd2vrm] ERROR:";
        while (messages.TryDequeue(out var line))
        {
            if (line.IndexOf(samplerWarning, StringComparison.Ordinal) >= 0 && ++repeatedSamplerWarnings > 1)
                continue;
            if (line.StartsWith(errorPrefix, StringComparison.Ordinal))
                workerError = line.Substring(errorPrefix.Length).Trim();
            log += line + "\n";
            if (log.Length > 16000)
            {
                int boundary = log.IndexOf('\n', log.Length - 12000);
                if (boundary >= 0) log = log.Substring(boundary + 1);
            }
        }
    }

    private void OnDestroy()
    {
        lifetime.Cancel();
        if (worker == null) ClearTemporaryFile();
        else
        {
            // Let an in-flight Blender conversion finish even if the window closes.
            var process = worker;
            var path = temporaryFile;
            process.Exited += (_, _) =>
            {
                if (path != null) TryDelete(path);
                process.Dispose();
            };
            process.EnableRaisingEvents = true;
        }
        if (view != null) { viewCamera.targetTexture = null; view.Release(); Destroy(view); }
        if (rigOverlay != null) Destroy(rigOverlay);
        poseHandler?.Dispose();
    }

    private void OnGUI()
    {
        if (viewCamera == null) return;
        GUI.skin.font = font;
        pathInputStyle ??= new GUIStyle(GUI.skin.textField) { wordWrap = true };
        float scale = Mathf.Min(1.25f, Screen.width / 1080f, Screen.height / 650f);
        GUI.matrix = Matrix4x4.Scale(new Vector3(scale, scale, 1));
        float width = Screen.width / scale, height = Screen.height / scale;
        Fill(new Rect(0, 0, width, height), new Color32(25, 31, 43, 255));
        GUI.Label(new Rect(20, 14, width - 40, 28), "MMD2VRM  /  변환 작업대", new GUIStyle(GUI.skin.label) { fontSize = 20 });
        GUI.Label(new Rect(20, 46, width - 40, 27), status);

        float sidebar = Mathf.Clamp(width * .39f, 390, 560);
        formWidth = sidebar - 26;
        tab = GUI.Toolbar(new Rect(20, 82, sidebar, 27), tab, new[] { "변환", "본 매핑", "재질", "설정 JSON", "결과" });
        bool showConversionActions = tab == 0;
        float formBottom = height - (showConversionActions ? 100 : 20);
        GUILayout.BeginArea(new Rect(20, 116, sidebar, formBottom - 116));
        scroll = GUILayout.BeginScrollView(scroll);
        if (tab == 0) DrawConversion();
        else if (tab == 1) DrawMappings();
        else if (tab == 2) DrawMaterials();
        else if (tab == 3) DrawJson();
        else DrawResults();
        GUILayout.EndScrollView();
        GUILayout.EndArea();
        if (showConversionActions)
            DrawConversionActions(new Rect(20, formBottom + 8, formWidth, 80));

        float previewX = 38 + sidebar;
        float right = width - previewX - 20;
        float pathWidth = right - 159;
        float pathHeight = PathInputHeight(vrmPath, pathWidth);
        float previewTop = 125 + pathHeight + (previewExpressions.Length > 0 ? 30 : 0);
        var rect = new Rect(previewX, previewTop, right, Mathf.Max(130, height - previewTop - 152));
        GUILayout.BeginArea(new Rect(previewX, 82, right, previewTop - 86));
        GUILayout.BeginHorizontal();
        var selectedVrm = picker.Take("vrm-preview");
        if (selectedVrm != null)
        {
            GUI.FocusControl(null);
            vrmPath = selectedVrm;
            if (!loading) LoadPreview(vrmPath);
        }
        vrmPath = DrawPathInput(vrmPath, pathWidth, pathHeight);
        using (new GuiDisabled(loading || worker != null || picker.IsOpen))
            if (GUILayout.Button("찾기", GUILayout.Width(54)))
                RunUi(() => picker.Open("vrm-preview", "VRM 파일 열기", "*.vrm", vrmPath));
        using (new GuiDisabled(loading || worker != null || !File.Exists(CleanPath(vrmPath))))
            if (GUILayout.Button("VRM 열기", GUILayout.Width(85))) LoadPreview(CleanPath(vrmPath));
        GUILayout.EndHorizontal();
        GUILayout.BeginHorizontal();
        showMesh = GUILayout.Toggle(showMesh, "모델", GUILayout.Width(70));
        showRig = GUILayout.Toggle(showRig, "본", GUILayout.Width(58));
        using (new GuiDisabled(model == null))
        {
            bool nextSway = GUILayout.Toggle(swayPreview, "흔들림 확인", GUILayout.Width(100));
            if (nextSway != swayPreview)
            {
                swayPreview = nextSway;
                if (!swayPreview && model != null) model.transform.rotation = modelRestRotation;
            }
        }
        GUILayout.FlexibleSpace();
        if (GUILayout.Button("시점 초기화", GUILayout.Width(105))) { yaw = 180; pitch = 8; zoom = 1; }
        GUILayout.EndHorizontal();
        if (previewExpressions.Length > 0) DrawExpressionPreview(right);
        GUILayout.EndArea();
        DrawPreview(rect);

        GUILayout.BeginArea(new Rect(previewX, rect.yMax + 8, right, height - rect.yMax - 20));
        if (poseHandler != null)
        {
            GUILayout.BeginHorizontal();
            GUILayout.Label("자세 테스트", GUILayout.Width(78));
            int nextPose = GUILayout.Toolbar(poseIndex, poseLabels, GUILayout.Width(Mathf.Min(420, right - 190)));
            float nextAmount = GUILayout.HorizontalSlider(poseAmount, 0, 1, GUILayout.Width(90));
            if (nextPose != poseIndex || !Mathf.Approximately(nextAmount, poseAmount))
            {
                poseIndex = nextPose;
                poseAmount = nextAmount;
                ApplyTestPose();
            }
            GUILayout.EndHorizontal();
        }
        GUILayout.Label($"스키닝 본 {bones.Count}개" + (selectedBone != null ? $"  ·  {selectedBone.name}" : "") +
                        (poseHandler != null ? "  ·  자세를 적용했을 때 따라오지 않는 메시는 본 매핑을 확인하세요." : ""));
        boneScroll = GUILayout.BeginScrollView(boneScroll);
        foreach (var bone in bones)
        {
            roles.TryGetValue(bone, out var role);
            if (GUILayout.Button($"{role ?? "—"}   {bone.name}   ←   {bone.parent?.name}", GUILayout.Width(right - 28))) selectedBone = bone;
        }
        GUILayout.EndScrollView();
        GUILayout.EndArea();
    }

    private void DrawExpressionPreview(float width)
    {
        GUILayout.BeginHorizontal();
        GUILayout.Label("표정", GUILayout.Width(37));
        if (GUILayout.Button("‹", GUILayout.Width(29))) SelectExpression(-1);
        if (GUILayout.Button("›", GUILayout.Width(29))) SelectExpression(1);
        var expression = previewExpressions[expressionIndex];
        GUILayout.Label($"{expression.Name}  ({expressionIndex + 1}/{previewExpressions.Length})",
            GUILayout.Width(Mathf.Max(70, width - 247)));
        float next = GUILayout.HorizontalSlider(expressionWeight, 0, 1, GUILayout.Width(80));
        if (GUILayout.Button("초기화", GUILayout.Width(56))) next = 0;
        if (!Mathf.Approximately(next, expressionWeight))
        {
            expressionWeight = next;
            model.Runtime.Expression.SetWeight(expression, expressionWeight);
        }
        GUILayout.EndHorizontal();
    }

    private void SelectExpression(int offset)
    {
        model.Runtime.Expression.SetWeight(previewExpressions[expressionIndex], 0);
        expressionWeight = 0;
        expressionIndex = (expressionIndex + offset + previewExpressions.Length) % previewExpressions.Length;
    }

    private void DrawConversion()
    {
        Field("원본 PMX / PMD", ref source, "*.pmx;*.pmd");
        if (File.Exists(CleanPath(source)))
        {
            string resolved = Path.GetFullPath(CleanPath(source));
            if (!string.Equals(selectedModel, resolved, StringComparison.OrdinalIgnoreCase))
                RunUi(() => SetSourceModel(resolved));
        }
        Field("변환 설정 JSON", ref configPath, "*.json", onPicked: LoadConfig);
        GUILayout.BeginHorizontal();
        float actionWidth = (formWidth - 12) / 3;
        if (GUILayout.Button("설정 불러오기", GUILayout.Width(actionWidth))) RunConversionUi(LoadConfigFromForm);
        if (GUILayout.Button("예제 열기", GUILayout.Width(actionWidth))) RunUi(() =>
        {
            var example = ParseConfig(File.ReadAllText(Path.Combine(Path.GetDirectoryName(cli), "config.example.json")));
            configPath = "";
            SetConfig(example, "");
            status = "예제 설정을 열었습니다. 모델에 맞게 수정하세요.";
        });
        if (GUILayout.Button("설정 저장", GUILayout.Width(actionWidth))) RunUi(() =>
        {
            RequireCurrentConfig();
            var suggested = CleanPath(configPath);
            if (suggested.Length == 0 && File.Exists(CleanPath(source)))
                suggested = Path.ChangeExtension(CleanPath(source), ".config.json");
            picker.Open("save-config", "변환 설정 저장", "*.json", suggested, save: true);
        });
        GUILayout.EndHorizontal();
        if (HasCurrentConfig())
            GUILayout.Label(loadedConfigPath.Length == 0 ? "현재 설정: 저장 전" : "현재 설정: " + Path.GetFileName(loadedConfigPath),
                new GUIStyle(GUI.skin.label) { wordWrap = true }, GUILayout.Width(formWidth));
        if (HasCurrentConfig())
        {
            GUILayout.Label("원본 작성자 (필수, 여러 명이면 ; 로 구분)");
            string entered = GUILayout.TextField(authorInput, GUILayout.Width(formWidth));
            if (entered != authorInput)
            {
                authorInput = entered;
                config["vrm"]["meta"]["authors"] = new JArray(entered.Split(';').Select(name => name.Trim()).Where(name => name.Length > 0));
                conversionFeedback = "";
            }
            var settings = (JObject)config["vrm"];
            bool preserve = (bool?)settings["preserve_all_morphs"] ?? true;
            bool nextPreserve = GUILayout.Toggle(preserve, "정점 모프 보존 및 VRM 표정 자동 연결");
            if (nextPreserve != preserve) settings["preserve_all_morphs"] = nextPreserve;
            bool autoSpring = (bool?)settings["auto_spring_bones"] ?? true;
            bool nextSpring = GUILayout.Toggle(autoSpring, "MMD 물리를 Spring Bone으로 근사");
            if (nextSpring != autoSpring) settings["auto_spring_bones"] = nextSpring;
        }
        if (File.Exists(CleanPath(source)) && !File.Exists(Path.ChangeExtension(CleanPath(source), ".config.json")))
            using (new GuiDisabled(worker != null || picker.IsOpen))
                if (GUILayout.Button("설정 초안 만들기", GUILayout.Width(formWidth))) RunUi(Inspect);
        Field("출력 VRM", ref output, "*.vrm", save: true);
        GUILayout.Label("변환 보고서는 VRM과 같은 폴더에 저장됩니다.",
            new GUIStyle(GUI.skin.label) { wordWrap = true }, GUILayout.Width(formWidth));
        Field("Python 실행 파일", ref python, "*.exe");
        Field("Blender 실행 파일", ref blender, "*.exe");
        Field("MMD Tools 폴더 (선택)", ref addon, folder: true);
        string expectedInventory = ExpectedInventoryPath(source);
        if (expectedInventory != null)
        {
            GUILayout.Label("조사 결과 저장 위치");
            GUILayout.Label(expectedInventory, new GUIStyle(GUI.skin.label) { wordWrap = true }, GUILayout.Width(formWidth));
        }
        using (new GuiDisabled(worker != null || loading))
            if (expectedInventory != null && File.Exists(expectedInventory))
                if (GUILayout.Button("저장된 조사 결과 열기")) RunUi(() => OpenSavedInventory(source));
        GUILayout.Space(10);
        GUILayout.Label("작업 로그");
        if (repeatedSamplerWarnings > 1)
            GUILayout.Label($"Blender 텍스처 샘플러 경고 로그 {repeatedSamplerWarnings}줄을 한 번만 표시합니다.",
                new GUIStyle(GUI.skin.label) { wordWrap = true }, GUILayout.Width(formWidth));
        GUILayout.TextArea(log, GUILayout.Width(formWidth), GUILayout.MinHeight(150));
    }

    private void DrawConversionActions(Rect area)
    {
        float inspectWidth = area.width * .42f;
        using (new GuiDisabled(worker != null || loading || picker.IsOpen))
        {
            if (GUI.Button(new Rect(area.x, area.y, inspectWidth, 35), "모델 조사")) RunUi(Inspect);
            if (GUI.Button(new Rect(area.x + inspectWidth + 6, area.y, area.width - inspectWidth - 6, 35), "VRM 변환"))
                RunConversionUi(BeginConversion);
        }
        var hint = conversionFeedback.Length > 0 ? conversionFeedback : ConversionHint();
        GUI.Label(new Rect(area.x, area.y + 40, area.width, area.height - 40), hint,
            new GUIStyle(GUI.skin.label) { wordWrap = true, alignment = TextAnchor.UpperLeft });
    }

    private void DrawMappings()
    {
        if (!HasCurrentConfig()) { GUILayout.Label("변환 탭에서 설정을 불러오세요."); return; }
        var map = GetObject(GetObject(config, "vrm"), "human_bones");
        var info = CurrentBoneInfo();
        using (new GuiDisabled(worker != null || info == null || picker.IsOpen))
            if (GUILayout.Button("자동 매핑으로 다시 채우기 (메타 · 재질 설정은 유지)", GUILayout.Width(formWidth)))
                RunUi(FillAutomaticMapping);
        if (info == null)
            GUILayout.Label("모델을 조사하면 매핑 검증과 본 가중치가 표시됩니다.", Wrapped(), GUILayout.Width(formWidth));
        else
        {
            int problems = map.Properties().Count(p => info.Check((string)p.Value, map).level > 0);
            Status(problems == 0 ? "모든 매핑이 메시를 변형하는 본을 가리킵니다." : $"확인이 필요한 매핑 {problems}개",
                problems == 0 ? 0 : 1);
        }
        GUILayout.Label("휴머노이드 역할 → 원본 본 이름");
        foreach (HumanBodyBones role in Enum.GetValues(typeof(HumanBodyBones)))
        {
            if (role == HumanBodyBones.LastBone) continue;
            var name = RoleName(role);
            var value = (string)map[name] ?? "";
            string next = value;
            Field(name, ref next);
            if (value != next)
            {
                if (next.Length == 0) map.Remove(name); else map[name] = next;
                conversionFeedback = "";
            }
            if (info != null && next.Length > 0)
            {
                var (level, message) = info.Check(next, map);
                if (level > 0) Status(message, level);
            }
        }
        GUILayout.Space(8);
        GUILayout.Label("원본 본 검색 · 가중치 0인 본은 흐리게 표시됩니다");
        filter = GUILayout.TextField(filter, GUILayout.Width(formWidth));
        if (info == null) return;
        var previous = GUI.color;
        foreach (var name in info.Names.Where(n => n.IndexOf(filter, StringComparison.OrdinalIgnoreCase) >= 0).Take(80))
        {
            float weight = info.Weight[name];
            GUI.color = weight > 0 ? previous : new Color(previous.r, previous.g, previous.b, .45f);
            string label = $"{name}   ·   가중치 {weight:F0}   ·   부모 {info.ParentOf(name) ?? "없음"}";
            if (GUILayout.Button(label, GUILayout.Width(formWidth))) GUIUtility.systemCopyBuffer = name;
        }
        GUI.color = previous;
        GUILayout.Label("본 이름을 클릭하면 복사됩니다.");
    }

    private BoneInfo cachedBoneInfo;
    private JObject cachedBoneInventory;

    private BoneInfo CurrentBoneInfo()
    {
        var current = CurrentInventory();
        if (current == null) return null;
        if (!ReferenceEquals(current, cachedBoneInventory))
        {
            cachedBoneInventory = current;
            cachedBoneInfo = BoneInfo.From(current);
        }
        return cachedBoneInfo;
    }

    private void FillAutomaticMapping()
    {
        RequireCurrentConfig();
        if (CurrentInventory() == null || inventoryPath == null || !File.Exists(inventoryPath))
            throw new InvalidOperationException("먼저 모델을 조사하세요.");
        string draftPath = Path.Combine(Path.GetTempPath(), $"mmd2vrm-draft-{Guid.NewGuid():N}.json");
        temporaryFile = draftPath;
        StartWorker(new[] { "draft", inventoryPath, "--output", draftPath, "--source", inventorySource }, () =>
        {
            var draft = JObject.Parse(File.ReadAllText(draftPath));
            config["vrm"]["human_bones"] = draft["vrm"]["human_bones"].DeepClone();
            var fixes = draft["rig"]?["hierarchy_fixes"];
            if (fixes != null) GetObject(config, "rig")["hierarchy_fixes"] = fixes.DeepClone();
            else (config["rig"] as JObject)?.Remove("hierarchy_fixes");
            json = config.ToString();
            conversionFeedback = "";
            int count = ((JObject)config["vrm"]["human_bones"]).Count;
            status = $"자동 매핑으로 휴머노이드 본 {count}개를 채웠습니다. 설정 저장을 눌러 보관하세요.";
        });
        status = "자동 매핑을 만드는 중…";
    }

    private static GUIStyle Wrapped() => new(GUI.skin.label) { wordWrap = true };

    /// <summary>A coloured note under a field: level 0 = fine, 1 = check this, 2 = broken.</summary>
    private void Status(string message, int level)
    {
        var previous = GUI.contentColor;
        GUI.contentColor = level == 0 ? new Color(.55f, .9f, .6f) : level == 1 ? new Color(1f, .82f, .35f) : new Color(1f, .5f, .45f);
        GUILayout.Label(message, Wrapped(), GUILayout.Width(formWidth));
        GUI.contentColor = previous;
    }

    /// <summary>Bone hierarchy and skin weights from the model inventory, for validating mappings.</summary>
    private sealed class BoneInfo
    {
        public readonly Dictionary<string, float> Weight = new();
        private readonly Dictionary<string, string> parents = new();
        private readonly Dictionary<string, List<string>> children = new();
        public string[] Names = Array.Empty<string>();

        public static BoneInfo From(JObject inventory)
        {
            var info = new BoneInfo();
            var armature = (inventory["armatures"] as JArray)?.OfType<JObject>()
                .OrderByDescending(a => (a["bone_details"] as JArray)?.Sum(b => (float?)b["weight"] ?? 0) ?? 0)
                .FirstOrDefault();
            if (armature?["bone_details"] is not JArray details) return info;
            foreach (var bone in details.OfType<JObject>())
            {
                var name = (string)bone["name"];
                if (string.IsNullOrEmpty(name)) continue;
                info.Weight[name] = (float?)bone["weight"] ?? 0;
                var parent = (string)bone["parent"];
                if (parent == null) continue;
                info.parents[name] = parent;
                if (!info.children.TryGetValue(parent, out var list)) info.children[parent] = list = new List<string>();
                list.Add(name);
            }
            info.Names = info.Weight.Keys.OrderBy(n => n, StringComparer.Ordinal).ToArray();
            return info;
        }

        public string ParentOf(string name) => parents.TryGetValue(name, out var parent) ? parent : null;

        /// <summary>Does this bone, or anything below it before the next mapped bone, carry skin weight?</summary>
        public (int level, string message) Check(string bone, JObject map)
        {
            if (string.IsNullOrEmpty(bone)) return (0, "");
            if (!Weight.ContainsKey(bone)) return (2, $"없음: '{bone}'은(는) 조사 결과에 없는 본입니다.");
            var mapped = new HashSet<string>(map.Properties().Select(p => (string)p.Value).Where(v => v != null && v != bone));
            var stack = new Stack<string>();
            stack.Push(bone);
            while (stack.Count > 0)
            {
                var current = stack.Pop();
                if (Weight.TryGetValue(current, out var weight) && weight > 0) return (0, "정상");
                if (!children.TryGetValue(current, out var list)) continue;
                foreach (var child in list)
                    if (!mapped.Contains(child)) stack.Push(child);
            }
            string twin = Weight.Keys.FirstOrDefault(n => n != bone && n.Replace("D", "") == bone && Weight[n] > 0);
            return (1, "주의: 이 구간은 메시를 움직이지 않습니다 (가중치 0)." + (twin != null ? $" '{twin}'을(를) 확인하세요." : ""));
        }
    }

    private void DrawMaterials()
    {
        var modelInventory = CurrentInventory();
        if (modelInventory != null && GUILayout.Button("조사 결과 파일 보기", GUILayout.Width(formWidth))) tab = 4;
        if (!HasCurrentConfig() || modelInventory == null)
        {
            GUILayout.Label("설정을 불러오고 원본 모델을 조사하세요.");
            return;
        }
        var overrides = GetObject(config, "material_alpha_overrides");
        var modes = new[] { "자동", "OPAQUE", "MASK", "BLEND" };
        var decisions = LastAlphaDecisions(modelInventory);
        GUILayout.Label(decisions != null
                ? "'자동' 옆에는 마지막 변환에서 자동 판정이 고른 값과 근거가 표시됩니다."
                : "변환을 한 번 하면 '자동'이 고른 값과 근거가 여기에 표시됩니다.", Wrapped(), GUILayout.Width(formWidth));
        foreach (var entry in modelInventory["materials"] ?? new JArray())
        {
            var name = (string)entry["name"];
            if (string.IsNullOrEmpty(name)) continue;
            var previous = overrides[name];
            var mode = previous is JObject settings ? (string)settings["mode"] : (string)previous;
            int current = Mathf.Max(0, Array.IndexOf(modes, mode));
            GUILayout.Label(name, GUILayout.Width(formWidth));
            if (decisions?[name] is JObject decision)
                GUILayout.Label("    마지막 변환: " + DescribeAlpha(decision), Wrapped(), GUILayout.Width(formWidth));
            int next = GUILayout.Toolbar(current, modes);
            if (next != current)
            {
                if (next == 0) overrides.Remove(name);
                else overrides[name] = modes[next];
            }
            if (next == 2)
            {
                float cutoff = overrides[name] is JObject mask ? (float?)mask["cutoff"] ?? .5f : .5f;
                GUILayout.Label($"Alpha cutoff  {cutoff:F2}");
                float changed = GUILayout.HorizontalSlider(cutoff, 0, 1);
                if (!Mathf.Approximately(cutoff, changed)) overrides[name] = new JObject { ["mode"] = "MASK", ["cutoff"] = changed };
            }
        }
    }

    /// <summary>The last report's alpha decisions, if that report belongs to the inspected model.</summary>
    private JObject LastAlphaDecisions(JObject modelInventory)
    {
        if (CurrentReport()?["material_alpha"] is not JObject decisions) return null;
        var names = (modelInventory["materials"] as JArray)?.Select(m => (string)m["name"]).Where(n => n != null).ToArray()
                    ?? Array.Empty<string>();
        int known = names.Count(n => decisions[n] != null);
        return names.Length > 0 && known * 2 >= names.Length ? decisions : null;
    }

    private static string DescribeAlpha(JObject decision)
    {
        string mode = (string)decision["mode"] ?? "?";
        string reason = (string)decision["source"] switch
        {
            "override" => "설정에서 지정",
            "uv_area" => "재질이 쓰는 UV 영역의 알파로 판정",
            "whole_texture" => "텍스처 전체 알파로 판정",
            "material_morph" => "재질 모프가 투명도를 바꾸므로 알파 사용",
            "no_texture" => "텍스처 없음",
            _ => "",
        };
        if (decision["opaque"] != null)
            reason += $" · 불투명 {(float)decision["opaque"] * 100:F0}% · 투명 {(float)decision["clear"] * 100:F0}%";
        return $"{mode} ({reason})";
    }

    private void DrawJson()
    {
        GUILayout.BeginHorizontal();
        if (GUILayout.Button("현재 설정 가져오기")) json = HasCurrentConfig() ? config.ToString() : "";
        if (GUILayout.Button("편집 내용 적용")) RunUi(() =>
        {
            var edited = ParseConfig(json);
            if (!HasCurrentConfig()) configPath = "";
            SetConfig(edited, HasCurrentConfig() ? loadedConfigPath : "");
            status = "JSON 편집 내용을 변환 설정에 적용했습니다.";
        });
        GUILayout.EndHorizontal();
        json = GUILayout.TextArea(json, GUILayout.Width(formWidth), GUILayout.MinHeight(450));
    }

    private void Inspect()
    {
        string input = ExistingFile(source, "PMX/PMD");
        string result = ExpectedInventoryPath(input);
        string draftPath = Path.ChangeExtension(input, ".config.json");
        bool createDraft = !File.Exists(draftPath);
        string staging = Path.Combine(Path.GetTempPath(), $"mmd2vrm-{Guid.NewGuid():N}.json");
        temporaryFile = staging;
        var command = new List<string> { "inspect", input, "--output", staging };
        if (createDraft) command.AddRange(new[] { "--draft-output", draftPath });
        StartWorker(command.ToArray(), () =>
        {
            var text = File.ReadAllText(staging);
            var data = JObject.Parse(text);
            Directory.CreateDirectory(Path.GetDirectoryName(result));
            File.WriteAllText(result, text, new UTF8Encoding(false));
            SetInventory(data, result, input, showResults: true);
            log += "\n[mmd2vrm] 조사 결과 저장: " + result + "\n";
            status = "조사 결과를 저장했습니다.";
            if (createDraft && File.Exists(draftPath))
            {
                status = "조사 결과와 설정 초안을 원본 옆에 저장했습니다.";
                if (File.Exists(CleanPath(source)) &&
                    string.Equals(Path.GetFullPath(CleanPath(source)), input, StringComparison.OrdinalIgnoreCase) &&
                    !HasCurrentConfig() && string.IsNullOrWhiteSpace(configPath))
                {
                    LoadConfig(draftPath);
                    status = "설정 초안을 만들었습니다. 원본 작성자와 본 매핑을 확인하세요.";
                }
                conversionFeedback = "";
            }
        });
        status = "모델 조사 중 · " + Path.GetFileName(result);
    }

    private static string ExpectedInventoryPath(string modelPath)
    {
        string path = CleanPath(modelPath);
        if (path.Length == 0) return null;
        try { return Path.ChangeExtension(Path.GetFullPath(path), ".inventory.json"); }
        catch (Exception ex) when (ex is ArgumentException || ex is IOException || ex is NotSupportedException) { return null; }
    }

    private void SetSourceModel(string path)
    {
        bool replacing = selectedModel != null;
        selectedModel = path;
        conversionFeedback = "";
        if (replacing || string.IsNullOrWhiteSpace(output)) output = Path.ChangeExtension(path, ".vrm");
        if (replacing)
        {
            configPath = "";
            loadedConfigPath = null;
            config = null;
            json = "";
        }
        string stored = ExpectedInventoryPath(path);
        if (File.Exists(stored))
        {
            OpenSavedInventory(path, showResults: false);
            status = "원본 옆에 저장된 조사 결과를 불러왔습니다.";
        }
    }

    private string ConversionHint()
    {
        if (worker != null) return workerConverts ? "VRM 변환 중입니다." : "모델 조사가 끝나면 변환할 수 있습니다.";
        if (loading) return "VRM 미리보기를 불러오는 중입니다.";
        if (!File.Exists(CleanPath(source))) return "먼저 원본 PMX / PMD 파일을 선택하세요.";
        if (!File.Exists(CleanPath(blender))) return "Blender 실행 파일 경로를 확인하세요.";
        if (HasCurrentConfig()) return ConfigReviewMessage(config) ?? "";
        if (!string.IsNullOrWhiteSpace(configPath)) return "변환할 때 입력한 설정 경로에서 파일을 읽습니다.";
        string sibling = Path.ChangeExtension(CleanPath(source), ".config.json");
        return File.Exists(sibling)
            ? Path.GetFileName(sibling) + " 설정을 자동으로 사용합니다."
            : "변환 설정이 없습니다. 모델을 조사해 설정 초안을 만듭니다.";
    }

    private void BeginConversion()
    {
        string input = ExistingFile(source, "PMX/PMD");
        ExistingFile(blender, "Blender");
        if (HasCurrentConfig())
        {
            ConvertModel();
            return;
        }
        if (!string.IsNullOrWhiteSpace(configPath))
        {
            try { LoadConfig(configPath); }
            catch (InventoryConfigException ex)
            {
                status = conversionFeedback = ex.Message;
                OfferConversionConfig(input);
                return;
            }
            ConvertModel();
            return;
        }
        OfferConversionConfig(input);
    }

    private void OfferConversionConfig(string input)
    {
        string sibling = Path.ChangeExtension(input, ".config.json");
        if (File.Exists(sibling))
        {
            LoadConfig(sibling);
            ConvertModel();
            return;
        }
        Inspect();
        conversionFeedback = "원본을 조사해 변환 설정 초안을 만드는 중입니다.";
    }

    private void RunConversionUi(Action action)
    {
        conversionFeedback = "";
        try { action(); }
        catch (Exception ex)
        {
            conversionFeedback = status = ex.Message;
            if (worker == null) ClearTemporaryFile();
        }
    }

    private void OpenSavedInventory(string modelPath, bool showResults = true)
    {
        string input = ExistingFile(modelPath, "PMX/PMD");
        string stored = ExpectedInventoryPath(input);
        var data = JObject.Parse(File.ReadAllText(stored));
        if (!string.Equals((string)data["source"], input, StringComparison.OrdinalIgnoreCase) ||
            data["armatures"] is not JArray || data["materials"] is not JArray)
            throw new InvalidDataException("이 원본 모델의 조사 결과를 찾지 못했습니다. 모델을 다시 조사하세요.");
        SetInventory(data, stored, input, showResults);
        status = "저장된 조사 결과를 불러왔습니다.";
    }

    private void SetInventory(JObject data, string path, string input, bool showResults)
    {
        inventory = data;
        inventoryPath = path;
        inventorySource = input;
        PlayerPrefs.SetString("latest-inventory", path);
        PlayerPrefs.Save();
        if (showResults) tab = 4;
    }

    private void ConvertModel()
    {
        string input = ExistingFile(source, "PMX/PMD");
        string target = ResolveOutput(input);
        output = target;
        if (!HasCurrentConfig()) LoadConfig(configPath);
        ValidateConfig(config);
        var review = ConfigReviewMessage(config);
        if (review != null) throw new InvalidDataException(review);
        temporaryFile = Path.Combine(Path.GetTempPath(), $"mmd2vrm-{Guid.NewGuid():N}.json");
        File.WriteAllText(temporaryFile, config.ToString(), new UTF8Encoding(false));
        StartWorker(new[] { "convert", input, target, "--config", temporaryFile }, () =>
        {
            if (!File.Exists(target)) throw new IOException("변환된 VRM 파일을 찾지 못했습니다.");
            generatedVrm = target;
            reportPath = Path.ChangeExtension(target, ".report.json");
            int warnings = (CurrentReport()?["warnings"] as JArray)?.Count ?? 0;
            conversionFeedback = "저장 완료 · " + Path.GetFileName(target) +
                                 (warnings > 0 ? $" · 경고 {warnings}개 (결과 탭에서 확인)" : "");
            PlayerPrefs.SetString("latest-vrm", generatedVrm);
            PlayerPrefs.Save();
            tab = 4;
            vrmPath = target;
            LoadPreview(target);
        });
    }

    private void LoadConfig(string path)
    {
        try
        {
            string resolved = ExistingFile(path, "변환 설정 JSON");
            var data = ParseConfig(File.ReadAllText(resolved));
            configPath = resolved;
            SetConfig(data, resolved);
            conversionFeedback = "";
            status = "변환 설정을 불러왔습니다. " + Path.GetFileName(resolved);
        }
        catch
        {
            configPath = "";
            loadedConfigPath = null;
            config = null;
            json = "";
            throw;
        }
    }

    private void LoadConfigFromForm()
    {
        if (!string.IsNullOrWhiteSpace(configPath))
        {
            LoadConfig(configPath);
            return;
        }
        if (File.Exists(CleanPath(source)))
        {
            var sibling = Path.ChangeExtension(CleanPath(source), ".config.json");
            if (File.Exists(sibling))
            {
                LoadConfig(sibling);
                return;
            }
        }
        picker.Open("변환 설정 JSON", "변환 설정 JSON 열기", "*.json", source);
    }

    private sealed class InventoryConfigException : IOException
    {
        public InventoryConfigException()
            : base("모델 조사 결과입니다. 변환에 사용할 .config.json을 선택하세요.") { }
    }

    private static JObject ParseConfig(string text)
    {
        var data = JObject.Parse(text);
        ValidateConfig(data);
        return data;
    }

    private static void ValidateConfig(JObject data)
    {
        if (data["vrm"] is not JObject vrm)
        {
            if (data["armatures"] is JArray && data["materials"] is JArray)
                throw new InventoryConfigException();
            throw new InvalidDataException("변환 설정에 vrm 항목이 없습니다.");
        }
        if (vrm["meta"] is not JObject || vrm["human_bones"] is not JObject)
            throw new InvalidDataException("변환 설정에 vrm.meta와 vrm.human_bones가 필요합니다.");
    }

    private void SetConfig(JObject data, string path)
    {
        config = data;
        loadedConfigPath = path;
        json = config.ToString();
        var authors = data["vrm"]["meta"]["authors"] as JArray;
        authorInput = authors == null ? "" : string.Join("; ", authors.Where(item => item.Type == JTokenType.String).Values<string>());
    }

    private static string ConfigReviewMessage(JObject data)
    {
        var vrm = data["vrm"];
        if (vrm["meta"]["authors"] is not JArray authors || authors.Count == 0 ||
            authors.Any(name => name.Type != JTokenType.String || string.IsNullOrWhiteSpace((string)name)))
            return "변환 탭의 원본 작성자 칸을 입력하세요.";
        if (data["draft_review"] == null) return null;
        var bones = vrm["human_bones"];
        var missing = requiredBones.Where(role => string.IsNullOrWhiteSpace((string)bones[role])).ToArray();
        if (missing.Length > 0) return "본 매핑 탭에서 필수 본을 지정하세요. " + string.Join(", ", missing);
        return null;
    }

    private bool HasCurrentConfig()
    {
        if (config == null || loadedConfigPath == null) return false;
        var selected = CleanPath(configPath);
        if (selected.Length == 0) return loadedConfigPath.Length == 0;
        try { return string.Equals(Path.GetFullPath(selected), loadedConfigPath, StringComparison.OrdinalIgnoreCase); }
        catch (ArgumentException) { return false; }
    }

    private void RequireCurrentConfig()
    {
        if (!HasCurrentConfig()) throw new InvalidOperationException("먼저 사용할 변환 설정을 불러오세요.");
    }

    private void SaveConfig(string path)
    {
        RequireCurrentConfig();
        ValidateConfig(config);
        if (path.EndsWith(".inventory.json", StringComparison.OrdinalIgnoreCase) ||
            path.EndsWith(".report.json", StringComparison.OrdinalIgnoreCase))
            throw new IOException("조사 결과나 변환 보고서 경로에는 설정을 저장할 수 없습니다.");
        File.WriteAllText(path, config.ToString(), new UTF8Encoding(false));
        configPath = loadedConfigPath = path;
        status = "변환 설정을 저장했습니다. " + Path.GetFileName(path);
    }

    private string ResolveOutput(string input)
    {
        string target = string.IsNullOrWhiteSpace(output) ? Path.ChangeExtension(input, ".vrm") : Path.GetFullPath(CleanPath(output));
        if (!target.EndsWith(".vrm", StringComparison.OrdinalIgnoreCase))
            throw new IOException("출력 파일 확장자는 .vrm이어야 합니다.");
        return target;
    }

    private void DrawResults()
    {
        DrawResultFile("모델 조사 · 본 / 모프 / 재질", inventoryPath);
        if (CurrentInventory() != null)
        {
            int materials = (inventory["materials"] as JArray)?.Count ?? 0;
            int morphs = (inventory["morphs"] as JArray)?.Count ?? 0;
            GUILayout.Label($"재질 {materials}개 · 모프 {morphs}개");
            GUILayout.BeginHorizontal();
            if (GUILayout.Button("재질 편집")) tab = 2;
            if (GUILayout.Button("본 매핑")) tab = 1;
            GUILayout.EndHorizontal();
        }
        GUILayout.Space(10);
        string modelConfig = File.Exists(CleanPath(source)) ? Path.ChangeExtension(Path.GetFullPath(CleanPath(source)), ".config.json") : null;
        DrawResultFile("변환 설정 파일", HasCurrentConfig() && loadedConfigPath.Length > 0
            ? loadedConfigPath : File.Exists(modelConfig) ? modelConfig : null);
        if (HasCurrentConfig() && config["draft_review"] != null)
            if (GUILayout.Button("설정 검토 및 작성자 입력", GUILayout.Width(formWidth))) tab = 0;
        GUILayout.Space(14);
        DrawResultFile("변환된 VRM", generatedVrm, preview: true);
        GUILayout.Space(14);
        DrawResultFile("변환 보고서", reportPath);
        DrawReportSummary();
    }

    private JObject cachedReport;
    private string cachedReportKey;

    private JObject CurrentReport()
    {
        if (string.IsNullOrEmpty(reportPath) || !File.Exists(reportPath)) return null;
        string key = reportPath + "|" + File.GetLastWriteTimeUtc(reportPath).Ticks;
        if (key != cachedReportKey)
        {
            cachedReportKey = key;
            try { cachedReport = JObject.Parse(File.ReadAllText(reportPath)); }
            catch (Exception ex) when (ex is IOException || ex is Newtonsoft.Json.JsonException) { cachedReport = null; }
        }
        return cachedReport;
    }

    private static readonly Dictionary<string, string> warningTitles = new()
    {
        ["alpha_skipped"] = "Pillow가 없어 재질 알파를 판정하지 못했습니다. 'python -m pip install Pillow' 후 다시 변환하세요.",
        ["humanoid_no_deform"] = "메시를 움직이지 않는 휴머노이드 본이 있습니다. 본 매핑 탭에서 가중치가 있는 본(MMD 다리는 보통 D 본)으로 바꾸세요.",
        ["missing_textures"] = "원본 폴더에 없는 텍스처 파일을 참조합니다.",
        ["unsupported_morphs"] = "변환하지 못하고 빠진 MMD 모프가 있습니다.",
        ["partial_morphs"] = "일부만 변환된 모프가 있습니다.",
        ["material_morph_unresolved"] = "재질 모프가 가리키는 재질을 찾지 못했습니다.",
        ["missing_presets"] = "대응하는 모프가 없는 립싱크 · 눈 깜빡임 프리셋이 있습니다.",
    };

    private void DrawReportSummary()
    {
        var report = CurrentReport();
        if (report == null) return;
        float maxTpose = (report["t_pose_adjustments_deg"] as JObject)?.Properties().Select(p => (float)p.Value)
            .DefaultIfEmpty(0).Max() ?? 0;
        GUILayout.Label($"휴머노이드 본 {(report["humanoid_bones"] as JArray)?.Count ?? 0}개 · 표정 프리셋 {(int?)report["preset_expression_count"] ?? 0}개 · " +
                        $"커스텀 표정 {(int?)report["custom_expression_count"] ?? 0}개 · 스프링 {(int?)report["spring_count"] ?? 0}개",
            Wrapped(), GUILayout.Width(formWidth));
        GUILayout.Label($"T-포즈 보정 최대 {maxTpose:F0}° · 시선(lookAt) {((string)report["look_at"] ?? "없음")} · " +
                        $"바닥 보정 {((float?)report["ground_shift_m"] ?? 0) * 100:F1} cm", Wrapped(), GUILayout.Width(formWidth));
        var warnings = (report["warnings"] as JArray)?.OfType<JObject>().ToArray() ?? Array.Empty<JObject>();
        if (warnings.Length == 0)
        {
            Status("경고 없음", 0);
            return;
        }
        foreach (var warning in warnings)
        {
            string code = (string)warning["code"] ?? "";
            Status(warningTitles.TryGetValue(code, out var title) ? title : (string)warning["message"], code == "humanoid_no_deform" || code == "alpha_skipped" ? 2 : 1);
            var items = (warning["items"] as JArray)?.Values<string>().ToArray() ?? Array.Empty<string>();
            if (items.Length > 0)
                GUILayout.Label("    " + string.Join(", ", items.Take(8)) + (items.Length > 8 ? $" 외 {items.Length - 8}개" : ""),
                    Wrapped(), GUILayout.Width(formWidth));
        }
    }

    private void DrawResultFile(string title, string path, bool preview = false)
    {
        GUILayout.Label(title, new GUIStyle(GUI.skin.label) { fontStyle = FontStyle.Bold });
        if (string.IsNullOrEmpty(path))
        {
            GUILayout.Label("저장된 결과가 없습니다.");
            return;
        }
        GUILayout.Label(path, new GUIStyle(GUI.skin.label) { wordWrap = true }, GUILayout.Width(formWidth));
        using (new GuiDisabled(!File.Exists(path)))
        {
            GUILayout.BeginHorizontal();
            using (new GuiDisabled(preview && (loading || worker != null)))
            {
                if (GUILayout.Button(preview ? "미리보기" : "JSON 열기"))
                {
                    if (preview) { vrmPath = path; LoadPreview(path); }
                    else RunUi(() => OpenInWindows(path, false));
                }
            }
            if (GUILayout.Button("탐색기에서 보기")) RunUi(() => OpenInWindows(path, true));
            if (GUILayout.Button("경로 복사")) GUIUtility.systemCopyBuffer = path;
            GUILayout.EndHorizontal();
        }
    }

    private static void OpenInWindows(string path, bool reveal)
    {
        var start = reveal
            ? new ProcessStartInfo("explorer.exe", "/select," + Quote(path))
            : new ProcessStartInfo(path);
        start.UseShellExecute = true;
        Process.Start(start)?.Dispose();
    }

    private void RestoreResults()
    {
        string lastInventory = PlayerPrefs.GetString("latest-inventory");
        if (File.Exists(lastInventory))
        {
            try
            {
                inventory = JObject.Parse(File.ReadAllText(lastInventory));
                inventoryPath = lastInventory;
                inventorySource = (string)inventory["source"];
                if (File.Exists(inventorySource))
                {
                    source = inventorySource;
                    output = Path.ChangeExtension(source, ".vrm");
                    var besideModel = ExpectedInventoryPath(source);
                    if (!string.Equals(besideModel, lastInventory, StringComparison.OrdinalIgnoreCase) && File.Exists(besideModel))
                        OpenSavedInventory(source, showResults: false);
                }
            }
            catch (Exception ex) when (ex is IOException || ex is UnauthorizedAccessException || ex is Newtonsoft.Json.JsonException)
            {
                status = "이전 조사 결과를 읽을 수 없습니다. " + ex.Message;
            }
        }
        string lastVrm = PlayerPrefs.GetString("latest-vrm");
        if (File.Exists(lastVrm))
        {
            generatedVrm = lastVrm;
            vrmPath = lastVrm;
            reportPath = Path.ChangeExtension(lastVrm, ".report.json");
        }
        if (inventoryPath != null || generatedVrm != null) tab = 4;
    }

    private void StartWorker(string[] command, Action success)
    {
        var arguments = new List<string> { "-X", "utf8", "-u", cli };
        arguments.AddRange(command);
        arguments.AddRange(new[] { "--blender", ExistingFile(blender, "Blender") });
        if (!string.IsNullOrWhiteSpace(addon)) arguments.AddRange(new[] { "--mmd-tools-path", CleanPath(addon) });
        var start = new ProcessStartInfo(CleanPath(python), string.Join(" ", arguments.Select(Quote)))
        {
            UseShellExecute = false,
            CreateNoWindow = true,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            StandardOutputEncoding = Encoding.UTF8,
            StandardErrorEncoding = Encoding.UTF8
        };
        var process = new Process { StartInfo = start };
        process.OutputDataReceived += (_, e) => { if (e.Data != null) messages.Enqueue(e.Data); };
        process.ErrorDataReceived += (_, e) => { if (e.Data != null) messages.Enqueue(e.Data); };
        try { process.Start(); }
        catch { process.Dispose(); throw; }
        worker = process;
        workerConverts = command[0] == "convert";
        onSuccess = success;
        log = "";
        workerError = null;
        repeatedSamplerWarnings = 0;
        status = command[0] == "inspect" ? "원본 모델 조사 중…" : "VRM 변환 중…";
        process.BeginOutputReadLine();
        process.BeginErrorReadLine();
    }

    private async void LoadPreview(string path)
    {
        if (loading) return;
        loading = true;
        status = "UniVRM으로 모델을 불러오는 중…";
        Vrm10Instance candidate = null;
        try
        {
            candidate = await Vrm10.LoadPathAsync(path, controlRigGenerationOption: ControlRigGenerationOption.None, ct: lifetime.Token);
            if (candidate == null) throw new IOException("VRM 데이터를 읽지 못했습니다.");
            lifetime.Token.ThrowIfCancellationRequested();
            var animator = candidate.GetComponent<Animator>();
            if (animator == null || !animator.isHuman || !animator.avatar.isValid)
                throw new IOException("UniVRM에서 유효한 Humanoid Avatar를 만들지 못했습니다.");
            var skins = candidate.GetComponentsInChildren<SkinnedMeshRenderer>(true);
            var newBones = skins.SelectMany(s => s.bones).Where(b => b != null).Distinct().OrderBy(b => b.name).ToList();
            var newExpressions = candidate.Runtime.Expression.ExpressionKeys
                .OrderBy(key => key.Preset == ExpressionPreset.custom)
                .ThenBy(key => key.Name, StringComparer.OrdinalIgnoreCase).ToArray();
            Bounds bounds = default;
            bool first = true;
            foreach (var renderer in candidate.GetComponentsInChildren<Renderer>())
            {
                if (first) { bounds = renderer.bounds; first = false; }
                else bounds.Encapsulate(renderer.bounds);
            }
            if (model != null) { model.gameObject.SetActive(false); Destroy(model.gameObject); }
            model = candidate;
            candidate = null;
            bones = newBones;
            previewExpressions = newExpressions;
            expressionIndex = 0;
            expressionWeight = 0;
            swayPreview = false;
            modelRestRotation = model.transform.rotation;
            roles.Clear();
            foreach (HumanBodyBones role in Enum.GetValues(typeof(HumanBodyBones)))
            {
                if (role == HumanBodyBones.LastBone) continue;
                var bone = animator.GetBoneTransform(role);
                if (bone != null) roles[bone] = RoleName(role);
            }
            selectedBone = null;
            poseHandler?.Dispose();
            poseHandler = new HumanPoseHandler(animator.avatar, animator.transform);
            poseHandler.GetHumanPose(ref restPose);
            restTransforms.Clear();
            foreach (var bone in animator.GetComponentsInChildren<Transform>(true))
                if (bone != animator.transform) restTransforms.Add((bone, bone.localPosition, bone.localRotation));
            poseAmount = 0;
            previewBounds = bounds;
            zoom = 1;
            status = $"미리보기 준비 완료 · {Path.GetFileName(path)}";
            UnityEngine.Debug.Log($"VRM preview loaded: {Path.GetFileName(path)} ({bones.Count} skinned bones)");
        }
        catch (OperationCanceledException) { }
        catch (Exception ex)
        {
            status = "미리보기 실패 · " + ex.Message;
            UnityEngine.Debug.LogException(ex);
        }
        finally
        {
            if (candidate != null) Destroy(candidate.gameObject);
            loading = false;
        }
    }

    private void DrawPreview(Rect rect)
    {
        Fill(rect, new Color32(18, 24, 34, 255));
        if (model == null)
        {
            GUI.Label(rect, "변환 결과 또는 기존 VRM을 여기에 표시합니다.", new GUIStyle(GUI.skin.label) { alignment = TextAnchor.MiddleCenter });
            return;
        }
        Event input = Event.current;
        if (input.type == EventType.MouseDown && input.button == 0 && rect.Contains(input.mousePosition)) orbiting = true;
        if (input.rawType == EventType.MouseUp) orbiting = false;
        if (input.type == EventType.MouseDrag && orbiting)
        {
            yaw += input.delta.x * .45f;
            pitch = Mathf.Clamp(pitch - input.delta.y * .45f, -75, 75);
            input.Use();
        }
        if (input.type == EventType.ScrollWheel && rect.Contains(input.mousePosition))
        {
            zoom = Mathf.Clamp(zoom * Mathf.Exp(input.delta.y * .07f), .2f, 4f);
            input.Use();
        }
        if (input.type != EventType.Repaint) return;
        int w = Mathf.Max(1, Mathf.RoundToInt(rect.width * GUI.matrix.m00));
        int h = Mathf.Max(1, Mathf.RoundToInt(rect.height * GUI.matrix.m11));
        if (view == null || view.width != w || view.height != h)
        {
            if (view != null) { view.Release(); Destroy(view); }
            view = new RenderTexture(w, h, 24);
            viewCamera.targetTexture = view;
        }
        var rotation = Quaternion.Euler(pitch, yaw, 0);
        viewCamera.aspect = (float)w / h;
        float distance = FitDistance(rotation) * zoom;
        var offset = rotation * Vector3.forward * distance;
        viewCamera.transform.SetPositionAndRotation(previewBounds.center - offset, rotation);
        viewCamera.nearClipPlane = Mathf.Max(.001f, distance / 1000f);
        viewCamera.farClipPlane = distance + Mathf.Max(.1f, previewBounds.size.magnitude * 2);
        if (showMesh) viewCamera.Render();

        var previous = RenderTexture.active;
        RenderTexture.active = view;
        try
        {
            if (!showMesh) GL.Clear(true, true, viewCamera.backgroundColor);
            if (showRig) DrawRigOverlay(w, h);
        }
        finally { RenderTexture.active = previous; }
        GUI.DrawTexture(rect, view);
    }

    private float FitDistance(Quaternion rotation)
    {
        var inverse = Quaternion.Inverse(rotation);
        var extents = previewBounds.extents;
        float tanY = Mathf.Tan(viewCamera.fieldOfView * .5f * Mathf.Deg2Rad);
        float tanX = tanY * viewCamera.aspect;
        float distance = .05f;
        for (int corner = 0; corner < 8; corner++)
        {
            var point = inverse * new Vector3(
                (corner & 1) == 0 ? -extents.x : extents.x,
                (corner & 2) == 0 ? -extents.y : extents.y,
                (corner & 4) == 0 ? -extents.z : extents.z);
            float framing = Mathf.Max(Mathf.Abs(point.x) / tanX, Mathf.Abs(point.y) / tanY);
            distance = Mathf.Max(distance, framing / .84f - point.z);
        }
        return distance;
    }

    private void DrawRigOverlay(int width, int height)
    {
        if (rigOverlay == null || !rigOverlay.SetPass(0)) return;
        GL.PushMatrix();
        GL.LoadPixelMatrix(0, width, 0, height);
        GL.Begin(GL.QUADS);
        foreach (var bone in bones)
        {
            if (bone.parent == null || bone.parent == model.transform) continue;
            var parent = viewCamera.WorldToViewportPoint(bone.parent.position);
            var joint = viewCamera.WorldToViewportPoint(bone.position);
            if (parent.z <= viewCamera.nearClipPlane || joint.z <= viewCamera.nearClipPlane) continue;
            var a = new Vector3(parent.x * width, parent.y * height);
            var b = new Vector3(joint.x * width, joint.y * height);
            bool selected = bone == selectedBone;
            var edge = b - a;
            if (edge.sqrMagnitude < .1f) continue;
            var perpendicular = new Vector3(-edge.y, edge.x).normalized * (selected ? 1.6f : .7f);
            GL.Color(selected ? Color.yellow : roles.ContainsKey(bone) ? Color.cyan : new Color(.38f, .54f, .68f, .72f));
            GL.Vertex(a - perpendicular);
            GL.Vertex(a + perpendicular);
            GL.Vertex(b + perpendicular);
            GL.Vertex(b - perpendicular);
        }
        GL.End();
        GL.PopMatrix();
    }

    private JObject CurrentInventory()
    {
        if (inventory == null || string.IsNullOrWhiteSpace(source)) return null;
        try
        {
            return string.Equals(Path.GetFullPath(CleanPath(source)), inventorySource, StringComparison.OrdinalIgnoreCase) ? inventory : null;
        }
        catch (ArgumentException) { return null; }
    }

    private static string RoleName(HumanBodyBones role)
    {
        string name = role.ToString();
        if (name.EndsWith("ThumbProximal", StringComparison.Ordinal)) name = name.Replace("ThumbProximal", "ThumbMetacarpal");
        else if (name.EndsWith("ThumbIntermediate", StringComparison.Ordinal)) name = name.Replace("ThumbIntermediate", "ThumbProximal");
        return char.ToLowerInvariant(name[0]) + name.Substring(1);
    }

    private void RunUi(Action run)
    {
        try { run(); }
        catch (Exception ex) { status = ex.Message; if (worker == null) ClearTemporaryFile(); }
    }

    private void ClearTemporaryFile()
    {
        if (temporaryFile == null) return;
        TryDelete(temporaryFile);
        temporaryFile = null;
    }

    private static void TryDelete(string path)
    {
        try { File.Delete(path); }
        catch (IOException) { }
        catch (UnauthorizedAccessException) { }
    }

    private static JObject GetObject(JObject parent, string key)
    {
        if (parent[key] is JObject obj) return obj;
        var result = new JObject();
        parent[key] = result;
        return result;
    }

    private void Field(string label, ref string value, string pattern = null, bool save = false, bool folder = false,
        Action<string> onPicked = null)
    {
        GUILayout.Label(label);
        GUILayout.BeginHorizontal();
        bool hasPicker = pattern != null || folder;
        var selected = picker.Take(label);
        if (selected != null)
        {
            GUI.FocusControl(null);
            value = selected;
            if (onPicked != null) RunConversionUi(() => onPicked(selected));
        }
        if (hasPicker) value = DrawPathInput(value, formWidth - 60);
        else value = GUILayout.TextField(value, GUILayout.Width(formWidth));
        using (new GuiDisabled(picker.IsOpen))
        {
            if (hasPicker && GUILayout.Button("찾기", GUILayout.Width(54)))
            {
                var current = value;
                RunUi(() => picker.Open(label, label, pattern, current, save));
            }
        }
        GUILayout.EndHorizontal();
    }

    private float PathInputHeight(string value, float width) =>
        Mathf.Max(GUI.skin.textField.lineHeight + 12, pathInputStyle.CalcHeight(new GUIContent(value), width));

    private string DrawPathInput(string value, float width, float height = 0)
    {
        if (height <= 0) height = PathInputHeight(value, width);
        return GUILayout.TextArea(value, pathInputStyle, GUILayout.Width(width), GUILayout.Height(height))
            .Replace("\r", "").Replace("\n", "");
    }

    private static string ExistingFile(string path, string label)
    {
        if (!File.Exists(CleanPath(path))) throw new IOException($"{label} 파일 경로를 확인하세요.");
        return Path.GetFullPath(CleanPath(path));
    }

    private static string CleanPath(string value) => value.Trim().Trim('"');
    private static string Quote(string value)
    {
        var argument = new StringBuilder("\"");
        int slashes = 0;
        foreach (char c in value)
        {
            if (c == '\\') { slashes++; continue; }
            argument.Append('\\', c == '"' ? slashes * 2 + 1 : slashes);
            argument.Append(c);
            slashes = 0;
        }
        return argument.Append('\\', slashes * 2).Append('"').ToString();
    }

    private static void Fill(Rect rect, Color color)
    {
        var old = GUI.color;
        GUI.color = color;
        GUI.DrawTexture(rect, Texture2D.whiteTexture);
        GUI.color = old;
    }

    private readonly struct GuiDisabled : IDisposable
    {
        private readonly bool previous;
        public GuiDisabled(bool disabled) { previous = GUI.enabled; GUI.enabled = previous && !disabled; }
        public void Dispose() { GUI.enabled = previous; }
    }
}
