"""C1 tile-local geometry, exact coverage checks, and consumer diagnostics."""
from collections import defaultdict
from fractions import Fraction
import math

import numpy as np

from . import metrics
from .contract import fail


def _exact(value):
    return [value.numerator, value.denominator] if value is not None else None


def _tile(points):
    if not np.isfinite(points).all():
        return None, "nonfinite_uv", []
    low, high = points.min(axis=0), points.max(axis=0)
    u, v = (math.floor(float(value)) for value in low)
    if u < 0 or u > 9 or v < 0 or v > 9 or 1001 + u + 10 * v > 1099:
        return None, "tile_out_of_range", []
    if high[0] > u + 1 or high[1] > v + 1:
        axes = [i for i, origin in enumerate((u, v)) if high[i] > origin + 1]
        return None, "island_crosses_tile_boundary", [("UV"[i], (u, v)[i] + 1) for i in axes]
    return (u, v), None, []


def _exact_overlaps(rows, aliases, budget, progress):
    primitives = []
    for row in rows:
        for triangle, face, root in zip(row["uv"], row["faces"], row["islands"]):
            vertices = [tuple(map(float, point)) for point in triangle]
            if metrics._orient(*vertices) == 0:
                continue
            points = metrics._ccw(vertices)
            x, y = zip(*points)
            primitives.append((min(x), max(x), min(y), max(y), row["name"], int(face), int(root), points))
    active = []
    count, checked = 0, 0
    exact_area = Fraction()
    examples = []
    for entry in sorted(primitives):
        x0, _, y0, y1, name, face, root, points = entry
        active = [other for other in active if other[1] > x0]
        for other in active:
            checked += 1
            if checked > budget:
                return exact_area, count, examples, budget, False
            if checked % 2048 == 0:
                progress("checking_udim_pairs")
            _, _, oy0, oy1, oname, oface, oroot, opoints = other
            if oy1 <= y0 or oy0 >= y1:
                continue
            a, b = (name, root), (oname, oroot)
            if a != b and a in aliases and aliases[a] == aliases.get(b):
                continue
            if metrics._positive_intersection(points, opoints):
                area = metrics._clip_area_fraction(points, opoints)
                if not area:
                    continue
                exact_area += area
                count += 1
                if len(examples) < 32:
                    examples.append({"first": {"object": name, "face": face, "island": root},
                                     "second": {"object": oname, "face": oface, "island": oroot},
                                     "area_uv2_fraction": _exact(area)})
        active.append(entry)
    return exact_area, count, examples, checked, True


def measure(objects, layer, unit, manifest, progress, usage=None):
    from . import core

    width, height = manifest["width"], manifest["height"]
    usage = usage or {"mode": "EXCLUSIVE", "reuse_groups": []}
    aliases = {(member["object"], member["island"]): group["id"]
               for group in usage["reuse_groups"] for member in group["members"]}
    by_tile = defaultdict(list)
    per_object = {}
    invalid = []
    outside_corners = 0
    border = {}
    for obj, row in zip(objects, core.measurement_input(objects, layer, unit)):
        mesh = obj.data
        roots, _ = core.islands(obj, layer)
        polygons = defaultdict(list)
        for polygon in mesh.polygons:
            polygons[roots[polygon.index]].append(polygon)
        triangles = defaultdict(list)
        for i, triangle in enumerate(mesh.loop_triangles):
            triangles[roots[triangle.polygon_index]].append(i)
        uv = core.coordinates(mesh, layer).astype(np.float64)
        object_tiles = defaultdict(list)
        touched_tiles = set()
        for root, faces in polygons.items():
            points = uv[[loop for face in faces for loop in face.loop_indices]]
            tile, problem, boundaries = _tile(points)
            if problem:
                outside_corners += len(points)
                nearby = []
                if np.isfinite(points).all():
                    local_min, local_max = points.min(axis=0), points.max(axis=0)
                    nearby = [1001 + u + 10 * v for v in range(10) for u in range(10)
                              if 1001 + u + 10 * v <= 1099
                              and local_min[0] < u + 1 and local_max[0] > u
                              and local_min[1] < v + 1 and local_max[1] > v]
                touched_tiles.update(nearby)
                invalid.append({"object": obj.name, "island": root,
                                "faces": [face.index for face in faces],
                                "reason": problem,
                                "candidate_tiles": nearby,
                                "crossed_boundaries": dict(boundaries)})
                continue
            number = 1001 + tile[0] + 10 * tile[1]
            object_tiles[number].extend(triangles[root])
            low, high = points.min(axis=0) - tile, points.max(axis=0) - tile
            sides = (Fraction(float(low[0])) * width, (1 - Fraction(float(high[0]))) * width,
                     Fraction(float(low[1])) * height, (1 - Fraction(float(high[1]))) * height)
            margin = min(sides)
            border[number] = min(border.get(number, margin), margin)
        per_object[obj.name] = sorted(touched_tiles.union(object_tiles))
        for tile, indices in object_tiles.items():
            offset = ((tile - 1001) % 10, (tile - 1001) // 10)
            by_tile[tile].append({"name": obj.name, "positions": row["positions"],
                                  "uv": row["uv"][indices].astype(np.float64) - offset,
                                  "triangles": row["triangles"][indices],
                                  "islands": row["islands"][indices],
                                  "faces": [mesh.loop_triangles[i].polygon_index for i in indices]})
    details, all_examples, all_density, gaps, gap_squares, measurements = {}, [], [], [], [], []
    exact_total = Fraction()
    complete = True
    remaining = manifest["pair_budget"]
    overlaps = 0
    for tile, rows in sorted(by_tile.items()):
        progress("checking_udim_tile", tile=tile)
        keys = {(row["name"], int(root)) for row in rows for root in row["islands"]}
        groups = []
        for group in usage["reuse_groups"]:
            members = [m for m in group["members"] if (m["object"], m["island"]) in keys]
            if len(members) >= 2:
                groups.append({"id": group["id"], "members": members})
        # The existing kernel supplies anisotropy, density and the nearest
        # Euclidean gap. Fraction triangle clipping binds overlap and borders.
        q = metrics.measure(rows, width, height, remaining, cancel=lambda: progress("checking"),
                            usage={"mode": "EXCLUSIVE", "reuse_groups": groups}, exact_gap=True)
        measurements.append(q)
        gap = q["gap"]
        if gap["min_px"] is not None:
            gaps.append(gap["min_px"])
        if gap["min_px_squared_fraction"] is not None:
            gap_squares.append(Fraction(*gap["min_px_squared_fraction"]))
        area, count, examples, checks, done = _exact_overlaps(rows, aliases, remaining, progress)
        remaining -= checks
        exact_total += area
        overlaps += count
        all_examples.extend(dict(example, tile=tile) for example in examples)
        complete &= done and q["status"] != "unknown"
        all_density.extend(q["density"]["islands"])
        failure = (count or q["status"] == "fail" or border[tile] < Fraction(manifest["border_px"])
                   or (gap["min_px_squared_fraction"] is not None
                       and gap_squares[-1] < Fraction(manifest["margin_px"]) ** 2))
        details[str(tile)] = {"status": "fail" if failure else "pass" if done and q["status"] == "pass" else "unknown",
                              "min_border_px": float(border[tile]),
                              "min_border_px_fraction": _exact(border[tile]),
                              "min_gap_px": gap["min_px"],
                              "min_gap_px_squared_fraction": gap["min_px_squared_fraction"],
                              "overlap_area_uv2": float(area),
                              "overlap_area_uv2_fraction": _exact(area),
                              "positive_pairs": count, "intersections": examples,
                              "pair_checks": checks, "complete": done and q["status"] != "unknown"}
    density_complete = bool(all_density) and all(r["px_per_m"] is not None and r["px_per_m"] > 0
                                                  for r in all_density)
    # Aggregate stretch in geometry-area order, avoiding a misleading average
    # of tile percentiles. Per-tile results below replace unit-square checks.
    all_rows = core.measurement_input(objects, layer, unit)
    aggregate = metrics.measure(all_rows, width, height, manifest["pair_budget"],
                                cancel=lambda: progress("checking"),
                                usage={"mode": "EXCLUSIVE", "reuse_groups": usage["reuse_groups"]})
    status = "fail" if invalid or overlaps or any(q["status"] == "fail" for q in measurements) else (
        "pass" if complete and by_tile and density_complete else "unknown")
    contract = {"enabled": True, "tiles": sorted({tile for tiles in per_object.values() for tile in tiles}), "tile_resolution": width,
                "tile_size_px": [width, height], "tile_resolution_basis": "width_px",
                "per_object_tiles": per_object, "tile_checks": details,
                "issues": invalid, "reuse_groups": usage["reuse_groups"],
                "overlap_area_uv2_fraction": _exact(exact_total), "complete": complete,
                "border_required_px": manifest["border_px"], "gap_required_px": manifest["margin_px"]}
    margin = min(border.values(), default=None)
    if margin is not None and margin < Fraction(manifest["border_px"]):
        status = "fail"
    if gap_squares and min(gap_squares) < Fraction(manifest["margin_px"]) ** 2:
        status = "fail"
    contract["status"] = status
    aggregate.update(status=status, udim=contract,
                     boundary_margin_px=float(margin) if margin is not None else None,
                     out_of_bounds_corners=outside_corners)
    aggregate["gap"]["min_px"] = min(gaps, default=None)
    aggregate["overlap"].update(complete=complete, positive_pairs=overlaps,
                                status="fail" if overlaps else "pass" if complete else "unknown",
                                pairwise_area_px2=float(exact_total * width * height),
                                examples=all_examples[:32])
    return aggregate


def require_layer(objects, layer):
    missing = [obj.name for obj in objects if layer not in obj.data.uv_layers]
    if missing:
        fail("UDIM UV layer is missing on " + ", ".join(missing), "NOT_FOUND")
