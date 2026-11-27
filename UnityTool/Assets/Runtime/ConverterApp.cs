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

public sealed partial class ConverterApp : MonoBehaviour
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
            // Unity muscle names read min-max: "Front-Back" at -1 bends forward, like "Down-Up" at -1 lowers.
            new[] { ("Spine Front-Back", -1f), ("Chest Front-Back", -1f), ("UpperChest Front-Back", -1f), ("Spine Twist Left-Right", 1f) },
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
        InitLayout();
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
        HandleDroppedFiles();
        PollEnvironmentCheck();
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
            if (line.StartsWith("[mmd2vrm]", StringComparison.Ordinal)) lastProgressLine = line.Substring(9).Trim();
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
        WindowFileDrop.Uninstall();
    }

    private void SelectExpression(int offset)
    {
        model.Runtime.Expression.SetWeight(previewExpressions[expressionIndex], 0);
        expressionWeight = 0;
        expressionIndex = (expressionIndex + offset + previewExpressions.Length) % previewExpressions.Length;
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
        if (modelInventory != null && GUILayout.Button("조사 결과 파일 보기", GUILayout.Width(formWidth))) tab = 3;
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
        if (showResults) tab = 0;
        RefreshSkeleton();
        RefreshLibraryEntry(input);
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
        var command = new List<string> { "convert", input, target, "--config", temporaryFile };
        if (!useCache) command.Add("--no-cache");
        if (fbxChoice > 0)
        {
            command.Add("--fbx");
            if (fbxChoice == 1 || fbxChoice == 3) command.Add("unity");
            if (fbxChoice == 2 || fbxChoice == 3) command.Add("unreal");
        }
        StartWorker(command.ToArray(), () =>
        {
            if (!File.Exists(target)) throw new IOException("변환된 VRM 파일을 찾지 못했습니다.");
            generatedVrm = target;
            reportPath = Path.ChangeExtension(target, ".report.json");
            int warnings = (CurrentReport()?["warnings"] as JArray)?.Count ?? 0;
            conversionFeedback = "저장 완료 · " + Path.GetFileName(target) +
                                 (warnings > 0 ? $" · 경고 {warnings}개 (⑤ 결과에서 확인)" : "");
            PlayerPrefs.SetString("latest-vrm", generatedVrm);
            PlayerPrefs.Save();
            tab = 0;
            vrmPath = target;
            RefreshLibraryEntry(input);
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
            return "작업 탭 ③ 설정 확인에서 원본 작성자를 입력하세요.";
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
        tab = 0;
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
        lastProgressLine = "";
        workerStarted = Time.realtimeSinceStartup;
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
            // Frame the bones, not renderer bounds: skinned bounds are computed in the bind
            // pose and can sit far from the T-posed model.
            var bounds = new Bounds(candidate.transform.position, Vector3.zero);
            foreach (var bone in newBones) bounds.Encapsulate(bone.position);
            bounds.Expand(new Vector3(.3f, .35f, .3f));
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
