"""Host-side tests for Trim Sheet policy, metrics classification, and conform_box/trim_fit contracts."""

from pathlib import Path
import sys
import unittest

import numpy as np

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path[:0] = [str(TOOLS / "blenderctl"), str(TOOLS)]

from uv_workflow_addon import contract, metrics, policies, recipes  # noqa: E402


def _dummy_binding():
    return {
        "geometry": {"Frame": "a" * 64},
        "geometry_basis": "BASE_MESH",
        "unit_scale": 1.0,
        "width": 2048,
        "height": 2048,
    }


def _valid_trim_settings():
    return {
        "version": "1.0",
        "binding": _dummy_binding(),
        "mode": "TRIM_SHEET",
        "reference": "Modular trim sheet bands",
        "reuse_groups": [],
        "density": {"default_px_m": None, "regions": [], "relative_tolerance": 0.05},
        "directions": [],
        "trim_sheet": {
            "orientation": "HORIZONTAL",
            "bands": [
                {"id": "bevel", "range_uv": [0.0, 0.25], "repeat_along_band": True, "pad_px": 4.0, "world_width_m": 0.1},
                {"id": "panel", "range_uv": [0.25, 0.75], "repeat_along_band": True, "pad_px": 6.0},
                {"id": "emblem", "range_uv": [0.75, 1.0], "repeat_along_band": False, "pad_px": 8.0},
            ],
            "assignments": [
                {"object": "Frame", "faces": [0, 1], "band_id": "bevel"},
            ],
        },
    }


class TrimSheetAndConformContractTests(unittest.TestCase):
    def test_valid_trim_sheet_settings_accepted(self):
        norm = policies.normalize(_valid_trim_settings(), ["Frame"])
        self.assertEqual(norm["mode"], "TRIM_SHEET")
        self.assertEqual(len(norm["trim_sheet"]["bands"]), 3)

    def test_overlapping_bands_rejected(self):
        s = _valid_trim_settings()
        s["trim_sheet"]["bands"][1]["range_uv"] = [0.20, 0.75]
        with self.assertRaises(contract.WorkflowError):
            policies.normalize(s, ["Frame"])

    def test_trim_sheet_disallows_atlas_reuse_groups(self):
        s = _valid_trim_settings()
        s["reuse_groups"] = [{"id": "g1", "members": [{"object": "Frame", "faces": [0]}, {"object": "Frame", "faces": [1]}]}]
        with self.assertRaises(contract.WorkflowError):
            policies.normalize(s, ["Frame"])

    def test_non_trim_mode_rejects_trim_sheet_field(self):
        s = _valid_trim_settings()
        s["mode"] = "EXCLUSIVE"
        with self.assertRaises(contract.WorkflowError):
            policies.normalize(s, ["Frame"])

    def test_unknown_band_assignment_rejected(self):
        s = _valid_trim_settings()
        s["trim_sheet"]["assignments"][0]["band_id"] = "missing_band"
        with self.assertRaises(contract.WorkflowError):
            policies.normalize(s, ["Frame"])

    def test_metrics_trim_sheet_allows_cross_island_overlap_but_forbids_self_fold(self):
        # Two distinct islands overlapping in U=[0, 1.5], V=[0.05, 0.20] (legal in TRIM_SHEET)
        positions = np.array([
            [0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0],
            [2, 0, 0], [3, 0, 0], [3, 1, 0], [2, 1, 0],
        ], dtype=np.float64)
        triangles = np.array([[0, 1, 2], [0, 2, 3], [4, 5, 6], [4, 6, 7]], dtype=np.int64)
        uv_shared = np.array([
            [[0.0, 0.05], [1.4, 0.05], [1.4, 0.20]],
            [[0.0, 0.05], [1.4, 0.20], [0.0, 0.20]],
            [[0.2, 0.05], [1.6, 0.05], [1.6, 0.20]],
            [[0.2, 0.05], [1.6, 0.20], [0.2, 0.20]],
        ], dtype=np.float32)
        islands = np.array([0, 0, 1, 1], dtype=np.int64)
        report = metrics.measure(
            [{"name": "Frame", "positions": positions, "triangles": triangles, "uv": uv_shared, "islands": islands}],
            2048, 2048, 200000, usage={"mode": "TRIM_SHEET", "reuse_groups": []},
        )
        self.assertEqual(report["status"], "pass")
        self.assertEqual(report["usage"]["mode"], "TRIM_SHEET")
        self.assertGreater(report["overlap"]["declared_positive_pairs"], 0)
        self.assertEqual(report["overlap"]["undeclared_positive_pairs"], 0)

        # Now fold triangle 1 back onto triangle 0 inside island 0 -> must fail!
        uv_folded = uv_shared.copy()
        uv_folded[1] = [[0.0, 0.05], [1.4, 0.05], [0.7, 0.20]]
        report_bad = metrics.measure(
            [{"name": "Frame", "positions": positions, "triangles": triangles, "uv": uv_folded, "islands": islands}],
            2048, 2048, 200000, usage={"mode": "TRIM_SHEET", "reuse_groups": []},
        )
        self.assertEqual(report_bad["status"], "fail")
        self.assertGreater(report_bad["overlap"]["undeclared_positive_pairs"], 0)

    def test_conform_box_and_trim_fit_contract_normalization(self):
        base = {
            "version": "1.0", "operation": "edit", "scene": "Scene", "view_layer": "ViewLayer",
            "objects": ["Frame"], "candidate": "c1",
            "selection": {"Frame": {"domain": "ISLANDS", "indices": [0]}},
        }
        r1 = contract.normalize({**base, "action": {"kind": "conform_box"}})
        self.assertEqual(r1["action"]["relax_method"], "WARP")
        self.assertEqual(r1["action"]["corners"], "AUTO")
        self.assertTrue(r1["action"]["corner_relief"])

        r2 = contract.normalize({**base, "action": {"kind": "trim_fit", "band_id": "bevel"}})
        self.assertEqual(r2["action"]["band_id"], "bevel")
        self.assertTrue(r2["action"]["preserve_aspect"])
        self.assertTrue(r2["action"]["assign_band"])

        # Reject invalid domain (FACES) for trim_fit
        with self.assertRaises(contract.WorkflowError):
            contract.normalize({
                **base,
                "selection": {"Frame": {"domain": "FACES", "indices": [0]}},
                "action": {"kind": "trim_fit", "band_id": "bevel"},
            })

        # Reject inverted rect_uv
        with self.assertRaises(contract.WorkflowError):
            contract.normalize({
                **base,
                "action": {"kind": "conform_box", "target": {"mode": "RECT_UV", "rect_uv": [0.8, 0.0, 0.2, 1.0]}},
            })

    def test_trim_sheet_omitted_band_defaults_materialized(self):
        s = _valid_trim_settings()
        s["trim_sheet"]["bands"] = [{"id": "minimal", "range_uv": [0.0, 0.25]}]
        s["trim_sheet"]["assignments"] = []
        norm = policies.normalize(s, ["Frame"])
        band = norm["trim_sheet"]["bands"][0]
        self.assertEqual(band["pad_px"], 4.0)
        self.assertTrue(band["repeat_along_band"])
        # Original input dict not mutated
        self.assertNotIn("pad_px", s["trim_sheet"]["bands"][0])

    def test_trim_sheet_recipe_marks_border_and_gap_not_applicable_and_tracks_band_changes(self):
        settings = policies.normalize(_valid_trim_settings(), ["Frame"])
        b_hash1 = recipes.usage_binding(settings, "ISLAND_AREA_REFERENCE")
        settings2 = policies.normalize(_valid_trim_settings(), ["Frame"])
        settings2["trim_sheet"]["bands"][0]["range_uv"] = [0.0, 0.20]
        b_hash2 = recipes.usage_binding(settings2, "ISLAND_AREA_REFERENCE")
        self.assertNotEqual(b_hash1, b_hash2)

        recipe = {
            "version": "1.0",
            "binding": _dummy_binding(),
            "usage_binding": b_hash1,
            "policy": {
                "name": "trim_policy", "purpose": "Trim Sheet QA", "reference": "Internal QA",
                "density_basis": "ISLAND_AREA_REFERENCE",
                "stretch_p95_max": 1.2, "stretch_max": 1.5,
                "density_relative_max": 0.5, "border_px_min": 8.0, "gap_px_min": 16.0,
            },
        }
        q = {
            "status": "pass",
            "anisotropy": {"area_p95": 1.02, "max": 1.1, "complete": True},
            "density": {"relative_max_deviation": 0.1, "complete": True},
            "boundary_margin_px": -500.0,
            "gap": {"min_px": None, "complete": False, "reason": "trim_sheet_usage"},
            "usage_policy": {"mode": "TRIM_SHEET"},
        }
        recipes.evaluate(q, recipe, _dummy_binding(), settings)
        self.assertEqual(q["purpose_checks"]["status"], "pass")
        self.assertEqual(q["purpose_checks"]["values"]["border_px_min"]["status"], "not_applicable")
        self.assertEqual(q["purpose_checks"]["values"]["gap_px_min"]["status"], "not_applicable")

    def test_conform_box_trim_band_target_contract(self):
        base = {
            "version": "1.0", "operation": "edit", "scene": "Scene", "view_layer": "ViewLayer",
            "objects": ["Frame"], "candidate": "c1",
            "selection": {"Frame": {"domain": "ISLANDS", "indices": [0]}},
        }
        r = contract.normalize({
            **base,
            "action": {"kind": "conform_box", "target": {"mode": "TRIM_BAND", "band_id": "bevel"}},
        })
        self.assertEqual(r["action"]["target"]["mode"], "TRIM_BAND")
        self.assertEqual(r["action"]["target"]["band_id"], "bevel")
        with self.assertRaises(contract.WorkflowError):
            contract.normalize({
                **base,
                "action": {"kind": "conform_box", "target": {"mode": "TRIM_BAND"}},
            })


if __name__ == "__main__":
    unittest.main()
