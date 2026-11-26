# Phase 0 Virtual Eval Visual Comparison & Handoff Package (2026-11-26)

## 1. Purpose & Ownership Handoff

This folder is a **visual comparison reference & handoff package** produced by Antigravity on **2026-11-26**, containing **6 EEVEE PBR counterfactual pilot clips (3 positive/negative pairs)**, DEC-006 8-frame contact sheets, a 3-pair overview reel/grid, the automated audit report, and the full design specification.

- **Role of this batch**: Visual benchmark and technical feasibility baseline for the independent virtual evaluation supplement (`eval-virtual-v1`).
- **Production handoff**: Formal virtual evaluation dataset generation is handed back to **Codex with Blender MCP**. Existing files in `BlenderTensileVideo` (including `review/visual-space-20261121/`) were left untouched.

## 2. Reference Locations

| Artifact | Location |
|---|---|
| Full design & research spec (local copy in `docs/`) | `../../docs/virtual-eval-v1-design-proposal-20261126.md` |
| Full design & research spec (canonical copy) | `TensileAgent-Finetune/docs/research/virtual-eval-supplement-design.md` |
| Reference Phase 0 generator code | Sibling worktree `/Users/pcoffeep/AgentPlayground/active-projects/BlenderTensileVideo-eval-phase0`, branch `work/eval-virtual-phase0` @ `c0fad80` (`eval_generator/{assets/eval_rig,voronoi_rb_explosive,unclamped_pilot,crack_pilot,audit_phase0,render_phase0}.py`) |
| Automated audit report (verbatim copy) | `./audit_report.json` (`all_gates_passed: true`; embedded source paths reflect the original generation worktree, while all media/JSON bytes match 1:1) |

## 3. Summary of the 3 Counterfactual Pairs & Automated Audit Metrics

All 6 individual clips are `960×720`, `30 fps`, `120 frames` (`4.0 s`), H.264 `yuv420p`, `0` black frames, full `ffmpeg` decode OK. Each clip has a DEC-006 8-frame contact sheet (`*_contact_sheet_8f.png`, indices `[0, 17, 34, 51, 68, 85, 102, 119]`). Combined visual comparison: `phase0_3pair_overview.mp4` (`1440×720`, `120 frames`) and `phase0_3pair_overview.png`.

| Pair (`pair_id` / seed) | Positive (`pos`) | Hard Negative (`neg`) | Anti-Shortcut (Frame 0) | Key Physics / Geometry & Divergence Audit |
|---|---|---|---|---|
| **Pair 1: Explosive Fracture**<br>`veval_p0_explosive` (`900101001`, event f62) | 3D Voronoi CFRP fragmentation into **23** unequal convex shards (**2** merged large fragments) with Bullet Rigid Body scatter + EEVEE motion blur | Clean rapid **2-piece** brittle snap (`0` free shards) under identical rig, lighting, camera & timing | `MSE=0.0`<br>`PSNR=inf`<br>`SSIM=1.0` | Volume error `0.0%` (`0.33152` vs `0.33152`); post-event visible moving shard vol `min=91.74%` / `mean=98.54%`; `14` shards visibly resting on catch tray (`65.17%` vol) + `1` on lower grip, `0` floating; ROI peak (f68) `SSIM=0.7456`, `maxDiff=172`, `changedPx(>=40)=42,299`. |
| **Pair 2: Unclamped Slip**<br>`veval_p0_unclamped` (`900102001`, onset f28) | Polymer strip slips out of upper wedge grip (`final_upper_grip_slip=1.1275`, `final_pulled_completely_free=true`, `gauge_strain=-0.24%`) | Properly clamped tensile elongation (`final_upper_grip_slip=0.0`, `gauge_strain=+36.13%`, `pulled_free=false`) | `MSE=0.4257`<br>`PSNR=51.84 dB`<br>`SSIM=0.9974` | `frame1_slip=0.0`, `lower_grip_max_slip=0.0` for both variants; ROI final `SSIM=0.8716`, `maxDiff=180`, `changedPx(>=40)=22,738`. |
| **Pair 3: Partial Crack**<br>`veval_p0_crack` (`900103001`, onset f38 / `null`) | Bilateral 3D jagged edge cracks opening to `0.21` while preserving a central load-bearing bridge (`bridge_width_ratio=0.25`) | Closed superficial surface mark (`opening=0.0`, `bridge_width_ratio=1.0`) under identical ceramic specimen & framing | `MSE=0.0`<br>`PSNR=inf`<br>`SSIM=1.0` | `single_connected_component_all_frames=true` (`1` component at frames `1, 35, 52, 69, 86, 103, 120`); ROI final `SSIM=0.9834`, `maxDiff=212`, `changedPx(>=40)=1,155`. |

## 4. 6-Axis Anti-Leakage Boundary vs. `review/visual-space-20261121/`

To prevent evaluation leakage from the virtual training pool (`review/visual-space-20261121/`), this eval pipeline enforces strict disjointness across 6 orthogonal axes:

1. **Render Engine & Optics**: `BLENDER_EEVEE` PBR lighting + `60 mm` perspective camera (`PERSP`) — completely separated from the training pool's CPU rasterizer (`raster.c`) and `BLENDER_WORKBENCH` (`paint.sl`) / `ORTHO` renders.
2. **Rig & Grip Geometry**: Newly modeled dual-column hydraulic UTM rig, serrated wedge grips, and visible lipped catch tray in `eval_generator/assets/` — AST-verified zero imports from `generator/` or `review/visual-space-20261121/replay/`.
3. **Palette & PBR Surface Disjointness**: Verified CIELAB `min_delta_e >= 15.0` against all 34 hex colors in `review/visual-space-20261121/scene-index.csv`:
   - `cfrp_obsidian` `#1B2028` (`min_delta_e = 27.333`, nearest `#595D65`)
   - `polymer_crimson` `#B92942` (`min_delta_e = 29.363`, nearest `#9D5239`)
   - `ceramic_rose_alumina` `#E09EB5` (`min_delta_e = 17.466`, nearest `#AB7695`)
4. **Zero Real-Source Derivation**: `reference_source_id: null` (`real_source_ids: []`), built purely from ASTM/mechanics phenomenology with no reference to the 110 real tensile videos.
5. **Isolated ID & Seed Namespace**: Pilot IDs `veval_p0_*` (formal eval: `veval_v1_*`) and seeds `>= 900_000_000` (`900101001..900103001`), reserved exclusively for evaluation and excluded from future SFT training pools.
6. **Counterfactual Anti-Shortcut Pairing**: Positive and hard-negative clips in each pair lock identical specimen appearance, rig, lighting, camera, duration, and event timing, flipping only the target physical mechanism.

## 5. Local Blender 5.2.1 LTS Environment Gotchas (Verified on This Machine)

Local executable: `/Applications/Blender.app/Contents/MacOS/Blender` (`Blender 5.2.1 LTS`, bundled Python `3.13.13`, NumPy `2.3.4`; `blender` is not on default `PATH`).

1. **No `object_fracture_cell` add-on installed**: `addon_utils.modules()` returns no fracture/cell add-ons. Do **not** call `bpy.ops.object.cell_fracture`; use deterministic pure Python/NumPy 3D Voronoi half-space clipping via `bmesh.ops.bisect_plane` (zero external add-ons, exact volume conservation).
2. **Headless Rigid Body requires sequential stepping or baking**: Direct `scene.frame_set(target_frame)` jumps do **not** advance Bullet Rigid Body simulation in headless mode (shards remain frozen in mid-air). Always step sequentially (`for f in range(1, total_frames + 1): scene.frame_set(f)`) or bake the point cache (`ptcache.bake_all`) before rendering or auditing.
3. **Blender 5.x Compositor API breaking change**: Legacy `scene.node_tree` is removed. For `视频异常` blur/defocus effects, explicitly create `bpy.data.node_groups.new('...', 'CompositorNodeTree')` and assign it to `scene.compositing_node_group` (`CompositorNodeRLayers`, `CompositorNodeBlur`, and `CompositorNodeDefocus` are verified available).
