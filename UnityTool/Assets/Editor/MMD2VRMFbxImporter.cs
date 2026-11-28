// MMD2VRM FBX importer for Unity.
//
// Copy this file into any Editor folder of your Unity project. When an FBX exported by
// `mmd2vrm fbx --target unity` is imported next to its "<name>.sidecar.json", this sets the
// model up as a Humanoid with the exact bone mapping from the converter. Unity's automatic
// mapping is not used, because it tends to pick MMD twist bones as the upper arm. It also
// bakes the axis conversion so the root has no -90 degree rotation.
//
// Licensed under the Apache License 2.0, like the rest of MMD2VRM.

using System;
using System.IO;
using System.Linq;
using UnityEditor;
using UnityEngine;

public sealed class MMD2VRMFbxImporter : AssetPostprocessor
{
    [Serializable]
    private sealed class Sidecar
    {
        public string format;
        public HumanEntry[] unityHumanoid;
        public MaterialEntry[] unityMaterials;
    }

    [Serializable]
    private sealed class MaterialEntry
    {
        public string name;
        public string alphaMode;
        public float alphaCutoff = 0.5f;
        public bool doubleSided;
    }

    [Serializable]
    private sealed class HumanEntry
    {
        public string humanName;
        public string boneName;
    }

    public static string SidecarPath(string fbxPath) =>
        Path.Combine(Path.GetDirectoryName(fbxPath) ?? "", Path.GetFileNameWithoutExtension(fbxPath) + ".sidecar.json");

    private Sidecar ReadSidecar()
    {
        if (!assetPath.EndsWith(".fbx", StringComparison.OrdinalIgnoreCase)) return null;
        string sidecarPath = SidecarPath(assetPath);
        if (!File.Exists(sidecarPath)) return null;
        Sidecar sidecar;
        try { sidecar = JsonUtility.FromJson<Sidecar>(File.ReadAllText(sidecarPath)); }
        catch (Exception ex)
        {
            Debug.LogWarning($"MMD2VRM: could not read {sidecarPath}: {ex.Message}");
            return null;
        }
        return sidecar?.format != null && sidecar.format.StartsWith("mmd2vrm-fbx-sidecar", StringComparison.Ordinal)
            ? sidecar : null;
    }

    /// <summary>FBX carries no alpha mode, so Unity imports every material opaque. Apply the VRM's.</summary>
    private void OnPostprocessModel(GameObject root)
    {
        var entries = ReadSidecar()?.unityMaterials;
        if (entries == null) return;
        foreach (var material in root.GetComponentsInChildren<Renderer>(true).SelectMany(r => r.sharedMaterials)
                     .Where(m => m != null).Distinct())
        {
            var entry = entries.FirstOrDefault(m => m.name == material.name);
            if (entry != null) ApplyAlphaMode(material, entry);
        }
    }

    private static void ApplyAlphaMode(Material material, MaterialEntry entry)
    {
        bool blend = entry.alphaMode == "BLEND", mask = entry.alphaMode == "MASK";
        if (!blend && !mask) return;
        if (material.HasProperty("_Cutoff")) material.SetFloat("_Cutoff", entry.alphaCutoff);
        if (material.HasProperty("_Mode"))
        {
            // Built-in Standard shader: 1 = Cutout, 2 = Fade.
            material.SetFloat("_Mode", blend ? 2 : 1);
        }
        else if (material.HasProperty("_Surface"))
        {
            // URP Lit: Surface 1 = Transparent; alpha clipping for MASK.
            material.SetFloat("_Surface", blend ? 1 : 0);
            if (material.HasProperty("_AlphaClip")) material.SetFloat("_AlphaClip", mask ? 1 : 0);
            if (blend) material.EnableKeyword("_SURFACE_TYPE_TRANSPARENT");
            if (entry.doubleSided && material.HasProperty("_Cull")) material.SetFloat("_Cull", 0);
        }
        if (material.HasProperty("_SrcBlend")) material.SetFloat("_SrcBlend", blend ? 5 : 1);   // SrcAlpha : One
        if (material.HasProperty("_DstBlend")) material.SetFloat("_DstBlend", blend ? 10 : 0);  // OneMinusSrcAlpha : Zero
        if (material.HasProperty("_ZWrite")) material.SetFloat("_ZWrite", blend ? 0 : 1);
        if (mask) material.EnableKeyword("_ALPHATEST_ON"); else material.DisableKeyword("_ALPHATEST_ON");
        if (blend) material.EnableKeyword("_ALPHABLEND_ON"); else material.DisableKeyword("_ALPHABLEND_ON");
        material.SetOverrideTag("RenderType", blend ? "Transparent" : "TransparentCutout");
        material.renderQueue = blend ? 3000 : 2450;
    }

    private void OnPreprocessModel()
    {
        var sidecar = ReadSidecar();
        if (sidecar?.unityHumanoid == null || sidecar.unityHumanoid.Length == 0) return;

        var importer = (ModelImporter)assetImporter;
        var known = HumanTrait.BoneName;
        var human = sidecar.unityHumanoid
            .Where(entry => known.Contains(entry.humanName) && !string.IsNullOrEmpty(entry.boneName))
            .Select(entry => new HumanBone
            {
                humanName = entry.humanName,
                boneName = entry.boneName,
                limit = new HumanLimit { useDefaultValues = true },
            })
            .ToArray();
        var description = importer.humanDescription;
        description.human = human;
        importer.humanDescription = description;
        importer.animationType = ModelImporterAnimationType.Human;
        importer.avatarSetup = ModelImporterAvatarSetup.CreateFromThisModel;
        importer.importBlendShapes = true;
        importer.bakeAxisConversion = true;
    }
}
