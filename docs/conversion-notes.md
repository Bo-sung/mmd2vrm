# Conversion design notes

Why each automatic decision works the way it does. The README covers usage and
configuration; this file covers the reasoning, for anyone changing a heuristic.

These heuristics were checked on 23 unrelated character models from five
sources: Hololive, Girls' Frontline, Girls' Frontline 2, Wuthering Waves, and
Zenless Zone Zero. Several rules exist because a simpler rule failed on one of
them.

## Guiding rule: data over names

MMD rigs share a naming tradition, but authors break it often enough that names
alone mislead. Every decision below uses names only to find candidates, then
picks or rejects them by data:

- skin weight
- bone hierarchy
- PMX tail links
- morph geometry
- texture alpha

A fix that only helps one model belongs in that model's config, not in the code.

## Humanoid mapping (`config_draft.py`)

- **Legs.** Many rigs carry an unweighted IK chain (`足/ひざ/足首`) beside a
  weighted rotation-follow chain (`足D/ひざD/足首D`). The two chains are
  siblings, so mapping the IK chain makes the humanoid legs rotate while the
  mesh stays put. The draft scores every candidate chain by total skin weight
  and takes the heaviest. Two of the hand-written configs had this bug before
  the weight check existed.
- **Bones hanging off the IK chain.** Mapping the D chain is not enough when
  weighted bones are children of the IK chain: per-toe bones under `足首`
  (Fleurdelys), or `足首先` and holster/hip-cloth bones under `足`/`足首` (Lenna).
  In MMD they move because the IK chain moves. In VRM only the D bones move, so
  toes and hip parts stayed behind, by up to 78 cm at a 30° ankle bend.
  `attach_to_append_followers` (Blender stage) reparents them onto the D bone. It
  does so only when the PMX append data, not the bone names, show that the D
  bone copies the full rotation of the IK bone (influence 1, no location) from
  the same rest head, on an equivalent parent chain. In that case the two bones
  always share a world transform, so the move changes nothing in MMD terms.
  Children that are IK-chain bones themselves stay where they are, because their
  own children are handled one level down.
- **Torso.** Upper-body bones are numbered differently from rig to rig:
  `上半身→上半身2`, `上半身→上半身3→上半身2`, and `上半身→上半身2→上半身1`
  all occur. chest and upperChest are therefore the first and last bones on the
  actual path from spine to neck.
- **Hips.** `下半身` and `上半身` are usually siblings under `腰`/`グルーブ`. VRM
  needs hips above spine, so the draft reparents `上半身` under `下半身` (a
  rest-preserving hierarchy fix), but only when the two share a parent.
- **Optional bones** (shoulders, fingers, eyes, toes) are mapped only if the bone
  or something below it carries weight. Otherwise lookAt or finger poses would
  drive bones that move nothing.
- The report's `humanoid_bones_without_deformation` re-checks the same thing on
  the exported skin, so hand-written configs get the same protection.

## T-pose (`normalize_tpose`, `ground_model`)

VRM 1.0 (`tpose.md` in the spec) defines the rest pose by appearance: arms,
hands, and fingers along ±X, thumbs at 45° toward +Z, toes along +Z, soles on
Y = 0. MMD models are authored in an A-pose of about 33–44°.

Only node rotations are changed. The inverse bind matrices keep the authored
bind pose, so skinning carries the mesh into the new rest pose. No mesh data is
rewritten, which keeps morph targets valid. Each segment is rotated by the
shortest arc onto its target direction, parent before child. Fingers and thumbs
are capped at 60°, so an unusual rig is not twisted into a knot. Feet turn about
the vertical axis only.

The batch check skins a vertex that belongs entirely to the hand and measures it
against the shoulder. That proves the T-pose shows on the rendered mesh, not
only in the bone positions.

## Expressions

- **Winks.** Rigs disagree about which eye `ウィンク` closes. In this test set,
  one author's four models name them the opposite way to everyone else's. The
  side is therefore measured: the displacement-weighted centroid of the morph is
  compared with the model's own `左`/`右` bones. `ウィンク２` (plain closure) is
  preferred over `ウィンク` (smiling closure).
- **Split morphs.** Some rigs ship only `びっくり左` + `びっくり右`. When the whole
  name is missing, both halves are bound together.
- **Bone morphs** cannot be expressions in VRM, so they are baked. Each morph is
  posed the way MMD Tools' "View Bone Morph" poses it, the armature-deformed mesh
  is evaluated, and the difference from rest becomes a shape key. MMD Tools pins
  the active shape key (`show_only_shape_key`); baking must turn that off.
  Otherwise each new key leaks into the next bake and the displacements double.
- **Material morphs** become `materialColorBinds` on diffuse and alpha. Specular,
  edge, and texture factors have no VRM equivalent, so a morph using them is
  reported as partial. A morph that fades an OPAQUE material switches that
  material to MASK (fade to 0) or BLEND (partial fade); otherwise the fade would
  not show.
- **UV morphs** become `textureTransformBinds` only when they shift every vertex of
  a material by the same offset. VRM transforms whole materials, so a morph that
  moves part of an eye texture cannot be represented and is reported as
  unsupported.

## Springs (`physics_graph`, `build_auto_springs`)

- **Split between the stages.** Blender extracts a physics graph that does not
  depend on the bone mapping: bodies, joint parameters, tails, tail links, and
  colliders. The VRM stage assembles the chains with the current humanoid
  mapping, because chains may not cross humanoid bones. Remapping a bone
  therefore reuses the cached Blender stage, and the output is identical to
  building the chains inside Blender (checked spring by spring on OuroKronii).
- Dynamic rigid bodies (mode 1 and 2) become chain joints. Bone-following
  bodies (mode 0) become colliders.
- **Branches.** At a bone with several dynamic children, the chain continues into
  the child the PMX bone's tail (`displayConnection`) points at, and the other
  children start their own springs. glTF child order comes from Blender's export
  and is meaningless. Before this rule, a cape's centre chain followed a belt
  strap because the strap sorted first.
- **Counterweights.** Some rigs hang physics-only `錘`/`锤` bones off each link to
  resist twisting. They have no skin weight anywhere below them, and glTF has no
  constraints, so simulating them cannot move the mesh. Every dynamic bone with
  no weighted descendant is skipped. In one model this removed 76 bones and cut
  its springs from 94 to 38.
- **Stiffness** = 0.5 + 2.5 × (1 − joint rotation freedom) + a small term for joint
  spring constants. Freedom is the mean of the clamped min/max rotation ranges
  divided by π. Typical hair and skirt joints land near 2.5, the old fixed value.
  **Gravity** rises as linear damping falls. **Drag** follows rotation damping.
- **Colliders.** A chain shares one collider group, so it gets only the colliders
  that every body in it may hit in both directions. This follows Bullet's group
  and mask rule. Springs without colliders usually mean the source physics did
  not collide either.

## Alpha mode (`material_uv_alpha`, `classify_alpha`)

Atlases often put opaque skin next to cut-out lashes in one texture. Judging the
whole texture made every material on such an atlas BLEND, which caused sorting
artefacts that were then patched model by model. The converter now rasterises
each material's UV triangles into a mask and builds the alpha histogram inside
that mask only:

- ≥ 99% of pixels opaque, or no fully clear pixels at all (only antialiased
  edges) → **OPAQUE**
- ≤ 3% soft pixels → **MASK**
- otherwise → **BLEND**

On the test set this reproduced most of the hand-written OPAQUE overrides. The
remaining overrides are artistic choices for genuinely translucent overlays,
such as blush and hair shadow, and they stay in configs.

## Known gaps

MMD IK and append (付与) transforms, SDEF, sphere and toon textures, partial
UV morphs, and flip/impulse morphs are not converted. The spring mapping is an
approximation, and its feel has not yet been tuned in a VRM runtime.
