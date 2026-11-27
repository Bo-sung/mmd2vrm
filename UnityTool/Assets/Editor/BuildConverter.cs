using System;
using System.IO;
using System.Linq;
using UnityEditor;
using UnityEditor.Build.Reporting;
using UnityEditor.SceneManagement;
using UnityEngine;

public static class BuildConverter
{
    [MenuItem("MMD2VRM/Build Windows App")]
    public static void Windows()
    {
        const string scenePath = "Assets/Converter.unity";
        if (!File.Exists(scenePath))
        {
            var scene = EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, NewSceneMode.Single);
            new GameObject("Converter").AddComponent<ConverterApp>();
            EditorSceneManager.SaveScene(scene, scenePath);
        }
        EditorBuildSettings.scenes = new[] { new EditorBuildSettingsScene(scenePath, true) };
        PlayerSettings.productName = "MMD2VRM Converter";
        PlayerSettings.defaultScreenWidth = 1280;
        PlayerSettings.defaultScreenHeight = 800;
        PlayerSettings.fullScreenMode = FullScreenMode.Windowed;
        PlayerSettings.resizableWindow = true;
        PlayerSettings.runInBackground = true;
        IncludePreviewShaders();
        AssetDatabase.SaveAssets();

        var directory = Path.GetFullPath(Environment.GetEnvironmentVariable("MMD2VRM_BUILD_DIR") ?? "Build/Windows");
        Directory.CreateDirectory(directory);
        var report = BuildPipeline.BuildPlayer(new[] { scenePath }, Path.Combine(directory, "MMD2VRM.exe"),
            BuildTarget.StandaloneWindows64, BuildOptions.None);
        if (report.summary.result != BuildResult.Succeeded)
            throw new InvalidOperationException($"Windows build failed: {report.summary.result}");

        var cliDirectory = Path.Combine(directory, "MMD2VRM_Data", "StreamingAssets", "CLI");
        Directory.CreateDirectory(cliDirectory);
        foreach (string file in new[] { "mmd2vrm.py", "mmd2vrm_backend.py", "blender_import_export.py", "blender_preserve.py", "vrm_injector.py", "config_draft.py", "mmd2vrm_batch.py", "mmd2vrm_fbx.py", "blender_fbx_export.py", "config.example.json" })
            File.Copy(Path.Combine("..", file), Path.Combine(cliDirectory, file), true);
        File.Copy("Assets/Editor/MMD2VRMFbxImporter.cs", Path.Combine(cliDirectory, "MMD2VRMFbxImporter.cs"), true);
        Debug.Log($"Windows app built at {directory}");
    }

    private static void IncludePreviewShaders()
    {
        var settings = new SerializedObject(AssetDatabase.LoadAllAssetsAtPath("ProjectSettings/GraphicsSettings.asset")[0]);
        var included = settings.FindProperty("m_AlwaysIncludedShaders");
        foreach (string name in new[] { "Standard", "VRM10/MToon10", "UniGLTF/UniUnlit", "Hidden/UniGLTF/StandardMapImporter" })
        {
            var shader = Shader.Find(name);
            if (shader == null) throw new InvalidOperationException($"Missing preview shader: {name}");
            if (Enumerable.Range(0, included.arraySize).Any(i => included.GetArrayElementAtIndex(i).objectReferenceValue == shader))
                continue;
            int index = included.arraySize;
            included.InsertArrayElementAtIndex(index);
            included.GetArrayElementAtIndex(index).objectReferenceValue = shader;
        }
        settings.ApplyModifiedPropertiesWithoutUndo();
    }
}
