using System;
using System.IO;
using System.Linq;
using System.Text;
using UnityEditor;
using UnityEngine;

/// <summary>
/// Imports an exported FBX into this project as a Humanoid and reports whether Unity's
/// automatic avatar mapping accepted it. Batch mode:
/// Unity.exe -batchmode -quit -projectPath UnityTool -executeMethod FbxImportCheck.Run -fbxCheck model.fbx -fbxCheckOut result.json
/// </summary>
public static class FbxImportCheck
{
    private const string Folder = "Assets/_FbxCheck";

    public static void Run()
    {
        var arguments = Environment.GetCommandLineArgs();
        string Argument(string name)
        {
            int index = Array.IndexOf(arguments, name);
            return index >= 0 && index + 1 < arguments.Length ? arguments[index + 1] : null;
        }
        string source = Argument("-fbxCheck");
        string output = Argument("-fbxCheckOut") ?? Path.ChangeExtension(source, ".unitycheck.json");
        if (string.IsNullOrEmpty(source) || !File.Exists(source)) throw new FileNotFoundException("Pass -fbxCheck <file.fbx>");

        Directory.CreateDirectory(Folder);
        string assetPath = $"{Folder}/{Path.GetFileName(source)}";
        // Copy the sidecar first so MMD2VRMFbxImporter sees it on the first import.
        string sidecar = MMD2VRMFbxImporter.SidecarPath(source);
        bool hasSidecar = File.Exists(sidecar);
        if (hasSidecar) File.Copy(sidecar, MMD2VRMFbxImporter.SidecarPath(assetPath), true);
        // MODEL.<target>.fbx references its textures in MODEL.textures beside it.
        string stem = Path.GetFileNameWithoutExtension(Path.GetFileNameWithoutExtension(source));
        string textures = Path.Combine(Path.GetDirectoryName(source) ?? "", stem + ".textures");
        if (Directory.Exists(textures))
        {
            string target = Path.Combine(Folder, stem + ".textures");
            Directory.CreateDirectory(target);
            foreach (string file in Directory.GetFiles(textures))
                File.Copy(file, Path.Combine(target, Path.GetFileName(file)), true);
            AssetDatabase.Refresh(ImportAssetOptions.ForceSynchronousImport);
        }
        File.Copy(source, assetPath, true);
        AssetDatabase.Refresh(ImportAssetOptions.ForceSynchronousImport);
        try
        {
            var importer = (ModelImporter)AssetImporter.GetAtPath(assetPath);
            importer.animationType = ModelImporterAnimationType.Human;
            importer.avatarSetup = ModelImporterAvatarSetup.CreateFromThisModel;
            importer.importBlendShapes = true;
            importer.SaveAndReimport();

            var avatar = AssetDatabase.LoadAllAssetsAtPath(assetPath).OfType<Avatar>().FirstOrDefault();
            var prefab = AssetDatabase.LoadAssetAtPath<GameObject>(assetPath);
            var instance = UnityEngine.Object.Instantiate(prefab);
            var animator = instance.GetComponent<Animator>() ?? instance.AddComponent<Animator>();
            animator.avatar = avatar;
            var renderers = instance.GetComponentsInChildren<SkinnedMeshRenderer>(true);
            int blendShapes = renderers.Sum(r => r.sharedMesh != null ? r.sharedMesh.blendShapeCount : 0);
            var bounds = renderers.Select(r => r.bounds).Aggregate((a, b) => { a.Encapsulate(b); return a; });

            string Mapped(HumanBodyBones bone) => avatar != null && avatar.isHuman ? animator.GetBoneTransform(bone)?.name : null;
            var leftUpperArm = animator.isHuman ? animator.GetBoneTransform(HumanBodyBones.LeftUpperArm) : null;
            var leftLowerArm = animator.isHuman ? animator.GetBoneTransform(HumanBodyBones.LeftLowerArm) : null;
            float armDrop = leftUpperArm != null && leftLowerArm != null
                ? Vector3.Angle(leftLowerArm.position - leftUpperArm.position,
                    Vector3.ProjectOnPlane(leftLowerArm.position - leftUpperArm.position, Vector3.up)) : -1;

            var json = new StringBuilder("{");
            json.Append($"\"sidecar\":{(hasSidecar ? "true" : "false")},\"rightUpperArm\":\"{Mapped(HumanBodyBones.RightUpperArm)}\",");
            json.Append($"\"leftLowerArm\":\"{Mapped(HumanBodyBones.LeftLowerArm)}\",\"leftThumbProximal\":\"{Mapped(HumanBodyBones.LeftThumbProximal)}\",");
            json.Append($"\"avatarValid\":{(avatar != null && avatar.isValid ? "true" : "false")},");
            json.Append($"\"avatarHuman\":{(avatar != null && avatar.isHuman ? "true" : "false")},");
            json.Append($"\"mappedBones\":{(avatar != null ? avatar.humanDescription.human.Length : 0)},");
            json.Append($"\"hips\":\"{Mapped(HumanBodyBones.Hips)}\",\"leftUpperArm\":\"{Mapped(HumanBodyBones.LeftUpperArm)}\",");
            json.Append($"\"leftIndexProximal\":\"{Mapped(HumanBodyBones.LeftIndexProximal)}\",\"leftEye\":\"{Mapped(HumanBodyBones.LeftEye)}\",");
            json.Append($"\"leftArmDropDegrees\":{armDrop:F2},");
            json.Append($"\"blendShapes\":{blendShapes},\"skinnedMeshes\":{renderers.Length},");
            json.Append($"\"height\":{bounds.size.y:F3},");
            json.Append($"\"rootChildren\":\"{string.Join("; ", instance.transform.Cast<Transform>().Select(t => $"{t.name} rot {t.localEulerAngles} scale {t.localScale}"))}\",");
            var hips = animator.isHuman ? animator.GetBoneTransform(HumanBodyBones.Hips) : null;
            json.Append($"\"hipsHeight\":{(hips != null ? hips.position.y : -1):F3},");
            var materials = renderers.SelectMany(r => r.sharedMaterials).Where(m => m != null).Distinct().ToArray();
            var untextured = materials.Where(m => !m.HasProperty("_MainTex") && !m.HasProperty("_BaseMap")
                || (m.mainTexture == null)).Select(m => m.name).ToArray();
            json.Append($"\"materials\":{materials.Length},\"texturedMaterials\":{materials.Length - untextured.Length},");
            json.Append($"\"untexturedMaterials\":\"{string.Join("; ", untextured)}\",");
            json.Append($"\"shader\":\"{materials.FirstOrDefault()?.shader.name}\",");
            // Standard shader _Mode: 0 opaque, 1 cutout, 2 fade, 3 transparent.
            json.Append($"\"materialModes\":\"{string.Join("; ", materials.Select(m => $"{m.name}={(m.HasProperty("_Mode") ? m.GetFloat("_Mode") : -1)}/{m.renderQueue}"))}\"");
            json.Append("}");
            File.WriteAllText(output, json.ToString());
            Debug.Log("FbxImportCheck " + json);
            UnityEngine.Object.DestroyImmediate(instance);
        }
        finally
        {
            AssetDatabase.DeleteAsset(Folder);
        }
    }
}
