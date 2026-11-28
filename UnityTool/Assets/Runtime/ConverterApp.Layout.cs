using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Threading.Tasks;
using Newtonsoft.Json.Linq;
using UniVRM10;
using UnityEngine;

/// <summary>
/// Window layout: model library | workflow panel | preview.
/// The conversion logic lives in ConverterApp.cs; this file only draws and routes input.
/// </summary>
public sealed partial class ConverterApp
{
    private static readonly Color Background = new Color32(22, 27, 38, 255);
    private static readonly Color PreviewBackground = new Color32(16, 21, 31, 255);
    private static readonly Color Muted = new(.62f, .67f, .76f);
    private static readonly Color Good = new(.5f, .86f, .58f);
    private static readonly Color Caution = new(1f, .8f, .33f);
    private static readonly Color Bad = new(1f, .5f, .45f);
    private static readonly Color Accent = new(.45f, .68f, 1f);

    private GUIStyle titleStyle, headingStyle, smallStyle, cardStyle, primaryButton, listButton, badgeStyle, foldoutStyle;
    private Texture2D cardTexture;

    private string libraryRoot = "";
    private readonly List<LibraryEntry> library = new();
    private string libraryFilter = "";
    private Vector2 libraryScroll, boneListScroll, expressionScroll;
    private bool showLibrary = true, scrollLibraryToSelection = true;
    private float workerStarted;
    private string lastProgressLine = "";
    private bool useCache = true;
    private int fbxChoice;
    private static readonly string[] FbxChoices = { "안 함", "Unity", "Unreal", "둘 다" };
    private string pendingPreview;
    private string highlightBone;
    private bool problemsOnly;
    private readonly HashSet<string> collapsedGroups = new() { "왼손가락", "오른손가락" };
    private bool showBoneList, expressionListOpen;
    private string expressionFilter = "";
    private readonly List<Rect> overlayRects = new();
    private readonly List<(string name, Vector3 head, string parent, float weight)> skeleton = new();
    private Bounds skeletonBounds;

    private bool envOpen;
    private Task<string> envTask;
    private string envPythonVersion, envPillowVersion, envError;

    private sealed class LibraryEntry
    {
        public string Path, Group, Name, Label;
    }

    private enum StepState { Waiting, Ready, Done, Attention }

    private static readonly (string title, string[] roles)[] MappingGroups = BuildMappingGroups();

    private static (string, string[])[] BuildMappingGroups()
    {
        string[] Side(string side, params string[] parts) => parts.Select(p => side + p).ToArray();
        string[] Fingers(string side) => new[] { "Thumb", "Index", "Middle", "Ring", "Little" }
            .SelectMany(f => f == "Thumb"
                ? new[] { "Metacarpal", "Proximal", "Distal" }.Select(s => side + f + s)
                : new[] { "Proximal", "Intermediate", "Distal" }.Select(s => side + f + s)).ToArray();
        return new (string, string[])[]
        {
            ("몸통", new[] { "hips", "spine", "chest", "upperChest", "neck", "head", "jaw" }),
            ("눈", new[] { "leftEye", "rightEye" }),
            ("왼팔", Side("left", "Shoulder", "UpperArm", "LowerArm", "Hand")),
            ("오른팔", Side("right", "Shoulder", "UpperArm", "LowerArm", "Hand")),
            ("왼다리", Side("left", "UpperLeg", "LowerLeg", "Foot", "Toes")),
            ("오른다리", Side("right", "UpperLeg", "LowerLeg", "Foot", "Toes")),
            ("왼손가락", Fingers("left")),
            ("오른손가락", Fingers("right")),
        };
    }

    // ───────────────────────── startup and per-frame routing

    private void InitLayout()
    {
        libraryRoot = PlayerPrefs.GetString("library-root", "");
        fbxChoice = Mathf.Clamp(PlayerPrefs.GetInt("fbx-choice", 0), 0, 3);
        // Command-line shortcuts: -mmd2vrm-library <folder>, -mmd2vrm-model <pmx>, -mmd2vrm-tab <0-3>.
        var arguments = Environment.GetCommandLineArgs();
        string Argument(string name)
        {
            int index = Array.IndexOf(arguments, name);
            return index >= 0 && index + 1 < arguments.Length ? arguments[index + 1] : null;
        }
        if (Directory.Exists(Argument("-mmd2vrm-library") ?? "")) SetLibraryRoot(Argument("-mmd2vrm-library"));
        RefreshLibrary();
        if (File.Exists(Argument("-mmd2vrm-model") ?? "")) RunUi(() => SelectModel(Argument("-mmd2vrm-model")));
        if (int.TryParse(Argument("-mmd2vrm-tab"), out int startTab)) tab = Mathf.Clamp(startTab, 0, 3);
        RefreshSkeleton();
        WindowFileDrop.Install();
        StartEnvironmentCheck();
    }

    private void HandleDroppedFiles()
    {
        if (!loading && pendingPreview != null)
        {
            var next = pendingPreview;
            pendingPreview = null;
            LoadPreview(next);
        }
        var pickedRoot = picker.Take("library-root");
        if (pickedRoot != null) SetLibraryRoot(pickedRoot);
        foreach (var path in WindowFileDrop.TakeDropped())
        {
            string extension = Path.GetExtension(path).ToLowerInvariant();
            if (Directory.Exists(path)) SetLibraryRoot(path);
            else if (extension == ".pmx" || extension == ".pmd") RunUi(() => SelectModel(path));
            else if (extension == ".vrm") { vrmPath = path; RequestPreview(path); }
            else if (extension == ".json") RunConversionUi(() => LoadConfig(path));
            else status = "PMX, PMD, VRM, 설정 JSON 파일이나 폴더를 끌어다 놓으세요.";
        }
    }

    private void RequestPreview(string path)
    {
        if (loading) pendingPreview = path;
        else LoadPreview(path);
    }

    private void UnloadPreview()
    {
        if (model != null) { model.gameObject.SetActive(false); Destroy(model.gameObject); }
        model = null;
        bones = new List<Transform>();
        roles.Clear();
        previewExpressions = Array.Empty<ExpressionKey>();
        poseHandler?.Dispose();
        poseHandler = null;
        restTransforms.Clear();
        selectedBone = null;
        expressionListOpen = false;
    }

    // ───────────────────────── environment check

    private void StartEnvironmentCheck()
    {
        string exe = CleanPath(python);
        envPythonVersion = envPillowVersion = envError = null;
        envTask = Task.Run(() =>
        {
            try
            {
                var start = new ProcessStartInfo(exe, "-X utf8 -c \"import sys;print(sys.version.split()[0]);import PIL;print(PIL.__version__)\"")
                {
                    UseShellExecute = false, CreateNoWindow = true,
                    RedirectStandardOutput = true, RedirectStandardError = true,
                };
                using var process = Process.Start(start);
                string text = process.StandardOutput.ReadToEnd();
                process.WaitForExit(15000);
                return text;
            }
            catch (Exception ex) { return "ERROR " + ex.Message; }
        });
    }

    private void PollEnvironmentCheck()
    {
        if (envTask == null || !envTask.IsCompleted) return;
        string result = envTask.Result;
        envTask = null;
        if (result.StartsWith("ERROR ", StringComparison.Ordinal)) { envError = result.Substring(6); envOpen = true; return; }
        var lines = result.Split('\n').Select(l => l.Trim()).Where(l => l.Length > 0).ToArray();
        envPythonVersion = lines.Length > 0 ? lines[0] : null;
        envPillowVersion = lines.Length > 1 ? lines[1] : null;
        if (envPythonVersion == null) envError = "Python을 실행할 수 없습니다.";
        if (envError != null || envPillowVersion == null || !File.Exists(CleanPath(blender))) envOpen = true;
    }

    private string EnvironmentSummary()
    {
        string py = envTask != null ? "Python 확인 중" : envError != null ? "Python 오류"
            : $"Python {envPythonVersion}" + (envPillowVersion != null ? " · Pillow 있음" : " · Pillow 없음");
        string bl = File.Exists(CleanPath(blender)) ? "Blender 있음" : "Blender 없음";
        return $"{py} · {bl}";
    }

    private bool EnvironmentHealthy() =>
        envTask == null && envError == null && envPillowVersion != null && File.Exists(CleanPath(blender));

    // ───────────────────────── model library

    private void SetLibraryRoot(string path)
    {
        libraryRoot = Path.GetFullPath(path);
        PlayerPrefs.SetString("library-root", libraryRoot);
        PlayerPrefs.Save();
        RefreshLibrary();
        status = $"모델 폴더: {libraryRoot} · {library.Count}개";
    }

    private void RefreshLibrary()
    {
        library.Clear();
        if (string.IsNullOrEmpty(libraryRoot) || !Directory.Exists(libraryRoot)) return;
        IEnumerable<string> files;
        try { files = Directory.EnumerateFiles(libraryRoot, "*.*", SearchOption.AllDirectories).ToList(); }
        catch (Exception ex) when (ex is IOException || ex is UnauthorizedAccessException)
        {
            status = "모델 폴더를 읽을 수 없습니다. " + ex.Message;
            return;
        }
        foreach (var file in files)
        {
            string extension = Path.GetExtension(file).ToLowerInvariant();
            if (extension != ".pmx" && extension != ".pmd") continue;
            var parts = Path.GetRelativePath(libraryRoot, file).Split(Path.DirectorySeparatorChar);
            // Skip batch output and archive folders such as _vrm_batch and zips.
            if (parts.Take(parts.Length - 1).Any(p => p.StartsWith("_") || p.Equals("zips", StringComparison.OrdinalIgnoreCase)))
                continue;
            var entry = new LibraryEntry
            {
                Path = Path.GetFullPath(file),
                Group = parts.Length > 1 ? parts[0] : "(폴더 바로 아래)",
                Name = parts.Length > 1 ? string.Join(" / ", parts.Skip(1)) : parts[0],
            };
            entry.Name = Path.ChangeExtension(entry.Name, null);
            UpdateEntryLabel(entry);
            library.Add(entry);
        }
        library.Sort((a, b) => string.Compare(a.Group + "\u0001" + a.Name, b.Group + "\u0001" + b.Name, StringComparison.OrdinalIgnoreCase));
    }

    private void RefreshLibraryEntry(string modelPath)
    {
        if (string.IsNullOrEmpty(modelPath)) return;
        foreach (var entry in library)
            if (string.Equals(entry.Path, Path.GetFullPath(modelPath), StringComparison.OrdinalIgnoreCase))
                UpdateEntryLabel(entry);
    }

    private static void UpdateEntryLabel(LibraryEntry entry)
    {
        string vrm = Path.ChangeExtension(entry.Path, ".vrm");
        string report = Path.ChangeExtension(entry.Path, ".report.json");
        string inventoryFile = Path.ChangeExtension(entry.Path, ".inventory.json");
        string state, color;
        if (File.Exists(vrm) && File.Exists(report))
        {
            int warnings = 0;
            try { warnings = (JObject.Parse(File.ReadAllText(report))["warnings"] as JArray)?.Count ?? 0; }
            catch (Exception ex) when (ex is IOException || ex is Newtonsoft.Json.JsonException) { }
            state = warnings == 0 ? "변환됨" : $"변환됨 · 경고 {warnings}";
            color = warnings == 0 ? "#7fd18b" : "#f2c14e";
        }
        else if (File.Exists(inventoryFile)) { state = "조사됨 · 변환 전"; color = "#7fb3ff"; }
        else { state = "아직 조사하지 않음"; color = "#6b7587"; }
        entry.Label = $"<color={color}>●</color>  {entry.Name}\n<size=11><color=#9aa4b5>      {state}</color></size>";
    }

    private void SelectModel(string path)
    {
        path = Path.GetFullPath(CleanPath(path));
        if (!File.Exists(path)) throw new IOException("원본 PMX/PMD 파일을 찾을 수 없습니다.");
        GUI.FocusControl(null);
        source = path;
        SetSourceModel(path);
        string configFile = Path.ChangeExtension(path, ".config.json");
        if (File.Exists(configFile)) LoadConfig(configFile);
        else { configPath = ""; config = null; loadedConfigPath = null; json = ""; }
        output = Path.ChangeExtension(path, ".vrm");
        conversionFeedback = "";
        if (File.Exists(output))
        {
            generatedVrm = output;
            reportPath = Path.ChangeExtension(output, ".report.json");
            vrmPath = output;
            RequestPreview(output);
        }
        else
        {
            generatedVrm = null;
            reportPath = null;
            vrmPath = "";
            pendingPreview = null;
            UnloadPreview();
        }
        RefreshSkeleton();
        scrollLibraryToSelection = true;
        status = Path.GetFileName(path) + " 선택됨";
    }

    private void RefreshSkeleton()
    {
        skeleton.Clear();
        var current = CurrentInventory();
        var armature = (current?["armatures"] as JArray)?.OfType<JObject>()
            .OrderByDescending(a => (a["bone_details"] as JArray)?.Sum(b => (float?)b["weight"] ?? 0) ?? 0).FirstOrDefault();
        if (armature?["bone_details"] is not JArray details) return;
        foreach (var bone in details.OfType<JObject>())
        {
            if (bone["head"] is not JArray head || head.Count != 3) continue;
            // glTF is right-handed; UniVRM shows models with X mirrored, so match it.
            var point = new Vector3(-(float)head[0], (float)head[1], (float)head[2]);
            skeleton.Add(((string)bone["name"], point, (string)bone["parent"], (float?)bone["weight"] ?? 0));
        }
        if (skeleton.Count == 0) return;
        skeletonBounds = new Bounds(skeleton[0].head, Vector3.zero);
        foreach (var bone in skeleton) skeletonBounds.Encapsulate(bone.head);
        skeletonBounds.Expand(new Vector3(.2f, .2f, .2f));
    }

    // ───────────────────────── frame layout

    private void EnsureStyles()
    {
        if (titleStyle != null) return;
        cardTexture = new Texture2D(1, 1);
        cardTexture.SetPixel(0, 0, new Color32(32, 40, 55, 255));
        cardTexture.Apply();
        titleStyle = new GUIStyle(GUI.skin.label) { fontSize = 19 };
        headingStyle = new GUIStyle(GUI.skin.label) { fontSize = 15, fontStyle = FontStyle.Bold };
        smallStyle = new GUIStyle(GUI.skin.label) { fontSize = 12, wordWrap = true };
        smallStyle.normal.textColor = Muted;
        cardStyle = new GUIStyle(GUI.skin.box) { padding = new RectOffset(12, 12, 8, 10), margin = new RectOffset(0, 0, 0, 8) };
        cardStyle.normal.background = cardTexture;
        primaryButton = new GUIStyle(GUI.skin.button) { fontSize = 15, fontStyle = FontStyle.Bold, fixedHeight = 36 };
        listButton = new GUIStyle(GUI.skin.button) { alignment = TextAnchor.MiddleLeft, richText = true, padding = new RectOffset(8, 8, 3, 3) };
        badgeStyle = new GUIStyle(GUI.skin.label) { fontSize = 15, fontStyle = FontStyle.Bold, alignment = TextAnchor.MiddleCenter };
        foldoutStyle = new GUIStyle(GUI.skin.button) { alignment = TextAnchor.MiddleLeft, padding = new RectOffset(10, 8, 4, 4) };
    }

    private void OnGUI()
    {
        if (viewCamera == null) return;
        GUI.skin.font = font;
        EnsureStyles();
        pathInputStyle ??= new GUIStyle(GUI.skin.textField) { wordWrap = true };
        float scale = Mathf.Clamp(Mathf.Min(Screen.width / 1440f, Screen.height / 820f), .8f, 1.6f);
        GUI.matrix = Matrix4x4.Scale(new Vector3(scale, scale, 1));
        float width = Screen.width / scale, height = Screen.height / scale;
        Fill(new Rect(0, 0, width, height), Background);

        DrawHeader(new Rect(16, 8, width - 32, 42));
        float top = 56, bottom = height - 12;
        float libraryWidth = showLibrary ? 250 : 34;
        float panelWidth = Mathf.Clamp(width * .3f, 390, 470);
        var libraryRect = new Rect(16, top, libraryWidth, bottom - top);
        var panelRect = new Rect(libraryRect.xMax + 12, top, panelWidth, bottom - top);
        var previewRect = new Rect(panelRect.xMax + 12, top, Mathf.Max(200, width - panelRect.xMax - 28), bottom - top);
        DrawLibrary(libraryRect);
        DrawPanel(panelRect);
        DrawPreviewArea(previewRect);
    }

    private void DrawHeader(Rect rect)
    {
        GUI.Label(new Rect(rect.x, rect.y, 140, 30), "MMD2VRM", titleStyle);
        string text = status;
        if (worker != null)
        {
            int seconds = Mathf.FloorToInt(Time.realtimeSinceStartup - workerStarted);
            text = $"{(workerConverts ? "VRM 변환 중" : "모델 조사 중")} · {seconds}초" +
                   (lastProgressLine.Length > 0 ? " · " + lastProgressLine : "");
        }
        var previous = GUI.contentColor;
        if (worker != null) GUI.contentColor = Accent;
        GUI.Label(new Rect(rect.x + 150, rect.y + 6, rect.width - 150, 26), text);
        GUI.contentColor = previous;
    }

    private void DrawLibrary(Rect rect)
    {
        GUILayout.BeginArea(rect);
        if (!showLibrary)
        {
            if (GUILayout.Button("▶", GUILayout.Width(30), GUILayout.Height(30))) showLibrary = true;
            GUILayout.EndArea();
            return;
        }
        GUILayout.BeginHorizontal();
        GUILayout.Label("모델 목록", headingStyle);
        GUILayout.FlexibleSpace();
        if (GUILayout.Button("◀", GUILayout.Width(30))) showLibrary = false;
        GUILayout.EndHorizontal();

        GUILayout.BeginHorizontal();
        string rootName = string.IsNullOrEmpty(libraryRoot) ? "모델 폴더를 고르세요" : Path.GetFileName(libraryRoot.TrimEnd('\\', '/'));
        GUILayout.Label(rootName, smallStyle, GUILayout.Width(rect.width - 118));
        using (new GuiDisabled(picker.IsOpen))
            if (GUILayout.Button("폴더", GUILayout.Width(50))) picker.Open("library-root", "모델 폴더 선택", null, libraryRoot);
        if (GUILayout.Button("갱신", GUILayout.Width(50))) RefreshLibrary();
        GUILayout.EndHorizontal();

        libraryFilter = GUILayout.TextField(libraryFilter);
        if (libraryFilter.Length == 0) GUI.Label(GUILayoutUtility.GetLastRect(), "  검색", smallStyle);
        GUILayout.Space(4);

        libraryScroll = GUILayout.BeginScrollView(libraryScroll, false, false, GUIStyle.none, GUI.skin.verticalScrollbar);
        string lastGroup = null;
        var shown = library.Where(e => libraryFilter.Length == 0 ||
                                       (e.Group + " " + e.Name).IndexOf(libraryFilter, StringComparison.OrdinalIgnoreCase) >= 0).ToList();
        foreach (var entry in shown)
        {
            if (entry.Group != lastGroup)
            {
                GUILayout.Space(lastGroup == null ? 0 : 6);
                GUILayout.Label(entry.Group, smallStyle);
                lastGroup = entry.Group;
            }
            bool selected = string.Equals(entry.Path, selectedModel, StringComparison.OrdinalIgnoreCase);
            var previous = GUI.backgroundColor;
            if (selected) GUI.backgroundColor = Accent;
            using (new GuiDisabled(worker != null))
                if (GUILayout.Button(entry.Label, listButton, GUILayout.Height(40), GUILayout.Width(rect.width - 22)))
                    RunUi(() => SelectModel(entry.Path));
            if (selected && Event.current.type == EventType.Repaint)
            {
                var row = GUILayoutUtility.GetLastRect();
                Fill(new Rect(row.x, row.y + 2, 4, row.height - 4), Accent);
            }
            if (selected && scrollLibraryToSelection && Event.current.type == EventType.Repaint)
            {
                // Bring a model chosen elsewhere (drop, command line, path field) into view.
                libraryScroll.y = Mathf.Max(0, GUILayoutUtility.GetLastRect().y - 80);
                scrollLibraryToSelection = false;
            }
            GUI.backgroundColor = previous;
        }
        if (library.Count == 0)
            GUILayout.Label(string.IsNullOrEmpty(libraryRoot)
                ? "'폴더'를 눌러 PMX가 들어 있는 폴더를 고르면 모델이 여기에 나열됩니다."
                : "이 폴더에서 PMX/PMD를 찾지 못했습니다.", smallStyle);
        GUILayout.EndScrollView();
        GUILayout.Label($"{library.Count}개 · PMX/VRM을 창에 끌어다 놓아도 됩니다", smallStyle);
        GUILayout.EndArea();
    }

    private void DrawPanel(Rect rect)
    {
        GUILayout.BeginArea(rect);
        int problems = MappingProblemCount();
        string mappingLabel = problems > 0 ? $"본 매핑 ({problems})" : "본 매핑";
        tab = GUILayout.Toolbar(Mathf.Clamp(tab, 0, 3), new[] { "작업", mappingLabel, "재질", "고급" }, GUILayout.Height(30));
        GUILayout.Space(6);
        formWidth = rect.width - 30;
        scroll = GUILayout.BeginScrollView(scroll, false, false, GUIStyle.none, GUI.skin.verticalScrollbar);
        if (tab == 0) DrawWorkflow();
        else if (tab == 1) DrawMappings();
        else if (tab == 2) DrawMaterials();
        else DrawAdvanced();
        GUILayout.EndScrollView();
        GUILayout.EndArea();
    }

    // ───────────────────────── workflow tab

    private float outerWidth;

    private void BeginStep(int number, string title, StepState state)
    {
        GUILayout.BeginVertical(cardStyle, GUILayout.Width(formWidth));
        // Content inside a card is narrower by the card's padding.
        outerWidth = formWidth;
        formWidth -= 26;
        GUILayout.BeginHorizontal();
        var (color, word) = state switch
        {
            StepState.Done => (Good, "완료"),
            StepState.Attention => (Caution, "확인 필요"),
            StepState.Ready => (Accent, "진행할 차례"),
            _ => (Muted, "대기"),
        };
        var previous = GUI.contentColor;
        GUI.contentColor = color;
        GUILayout.Label(number.ToString(), badgeStyle, GUILayout.Width(22));
        GUI.contentColor = previous;
        GUILayout.Label(title, headingStyle);
        GUILayout.FlexibleSpace();
        GUI.contentColor = color;
        GUILayout.Label(word, smallStyle, GUILayout.Width(80));
        GUI.contentColor = previous;
        GUILayout.EndHorizontal();
    }

    private void EndStep()
    {
        formWidth = outerWidth;
        GUILayout.EndVertical();
    }

    private void PathRow(string key, ref string value, string pattern, bool save = false, bool folder = false,
        Action<string> onPicked = null)
    {
        GUILayout.BeginHorizontal();
        var selected = picker.Take(key);
        if (selected != null)
        {
            GUI.FocusControl(null);
            value = selected;
            if (onPicked != null) RunConversionUi(() => onPicked(selected));
        }
        value = DrawPathInput(value, formWidth - 92);
        using (new GuiDisabled(picker.IsOpen))
            if (GUILayout.Button("찾기", GUILayout.Width(54)))
            {
                var current = value;
                RunUi(() => picker.Open(key, key, folder ? null : pattern, current, save));
            }
        GUILayout.EndHorizontal();
    }

    private void DrawWorkflow()
    {
        bool busy = worker != null;
        bool hasSource = File.Exists(CleanPath(source));
        var currentInventory = CurrentInventory();
        bool hasConfig = HasCurrentConfig();
        var report = CurrentReport();
        if (report != null && !string.Equals(Path.GetFullPath(reportPath), SafeFullPath(Path.ChangeExtension(CleanPath(output), ".report.json")),
                StringComparison.OrdinalIgnoreCase)) report = null;
        int problems = MappingProblemCount();
        bool authorsMissing = hasConfig && ConfigReviewMessage(config)?.Contains("작성자") == true;

        BeginStep(1, "원본 모델", hasSource ? StepState.Done : StepState.Ready);
        if (hasSource)
        {
            GUILayout.Label(Path.GetFileName(CleanPath(source)), headingStyle);
            GUILayout.Label(Path.GetDirectoryName(Path.GetFullPath(CleanPath(source))), smallStyle);
        }
        else GUILayout.Label("왼쪽 목록에서 고르거나, PMX를 창에 끌어다 놓거나, 경로를 입력하세요.", smallStyle);
        PathRow("원본 PMX / PMD", ref source, "*.pmx;*.pmd", onPicked: path => SelectModel(path));
        if (File.Exists(CleanPath(source)))
        {
            string resolved = Path.GetFullPath(CleanPath(source));
            if (!string.Equals(selectedModel, resolved, StringComparison.OrdinalIgnoreCase))
                RunUi(() => SelectModel(resolved));
        }
        EndStep();

        BeginStep(2, "모델 조사", currentInventory != null ? StepState.Done : hasSource ? StepState.Ready : StepState.Waiting);
        if (currentInventory != null)
        {
            var details = (currentInventory["armatures"] as JArray)?.OfType<JObject>().SelectMany(a => (a["bone_details"] as JArray)?.OfType<JObject>() ?? Enumerable.Empty<JObject>()).ToArray();
            int weighted = details?.Count(b => ((float?)b["weight"] ?? 0) > 0) ?? 0;
            GUILayout.Label($"본 {details?.Length ?? 0}개 (가중치 있음 {weighted}) · 모프 {(currentInventory["morphs"] as JArray)?.Count ?? 0}개 · " +
                            $"재질 {(currentInventory["materials"] as JArray)?.Count ?? 0}개");
            if (skeleton.Count == 0)
                GUILayout.Label("이전 버전으로 조사한 결과라 골격 미리보기가 없습니다. 다시 조사하면 표시됩니다.", smallStyle);
            using (new GuiDisabled(busy || !hasSource))
                if (GUILayout.Button("다시 조사", GUILayout.Width(110))) RunUi(Inspect);
        }
        else
        {
            GUILayout.Label("Blender로 모델을 열어 본·모프·재질 목록을 만들고, 설정 초안이 없으면 함께 만듭니다.", smallStyle);
            using (new GuiDisabled(busy || !hasSource))
                if (GUILayout.Button("모델 조사", primaryButton)) RunUi(Inspect);
        }
        EndStep();

        var configState = !hasConfig ? StepState.Waiting : authorsMissing || problems > 0 ? StepState.Attention : StepState.Done;
        BeginStep(3, "설정 확인", configState);
        if (!hasConfig)
            GUILayout.Label("조사하면 설정 초안이 자동으로 만들어집니다. 기존 설정 JSON을 불러올 수도 있습니다.", smallStyle);
        else
        {
            GUILayout.Label(loadedConfigPath.Length == 0 ? "설정 파일: 저장 전" : "설정 파일: " + Path.GetFileName(loadedConfigPath), smallStyle);
            var previous = GUI.contentColor;
            if (authorsMissing) GUI.contentColor = Bad;
            GUILayout.Label("원본 작성자 (필수 · 여러 명이면 ; 로 구분)");
            GUI.contentColor = previous;
            string entered = GUILayout.TextField(authorInput, GUILayout.Width(formWidth));
            if (entered != authorInput)
            {
                authorInput = entered;
                config["vrm"]["meta"]["authors"] = new JArray(entered.Split(';').Select(n => n.Trim()).Where(n => n.Length > 0));
                conversionFeedback = "";
            }
            var info = CurrentBoneInfo();
            int mapped = ((JObject)config["vrm"]["human_bones"]).Count;
            if (info == null) Status($"휴머노이드 본 {mapped}개 매핑됨 · 조사하면 매핑을 검증할 수 있습니다.", 1);
            else if (problems == 0) Status($"휴머노이드 본 {mapped}개 매핑 · 모두 메시를 움직이는 본입니다.", 0);
            else
            {
                Status($"휴머노이드 본 {mapped}개 매핑 · 확인이 필요한 매핑 {problems}개", 1);
                if (GUILayout.Button("본 매핑 열기", GUILayout.Width(120))) tab = 1;
            }
            var settings = (JObject)config["vrm"];
            Toggle(settings, "preserve_all_morphs", "모프 보존 및 VRM 표정 자동 연결");
            Toggle(settings, "auto_spring_bones", "MMD 물리를 스프링 본으로 변환");
            Toggle(settings, "normalize_t_pose", "T-포즈로 정규화 (VRM 1.0 규격)");
        }
        GUILayout.BeginHorizontal();
        float third = (formWidth - 12) / 3;
        if (GUILayout.Button("설정 불러오기", GUILayout.Width(third))) RunConversionUi(LoadConfigFromForm);
        using (new GuiDisabled(!hasConfig))
            if (GUILayout.Button("설정 저장", GUILayout.Width(third))) RunUi(() =>
            {
                RequireCurrentConfig();
                var suggested = CleanPath(configPath);
                if (suggested.Length == 0 && File.Exists(CleanPath(source)))
                    suggested = Path.ChangeExtension(CleanPath(source), ".config.json");
                picker.Open("save-config", "변환 설정 저장", "*.json", suggested, save: true);
            });
        if (GUILayout.Button("예제 설정", GUILayout.Width(third))) RunUi(() =>
        {
            var example = ParseConfig(File.ReadAllText(Path.Combine(Path.GetDirectoryName(cli), "config.example.json")));
            configPath = "";
            SetConfig(example, "");
            status = "예제 설정을 열었습니다. 모델에 맞게 수정하세요.";
        });
        GUILayout.EndHorizontal();
        EndStep();

        BeginStep(4, "VRM 변환", busy && workerConverts ? StepState.Ready : report != null ? StepState.Done
            : hasSource && hasConfig && !authorsMissing ? StepState.Ready : StepState.Waiting);
        GUILayout.Label("출력 VRM (보고서도 같은 폴더에 저장됩니다)", smallStyle);
        PathRow("출력 VRM", ref output, "*.vrm", save: true);
        useCache = GUILayout.Toggle(useCache, "빠른 재변환 (Blender 단계 재사용)");
        GUILayout.Label("매핑·재질·표정·메타만 바꿨다면 몇 초 안에 끝납니다.", smallStyle);
        GUILayout.BeginHorizontal();
        GUILayout.Label("FBX도 함께", GUILayout.Width(84));
        int nextFbx = GUILayout.Toolbar(fbxChoice, FbxChoices);
        GUILayout.EndHorizontal();
        if (nextFbx != fbxChoice)
        {
            fbxChoice = nextFbx;
            PlayerPrefs.SetInt("fbx-choice", fbxChoice);
            PlayerPrefs.Save();
        }
        if (fbxChoice > 0)
            GUILayout.Label("VRM 옆에 이름.unity.fbx / 이름.unreal.fbx, 사이드카 JSON, 텍스처 폴더(이름.textures)를 만듭니다. FBX에 없는 표정 프리셋·스프링·재질 모드는 사이드카에 담깁니다.", smallStyle);
        using (new GuiDisabled(busy || loading || picker.IsOpen || !hasSource))
        {
            string label = busy && workerConverts
                ? $"변환 중… {Mathf.FloorToInt(Time.realtimeSinceStartup - workerStarted)}초" : "VRM 변환";
            if (GUILayout.Button(label, primaryButton)) RunConversionUi(BeginConversion);
        }
        string hint = busy ? lastProgressLine : conversionFeedback.Length > 0 ? conversionFeedback : ConversionHint();
        if (!string.IsNullOrEmpty(hint)) GUILayout.Label(hint, smallStyle);
        EndStep();

        int warnings = (report?["warnings"] as JArray)?.Count ?? 0;
        BeginStep(5, "결과", report == null ? StepState.Waiting : warnings > 0 ? StepState.Attention : StepState.Done);
        if (report == null) GUILayout.Label("변환하면 요약과 경고가 여기에 표시됩니다.", smallStyle);
        else
        {
            DrawReportSummary();
            if (report["blender_stage"] is JObject stage)
                GUILayout.Label(((bool?)stage["cached"] ?? false)
                    ? $"Blender 단계 캐시 사용 · VRM 단계 {(float?)stage["vrm_stage_seconds"] ?? 0:F1}초"
                    : $"Blender 단계 {(float?)stage["seconds"] ?? 0:F0}초 · VRM 단계 {(float?)stage["vrm_stage_seconds"] ?? 0:F1}초", smallStyle);
            if (report["fbx"] is JArray fbxFiles)
                foreach (var file in fbxFiles.OfType<JObject>())
                {
                    string target = (string)file["target"] == "unity" ? "Unity" : "Unreal";
                    GUILayout.BeginHorizontal();
                    GUILayout.Label($"{target} FBX · 본 {(int?)file["bones"] ?? 0} · 셰이프 키 {(int?)file["shape_keys"] ?? 0}", smallStyle);
                    if (GUILayout.Button("폴더 열기", GUILayout.Width(90))) RunUi(() => OpenInWindows((string)file["fbx"], true));
                    GUILayout.EndHorizontal();
                    if ((string)file["target"] == "unity" && file["unity_importer"]?.Type == JTokenType.String)
                        GUILayout.Label("출력 폴더를 텍스처 폴더까지 Unity 프로젝트에 통째로 넣으면 Editor/MMD2VRMFbxImporter.cs가 휴머노이드 매핑과 투명 재질 설정을 적용합니다.", smallStyle);
                }
            GUILayout.BeginHorizontal();
            using (new GuiDisabled(loading || !File.Exists(CleanPath(output))))
                if (GUILayout.Button("미리보기 다시 열기")) { vrmPath = CleanPath(output); RequestPreview(vrmPath); }
            if (GUILayout.Button("보고서 열기")) RunUi(() => OpenInWindows(reportPath, false));
            if (GUILayout.Button("폴더 열기")) RunUi(() => OpenInWindows(CleanPath(output), true));
            GUILayout.EndHorizontal();
        }
        EndStep();

        GUILayout.Space(4);
        bool healthy = EnvironmentHealthy();
        var before = GUI.contentColor;
        if (!healthy && envTask == null) GUI.contentColor = Caution;
        if (GUILayout.Button($"{(envOpen ? "▼" : "▶")} 환경 설정 · {EnvironmentSummary()}", foldoutStyle, GUILayout.Width(formWidth)))
            envOpen = !envOpen;
        GUI.contentColor = before;
        if (envOpen)
        {
            GUILayout.BeginVertical(cardStyle, GUILayout.Width(formWidth));
            float savedWidth = formWidth;
            formWidth -= 26;
            if (envError != null) Status("Python 실행 실패: " + envError, 2);
            else if (envTask == null && envPillowVersion == null)
                Status("이 Python에 Pillow가 없습니다. 재질 알파를 판정하려면 'python -m pip install Pillow'를 실행하세요.", 1);
            Field("Python 실행 파일", ref python, "*.exe");
            Field("Blender 실행 파일", ref blender, "*.exe");
            if (!File.Exists(CleanPath(blender))) Status("Blender 실행 파일을 찾을 수 없습니다.", 2);
            Field("MMD Tools 폴더 (선택)", ref addon, folder: true);
            using (new GuiDisabled(envTask != null))
                if (GUILayout.Button("다시 확인", GUILayout.Width(110))) StartEnvironmentCheck();
            formWidth = savedWidth;
            GUILayout.EndVertical();
        }
    }

    private static string SafeFullPath(string path)
    {
        try { return Path.GetFullPath(path); }
        catch (Exception) { return path; }
    }

    private void Toggle(JObject settings, string key, string label)
    {
        bool current = (bool?)settings[key] ?? true;
        bool next = GUILayout.Toggle(current, label);
        if (next != current) settings[key] = next;
    }

    // ───────────────────────── mapping tab

    private int MappingProblemCount()
    {
        if (!HasCurrentConfig()) return 0;
        var info = CurrentBoneInfo();
        if (info == null || config["vrm"]?["human_bones"] is not JObject map) return 0;
        return map.Properties().Count(p => info.Check((string)p.Value, map).level > 0);
    }

    private void Highlight(string boneName)
    {
        highlightBone = boneName;
        selectedBone = model == null || string.IsNullOrEmpty(boneName) ? null
            : bones.FirstOrDefault(b => b.name == boneName)
              ?? model.GetComponentsInChildren<Transform>(true).FirstOrDefault(t => t.name == boneName);
    }

    private void DrawMappings()
    {
        if (!HasCurrentConfig()) { GUILayout.Label("작업 탭에서 모델을 고르고 설정을 불러오세요.", smallStyle); return; }
        var map = GetObject(GetObject(config, "vrm"), "human_bones");
        var info = CurrentBoneInfo();
        using (new GuiDisabled(worker != null || info == null || picker.IsOpen))
            if (GUILayout.Button("자동 매핑으로 다시 채우기 (메타 · 재질 설정은 유지)", GUILayout.Width(formWidth)))
                RunUi(FillAutomaticMapping);
        if (info == null)
            GUILayout.Label("모델을 조사하면 매핑 검증과 본 가중치가 표시됩니다.", smallStyle);
        else
        {
            int problems = MappingProblemCount();
            Status(problems == 0 ? "모든 매핑이 메시를 움직이는 본을 가리킵니다." : $"확인이 필요한 매핑 {problems}개", problems == 0 ? 0 : 1);
        }
        GUILayout.BeginHorizontal();
        problemsOnly = GUILayout.Toggle(problemsOnly, "문제 있는 칸만 보기", GUILayout.Width(170));
        if (GUILayout.Button("모두 펼치기", GUILayout.Width(100))) collapsedGroups.Clear();
        if (GUILayout.Button("모두 접기", GUILayout.Width(90))) foreach (var group in MappingGroups) collapsedGroups.Add(group.title);
        GUILayout.EndHorizontal();
        GUILayout.Label("◎를 누르면 미리보기에서 그 본을 노란색으로 표시합니다. * 는 필수 본입니다.", smallStyle);
        GUILayout.Space(4);

        foreach (var (title, roleNames) in MappingGroups)
        {
            int mapped = roleNames.Count(r => !string.IsNullOrEmpty((string)map[r]));
            int issues = roleNames.Count(r => RowLevel(r, map, info) > 0);
            if (problemsOnly && issues == 0) continue;
            bool open = !collapsedGroups.Contains(title) || problemsOnly;
            string header = $"{(open ? "▼" : "▶")}  {title}   {mapped}/{roleNames.Length}" + (issues > 0 ? $"   · 확인 {issues}" : "");
            var before = GUI.contentColor;
            if (issues > 0) GUI.contentColor = Caution;
            if (GUILayout.Button(header, foldoutStyle, GUILayout.Width(formWidth)))
            {
                if (collapsedGroups.Contains(title)) collapsedGroups.Remove(title); else collapsedGroups.Add(title);
            }
            GUI.contentColor = before;
            if (!open) continue;
            foreach (var role in roleNames)
            {
                if (problemsOnly && RowLevel(role, map, info) == 0) continue;
                DrawMappingRow(role, map, info);
            }
            GUILayout.Space(4);
        }

        GUILayout.Space(8);
        GUILayout.Label("원본 본 검색 · 클릭하면 이름이 복사되고 미리보기에 표시됩니다", headingStyle);
        filter = GUILayout.TextField(filter, GUILayout.Width(formWidth));
        if (filter.Length == 0) GUI.Label(GUILayoutUtility.GetLastRect(), "  본 이름 검색", smallStyle);
        if (info == null) return;
        var previous = GUI.color;
        foreach (var name in info.Names.Where(n => n.IndexOf(filter, StringComparison.OrdinalIgnoreCase) >= 0).Take(80))
        {
            float weight = info.Weight[name];
            GUI.color = weight > 0 ? previous : new Color(previous.r, previous.g, previous.b, .45f);
            if (GUILayout.Button($"{name}   ·   가중치 {weight:F0}   ·   부모 {info.ParentOf(name) ?? "없음"}", GUILayout.Width(formWidth)))
            {
                GUIUtility.systemCopyBuffer = name;
                Highlight(name);
            }
        }
        GUI.color = previous;
    }

    private static readonly HashSet<string> RequiredRoles = new(new[]
    {
        "hips", "spine", "head", "leftUpperArm", "leftLowerArm", "leftHand", "rightUpperArm", "rightLowerArm",
        "rightHand", "leftUpperLeg", "leftLowerLeg", "leftFoot", "rightUpperLeg", "rightLowerLeg", "rightFoot",
    });

    private static int RowLevel(string role, JObject map, BoneInfo info)
    {
        var value = (string)map[role] ?? "";
        if (value.Length == 0) return RequiredRoles.Contains(role) ? 2 : 0;
        return info?.Check(value, map).level ?? 0;
    }

    private void DrawMappingRow(string role, JObject map, BoneInfo info)
    {
        var value = (string)map[role] ?? "";
        GUILayout.BeginHorizontal();
        GUILayout.Label(role + (RequiredRoles.Contains(role) ? " *" : ""), GUILayout.Width(170));
        string next = GUILayout.TextField(value, GUILayout.Width(formWidth - 240));
        if (next != value)
        {
            if (next.Length == 0) map.Remove(role); else map[role] = next;
            conversionFeedback = "";
        }
        int level = next.Length == 0 ? (RequiredRoles.Contains(role) ? 2 : -1) : info?.Check(next, map).level ?? -1;
        var previous = GUI.contentColor;
        GUI.contentColor = level switch { 0 => Good, 1 => Caution, 2 => Bad, _ => Muted };
        GUILayout.Label("●", GUILayout.Width(16));
        GUI.contentColor = previous;
        using (new GuiDisabled(next.Length == 0))
            if (GUILayout.Button("◎", GUILayout.Width(30))) Highlight(next);
        GUILayout.EndHorizontal();
        if (level > 0)
        {
            string message = next.Length == 0 ? "필수 본입니다. 원본 본 이름을 입력하세요." : info.Check(next, map).message;
            Status("    " + message, level);
        }
    }

    // ───────────────────────── advanced tab

    private void DrawAdvanced()
    {
        GUILayout.Label("설정 JSON", headingStyle);
        GUILayout.Label("본 매핑·재질 탭에 없는 항목(예: rig.hierarchy_fixes)은 여기서 고친 뒤 '편집 내용 적용'을 누르세요.", smallStyle);
        DrawJson();
        GUILayout.Space(12);
        GUILayout.Label("결과 파일", headingStyle);
        DrawResultFile("모델 조사 결과", inventoryPath);
        string modelConfig = File.Exists(CleanPath(source)) ? Path.ChangeExtension(Path.GetFullPath(CleanPath(source)), ".config.json") : null;
        DrawResultFile("변환 설정", HasCurrentConfig() && loadedConfigPath.Length > 0 ? loadedConfigPath : File.Exists(modelConfig) ? modelConfig : null);
        DrawResultFile("변환된 VRM", generatedVrm, preview: true);
        DrawResultFile("변환 보고서", reportPath);
        GUILayout.Space(12);
        GUILayout.Label("작업 로그", headingStyle);
        if (repeatedSamplerWarnings > 1)
            GUILayout.Label($"Blender 텍스처 샘플러 경고 {repeatedSamplerWarnings}줄은 한 번만 표시합니다.", smallStyle);
        GUILayout.TextArea(log, GUILayout.Width(formWidth), GUILayout.MinHeight(220));
    }

    // ───────────────────────── preview

    private void DrawPreviewArea(Rect rect)
    {
        overlayRects.Clear();
        var selectedVrm = picker.Take("vrm-preview");
        if (selectedVrm != null) { GUI.FocusControl(null); vrmPath = selectedVrm; RequestPreview(vrmPath); }

        GUILayout.BeginArea(new Rect(rect.x, rect.y, rect.width, 32));
        GUILayout.BeginHorizontal();
        using (new GuiDisabled(loading || worker != null || picker.IsOpen))
            if (GUILayout.Button("VRM 열기", GUILayout.Width(90)))
                RunUi(() => picker.Open("vrm-preview", "VRM 파일 열기", "*.vrm", vrmPath));
        string title = loading ? "불러오는 중…" : model != null ? Path.GetFileName(CleanPath(vrmPath))
            : skeleton.Count > 0 ? "골격 미리보기 (변환 전)" : "미리볼 모델이 없습니다";
        GUILayout.Label(title, GUILayout.Width(Mathf.Max(80, rect.width - 470)));
        GUILayout.FlexibleSpace();
        showMesh = GUILayout.Toggle(showMesh, "모델", GUILayout.Width(62));
        showRig = GUILayout.Toggle(showRig, "본", GUILayout.Width(50));
        using (new GuiDisabled(model == null))
        {
            bool nextSway = GUILayout.Toggle(swayPreview, "흔들림", GUILayout.Width(70));
            if (nextSway != swayPreview)
            {
                swayPreview = nextSway;
                if (!swayPreview && model != null) model.transform.rotation = modelRestRotation;
            }
        }
        if (GUILayout.Button("시점 초기화", GUILayout.Width(100))) { yaw = 180; pitch = 8; zoom = 1; }
        GUILayout.EndHorizontal();
        GUILayout.EndArea();

        float controls = model != null ? 70 : 0;
        var view = new Rect(rect.x, rect.y + 36, rect.width, rect.height - 36 - controls);
        var boneListRect = new Rect(view.xMax - 372, view.y + 8, 364, Mathf.Min(420, view.height - 16));
        var expressionRect = new Rect(view.x + 8, view.yMax - Mathf.Min(380, view.height - 16) - 8, 340, Mathf.Min(380, view.height - 16));
        if (showBoneList && model != null) overlayRects.Add(boneListRect);
        if (expressionListOpen && model != null) overlayRects.Add(expressionRect);
        DrawPreview(view);
        if (showBoneList && model != null) DrawBoneList(boneListRect);
        if (expressionListOpen && model != null) DrawExpressionList(expressionRect);
        if (model != null) DrawPreviewControls(new Rect(rect.x, view.yMax + 6, rect.width, controls - 6));
    }

    private void DrawPreviewControls(Rect rect)
    {
        GUILayout.BeginArea(rect);
        GUILayout.BeginHorizontal();
        GUILayout.Label("자세", GUILayout.Width(40));
        int nextPose = GUILayout.Toolbar(poseIndex, poseLabels, GUILayout.Width(Mathf.Min(440, rect.width - 260)));
        float nextAmount = GUILayout.HorizontalSlider(poseAmount, 0, 1, GUILayout.Width(100));
        if (nextPose != poseIndex || !Mathf.Approximately(nextAmount, poseAmount))
        {
            poseIndex = nextPose;
            poseAmount = nextAmount;
            ApplyTestPose();
        }
        GUILayout.FlexibleSpace();
        showBoneList = GUILayout.Toggle(showBoneList, "본 목록", GUI.skin.button, GUILayout.Width(80));
        GUILayout.EndHorizontal();

        GUILayout.BeginHorizontal();
        GUILayout.Label("표정", GUILayout.Width(40));
        if (previewExpressions.Length > 0)
        {
            var expression = previewExpressions[expressionIndex];
            if (GUILayout.Button("‹", GUILayout.Width(28))) SelectExpression(-1);
            if (GUILayout.Button($"{expression.Name}  ({expressionIndex + 1}/{previewExpressions.Length})  ▼", GUILayout.Width(Mathf.Min(300, rect.width - 330))))
                expressionListOpen = !expressionListOpen;
            if (GUILayout.Button("›", GUILayout.Width(28))) SelectExpression(1);
            float next = GUILayout.HorizontalSlider(expressionWeight, 0, 1, GUILayout.Width(100));
            if (GUILayout.Button("초기화", GUILayout.Width(60))) next = 0;
            if (!Mathf.Approximately(next, expressionWeight))
            {
                expressionWeight = next;
                model.Runtime.Expression.SetWeight(expression, expressionWeight);
            }
        }
        else GUILayout.Label("표정이 없습니다", smallStyle);
        GUILayout.EndHorizontal();
        GUILayout.EndArea();
    }

    private void DrawExpressionList(Rect rect)
    {
        Fill(rect, new Color32(30, 37, 51, 245));
        GUILayout.BeginArea(new Rect(rect.x + 8, rect.y + 8, rect.width - 16, rect.height - 16));
        GUILayout.BeginHorizontal();
        expressionFilter = GUILayout.TextField(expressionFilter, GUILayout.Width(rect.width - 70));
        if (expressionFilter.Length == 0) GUI.Label(GUILayoutUtility.GetLastRect(), "  표정 검색", smallStyle);
        if (GUILayout.Button("닫기", GUILayout.Width(44))) expressionListOpen = false;
        GUILayout.EndHorizontal();
        expressionScroll = GUILayout.BeginScrollView(expressionScroll);
        for (int i = 0; i < previewExpressions.Length; i++)
        {
            var key = previewExpressions[i];
            if (expressionFilter.Length > 0 && key.Name.IndexOf(expressionFilter, StringComparison.OrdinalIgnoreCase) < 0) continue;
            string label = (key.Preset == ExpressionPreset.custom ? "" : "[프리셋] ") + key.Name;
            var previous = GUI.backgroundColor;
            if (i == expressionIndex) GUI.backgroundColor = Accent;
            if (GUILayout.Button(label, listButton))
            {
                model.Runtime.Expression.SetWeight(previewExpressions[expressionIndex], 0);
                expressionIndex = i;
                expressionWeight = 1;
                model.Runtime.Expression.SetWeight(key, 1);
                expressionListOpen = false;
            }
            GUI.backgroundColor = previous;
        }
        GUILayout.EndScrollView();
        GUILayout.EndArea();
    }

    private void DrawBoneList(Rect rect)
    {
        Fill(rect, new Color32(30, 37, 51, 245));
        GUILayout.BeginArea(new Rect(rect.x + 8, rect.y + 8, rect.width - 16, rect.height - 16));
        GUILayout.BeginHorizontal();
        GUILayout.Label($"스키닝 본 {bones.Count}개", headingStyle);
        GUILayout.FlexibleSpace();
        if (GUILayout.Button("닫기", GUILayout.Width(44))) showBoneList = false;
        GUILayout.EndHorizontal();
        boneListScroll = GUILayout.BeginScrollView(boneListScroll);
        foreach (var bone in bones)
        {
            roles.TryGetValue(bone, out var role);
            var previous = GUI.backgroundColor;
            if (bone == selectedBone) GUI.backgroundColor = Caution;
            if (GUILayout.Button($"{role ?? "—"}   {bone.name}", listButton)) { selectedBone = bone; highlightBone = bone.name; }
            GUI.backgroundColor = previous;
        }
        GUILayout.EndScrollView();
        GUILayout.EndArea();
    }

    private void DrawPreview(Rect rect)
    {
        Fill(rect, PreviewBackground);
        bool showSkeleton = model == null && skeleton.Count > 0;
        if (model == null && !showSkeleton)
        {
            GUI.Label(rect, loading ? "모델을 불러오는 중…"
                : "변환한 VRM이 여기에 표시됩니다.\n조사만 한 모델은 골격이 먼저 표시됩니다.",
                new GUIStyle(GUI.skin.label) { alignment = TextAnchor.MiddleCenter, wordWrap = true });
            return;
        }
        Event input = Event.current;
        bool overOverlay = overlayRects.Any(r => r.Contains(input.mousePosition));
        if (input.type == EventType.MouseDown && input.button == 0 && rect.Contains(input.mousePosition) && !overOverlay) orbiting = true;
        if (input.rawType == EventType.MouseUp) orbiting = false;
        if (input.type == EventType.MouseDrag && orbiting)
        {
            yaw += input.delta.x * .45f;
            pitch = Mathf.Clamp(pitch - input.delta.y * .45f, -75, 75);
            input.Use();
        }
        if (input.type == EventType.ScrollWheel && rect.Contains(input.mousePosition) && !overOverlay)
        {
            zoom = Mathf.Clamp(zoom * Mathf.Exp(input.delta.y * .07f), .2f, 4f);
            input.Use();
        }
        if (input.type == EventType.Repaint)
        {
            int w = Mathf.Max(1, Mathf.RoundToInt(rect.width * GUI.matrix.m00));
            int h = Mathf.Max(1, Mathf.RoundToInt(rect.height * GUI.matrix.m11));
            if (view == null || view.width != w || view.height != h)
            {
                if (view != null) { view.Release(); Destroy(view); }
                view = new RenderTexture(w, h, 24);
                viewCamera.targetTexture = view;
            }
            var framed = showSkeleton ? skeletonBounds : previewBounds;
            var rotation = Quaternion.Euler(pitch, yaw, 0);
            viewCamera.aspect = (float)w / h;
            previewBounds = framed;
            float distance = FitDistance(rotation) * zoom;
            viewCamera.transform.SetPositionAndRotation(framed.center - rotation * Vector3.forward * distance, rotation);
            viewCamera.nearClipPlane = Mathf.Max(.001f, distance / 1000f);
            viewCamera.farClipPlane = distance + Mathf.Max(.1f, framed.size.magnitude * 2);
            if (showMesh && !showSkeleton) viewCamera.Render();
            var previous = RenderTexture.active;
            RenderTexture.active = view;
            try
            {
                if (!showMesh || showSkeleton) GL.Clear(true, true, viewCamera.backgroundColor);
                if (showSkeleton) DrawSkeletonOverlay(w, h);
                else if (showRig) DrawRigOverlay(w, h);
            }
            finally { RenderTexture.active = previous; }
            GUI.DrawTexture(rect, view);
        }
        if (showSkeleton)
            GUI.Label(new Rect(rect.x + 10, rect.y + 8, rect.width - 20, 44),
                "골격 미리보기 · 변환 전 · 청록 = 매핑됨, 노랑 = 확인 필요, 회색 = 가중치 없음", smallStyle);
    }

    private void DrawLine(Vector3 from, Vector3 to, int width, int height, Color color, float thickness)
    {
        var a3 = viewCamera.WorldToViewportPoint(from);
        var b3 = viewCamera.WorldToViewportPoint(to);
        if (a3.z <= viewCamera.nearClipPlane || b3.z <= viewCamera.nearClipPlane) return;
        var a = new Vector3(a3.x * width, a3.y * height);
        var b = new Vector3(b3.x * width, b3.y * height);
        var edge = b - a;
        if (edge.sqrMagnitude < .1f) return;
        var side = new Vector3(-edge.y, edge.x).normalized * thickness;
        GL.Color(color);
        GL.Vertex(a - side);
        GL.Vertex(a + side);
        GL.Vertex(b + side);
        GL.Vertex(b - side);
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
            bool selected = bone == selectedBone || (highlightBone != null && bone.name == highlightBone);
            var color = selected ? Color.yellow : roles.ContainsKey(bone) ? Color.cyan : new Color(.38f, .54f, .68f, .72f);
            DrawLine(bone.parent.position, bone.position, width, height, color, selected ? 2f : .7f);
        }
        GL.End();
        GL.PopMatrix();
    }

    private void DrawSkeletonOverlay(int width, int height)
    {
        if (rigOverlay == null || !rigOverlay.SetPass(0)) return;
        var heads = new Dictionary<string, Vector3>();
        foreach (var bone in skeleton) heads[bone.name] = bone.head;
        JObject map = HasCurrentConfig() ? config["vrm"]?["human_bones"] as JObject : null;
        var info = CurrentBoneInfo();
        var mapped = new Dictionary<string, int>();
        if (map != null)
            foreach (var property in map.Properties())
            {
                string name = (string)property.Value;
                if (!string.IsNullOrEmpty(name)) mapped[name] = info?.Check(name, map).level ?? 0;
            }
        GL.PushMatrix();
        GL.LoadPixelMatrix(0, width, 0, height);
        GL.Begin(GL.QUADS);
        foreach (var (name, head, parent, weight) in skeleton)
        {
            if (parent == null || !heads.TryGetValue(parent, out var start)) continue;
            bool highlighted = highlightBone != null && name == highlightBone;
            Color color = highlighted ? Color.yellow
                : mapped.TryGetValue(name, out var level) ? (level > 0 ? Caution : Color.cyan)
                : weight > 0 ? new Color(.45f, .6f, .78f, .85f) : new Color(.4f, .42f, .48f, .45f);
            float thickness = highlighted ? 2.4f : mapped.ContainsKey(name) ? 1.4f : .7f;
            DrawLine(start, head, width, height, color, thickness);
        }
        GL.End();
        GL.PopMatrix();
    }
}
