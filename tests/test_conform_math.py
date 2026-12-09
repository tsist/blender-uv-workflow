"""Host-side unit tests for pure-NumPy conform_math (zero bpy dependency)."""

import math
from pathlib import Path
import sys
import unittest

import numpy as np

ADDON_ROOT = Path(__file__).resolve().parents[1] / "tools" / "uv_workflow_addon"
if str(ADDON_ROOT.parent) not in sys.path:
    sys.path.insert(0, str(ADDON_ROOT.parent))

from uv_workflow_addon import conform_math as cm  # noqa: E402


def _make_tri_grid(nx, ny, *, warp_fn=None, scale_3d=(1.0, 1.0), hole_cells=()):
    """Build a triangulated (nx x ny) grid mesh with optional holes and UV warp."""
    hole_set = set(hole_cells)
    positions_3d = []
    uv_verts = []
    grid_id = {}
    for j in range(ny + 1):
        for i in range(nx + 1):
            u = i / nx
            v = j / ny
            x = u * scale_3d[0]
            y = v * scale_3d[1]
            if warp_fn is not None:
                uw, vw = warp_fn(u, v)
            else:
                uw, vw = u, v
            vid = len(positions_3d)
            positions_3d.append([x, y, 0.0])
            uv_verts.append([uw, vw])
            grid_id[(i, j)] = vid

    uv_loops = []
    loop_verts = []
    face_loops = []
    for j in range(ny):
        for i in range(nx):
            if (i, j) in hole_set:
                continue
            v00 = grid_id[(i, j)]
            v10 = grid_id[(i + 1, j)]
            v11 = grid_id[(i + 1, j + 1)]
            v01 = grid_id[(i, j + 1)]
            for tri in ((v00, v10, v11), (v00, v11, v01)):
                base = len(uv_loops)
                for vid in tri:
                    uv_loops.append(uv_verts[vid])
                    loop_verts.append(vid)
                face_loops.append((base, base + 1, base + 2))
    return (
        np.asarray(uv_loops, dtype=np.float32),
        np.asarray(loop_verts, dtype=np.int64),
        np.asarray(positions_3d, dtype=np.float64),
        face_loops,
        grid_id,
    )


def _find_loop_for_vert(loop_verts, face_loops, target_vid):
    for fl in face_loops:
        for li in fl:
            if int(loop_verts[li]) == target_vid:
                return int(li)
    raise KeyError(target_vid)


class ConformMathTests(unittest.TestCase):
    def test_no_bpy_or_bmesh_import(self):
        src = (ADDON_ROOT / "conform_math.py").read_text(encoding="utf-8")
        self.assertNotIn("import bpy", src)
        self.assertNotIn("import bmesh", src)

    def test_curved_triangulated_strip_auto_corners_warp(self):
        def wave(u, v):
            return 0.1 + 0.8 * u, 0.2 + 0.22 * v + 0.06 * math.sin(math.pi * u)

        uv, lv, pos3d, faces, _ = _make_tri_grid(12, 4, warp_fn=wave, scale_3d=(4.0, 1.0))
        out, detail = cm.solve_conform_uv(
            uv, lv, pos3d, faces,
            target_mode="RECT_UV",
            target_rect=(0.0, 0.0, 1.0, 0.25),
            corners="AUTO",
            relax_method="WARP",
        )
        self.assertEqual(detail["corner_source"], "AUTO")
        self.assertEqual(detail["corner_count"], 4)
        self.assertGreater(detail["corner_confidence"], 0.6)
        self.assertEqual(detail["inverted_faces"], 0)
        self.assertEqual(detail["degenerate_faces"], 0)
        self.assertEqual(detail["solver"]["solver"], "dense")
        self.assertAlmostEqual(float(out[:, 0].min()), 0.0, places=5)
        self.assertAlmostEqual(float(out[:, 0].max()), 1.0, places=5)
        self.assertAlmostEqual(float(out[:, 1].min()), 0.0, places=5)
        self.assertAlmostEqual(float(out[:, 1].max()), 0.25, places=5)

    def test_triangulated_panel_with_two_cutout_holes(self):
        def bent(u, v):
            return u + 0.04 * math.sin(math.pi * v), v + 0.05 * math.sin(2.0 * math.pi * u)

        holes = {(3, 2), (4, 2), (8, 2), (9, 2)}
        uv, lv, pos3d, faces, _ = _make_tri_grid(12, 5, warp_fn=bent, hole_cells=holes)
        out, detail = cm.solve_conform_uv(
            uv, lv, pos3d, faces,
            target_mode="UNIT_TILE",
            border_uv=(0.02, 0.02),
            corners="AUTO",
            relax_method="WARP",
        )
        self.assertEqual(detail["hole_count"], 2)
        self.assertEqual(detail["inverted_faces"], 0)
        self.assertEqual(detail["degenerate_faces"], 0)
        self.assertAlmostEqual(float(out[:, 0].min()), 0.02, places=5)
        self.assertAlmostEqual(float(out[:, 0].max()), 0.98, places=5)

    def test_corner_relief_protects_border_ear_triangle_and_chamfer(self):
        # Construct a rectangle with an explicit border ear triangle on the bottom edge
        # and a short 45-degree chamfer edge next to the bottom-left corner.
        coords = np.array([
            [0.00, 0.08],  # 0: BL corner
            [0.05, 0.00],  # 1: short chamfer transition
            [0.50, 0.00],  # 2: bottom mid (ear apex)
            [0.95, 0.00],  # 3: bottom right pre
            [1.00, 0.00],  # 4: BR corner
            [1.00, 1.00],  # 5: TR corner
            [0.00, 1.00],  # 6: TL corner
            [0.50, 0.50],  # 7: interior center
        ], dtype=np.float64)
        # Ear triangle (1, 2, 3) sits wholly on bottom chain [0, 1, 2, 3, 4]
        tris = [
            (0, 1, 7),
            (1, 2, 3),  # border ear triangle!
            (1, 3, 7),
            (3, 4, 7),
            (4, 5, 7),
            (5, 6, 7),
            (6, 0, 7),
        ]
        # Shift vertex 2 slightly downward so the ear triangle has positive area before conform
        coords[2, 1] = -0.04
        pos3d = np.column_stack((coords, np.zeros(len(coords), dtype=np.float64)))
        uv_loops, lv_list, faces = [], [], []
        for t in tris:
            b = len(uv_loops)
            for v in t:
                uv_loops.append(coords[v])
                lv_list.append(v)
            faces.append((b, b + 1, b + 2))
        uv = np.asarray(uv_loops, dtype=np.float32)
        lv = np.asarray(lv_list, dtype=np.int64)
        corners = [_find_loop_for_vert(lv, faces, v) for v in (0, 4, 5, 6)]

        out_no_relief, det_no = cm.solve_conform_uv(
            uv, lv, pos3d, faces,
            target_mode="RECT_UV", target_rect=(0.0, 0.0, 1.0, 1.0),
            corners=corners, corner_relief=False, relax_method="WARP",
        )
        out_relief, det_yes = cm.solve_conform_uv(
            uv, lv, pos3d, faces,
            target_mode="RECT_UV", target_rect=(0.0, 0.0, 1.0, 1.0),
            corners=corners, corner_relief=True, relax_method="WARP",
        )
        self.assertGreater(det_no["degenerate_faces"], 0)
        self.assertGreaterEqual(det_yes["relief_count"], 2)
        self.assertEqual(det_yes["degenerate_faces"], 0)
        self.assertEqual(det_yes["inverted_faces"], 0)
        self.assertEqual(out_no_relief.shape, out_relief.shape)

    def test_8_corner_t_shape_rectilinear_polygon(self):
        # T-shaped triangulated grid: stem (x in 2..4, y in 0..4) + crossbar (x in 0..6, y in 4..6)
        holes = set()
        for j in range(4):
            for i in range(6):
                if i < 2 or i >= 4:
                    holes.add((i, j))

        def skew(u, v):
            return u + 0.06 * math.sin(math.pi * v), v + 0.04 * math.sin(math.pi * u)

        uv, lv, pos3d, faces, gid = _make_tri_grid(6, 6, warp_fn=skew, hole_cells=holes)
        t_verts = [
            gid[(2, 0)], gid[(4, 0)], gid[(4, 4)], gid[(6, 4)],
            gid[(6, 6)], gid[(0, 6)], gid[(0, 4)], gid[(2, 4)],
        ]
        corners = [_find_loop_for_vert(lv, faces, v) for v in t_verts]
        out, detail = cm.solve_conform_uv(
            uv, lv, pos3d, faces,
            target_mode="RECT_UV",
            target_rect=(0.1, 0.1, 0.9, 0.9),
            corners=corners,
            relax_method="HARMONIC",
        )
        self.assertEqual(detail["corner_count"], 8)
        self.assertEqual(detail["inverted_faces"], 0)
        self.assertEqual(detail["degenerate_faces"], 0)
        self.assertAlmostEqual(float(out[:, 0].min()), 0.1, places=4)
        self.assertAlmostEqual(float(out[:, 0].max()), 0.9, places=4)
        self.assertAlmostEqual(float(out[:, 1].min()), 0.1, places=4)
        self.assertAlmostEqual(float(out[:, 1].max()), 0.9, places=4)

    def test_6_corner_l_shape_and_rotation_90(self):
        holes = {(i, j) for i in range(2, 4) for j in range(2, 4)}
        uv, lv, pos3d, faces, gid = _make_tri_grid(4, 4, hole_cells=holes)
        l_verts = [gid[(0, 0)], gid[(4, 0)], gid[(4, 2)], gid[(2, 2)], gid[(2, 4)], gid[(0, 4)]]
        corners = [_find_loop_for_vert(lv, faces, v) for v in l_verts]
        out0, det0 = cm.solve_conform_uv(
            uv, lv, pos3d, faces,
            target_mode="RECT_UV", target_rect=(0.0, 0.0, 1.0, 1.0),
            corners=corners, rotation_steps=0, relax_method="WARP",
        )
        out1, det1 = cm.solve_conform_uv(
            uv, lv, pos3d, faces,
            target_mode="RECT_UV", target_rect=(0.0, 0.0, 1.0, 1.0),
            corners=corners, rotation_steps=1, relax_method="WARP",
        )
        self.assertEqual(det0["inverted_faces"], 0)
        self.assertEqual(det1["inverted_faces"], 0)
        self.assertFalse(np.allclose(out0, out1))

    def test_harmonic_mode_3d_nonuniform_scale(self):
        uv, lv, pos3d, faces, _ = _make_tri_grid(8, 4, scale_3d=(5.0, 1.0))
        out, detail = cm.solve_conform_uv(
            uv, lv, pos3d, faces,
            target_mode="RECT_UV", target_rect=(0.0, 0.0, 1.0, 0.5),
            corners="AUTO", relax_method="HARMONIC", spacing_mode="LENGTH_3D",
        )
        self.assertEqual(detail["relax_method"], "HARMONIC")
        self.assertEqual(detail["inverted_faces"], 0)
        self.assertAlmostEqual(detail["natural_aspect"], 5.0, places=3)
        self.assertAlmostEqual(float(out[:, 1].max()), 0.5, places=5)

    def test_spacing_modes_length3d_vs_even(self):
        # Create a 4x2 grid where 3D x-columns are non-uniform (0, 0.1, 0.2, 0.3, 1.0)
        uv, lv, pos3d, faces, gid = _make_tri_grid(4, 2)
        x_map = [0.0, 0.1, 0.2, 0.3, 1.0]
        for j in range(3):
            for i in range(5):
                pos3d[gid[(i, j)], 0] = x_map[i]
        out_3d, _ = cm.solve_conform_uv(
            uv, lv, pos3d, faces,
            target_mode="RECT_UV", target_rect=(0.0, 0.0, 1.0, 1.0),
            corners="AUTO", spacing_mode="LENGTH_3D",
        )
        out_even, _ = cm.solve_conform_uv(
            uv, lv, pos3d, faces,
            target_mode="RECT_UV", target_rect=(0.0, 0.0, 1.0, 1.0),
            corners="AUTO", spacing_mode="EVEN",
        )
        li_mid = _find_loop_for_vert(lv, faces, gid[(2, 0)])
        self.assertAlmostEqual(float(out_3d[li_mid, 0]), 0.2, places=4)
        self.assertAlmostEqual(float(out_even[li_mid, 0]), 0.5, places=4)

    def test_pin_mode_corners_only(self):
        def bow(u, v):
            return u, v + 0.12 * math.sin(math.pi * u)

        uv, lv, pos3d, faces, gid = _make_tri_grid(6, 3, warp_fn=bow)
        out_full, _ = cm.solve_conform_uv(
            uv, lv, pos3d, faces,
            target_mode="RECT_UV", target_rect=(0.0, 0.0, 1.0, 1.0),
            corners="AUTO", pin_mode="FULL_BOUNDARY",
        )
        out_corners, det_c = cm.solve_conform_uv(
            uv, lv, pos3d, faces,
            target_mode="RECT_UV", target_rect=(0.0, 0.0, 1.0, 1.0),
            corners="AUTO", pin_mode="CORNERS_ONLY",
        )
        li_top_mid = _find_loop_for_vert(lv, faces, gid[(3, 3)])
        self.assertAlmostEqual(float(out_full[li_top_mid, 1]), 1.0, places=5)
        self.assertEqual(det_c["pin_mode"], "CORNERS_ONLY")
        self.assertEqual(det_c["inverted_faces"], 0)
        # Corners-only leaves intermediate boundary slightly curved (not flat y=1.0)
        self.assertGreater(abs(float(out_corners[li_top_mid, 1]) - 1.0), 1e-3)

    def test_strength_blending_monotonic(self):
        def bow(u, v):
            return u, v + 0.15 * math.sin(math.pi * u)

        uv, lv, pos3d, faces, gid = _make_tri_grid(8, 3, warp_fn=bow)
        out0, _ = cm.solve_conform_uv(
            uv, lv, pos3d, faces, target_mode="RECT_UV", target_rect=(0.0, 0.0, 1.0, 1.0), strength=0.0
        )
        out5, _ = cm.solve_conform_uv(
            uv, lv, pos3d, faces, target_mode="RECT_UV", target_rect=(0.0, 0.0, 1.0, 1.0), strength=0.5
        )
        out1, _ = cm.solve_conform_uv(
            uv, lv, pos3d, faces, target_mode="RECT_UV", target_rect=(0.0, 0.0, 1.0, 1.0), strength=1.0
        )
        li = _find_loop_for_vert(lv, faces, gid[(4, 0)])
        self.assertAlmostEqual(float(out5[li, 1]), 0.5 * (float(out0[li, 1]) + float(out1[li, 1])), places=5)
        self.assertAlmostEqual(float(out1[li, 1]), 0.0, places=5)
        self.assertGreater(float(out0[li, 1]), 0.05)

    def test_lock_aspect_preserves_natural_ratio(self):
        uv, lv, pos3d, faces, _ = _make_tri_grid(6, 3, scale_3d=(4.0, 1.0))
        out, det = cm.solve_conform_uv(
            uv, lv, pos3d, faces,
            target_mode="RECT_UV", target_rect=(0.0, 0.0, 1.0, 1.0),
            lock_aspect=True, spacing_mode="LENGTH_3D",
        )
        w = float(out[:, 0].max() - out[:, 0].min())
        h = float(out[:, 1].max() - out[:, 1].min())
        self.assertAlmostEqual(w / h, 4.0, places=3)
        self.assertAlmostEqual(det["natural_aspect"], 4.0, places=3)

    def test_large_mesh_triggers_pcg_and_converges(self):
        def wave(u, v):
            return u, v + 0.05 * math.sin(math.pi * u)

        # 36 x 36 => 35 x 35 = 1225 interior free vertices (> 500 threshold)
        uv, lv, pos3d, faces, _ = _make_tri_grid(36, 36, warp_fn=wave)
        out, det = cm.solve_conform_uv(
            uv, lv, pos3d, faces,
            target_mode="RECT_UV", target_rect=(0.0, 0.0, 1.0, 1.0),
            corners="AUTO", relax_method="WARP",
        )
        self.assertEqual(det["solver"]["solver"], "pcg")
        self.assertGreater(det["solver"]["n_free"], 1000)
        self.assertLess(det["solver"]["residual"], 1e-5)
        self.assertEqual(det["inverted_faces"], 0)
        self.assertEqual(det["degenerate_faces"], 0)
        self.assertAlmostEqual(float(out[:, 1].min()), 0.0, places=4)
        self.assertAlmostEqual(float(out[:, 1].max()), 1.0, places=4)

    def test_unselected_island_is_byte_exact(self):
        uv1, lv1, pos1, f1, _ = _make_tri_grid(4, 2)
        uv2, lv2, pos2, f2, _ = _make_tri_grid(2, 2)
        uv2 = uv2 + np.array([2.5, 3.25], dtype=np.float32)
        lv2 = lv2 + len(pos1)
        offset = len(uv1)
        uv = np.vstack((uv1, uv2))
        lv = np.concatenate((lv1, lv2))
        pos3d = np.vstack((pos1, pos2))
        out, _ = cm.solve_conform_uv(
            uv, lv, pos3d, f1,
            target_mode="RECT_UV", target_rect=(0.0, 0.0, 0.5, 0.5),
            corners="AUTO",
        )
        self.assertTrue(np.array_equal(out[offset:], uv[offset:]))
        self.assertFalse(np.array_equal(out[:offset], uv[:offset]))

    def test_circular_featureless_boundary_rejected_by_auto_corners(self):
        # Regular 32-gon fan around center: uniform tiny turns everywhere -> low confidence
        m = 32
        coords = [[0.5, 0.5]]
        for k in range(m):
            a = 2.0 * math.pi * k / m
            coords.append([0.5 + 0.4 * math.cos(a), 0.5 + 0.4 * math.sin(a)])
        coords = np.asarray(coords, dtype=np.float64)
        pos3d = np.column_stack((coords, np.zeros(len(coords), dtype=np.float64)))
        uv_loops, lv_list, faces = [], [], []
        for k in range(m):
            tri = (0, 1 + k, 1 + ((k + 1) % m))
            b = len(uv_loops)
            for v in tri:
                uv_loops.append(coords[v])
                lv_list.append(v)
            faces.append((b, b + 1, b + 2))
        uv = np.asarray(uv_loops, dtype=np.float32)
        lv = np.asarray(lv_list, dtype=np.int64)
        with self.assertRaisesRegex(ValueError, "confidence"):
            cm.solve_conform_uv(uv, lv, pos3d, faces, corners="AUTO", min_auto_confidence=0.45)

    def test_disconnected_islands_rejected(self):
        uv1, lv1, pos1, f1, _ = _make_tri_grid(2, 2)
        uv2, lv2, pos2, f2, _ = _make_tri_grid(2, 2)
        uv2 = uv2 + np.array([3.0, 0.0], dtype=np.float32)
        lv2 = lv2 + len(pos1)
        off = len(uv1)
        f2_shifted = [tuple(i + off for i in fl) for fl in f2]
        with self.assertRaisesRegex(ValueError, "single connected"):
            cm.build_island_topology(
                np.vstack((uv1, uv2)),
                np.concatenate((lv1, lv2)),
                np.vstack((pos1, pos2)),
                f1 + f2_shifted,
            )

    def test_non_manifold_uv_edge_rejected(self):
        # 3 triangles sharing edge (0, 1)
        coords = np.array([[0, 0], [1, 0], [0.5, 1], [0.5, -1], [0.5, 0.5]], dtype=np.float64)
        pos3d = np.column_stack((coords, np.zeros(5)))
        tris = [(0, 1, 2), (1, 0, 3), (0, 1, 4)]
        uv_loops, lv_list, faces = [], [], []
        for t in tris:
            b = len(uv_loops)
            for v in t:
                uv_loops.append(coords[v])
                lv_list.append(v)
            faces.append((b, b + 1, b + 2))
        with self.assertRaisesRegex(ValueError, "Non-manifold"):
            cm.build_island_topology(
                np.asarray(uv_loops, dtype=np.float32),
                np.asarray(lv_list, dtype=np.int64),
                pos3d,
                faces,
            )

    def test_closed_sphere_without_boundary_rejected(self):
        # Closed tetrahedron (every edge shared by 2 faces -> no boundary cycle)
        coords = np.array([[0, 0], [1, 0], [0.5, 1], [0.5, 0.4]], dtype=np.float64)
        pos3d = np.array([[0, 0, 0], [1, 0, 0], [0.5, 1, 0], [0.5, 0.4, 1]], dtype=np.float64)
        tris = [(0, 2, 1), (0, 1, 3), (1, 2, 3), (2, 0, 3)]
        uv_loops, lv_list, faces = [], [], []
        for t in tris:
            b = len(uv_loops)
            for v in t:
                uv_loops.append(coords[v])
                lv_list.append(v)
            faces.append((b, b + 1, b + 2))
        with self.assertRaisesRegex(ValueError, "no closed outer boundary"):
            cm.build_island_topology(
                np.asarray(uv_loops, dtype=np.float32),
                np.asarray(lv_list, dtype=np.int64),
                pos3d,
                faces,
            )

    def test_odd_explicit_corners_rejected(self):
        uv, lv, pos3d, faces, gid = _make_tri_grid(4, 2)
        corners = [_find_loop_for_vert(lv, faces, gid[c]) for c in ((0, 0), (2, 0), (4, 0), (4, 2), (0, 2))]
        with self.assertRaisesRegex(ValueError, "even"):
            cm.solve_conform_uv(uv, lv, pos3d, faces, corners=corners)

    def test_warp_fold_safety_fallback_recovers_zero_inversions(self):
        # Strongly bowed C-shaped strip where pure affine + delta warp risks folding without guard
        def strong_arch(u, v):
            ang = math.pi * (0.1 + 0.8 * u)
            r = 0.25 + 0.18 * v
            return 0.5 - r * math.cos(ang), r * math.sin(ang)

        uv, lv, pos3d, faces, gid = _make_tri_grid(14, 4, warp_fn=strong_arch)
        corners = [_find_loop_for_vert(lv, faces, gid[c]) for c in ((0, 0), (14, 0), (14, 4), (0, 4))]
        out, det = cm.solve_conform_uv(
            uv, lv, pos3d, faces,
            target_mode="RECT_UV", target_rect=(0.0, 0.0, 1.0, 0.3),
            corners=corners, relax_method="WARP",
        )
        self.assertEqual(det["inverted_faces"], 0)
        self.assertEqual(det["degenerate_faces"], 0)
        self.assertAlmostEqual(float(out[:, 0].min()), 0.0, places=5)
        self.assertAlmostEqual(float(out[:, 0].max()), 1.0, places=5)

    def test_mirrored_cw_island_preserves_winding_without_false_inversion(self):
        # Mirror a curved triangulated strip across U (negative/CW winding)
        def mirrored_wave(u, v):
            return 0.9 - 0.8 * u, 0.2 + 0.22 * v + 0.05 * math.sin(math.pi * u)

        uv, lv, pos3d, faces, _ = _make_tri_grid(8, 3, warp_fn=mirrored_wave, scale_3d=(3.0, 1.0))
        out, det = cm.solve_conform_uv(
            uv, lv, pos3d, faces,
            target_mode="RECT_UV",
            target_rect=(0.1, 0.1, 0.9, 0.4),
            corners="AUTO",
            relax_method="WARP",
        )
        self.assertEqual(det["winding_sign"], -1.0)
        self.assertEqual(det["inverted_faces"], 0)
        self.assertEqual(det["degenerate_faces"], 0)
        self.assertAlmostEqual(float(out[:, 0].min()), 0.1, places=5)
        self.assertAlmostEqual(float(out[:, 0].max()), 0.9, places=5)
        self.assertAlmostEqual(float(out[:, 1].min()), 0.1, places=5)
        self.assertAlmostEqual(float(out[:, 1].max()), 0.4, places=5)


if __name__ == "__main__":
    unittest.main()
