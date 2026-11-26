"""Build a reviewable VRM conversion config from model inspection data."""

from __future__ import annotations

import re
import unicodedata
from itertools import product
from pathlib import Path

from vrm_injector import REQUIRED_HUMAN_BONES


def _key(name):
    return re.sub(r"[\s_.-]+", "", unicodedata.normalize("NFKC", name).casefold())


def build_draft(inventory: dict, source: Path) -> dict:
    armatures = inventory.get("armatures", [])
    armature = max(
        armatures,
        key=lambda item: sum(bone["weight"] for bone in item.get("bone_details", [])),
        default={},
    )
    details = {bone["name"]: bone for bone in armature.get("bone_details", [])}
    by_key = {}
    for name in details:
        by_key.setdefault(_key(name), []).append(name)
    parents = {name: bone["parent"] for name, bone in details.items()}
    mapping = {}
    fixes = []

    def candidates(aliases):
        return list(dict.fromkeys(name for alias in aliases for name in by_key.get(_key(alias), [])))

    def find(*aliases):
        return next(iter(candidates(aliases)), None)

    def ancestor(parent, child):
        while child in parents:
            child = parents[child]
            if child == parent:
                return True
        return False

    def assign(role, node):
        if node and node not in mapping.values():
            mapping[role] = node

    hips = find("下半身", "hips", "pelvis", "j_bip_c_hips", "骨盆")
    spine = find("上半身", "spine", "spine01", "j_bip_c_spine", "脊柱")
    if hips and spine and not ancestor(hips, spine):
        if _key(hips) == _key("下半身") and _key(spine) == _key("上半身") and parents[spine] and parents[spine] == parents[hips]:
            parents[spine] = hips
            fixes.append({"child": spine, "parent": hips})
        else:
            spine = None
    assign("hips", hips)
    assign("spine", spine)
    neck = find("首", "neck", "j_bip_c_neck", "颈")
    head = find("頭", "head", "j_bip_c_head", "头")
    # Derive chest/upperChest from the actual spine-to-neck path. Rigs number their
    # upper-body bones differently (上半身→上半身2, →上半身3→上半身2, →上半身2→上半身1).
    torso_path = []
    if spine and neck and ancestor(spine, neck):
        node = parents.get(neck)
        while node and node != spine:
            torso_path.insert(0, node)
            node = parents.get(node)
    if torso_path:
        chest, upper_chest = torso_path[0], (torso_path[-1] if len(torso_path) > 1 else None)
    else:
        chest = find("上半身2", "上半身1", "chest", "spine02", "j_bip_c_chest")
        upper_chest = find("upperChest", "spine03", "j_bip_c_upperchest")
    torso = spine
    for role, node in (("chest", chest), ("upperChest", upper_chest), ("neck", neck), ("head", head)):
        if torso and node and ancestor(torso, node) and (role == "head" or not head or ancestor(node, head)):
            assign(role, node)
            torso = node

    def side_names(jp, english, marker, short, side):
        aliases = [name for word in jp for name in (f"{word}.{short}", marker + word)]
        return aliases + [name for word in english for name in
                          (side + word, f"{word}.{short}", f"{short}_{word}", f"j_bip_{short}_{word}")]

    for side, short, marker in (("left", "L", "左"), ("right", "R", "右")):
        limbs = (
            (("UpperLeg", "LowerLeg", "Foot"), (("足D", "足"), ("ひざD", "ひざ", "膝"), ("足首D", "足首")),
             (("UpperLeg", "Thigh"), ("LowerLeg", "Calf", "Shin"), ("Foot", "Ankle")), hips),
            (("UpperArm", "LowerArm", "Hand"), (("腕",), ("ひじ", "肘"), ("手首",)),
             (("UpperArm", "Arm"), ("LowerArm", "Forearm"), ("Hand", "Wrist")), spine),
        )
        for roles, japanese, english, root in limbs:
            choices = [candidates(side_names(jp, en, marker, short, side)) for jp, en in zip(japanese, english)]
            chains = (chain for chain in product(*choices)
                      if root and ancestor(root, chain[0]) and ancestor(chain[0], chain[1]) and ancestor(chain[1], chain[2]))
            chain = max(chains, key=lambda names: sum(details[name]["weight"] for name in names), default=None)
            if chain:
                for role, name in zip(roles, chain):
                    assign(side + role, name)

    children = {}
    for name, parent in parents.items():
        children.setdefault(parent, []).append(name)

    def deforms(name):
        stack = [name]
        while stack:
            current = stack.pop()
            if details[current]["weight"] > 0:
                return True
            stack.extend(children.get(current, []))
        return False

    def pick(aliases, below, above=None):
        """Best weighted candidate that sits between two already mapped bones."""
        found = [name for name in candidates(aliases)
                 if below and ancestor(below, name) and (not above or ancestor(name, above))
                 and name not in mapping.values() and deforms(name)]
        return max(found, key=lambda name: details[name]["weight"], default=None)

    fingers = (
        ("Thumb", ("Metacarpal", "Proximal", "Distal"), ("親指０", "親指１", "親指２"), ("thumb0", "thumb1", "thumb2")),
        ("Index", ("Proximal", "Intermediate", "Distal"), ("人指１", "人指２", "人指３"), ("index1", "index2", "index3")),
        ("Middle", ("Proximal", "Intermediate", "Distal"), ("中指１", "中指２", "中指３"), ("middle1", "middle2", "middle3")),
        ("Ring", ("Proximal", "Intermediate", "Distal"), ("薬指１", "薬指２", "薬指３"), ("ring1", "ring2", "ring3")),
        ("Little", ("Proximal", "Intermediate", "Distal"), ("小指１", "小指２", "小指３"), ("little1", "little2", "little3")),
    )
    for side, short, marker in (("left", "L", "左"), ("right", "R", "右")):
        upper_arm, hand = mapping.get(side + "UpperArm"), mapping.get(side + "Hand")
        assign(side + "Shoulder", pick(side_names(("肩",), ("Shoulder", "Clavicle"), marker, short, side),
                                       mapping.get("spine"), upper_arm))
        if mapping.get("head"):
            assign(side + "Eye", pick(side_names(("目",), ("Eye",), marker, short, side), mapping["head"]))
        if mapping.get(side + "Foot"):
            assign(side + "Toes", pick(side_names(("足先EX", "つま先"), ("Toes", "Toe"), marker, short, side),
                                       mapping[side + "Foot"]))
        if not hand:
            continue
        for finger, segments, japanese, english in fingers:
            parent = hand
            # Missing segments are skipped; a rig without 親指０ starts its thumb at Proximal.
            names = [pick(side_names((jp,), (en,), marker, short, side), hand) for jp, en in zip(japanese, english)]
            for segment, name in zip(segments, names):
                if name and ancestor(parent, name):
                    assign(side + finger + segment, name)
                    parent = name

    template = {
        "import": {"scale": 0.08, "fix_bone_order": True, "import_adduv2_as_vertex_colors": False},
        "vrm": {
            "meta": {
                "name": source.stem, "authors": [], "licenseUrl": "https://vrm.dev/licenses/1.0/",
                "avatarPermission": "onlyAuthor", "creditNotation": "required",
                "commercialUsage": "personalNonProfit", "allowRedistribution": False,
                "modification": "prohibited", "thirdPartyLicenses": "See the original model's terms.",
            },
            "human_bones": mapping,
            "unlit_materials": True,
        },
    }
    if fixes:
        template["rig"] = {"hierarchy_fixes": fixes}
    template["draft_review"] = {
        "missing_required_bones": sorted(REQUIRED_HUMAN_BONES - mapping.keys()),
        "notes": ["Review the mapped bones and enter the original author before converting."],
    }
    return template
