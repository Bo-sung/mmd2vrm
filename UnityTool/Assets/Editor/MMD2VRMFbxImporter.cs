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
    }

    [Serializable]
    private sealed class HumanEntry
    {
        public string humanName;
        public string boneName;
    }

    public static string SidecarPath(string fbxPath) =>
        Path.Combine(Path.GetDirectoryName(fbxPath) ?? "", Path.GetFileNameWithoutExtension(fbxPath) + ".sidecar.json");

    private void OnPreprocessModel()
    {
        if (!assetPath.EndsWith(".fbx", StringComparison.OrdinalIgnoreCase)) return;
        string sidecarPath = SidecarPath(assetPath);
        if (!File.Exists(sidecarPath)) return;
        Sidecar sidecar;
        try { sidecar = JsonUtility.FromJson<Sidecar>(File.ReadAllText(sidecarPath)); }
        catch (Exception ex)
        {
            Debug.LogWarning($"MMD2VRM: could not read {sidecarPath}: {ex.Message}");
            return;
        }
        if (sidecar?.format == null || !sidecar.format.StartsWith("mmd2vrm-fbx-sidecar", StringComparison.Ordinal)
            || sidecar.unityHumanoid == null || sidecar.unityHumanoid.Length == 0) return;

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
