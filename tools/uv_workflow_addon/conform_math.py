"""Pure-NumPy topology-agnostic UV box and rectilinear polygon conform math.

This module has zero dependency on ``bpy`` or ``bmesh`` so it can be unit-tested
directly on the host Python interpreter with deterministic float64 intermediate
solves and float32 UV outputs.
"""

from collections import defaultdict
from dataclasses import dataclass
import math

import numpy as np

__all__ = [
    "IslandTopology",
    "ConformPlan",
    "build_island_topology",
    "detect_auto_corners_4",
    "prepare_conform_plan",
    "solve_conform_plan",
    "solve_conform_uv",
    "blend_and_finalize_uv",
    "count_inverted_and_degenerate",
]

_VALID_RELAX = frozenset(("WARP", "HARMONIC", "MIN_STRETCH", "UNWRAP"))
_VALID_SPACING = frozenset(("LENGTH_3D", "LENGTH_UV", "EVEN"))
_VALID_PIN = frozenset(("FULL_BOUNDARY", "CORNERS_ONLY"))
_VALID_TARGET_MODES = frozenset(("BOUNDS", "UNIT_TILE", "RECT_UV", "TRIM_BAND"))


@dataclass(frozen=True)
class IslandTopology:
    uvv_coords: np.ndarray        # (N, 2) float64
    uvv_pos3d: np.ndarray         # (N, 3) float64
    loop_to_uvv: dict             # loop_index -> uvv_id
    uvv_to_loops: tuple           # tuple[tuple[int, ...], ...]
    face_uvvs: tuple              # tuple[tuple[int, ...], ...]
    outer_cycle: tuple            # tuple[int, ...] CCW
    hole_cycles: tuple            # tuple[tuple[int, ...], ...]
    all_loops: tuple              # sorted unique loop indices belonging to this island
    winding_sign: float = 1.0     # +1.0 for CCW island, -1.0 for mirrored CW island


@dataclass(frozen=True)
class ConformPlan:
    topology: IslandTopology
    corner_uvvs: tuple            # tuple[int, ...]
    corner_source: str            # 'AUTO' | 'EXPLICIT'
    corner_confidence: float      # 1.0 for explicit; [0, 1] for auto
    ordered_chains: tuple         # tuple[tuple[int, ...], ...]
    target_corners: np.ndarray    # (K, 2) float64
    target_rect: tuple            # (u0, v0, u1, v1)
    natural_aspect: float
    pinned_uvv_targets: dict      # uvv_id -> np.ndarray(2,) float64
    relief_uvvs: tuple            # tuple[int, ...]
    base_uvv: np.ndarray          # (N, 2) float64 affine fit into target_corners


def _signed_area_2d(pts):
    arr = np.asarray(pts, dtype=np.float64)
    if len(arr) < 3:
        return 0.0
    x = arr[:, 0]
    y = arr[:, 1]
    return float(0.5 * (np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1))))


def _validate_inputs(uv, loop_verts, positions_3d, face_loops):
    uv_arr = np.asarray(uv, dtype=np.float64)
    if uv_arr.ndim != 2 or uv_arr.shape[1] != 2 or not bool(np.isfinite(uv_arr).all()):
        raise ValueError("uv must be a finite (L, 2) array")
    lv_arr = np.asarray(loop_verts, dtype=np.int64)
    if lv_arr.ndim != 1 or len(lv_arr) != len(uv_arr):
        raise ValueError("loop_verts must match uv length")
    pos_arr = np.asarray(positions_3d, dtype=np.float64)
    if pos_arr.ndim != 2 or pos_arr.shape[1] != 3 or not bool(np.isfinite(pos_arr).all()):
        raise ValueError("positions_3d must be a finite (V, 3) array")
    if not face_loops:
        raise ValueError("face_loops must be non-empty")
    return uv_arr, lv_arr, pos_arr


def build_island_topology(uv, loop_verts, positions_3d, face_loops, uv_tol=1e-5):
    """Build clustered UV vertex topology and extract outer/hole boundary cycles."""
    uv_arr, lv_arr, pos_arr = _validate_inputs(uv, loop_verts, positions_3d, face_loops)
    tol_sq = float(uv_tol) * float(uv_tol)

    loop_to_uvv = {}
    uvv_coords = []
    uvv_pos3d = []
    uvv_to_loops = []
    vert_buckets = defaultdict(list)

    all_loops_set = set()
    face_uvvs = []
    for loops in face_loops:
        if len(loops) < 3:
            raise ValueError("Each face must have at least 3 loops")
        f_ids = []
        for li in loops:
            idx = int(li)
            if idx < 0 or idx >= len(uv_arr):
                raise ValueError(f"Loop index out of range: {idx}")
            all_loops_set.add(idx)
            if idx in loop_to_uvv:
                f_ids.append(loop_to_uvv[idx])
                continue
            vi = int(lv_arr[idx])
            if vi < 0 or vi >= len(pos_arr):
                raise ValueError(f"Vertex index out of range: {vi}")
            pt = uv_arr[idx]
            matched = None
            for uid, ref in vert_buckets[vi]:
                du = pt[0] - ref[0]
                dv = pt[1] - ref[1]
                if du * du + dv * dv <= tol_sq:
                    matched = uid
                    break
            if matched is None:
                matched = len(uvv_coords)
                uvv_coords.append(pt.copy())
                uvv_pos3d.append(pos_arr[vi].copy())
                uvv_to_loops.append([idx])
                vert_buckets[vi].append((matched, pt.copy()))
            else:
                uvv_to_loops[matched].append(idx)
            loop_to_uvv[idx] = matched
            f_ids.append(matched)
        face_uvvs.append(tuple(f_ids))

    # Build undirected edge adjacency to check connectivity & manifoldness
    edge_faces = defaultdict(list)
    half_edges = []
    for fi, f_ids in enumerate(face_uvvs):
        m = len(f_ids)
        for i in range(m):
            a = f_ids[i]
            b = f_ids[(i + 1) % m]
            if a == b:
                continue
            key = (a, b) if a < b else (b, a)
            edge_faces[key].append(fi)
            half_edges.append((a, b, key))

    for key, flist in edge_faces.items():
        if len(flist) > 2:
            raise ValueError(f"Non-manifold UV edge {key} shared by {len(flist)} faces")

    # Verify single connected face component
    visited = {0}
    stack = [0]
    while stack:
        cur = stack.pop()
        f_ids = face_uvvs[cur]
        m = len(f_ids)
        for i in range(m):
            a, b = f_ids[i], f_ids[(i + 1) % m]
            if a == b:
                continue
            key = (a, b) if a < b else (b, a)
            for nb in edge_faces[key]:
                if nb not in visited:
                    visited.add(nb)
                    stack.append(nb)
    if len(visited) != len(face_uvvs):
        raise ValueError("Conform requires a single connected UV island")

    # Extract closed boundary cycles from edges with count == 1
    outgoing = defaultdict(list)
    for a, b, key in half_edges:
        if len(edge_faces[key]) == 1:
            outgoing[a].append((b, key))

    if not outgoing:
        raise ValueError("UV island has no closed outer boundary")

    for uid, outs in outgoing.items():
        if len(outs) > 1:
            raise ValueError(f"UV boundary pinch/branch at vertex {uid} is not supported")

    used_keys = set()
    cycles = []
    for start_a, outs in outgoing.items():
        for start_b, start_key in outs:
            if start_key in used_keys:
                continue
            cycle = [start_a]
            used_keys.add(start_key)
            cur = start_b
            guard = len(half_edges) + 4
            while cur != start_a and guard > 0:
                cycle.append(cur)
                nxt = None
                for nb, k in outgoing.get(cur, ()):
                    if k not in used_keys:
                        nxt = (nb, k)
                        break
                if nxt is None:
                    break
                used_keys.add(nxt[1])
                cur = nxt[0]
                guard -= 1
            if cur != start_a or len(cycle) < 3:
                raise ValueError("UV island boundary is not a clean closed cycle")
            cycles.append(cycle)

    coords_arr = np.asarray(uvv_coords, dtype=np.float64)
    pos3d_arr = np.asarray(uvv_pos3d, dtype=np.float64)

    cycles.sort(key=lambda c: abs(_signed_area_2d(coords_arr[c])), reverse=True)
    outer = cycles[0]
    raw_outer_area = _signed_area_2d(coords_arr[outer])
    if abs(raw_outer_area) <= 1e-12:
        raise ValueError("Degenerate zero-area outer UV boundary")
    winding_sign = -1.0 if raw_outer_area < 0.0 else 1.0
    if raw_outer_area < 0.0:
        outer = list(reversed(outer))
    holes = tuple(tuple(c) for c in cycles[1:])

    return IslandTopology(
        uvv_coords=coords_arr,
        uvv_pos3d=pos3d_arr,
        loop_to_uvv=loop_to_uvv,
        uvv_to_loops=tuple(tuple(ls) for ls in uvv_to_loops),
        face_uvvs=tuple(face_uvvs),
        outer_cycle=tuple(outer),
        hole_cycles=holes,
        all_loops=tuple(sorted(all_loops_set)),
        winding_sign=winding_sign,
    )


def _cycle_arc_lengths(coords, cycle):
    pts = coords[list(cycle)]
    nxt = np.roll(pts, -1, axis=0)
    seg = np.linalg.norm(nxt - pts, axis=1)
    cum = np.zeros(len(cycle), dtype=np.float64)
    if len(cycle) > 1:
        cum[1:] = np.cumsum(seg[:-1])
    total = float(np.sum(seg))
    return seg, cum, total


def _multiscale_turn_scores(coords, cycle):
    """Compute positive convex-corner turn salience along a CCW cycle."""
    n = len(cycle)
    pts = coords[list(cycle)]
    _, _, total_len = _cycle_arc_lengths(coords, cycle)
    if total_len <= 1e-12:
        return np.zeros(n, dtype=np.float64)

    # Combine immediate 1-step turn with a macro window (handles chamfered/filleted corners)
    win = max(1, min(6, n // 16))
    scores = np.zeros(n, dtype=np.float64)
    for k in range(n):
        best_ang = 0.0
        for step in (1, win):
            p_prev = pts[(k - step) % n]
            p_cur = pts[k]
            p_next = pts[(k + step) % n]
            v1 = p_cur - p_prev
            v2 = p_next - p_cur
            l1 = float(np.linalg.norm(v1))
            l2 = float(np.linalg.norm(v2))
            if l1 <= 1e-12 or l2 <= 1e-12:
                continue
            v1 /= l1
            v2 /= l2
            cross = float(v1[0] * v2[1] - v1[1] * v2[0])
            dot = float(np.clip(v1[0] * v2[0] + v1[1] * v2[1], -1.0, 1.0))
            ang = math.atan2(cross, dot)
            # Prefer convex turns (positive CCW) around pi/2
            if ang > best_ang:
                best_ang = ang
        scores[k] = best_ang
    return scores


def detect_auto_corners_4(topology):
    """Automatically detect 4 primary corners on the outer CCW boundary.

    Returns (corner_uvvs_tuple, confidence_float).
    """
    cycle = topology.outer_cycle
    n = len(cycle)
    if n < 4:
        raise ValueError("Outer UV boundary needs at least 4 vertices")
    if n == 4:
        return tuple(cycle), 1.0

    pts = topology.uvv_coords[list(cycle)]
    mean = pts.mean(axis=0)
    centered = pts - mean
    # PCA principal axes for rotation-invariant quadrant extrema
    cov = (centered.T @ centered) / max(1, n)
    eigvals, eigvecs = np.linalg.eigh(cov)
    # Order major axis first, ensure right-handed basis
    ax0 = eigvecs[:, 1]
    ax1 = eigvecs[:, 0]
    if ax0[0] * ax1[1] - ax0[1] * ax1[0] < 0.0:
        ax1 = -ax1
    proj = np.column_stack((centered @ ax0, centered @ ax1))

    # Normalize projected coordinates so elongated strips weight both axes fairly
    span = np.maximum(proj.max(axis=0) - proj.min(axis=0), 1e-8)
    norm_p = (proj - proj.min(axis=0)) / span

    turns = _multiscale_turn_scores(topology.uvv_coords, cycle)
    win = max(1, min(6, n // 12))

    # Target the 4 canonical corners of the oriented bounding box: BL, BR, TR, TL
    targets = (
        np.array([0.0, 0.0]),
        np.array([1.0, 0.0]),
        np.array([1.0, 1.0]),
        np.array([0.0, 1.0]),
    )

    picked_pos = []
    for t in targets:
        dists = np.linalg.norm(norm_p - t, axis=1)
        seed = int(np.argmin(dists))
        # Refine inside a small local window along the boundary favoring sharp turns near the corner
        best_idx = seed
        best_val = -1e9
        for off in range(-win, win + 1):
            idx = (seed + off) % n
            if idx in picked_pos:
                continue
            # Higher turn angle and smaller distance to OBB corner both reward true corners
            val = 1.6 * turns[idx] - 2.2 * float(dists[idx])
            if val > best_val:
                best_val = val
                best_idx = idx
        picked_pos.append(best_idx)

    if len(set(picked_pos)) != 4:
        # Fallback: pick top 4 well-separated local maxima of turns around the cycle
        min_sep = max(1, n // 10)
        order = np.argsort(-turns)
        picked_pos = []
        for idx in order:
            idx = int(idx)
            if all(min((idx - p) % n, (p - idx) % n) >= min_sep for p in picked_pos):
                picked_pos.append(idx)
                if len(picked_pos) == 4:
                    break
        if len(picked_pos) != 4:
            raise ValueError("Unable to identify 4 distinct boundary corners automatically")

    picked_pos.sort()
    corners = tuple(cycle[p] for p in picked_pos)

    # Assess corner confidence: distinguish rectangular/chamfered/curved strips from featureless circles
    corner_turns = np.array([turns[p] for p in picked_pos], dtype=np.float64)
    mean_turn = float(np.mean(corner_turns))
    min_turn = float(np.min(corner_turns))
    # Compare macro-turn peakiness relative to median boundary turn
    med_turn = float(np.median(np.maximum(turns, 0.0)))
    # Also check how closely the 4 corners span the OBB area
    quad_area = abs(_signed_area_2d(pts[picked_pos]))
    outer_area = abs(_signed_area_2d(pts))
    area_ratio = quad_area / max(outer_area, 1e-12)

    # A true circle has tiny uniform turns (~2*pi/n) everywhere and low contrast ratio;
    # a rectangle/strip has turns near pi/2 (1.57 rad) and sharp contrast over flat edges.
    turn_score = min(1.0, mean_turn / (0.65 * (math.pi / 2.0)))
    contrast_ratio = (mean_turn - med_turn) / max(mean_turn, 1e-8)
    contrast_score = float(np.clip(contrast_ratio / 0.55, 0.0, 1.0))
    # On very coarse meshes (e.g. 4-8 verts) median can be high, relax contrast weight
    if n <= 12:
        contrast_score = max(contrast_score, 0.85)
    min_turn_score = min(1.0, max(0.0, min_turn) / (0.35 * (math.pi / 2.0)))
    area_score = float(np.clip(area_ratio / 0.7, 0.0, 1.0))

    confidence = float(np.clip(
        0.40 * turn_score + 0.30 * contrast_score + 0.20 * min_turn_score + 0.10 * area_score,
        0.0,
        1.0,
    ))
    return corners, confidence


def split_cycle_at_corners(cycle, corner_uvvs):
    """Split a closed CCW cycle into N even inclusive chains."""
    unique = set(corner_uvvs)
    n = len(unique)
    if n < 4 or n % 2 != 0:
        raise ValueError("Conform requires an even number (>= 4) of distinct boundary corners")
    pos = {}
    for idx, uid in enumerate(cycle):
        if uid in unique and uid not in pos:
            pos[uid] = idx
    if len(pos) != n:
        raise ValueError("All corners must lie on the island outer boundary loop")
    indices = sorted(pos.values())
    chains = [tuple(cycle[indices[i]:indices[i + 1] + 1]) for i in range(n - 1)]
    chains.append(tuple(cycle[indices[-1]:] + cycle[:indices[0] + 1]))
    return tuple(chains)


def _box_corners_ccw(rect):
    u0, v0, u1, v1 = map(float, rect)
    return np.array([[u0, v0], [u1, v0], [u1, v1], [u0, v1]], dtype=np.float64)


def _segments_intersect(a0, a1, b0, b1, eps=1e-6):
    if (
        max(a0[0], a1[0]) < min(b0[0], b1[0]) - eps
        or max(b0[0], b1[0]) < min(a0[0], a1[0]) - eps
        or max(a0[1], a1[1]) < min(b0[1], b1[1]) - eps
        or max(b0[1], b1[1]) < min(a0[1], a1[1]) - eps
    ):
        return False

    def cross(p, q, r):
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])

    c1 = cross(a0, a1, b0)
    c2 = cross(a0, a1, b1)
    c3 = cross(b0, b1, a0)
    c4 = cross(b0, b1, a1)
    if abs(c1) <= eps and abs(c2) <= eps and abs(c3) <= eps and abs(c4) <= eps:
        return True
    return (c1 * c2 <= eps) and (c3 * c4 <= eps)


def _is_simple_ccw_polygon(pts):
    n = len(pts)
    if n < 4 or _signed_area_2d(pts) <= 1e-8:
        return False
    for i in range(n):
        if float(np.linalg.norm(pts[(i + 1) % n] - pts[i])) <= 1e-5:
            return False
    for i in range(n):
        a0, a1 = pts[i], pts[(i + 1) % n]
        for j in range(i + 2, n):
            if i == 0 and j == n - 1:
                continue
            b0, b1 = pts[j], pts[(j + 1) % n]
            if _segments_intersect(a0, a1, b0, b1):
                return False
    return True


def _normalize_to_unit(pts):
    arr = np.asarray(pts, dtype=np.float64)
    lo = arr.min(axis=0)
    hi = arr.max(axis=0)
    span = np.maximum(hi - lo, 1e-8)
    return (arr - lo) / span, float(span[0] / span[1])


def _rotate_unit_corners(pts, rotation_steps):
    steps = int(rotation_steps) % 4
    cur = np.asarray(pts, dtype=np.float64).copy()
    for _ in range(steps):
        cur = np.column_stack((1.0 - cur[:, 1], cur[:, 0]))
    norm, _ = _normalize_to_unit(cur)
    return norm


def _chain_length(chain, uvv_coords, uvv_pos3d, spacing_mode):
    ids = list(chain)
    if spacing_mode == "LENGTH_3D":
        pts = uvv_pos3d[ids]
        total = float(np.sum(np.linalg.norm(np.diff(pts, axis=0), axis=1)))
        if total > 1e-8:
            return total
    if spacing_mode in ("LENGTH_3D", "LENGTH_UV"):
        pts = uvv_coords[ids]
        total = float(np.sum(np.linalg.norm(np.diff(pts, axis=0), axis=1)))
        if total > 1e-8:
            return total
    chord = float(np.linalg.norm(uvv_coords[ids[-1]] - uvv_coords[ids[0]]))
    return chord if chord > 1e-8 else float(max(1, len(chain) - 1))


def _assign_orthogonal_directions(chains, uvv_coords):
    n = len(chains)
    chords = [uvv_coords[ch[-1]] - uvv_coords[ch[0]] for ch in chains]
    score0 = sum(abs(chords[k][0]) if k % 2 == 0 else abs(chords[k][1]) for k in range(n))
    score1 = sum(abs(chords[k][0]) if (k + 1) % 2 == 0 else abs(chords[k][1]) for k in range(n))
    parity = 0 if score0 >= score1 else 1

    dirs = []
    for k in range(n):
        d = chords[k]
        if (k + parity) % 2 == 0:
            dirs.append((1, 0) if d[0] >= 0.0 else (-1, 0))
        else:
            dirs.append((0, 1) if d[1] >= 0.0 else (0, -1))

    def valid(dlist):
        if not (
            any(dx > 0 for dx, _ in dlist)
            and any(dx < 0 for dx, _ in dlist)
            and any(dy > 0 for _, dy in dlist)
            and any(dy < 0 for _, dy in dlist)
        ):
            return False
        turn_sum = sum(
            dlist[k][0] * dlist[(k + 1) % n][1] - dlist[k][1] * dlist[(k + 1) % n][0]
            for k in range(n)
        )
        return turn_sum == 4

    if valid(dirs):
        return dirs

    # Fallback: classify exact concave turn count (N/2 - 2) from signed chord angles
    angles = []
    for k in range(n):
        dp = chords[(k - 1) % n]
        dc = chords[k]
        lp = float(np.linalg.norm(dp))
        lc = float(np.linalg.norm(dc))
        if lp <= 1e-8 or lc <= 1e-8:
            ang = 0.0
        else:
            up = dp / lp
            uc = dc / lc
            ang = math.atan2(up[0] * uc[1] - up[1] * uc[0], up[0] * uc[0] + up[1] * uc[1])
        angles.append((ang, k))
    angles.sort(key=lambda item: item[0])
    n_concave = (n // 2) - 2
    turns = [1] * n
    for _, k in angles[:n_concave]:
        turns[k] = -1

    k0 = max(range(n), key=lambda k: float(np.dot(chords[k], chords[k])))
    d0 = chords[k0]
    if abs(d0[0]) >= abs(d0[1]):
        cur_dir = (1, 0) if d0[0] >= 0.0 else (-1, 0)
    else:
        cur_dir = (0, 1) if d0[1] >= 0.0 else (0, -1)

    fallback = [None] * n
    fallback[k0] = cur_dir
    for step in range(1, n):
        idx = (k0 + step) % n
        dx, dy = cur_dir
        cur_dir = (-dy, dx) if turns[idx] > 0 else (dy, -dx)
        fallback[idx] = cur_dir
    return fallback


def _snap_collinear_walls(pts, dirs, tol=0.04, min_edge=0.015):
    n = len(pts)
    cur = pts.copy()
    for axis in (0, 1):
        walls = []
        for k in range(n):
            is_h = dirs[k][1] == 0
            if (axis == 1 and is_h) or (axis == 0 and not is_h):
                walls.append((float(cur[k, axis]), k))
        walls.sort(key=lambda item: item[0])
        if not walls:
            continue
        clusters = [[walls[0]]]
        for item in walls[1:]:
            if item[0] - clusters[-1][0][0] <= tol:
                clusters[-1].append(item)
            else:
                clusters.append([item])
        for grp in clusters:
            if len(grp) < 2:
                continue
            # Do not collapse opposite walls of a U-slit separated by one perpendicular edge
            if any((ka - kb) % n in (2, n - 2) for _, ka in grp for _, kb in grp if ka != kb):
                continue
            cand = cur.copy()
            mean_val = sum(float(cur[k, axis]) for _, k in grp) / len(grp)
            for _, k in grp:
                cand[k, axis] = mean_val
                cand[(k + 1) % n, axis] = mean_val
            norm, _ = _normalize_to_unit(cand)
            ok = True
            for k in range(n):
                delta = norm[(k + 1) % n] - norm[k]
                dx, dy = dirs[k]
                if dx != 0:
                    if abs(delta[1]) > 1e-5 or delta[0] * dx < min_edge:
                        ok = False
                        break
                elif abs(delta[0]) > 1e-5 or delta[1] * dy < min_edge:
                    ok = False
                    break
            if ok and _is_simple_ccw_polygon(norm):
                cur = norm
    return cur


def _solve_rectilinear_unit_polygon(chains, uvv_coords, uvv_pos3d, spacing_mode="LENGTH_3D", rotation_steps=0):
    n = len(chains)
    dirs = _assign_orthogonal_directions(chains, uvv_coords)
    lengths = [_chain_length(ch, uvv_coords, uvv_pos3d, spacing_mode) for ch in chains]

    for is_h in (True, False):
        pos_idx = [k for k in range(n) if (dirs[k][1] == 0) == is_h and (dirs[k][0] if is_h else dirs[k][1]) > 0]
        neg_idx = [k for k in range(n) if (dirs[k][1] == 0) == is_h and (dirs[k][0] if is_h else dirs[k][1]) < 0]
        axis_scale = max(1e-6, sum(lengths[k] for k in pos_idx), sum(lengths[k] for k in neg_idx))
        min_seg = 0.015 * axis_scale
        for k in pos_idx + neg_idx:
            if lengths[k] < min_seg:
                lengths[k] = min_seg
        s_pos = sum(lengths[k] for k in pos_idx)
        s_neg = sum(lengths[k] for k in neg_idx)
        if s_pos > 1e-8 and s_neg > 1e-8:
            s_mid = 0.5 * (s_pos + s_neg)
            for k in pos_idx:
                lengths[k] *= s_mid / s_pos
            for k in neg_idx:
                lengths[k] *= s_mid / s_neg

    pts = [np.array([0.0, 0.0], dtype=np.float64)]
    for k in range(n - 1):
        dx, dy = dirs[k]
        pts.append(pts[-1] + np.array([dx * lengths[k], dy * lengths[k]], dtype=np.float64))
    unit_pts, aspect = _normalize_to_unit(pts)

    if not _is_simple_ccw_polygon(unit_pts):
        # Orthogonal projection fallback directly from original UV corner coordinates
        orig = np.array([uvv_coords[ch[0]] for ch in chains], dtype=np.float64)
        fb = orig.copy()
        for k in range(n):
            kn = (k + 1) % n
            if dirs[k][1] == 0:
                v = 0.5 * (orig[k, 1] + orig[kn, 1])
                fb[k, 1] = v
                fb[kn, 1] = v
            else:
                u = 0.5 * (orig[k, 0] + orig[kn, 0])
                fb[k, 0] = u
                fb[kn, 0] = u
        fb_unit, fb_aspect = _normalize_to_unit(fb)
        if _is_simple_ccw_polygon(fb_unit):
            unit_pts, aspect = fb_unit, fb_aspect

    unit_pts = _snap_collinear_walls(unit_pts, dirs)
    steps = int(rotation_steps) % 4
    if steps:
        unit_pts = _rotate_unit_corners(unit_pts, steps)
        if steps % 2 == 1 and aspect > 1e-8:
            aspect = 1.0 / aspect
    return chains, unit_pts, aspect


def _resolve_box_and_chains(topology, chains, target_rect, spacing_mode, rotation_steps, lock_aspect):
    u0, v0, u1, v1 = map(float, target_rect)
    if not (math.isfinite(u0) and math.isfinite(v0) and math.isfinite(u1) and math.isfinite(v1)):
        raise ValueError("Target rectangle must contain finite coordinates")
    if u1 - u0 <= 1e-7 or v1 - v0 <= 1e-7:
        raise ValueError("Target rectangle must have positive width and height")

    if len(chains) == 4:
        corners_box = _box_corners_ccw((u0, v0, u1, v1))
        best_shift = 0
        best_err = float("inf")
        for shift in range(4):
            err = sum(
                float(np.sum((topology.uvv_coords[chains[k][0]] - corners_box[(k + shift) % 4]) ** 2))
                for k in range(4)
            )
            if err < best_err:
                best_err = err
                best_shift = shift
        total_shift = (best_shift + int(rotation_steps)) % 4
        ordered_chains = tuple(chains[(k - total_shift) % 4] for k in range(4))
        w_len = 0.5 * (
            _chain_length(ordered_chains[0], topology.uvv_coords, topology.uvv_pos3d, spacing_mode)
            + _chain_length(ordered_chains[2], topology.uvv_coords, topology.uvv_pos3d, spacing_mode)
        )
        h_len = 0.5 * (
            _chain_length(ordered_chains[1], topology.uvv_coords, topology.uvv_pos3d, spacing_mode)
            + _chain_length(ordered_chains[3], topology.uvv_coords, topology.uvv_pos3d, spacing_mode)
        )
        natural_aspect = float(w_len / max(h_len, 1e-8))
        unit_corners = _box_corners_ccw((0.0, 0.0, 1.0, 1.0))
    else:
        ordered_chains, unit_corners, natural_aspect = _solve_rectilinear_unit_polygon(
            chains, topology.uvv_coords, topology.uvv_pos3d,
            spacing_mode=spacing_mode, rotation_steps=rotation_steps,
        )

    if lock_aspect:
        target_aspect = natural_aspect if len(chains) > 4 else natural_aspect
        cx = 0.5 * (u0 + u1)
        cy = 0.5 * (v0 + v1)
        bw = u1 - u0
        bh = v1 - v0
        if bw / max(target_aspect, 1e-6) <= bh:
            bh = bw / max(target_aspect, 1e-6)
        else:
            bw = bh * max(target_aspect, 1e-6)
        u0, u1 = cx - 0.5 * bw, cx + 0.5 * bw
        v0, v1 = cy - 0.5 * bh, cy + 0.5 * bh

    du = u1 - u0
    dv = v1 - v0
    target_corners = np.column_stack((u0 + unit_corners[:, 0] * du, v0 + unit_corners[:, 1] * dv))
    return ordered_chains, target_corners, (u0, v0, u1, v1), natural_aspect


def detect_corner_relief(topology, ordered_chains, target_corners):
    """Unpin border ear triangles and short chamfered convex-corner transition verts."""
    relief = set()
    n = len(ordered_chains)
    corner_set = {ch[0] for ch in ordered_chains}
    chain_pos_maps = []
    for ch in ordered_chains:
        cmap = {}
        for pos, uid in enumerate(ch):
            if uid not in cmap:
                cmap[uid] = pos
        chain_pos_maps.append((ch, cmap))

    # 1. Border ear triangles: all 3 vertices lie on the same boundary chain
    for f_ids in topology.face_uvvs:
        if len(f_ids) != 3:
            continue
        for ch, cmap in chain_pos_maps:
            if all(uid in cmap for uid in f_ids):
                positions = sorted(cmap[uid] for uid in f_ids)
                for p in positions[1:-1]:
                    uid = ch[p]
                    if uid not in corner_set:
                        relief.add(uid)
                break

    # 2. Short chamfered edges immediately adjacent to a convex target corner
    convex = [True] * n
    if n > 4:
        for k in range(n):
            e_prev = target_corners[k] - target_corners[(k - 1) % n]
            e_next = target_corners[(k + 1) % n] - target_corners[k]
            convex[k] = float(e_prev[0] * e_next[1] - e_prev[1] * e_next[0]) > 0.0

    coords = topology.uvv_coords
    for k, ch in enumerate(ordered_chains):
        if len(ch) < 4:
            continue
        chord = coords[ch[-1]] - coords[ch[0]]
        clen = float(np.linalg.norm(chord))
        if clen <= 1e-8:
            continue
        cdir = chord / clen

        if convex[k]:
            e0 = coords[ch[1]] - coords[ch[0]]
            e1 = coords[ch[2]] - coords[ch[1]]
            l0 = float(np.linalg.norm(e0))
            l1 = float(np.linalg.norm(e1))
            if 1e-8 < l0 < 0.18 * clen and l1 > 1e-8:
                cos0 = float(np.dot(e0 / l0, cdir))
                cos1 = float(np.dot(e1 / l1, cdir))
                if cos0 < 0.90 and cos1 > cos0 + 0.12 and ch[1] not in corner_set:
                    relief.add(ch[1])

        if convex[(k + 1) % n]:
            e0 = coords[ch[-1]] - coords[ch[-2]]
            e1 = coords[ch[-2]] - coords[ch[-3]]
            l0 = float(np.linalg.norm(e0))
            l1 = float(np.linalg.norm(e1))
            if 1e-8 < l0 < 0.18 * clen and l1 > 1e-8:
                cos0 = float(np.dot(e0 / l0, cdir))
                cos1 = float(np.dot(e1 / l1, cdir))
                if cos0 < 0.90 and cos1 > cos0 + 0.12 and ch[-2] not in corner_set:
                    relief.add(ch[-2])

    return tuple(sorted(relief))


def _compute_boundary_targets(topology, ordered_chains, target_corners, spacing_mode, pin_mode, corner_relief):
    n = len(ordered_chains)
    if pin_mode == "CORNERS_ONLY":
        return {ordered_chains[k][0]: target_corners[k].copy() for k in range(n)}, ()

    relief_tuple = detect_corner_relief(topology, ordered_chains, target_corners) if corner_relief else ()
    relief_set = set(relief_tuple)
    targets = {}
    for k in range(n):
        ch = ordered_chains[k]
        p0 = target_corners[k]
        p1 = target_corners[(k + 1) % n]
        targets[ch[0]] = p0.copy()
        if len(ch) <= 2:
            continue
        if spacing_mode == "EVEN":
            denom = float(len(ch) - 1)
            for i in range(1, len(ch) - 1):
                if ch[i] not in relief_set:
                    t = i / denom
                    targets[ch[i]] = (1.0 - t) * p0 + t * p1
            continue

        src = topology.uvv_pos3d if spacing_mode == "LENGTH_3D" else topology.uvv_coords
        segs = np.linalg.norm(np.diff(src[list(ch)], axis=0), axis=1)
        cum = np.concatenate(([0.0], np.cumsum(segs)))
        total = float(cum[-1])
        if total <= 1e-12:
            denom = float(len(ch) - 1)
            for i in range(1, len(ch) - 1):
                if ch[i] not in relief_set:
                    t = i / denom
                    targets[ch[i]] = (1.0 - t) * p0 + t * p1
        else:
            for i in range(1, len(ch) - 1):
                if ch[i] not in relief_set:
                    t = float(cum[i] / total)
                    targets[ch[i]] = (1.0 - t) * p0 + t * p1
    return targets, relief_tuple


def _fit_affine_base(topology, ordered_chains, target_corners):
    src = np.array(
        [[topology.uvv_coords[ch[0], 0], topology.uvv_coords[ch[0], 1], 1.0] for ch in ordered_chains],
        dtype=np.float64,
    )
    dst = np.asarray(target_corners, dtype=np.float64)
    use_affine = False
    mat = None
    try:
        mat, _, rank, _ = np.linalg.lstsq(src, dst, rcond=None)
        if rank >= 3:
            det = float(mat[0, 0] * mat[1, 1] - mat[0, 1] * mat[1, 0])
            if math.isfinite(det) and det > 1e-8:
                use_affine = True
    except np.linalg.LinAlgError:
        use_affine = False

    coords = topology.uvv_coords
    if use_affine:
        ones = np.ones((len(coords), 1), dtype=np.float64)
        hom = np.hstack((coords, ones))
        return hom @ mat

    # Fallback: axis-aligned bounding box scale
    lo = coords.min(axis=0)
    hi = coords.max(axis=0)
    t_lo = dst.min(axis=0)
    t_hi = dst.max(axis=0)
    scale = (t_hi - t_lo) / np.maximum(hi - lo, 1e-8)
    return t_lo + (coords - lo) * scale


def _uniform_edge_weights(face_uvvs):
    weights = {}
    for f_ids in face_uvvs:
        m = len(f_ids)
        for i in range(m):
            a, b = f_ids[i], f_ids[(i + 1) % m]
            if a != b:
                weights[(a, b) if a < b else (b, a)] = 1.0
    return weights


def _cotangent_edge_weights(face_uvvs, uvv_pos3d):
    weights = defaultdict(float)
    for f_ids in face_uvvs:
        m = len(f_ids)
        if m < 3:
            continue
        for i in range(1, m - 1):
            a, b, c = f_ids[0], f_ids[i], f_ids[i + 1]
            if a == b or b == c or c == a:
                continue
            pa, pb, pc = uvv_pos3d[a], uvv_pos3d[b], uvv_pos3d[c]
            ab = pb - pa
            ac = pc - pa
            bc = pc - pb
            area2 = float(np.linalg.norm(np.cross(ab, ac)))
            if area2 <= 1e-12:
                for u, v in ((a, b), (b, c), (c, a)):
                    k = (u, v) if u < v else (v, u)
                    weights[k] += 0.25
                continue
            cot_a = float(np.dot(ab, ac)) / area2
            cot_b = float(np.dot(-ab, bc)) / area2
            cot_c = float(np.dot(-ac, -bc)) / area2
            for u, v, cot in ((b, c, cot_a), (a, c, cot_b), (a, b, cot_c)):
                k = (u, v) if u < v else (v, u)
                weights[k] += 0.5 * cot

    for k in list(weights.keys()):
        w = weights[k]
        if not math.isfinite(w) or w < 0.05:
            weights[k] = 0.05
        elif w > 1e4:
            weights[k] = 1e4
    return dict(weights)


def _solve_laplacian(n_verts, pinned_map, edge_weights, pcg_threshold=500, pcg_max_iters=600, pcg_tol=1e-7):
    result = np.zeros((n_verts, 2), dtype=np.float64)
    for uid, pt in pinned_map.items():
        result[uid] = pt

    free_ids = [uid for uid in range(n_verts) if uid not in pinned_map]
    n_free = len(free_ids)
    if n_free == 0:
        return result, {"solver": "none", "n_free": 0, "iterations": 0, "residual": 0.0}

    free_index = {uid: idx for idx, uid in enumerate(free_ids)}
    diag = np.zeros(n_free, dtype=np.float64)
    rhs = np.zeros((n_free, 2), dtype=np.float64)
    rows_u = []
    rows_v = []
    edge_w = []

    for (a, b), w in edge_weights.items():
        ia = free_index.get(a)
        ib = free_index.get(b)
        if ia is not None and ib is not None:
            diag[ia] += w
            diag[ib] += w
            rows_u.append(ia)
            rows_v.append(ib)
            edge_w.append(w)
        elif ia is not None and b in pinned_map:
            diag[ia] += w
            rhs[ia] += w * pinned_map[b]
        elif ib is not None and a in pinned_map:
            diag[ib] += w
            rhs[ib] += w * pinned_map[a]

    diag = np.maximum(diag, 1e-12)

    if n_free <= pcg_threshold:
        mat = np.diag(diag)
        if edge_w:
            ru = np.asarray(rows_u, dtype=np.int32)
            rv = np.asarray(rows_v, dtype=np.int32)
            ew = np.asarray(edge_w, dtype=np.float64)
            np.add.at(mat, (ru, rv), -ew)
            np.add.at(mat, (rv, ru), -ew)
        sol = np.linalg.solve(mat, rhs)
        diag_info = {"solver": "dense", "n_free": n_free, "iterations": 1, "residual": 0.0}
    else:
        ru = np.asarray(rows_u, dtype=np.int32)
        rv = np.asarray(rows_v, dtype=np.int32)
        ew = np.asarray(edge_w, dtype=np.float64)
        inv_diag = 1.0 / diag

        def apply_l(vec):
            out = diag * vec
            if len(ew):
                out -= np.bincount(ru, weights=ew * vec[rv], minlength=n_free)
                out -= np.bincount(rv, weights=ew * vec[ru], minlength=n_free)
            return out

        sol = np.empty((n_free, 2), dtype=np.float64)
        max_iters = min(int(pcg_max_iters), max(120, n_free * 2))
        total_iters = 0
        worst_res = 0.0
        for col in range(2):
            b_vec = rhs[:, col]
            x = b_vec * inv_diag
            r = b_vec - apply_l(x)
            z = inv_diag * r
            p = z.copy()
            rz = float(np.dot(r, z))
            b_norm = float(np.linalg.norm(b_vec))
            tol = pcg_tol * max(1.0, b_norm)
            iters = 0
            r_norm = float(np.linalg.norm(r))
            for it in range(1, max_iters + 1):
                if r_norm <= tol:
                    break
                ap = apply_l(p)
                pap = float(np.dot(p, ap))
                if pap <= 1e-20:
                    break
                alpha = rz / pap
                x = x + alpha * p
                r = r - alpha * ap
                r_norm = float(np.linalg.norm(r))
                iters = it
                z = inv_diag * r
                rz_new = float(np.dot(r, z))
                if rz <= 1e-24:
                    break
                p = z + (rz_new / rz) * p
                rz = rz_new
            sol[:, col] = x
            total_iters = max(total_iters, iters)
            worst_res = max(worst_res, r_norm / max(1.0, b_norm))
        diag_info = {
            "solver": "pcg",
            "n_free": n_free,
            "iterations": int(total_iters),
            "residual": float(worst_res),
        }

    for idx, uid in enumerate(free_ids):
        result[uid] = sol[idx]
    return result, diag_info


def count_inverted_and_degenerate(face_uvvs, uvv_coords, eps=1e-9, expected_sign=1.0):
    """Return (inverted_face_count, degenerate_face_count) relative to expected winding sign."""
    sign = -1.0 if float(expected_sign) < 0.0 else 1.0
    inverted = 0
    degenerate = 0
    for f_ids in face_uvvs:
        if len(f_ids) < 3:
            continue
        area = _signed_area_2d(uvv_coords[list(f_ids)])
        if area * sign < -eps:
            inverted += 1
        elif abs(area) <= eps:
            degenerate += 1
        elif len(f_ids) == 4:
            # Also ensure quad is not bowtie-folded across its diagonal
            p0, p1, p2, p3 = uvv_coords[list(f_ids)]
            a1 = 0.5 * ((p1[0] - p0[0]) * (p2[1] - p0[1]) - (p1[1] - p0[1]) * (p2[0] - p0[0]))
            a2 = 0.5 * ((p2[0] - p0[0]) * (p3[1] - p0[1]) - (p2[1] - p0[1]) * (p3[0] - p0[0]))
            if a1 * sign < -eps or a2 * sign < -eps:
                inverted += 1
    return inverted, degenerate


def prepare_conform_plan(
    uv,
    loop_verts,
    positions_3d,
    face_loops,
    *,
    target_rect=None,
    target_mode="BOUNDS",
    border_uv=(0.0, 0.0),
    corners="AUTO",
    spacing_mode="LENGTH_3D",
    pin_mode="FULL_BOUNDARY",
    corner_relief=True,
    rotation_steps=0,
    lock_aspect=False,
    min_auto_confidence=0.25,
    uv_tol=1e-5,
):
    """Build deterministic conform geometry plan (target polygon, pinned targets, affine base)."""
    if spacing_mode not in _VALID_SPACING:
        raise ValueError(f"Unsupported spacing_mode: {spacing_mode}")
    if pin_mode not in _VALID_PIN:
        raise ValueError(f"Unsupported pin_mode: {pin_mode}")
    if target_mode not in _VALID_TARGET_MODES:
        raise ValueError(f"Unsupported target_mode: {target_mode}")

    topology = build_island_topology(uv, loop_verts, positions_3d, face_loops, uv_tol=uv_tol)

    if corners == "AUTO":
        corner_uvvs, confidence = detect_auto_corners_4(topology)
        if confidence < float(min_auto_confidence):
            raise ValueError(
                f"Automatic corner detection confidence ({confidence:.3f}) is below threshold "
                f"({min_auto_confidence:.2f}); supply explicit boundary corners"
            )
        corner_source = "AUTO"
    else:
        if not isinstance(corners, (list, tuple)) or len(corners) < 4 or len(corners) % 2 != 0:
            raise ValueError("Explicit corners must be an even list of >= 4 loop indices")
        mapped = []
        for li in corners:
            idx = int(li)
            if idx not in topology.loop_to_uvv:
                raise ValueError(f"Corner loop index {idx} is not part of the selected UV island")
            uid = topology.loop_to_uvv[idx]
            if uid not in mapped:
                mapped.append(uid)
        if len(mapped) < 4 or len(mapped) % 2 != 0:
            raise ValueError("Explicit corners collapsed to fewer than 4 or odd distinct UV vertices")
        corner_uvvs = tuple(mapped)
        corner_source = "EXPLICIT"
        confidence = 1.0

    chains = split_cycle_at_corners(topology.outer_cycle, corner_uvvs)

    if target_mode == "BOUNDS":
        outer_pts = topology.uvv_coords[list(topology.outer_cycle)]
        lo = outer_pts.min(axis=0)
        hi = outer_pts.max(axis=0)
        rect = (float(lo[0]), float(lo[1]), float(hi[0]), float(hi[1]))
    elif target_mode == "UNIT_TILE":
        bu, bv = float(border_uv[0]), float(border_uv[1])
        rect = (bu, bv, 1.0 - bu, 1.0 - bv)
    else:
        if target_rect is None or len(target_rect) != 4:
            raise ValueError(f"target_mode={target_mode} requires target_rect=(u0, v0, u1, v1)")
        rect = tuple(map(float, target_rect))

    ordered_chains, target_corners, resolved_rect, natural_aspect = _resolve_box_and_chains(
        topology, chains, rect, spacing_mode, rotation_steps, lock_aspect
    )
    pinned_targets, relief_uvvs = _compute_boundary_targets(
        topology, ordered_chains, target_corners, spacing_mode, pin_mode, corner_relief
    )
    base_uvv = _fit_affine_base(topology, ordered_chains, target_corners)

    return ConformPlan(
        topology=topology,
        corner_uvvs=corner_uvvs,
        corner_source=corner_source,
        corner_confidence=confidence,
        ordered_chains=ordered_chains,
        target_corners=target_corners,
        target_rect=resolved_rect,
        natural_aspect=natural_aspect,
        pinned_uvv_targets=pinned_targets,
        relief_uvvs=relief_uvvs,
        base_uvv=base_uvv,
    )


def blend_and_finalize_uv(uv, plan, solved_uvv, *, strength=1.0):
    """Blend base and solved UVs by strength and write back only the island loops."""
    s = float(strength)
    if not math.isfinite(s) or not (0.0 <= s <= 1.0):
        raise ValueError("strength must be within [0.0, 1.0]")

    if s >= 1.0 - 1e-6:
        final_uvv = np.asarray(solved_uvv, dtype=np.float64)
    elif s <= 1e-6:
        final_uvv = plan.base_uvv.copy()
    else:
        final_uvv = (1.0 - s) * plan.base_uvv + s * np.asarray(solved_uvv, dtype=np.float64)

    if not bool(np.isfinite(final_uvv).all()):
        raise ValueError("Solved UV coordinates contain non-finite values")

    inv_count, deg_count = count_inverted_and_degenerate(
        plan.topology.face_uvvs, final_uvv, expected_sign=plan.topology.winding_sign
    )

    original = np.array(uv, dtype=np.float32, copy=True, order="C")
    out = original.copy()
    for uid, loops in enumerate(plan.topology.uvv_to_loops):
        pt32 = final_uvv[uid].astype(np.float32)
        if not bool(np.isfinite(pt32).all()):
            raise ValueError("Solved UV overflows float32")
        for li in loops:
            out[li] = pt32

    changed = int(np.count_nonzero(np.any(out[list(plan.topology.all_loops)] != original[list(plan.topology.all_loops)], axis=1)))
    return out, {
        "inverted_faces": int(inv_count),
        "degenerate_faces": int(deg_count),
        "changed_loops": changed,
    }


def solve_conform_plan(
    uv,
    plan,
    *,
    relax_method="WARP",
    spacing_mode="LENGTH_3D",
    pin_mode="FULL_BOUNDARY",
    corner_relief=True,
    target_mode="RECT_UV",
    strength=1.0,
    pcg_threshold=500,
    pcg_max_iters=600,
):
    """Solve a pre-built ConformPlan using pure-NumPy WARP or HARMONIC."""
    if relax_method not in ("WARP", "HARMONIC"):
        raise ValueError("solve_conform_plan supports pure-NumPy WARP or HARMONIC")

    topo = plan.topology
    n_verts = len(topo.uvv_coords)
    fold_fallback = False

    if relax_method == "WARP":
        u_weights = _uniform_edge_weights(topo.face_uvvs)
        pinned_delta = {uid: pt - plan.base_uvv[uid] for uid, pt in plan.pinned_uvv_targets.items()}
        delta, solver_info = _solve_laplacian(
            n_verts, pinned_delta, u_weights,
            pcg_threshold=pcg_threshold, pcg_max_iters=pcg_max_iters,
        )
        solved_uvv = plan.base_uvv + delta
        inv_cnt, _ = count_inverted_and_degenerate(topo.face_uvvs, solved_uvv, expected_sign=topo.winding_sign)
        if inv_cnt > 0:
            tutte, _ = _solve_laplacian(
                n_verts, plan.pinned_uvv_targets, u_weights,
                pcg_threshold=pcg_threshold, pcg_max_iters=pcg_max_iters,
            )
            tutte_inv, _ = count_inverted_and_degenerate(topo.face_uvvs, tutte, expected_sign=topo.winding_sign)
            if tutte_inv == 0:
                lo, hi = 0.0, 1.0
                best = tutte
                for _ in range(10):
                    mid = 0.5 * (lo + hi)
                    cand = (1.0 - mid) * tutte + mid * solved_uvv
                    if count_inverted_and_degenerate(topo.face_uvvs, cand, expected_sign=topo.winding_sign)[0] > 0:
                        hi = mid
                    else:
                        lo = mid
                        best = cand
                solved_uvv = best
                fold_fallback = True
    else:
        cot_weights = _cotangent_edge_weights(topo.face_uvvs, topo.uvv_pos3d)
        solved_uvv, solver_info = _solve_laplacian(
            n_verts, plan.pinned_uvv_targets, cot_weights,
            pcg_threshold=pcg_threshold, pcg_max_iters=pcg_max_iters,
        )

    out_uv, fin = blend_and_finalize_uv(uv, plan, solved_uvv, strength=strength)
    details = {
        "kind": "conform_box",
        "relax_method": relax_method,
        "spacing_mode": spacing_mode,
        "pin_mode": pin_mode,
        "corner_relief": bool(corner_relief),
        "relief_count": len(plan.relief_uvvs),
        "corner_source": plan.corner_source,
        "corner_count": len(plan.corner_uvvs),
        "corner_confidence": float(plan.corner_confidence),
        "corner_loops": [int(topo.uvv_to_loops[uid][0]) for uid in plan.corner_uvvs],
        "target_mode": target_mode,
        "target_rect": [float(x) for x in plan.target_rect],
        "natural_aspect": float(plan.natural_aspect),
        "hole_count": len(topo.hole_cycles),
        "winding_sign": float(topo.winding_sign),
        "strength": float(strength),
        "fold_fallback": fold_fallback,
        "solver": solver_info,
        **fin,
    }
    return out_uv, details


def solve_conform_uv(
    uv,
    loop_verts,
    positions_3d,
    face_loops,
    *,
    target_rect=None,
    target_mode="BOUNDS",
    border_uv=(0.0, 0.0),
    corners="AUTO",
    relax_method="WARP",
    spacing_mode="LENGTH_3D",
    pin_mode="FULL_BOUNDARY",
    corner_relief=True,
    rotation_steps=0,
    lock_aspect=False,
    strength=1.0,
    min_auto_confidence=0.25,
    pcg_threshold=500,
    pcg_max_iters=600,
    uv_tol=1e-5,
):
    """Headless pure-NumPy UV conform solver for WARP and HARMONIC modes.

    Returns ``(new_uv_float32, details_dict)``.
    """
    if relax_method not in ("WARP", "HARMONIC"):
        raise ValueError("solve_conform_uv supports pure-NumPy WARP or HARMONIC; use editing integration for MIN_STRETCH/UNWRAP")

    plan = prepare_conform_plan(
        uv, loop_verts, positions_3d, face_loops,
        target_rect=target_rect,
        target_mode=target_mode,
        border_uv=border_uv,
        corners=corners,
        spacing_mode=spacing_mode,
        pin_mode=pin_mode,
        corner_relief=corner_relief,
        rotation_steps=rotation_steps,
        lock_aspect=lock_aspect,
        min_auto_confidence=min_auto_confidence,
        uv_tol=uv_tol,
    )
    return solve_conform_plan(
        uv, plan,
        relax_method=relax_method,
        spacing_mode=spacing_mode,
        pin_mode=pin_mode,
        corner_relief=corner_relief,
        target_mode=target_mode,
        strength=strength,
        pcg_threshold=pcg_threshold,
        pcg_max_iters=pcg_max_iters,
    )
