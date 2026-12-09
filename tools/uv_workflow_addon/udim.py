"""Author C1 layouts without rewriting existing layers or their material bindings."""
from collections import defaultdict
from dataclasses import dataclass
import math

import bpy
import numpy as np

from . import core, policies, rectangular
from .contract import fail
from .udim_contract import tile_offset
from .udim_measure import require_layer


@dataclass(frozen=True)
class Island:
    obj: object
    root: int
    faces: tuple
    loops: tuple
    points: np.ndarray
    area_m2: float
    pixel_area: float
    materials: tuple

    @property
    def key(self):
        return self.obj.name, self.root


def _collect(objects, layer, size, unit):
    output = []
    for obj in objects:
        mesh = obj.data
        mesh.calc_loop_triangles()
        uv = core.coordinates(mesh, layer).astype(np.float64) * size
        positions = core.world_positions(obj, unit)
        roots, _ = core.islands(obj, layer)
        faces, world, pixel = defaultdict(list), defaultdict(float), defaultdict(float)
        for face in mesh.polygons:
            faces[roots[face.index]].append(face)
        for triangle in mesh.loop_triangles:
            root = roots[triangle.polygon_index]
            a, b, c = positions[list(triangle.vertices)]
            world[root] += np.linalg.norm(np.cross(b - a, c - a)) / 2
            p, q, r = uv[list(triangle.loops)]
            d, e = q - p, r - p
            pixel[root] += abs(d[0] * e[1] - d[1] * e[0]) / 2
        for root, polygons in faces.items():
            loops = tuple(loop for face in polygons for loop in face.loop_indices)
            points = uv[list(loops)]
            if not np.isfinite(points).all() or world[root] <= 0 or pixel[root] <= 0:
                fail("Degenerate UV or mesh island: " + obj.name + "/" + str(root), "VALIDATION_FAILED")
            slots = obj.material_slots
            materials = {slots[p.material_index].material.name
                         if p.material_index < len(slots) and slots[p.material_index].material
                         else "" for p in polygons}
            output.append(Island(obj, root, tuple(p.index for p in polygons), loops, points,
                                 float(world[root]), float(pixel[root]), tuple(sorted(materials))))
    return output


def _symmetry_map(source, target, position, axis, origin, tolerance):
    if len(source.loops) != len(target.loops) or len(source.faces) != len(target.faces):
        return None
    # Match world vertices first, then prove a unique whole-face bijection.
    from mathutils.kdtree import KDTree

    mesh_a, mesh_b = source.obj.data, target.obj.data
    va = sorted({mesh_a.loops[i].vertex_index for i in source.loops})
    vb = sorted({mesh_b.loops[i].vertex_index for i in target.loops})
    if len(va) != len(vb):
        return None
    pa, pb = position[source.obj.name], position[target.obj.name]
    local_origin = pa[va].mean(axis=0)
    spatial = KDTree(len(va))
    for index in va:
        spatial.insert(pa[index] - local_origin, index)
    spatial.balance()
    mapping = {}
    for index in vb:
        reflected = pb[index].copy()
        reflected[axis] = 2 * origin - reflected[axis]
        nearby = [i for _, i, _ in spatial.find_range(reflected - local_origin, tolerance * 1.01)
                  if np.linalg.norm(reflected - pa[i]) <= tolerance]
        if len(nearby) != 1:
            return None
        mapping[index] = nearby[0]
    if set(mapping.values()) != set(va):
        return None
    faces = {}
    for f in source.faces:
        polygon = mesh_a.polygons[f]
        corners = {mesh_a.loops[i].vertex_index: i for i in polygon.loop_indices}
        key = frozenset(corners)
        if key in faces:
            return None
        faces[key] = corners
    source_loops = {}
    for f in target.faces:
        polygon = mesh_b.polygons[f]
        vertices = [mapping[mesh_b.loops[i].vertex_index] for i in polygon.loop_indices]
        corners = faces.pop(frozenset(vertices), None)
        if corners is None:
            return None
        # A face with the right vertex set can still have a different edge order.
        ring = list(corners)
        start = ring.index(vertices[0])
        if vertices not in ([ring[(start + n) % len(ring)] for n in range(len(ring))],
                            [ring[(start - n) % len(ring)] for n in range(len(ring))]):
            return None
        source_loops.update({i: corners[v] for i, v in zip(polygon.loop_indices, vertices)})
    return [source_loops[i] for i in target.loops]


def _stacks(islands, objects, unit, spec, group_by):
    if spec is None:
        return {}, []
    axis, origin, tolerance = "XYZ".index(spec["axis"]), spec["origin"], spec["tolerance_m"]
    positions = {obj.name: core.world_positions(obj, unit) for obj in objects}
    sides = [[], []]
    for island in islands:
        mesh = island.obj.data
        vertices = [mesh.loops[i].vertex_index for i in island.loops]
        coord = positions[island.obj.name][vertices, axis]
        if coord.max() < origin - tolerance:
            sides[0].append(island)
        elif coord.min() > origin + tolerance:
            sides[1].append(island)
    matches, reverse_counts = {}, defaultdict(int)
    for source in sides[0]:
        for target in sides[1]:
            if group_by == "MATERIAL" and source.materials != target.materials:
                continue
            mapping = _symmetry_map(source, target, positions, axis, origin, tolerance)
            if mapping is not None:
                matches.setdefault(source.key, []).append((target, mapping))
                reverse_counts[target.key] += 1
    aliases, groups = {}, []
    for source in sides[0]:
        options = matches.get(source.key, ())
        if len(options) != 1:
            continue
        target, mapping = options[0]
        if reverse_counts[target.key] != 1:
            continue
        aliases[target.key] = (source, mapping)
        groups.append({"id": "symmetry_%03d" % (len(groups) + 1),
                       "members": [{"object": member.obj.name, "faces": list(member.faces)}
                                   for member in (source, target)]})
    return aliases, groups


def _group_pages(islands, aliases, spec):
    by = spec["by"]
    reps = [island for island in islands if island.key not in aliases]
    if by == "FACE_BUDGET":
        maximum = spec["faces_per_tile"]
        costs = defaultdict(int)
        for island in islands:
            representative = aliases[island.key][0] if island.key in aliases else island
            costs[representative.key] += len(island.faces)
        pages, used = [], []
        for island in sorted(reps, key=lambda item: (-costs[item.key], item.key)):
            cost = costs[island.key]
            if cost > maximum:
                fail("Face budget is smaller than a complete island or reuse group", "RESOURCE_LIMIT")
            for i, occupied in enumerate(used):
                if occupied + cost <= maximum:
                    pages[i].append(island)
                    used[i] += cost
                    break
            else:
                pages.append([island])
                used.append(cost)
        return pages
    groups = defaultdict(list)
    for island in reps:
        key = island.obj.name if by == "OBJECT" else island.materials
        if by == "MATERIAL" and len(key) > 1:
            fail("Material grouping needs UV seams at material boundaries: " + island.obj.name, "CONFLICT")
        groups[key].append(island)
    return [groups[key] for key in sorted(groups)]


def _equalize(islands, manifest):
    spec = manifest["udim"]
    mode = spec.get("equalize")
    if mode is None:
        return {island.key: island.points for island in islands}
    if mode == "TARGET":
        target = manifest["density_px_m"]
    elif mode == "REFERENCE":
        ref = spec["reference"]
        match = next((i for i in islands if i.obj.name == ref["object"] and ref["face"] in i.faces), None)
        if match is None:
            fail("Reference face is outside the target mesh", "NOT_FOUND")
        target = math.sqrt(match.pixel_area / match.area_m2)
    else:
        target = math.sqrt(math.fsum(i.pixel_area for i in islands) /
                           math.fsum(i.area_m2 for i in islands))
    return {i.key: (i.points - i.points.min(axis=0)) * target * math.sqrt(i.area_m2 / i.pixel_area)
            for i in islands}


def _rectify(obj, clone, layer, anchors, unit, size):
    import bmesh
    from .local_solver import uv_area

    mesh = clone.data
    mesh.uv_layers.active = mesh.uv_layers[layer]
    roots, cuts = core.islands(clone, layer)
    for edge in mesh.edges:
        edge.use_seam = tuple(sorted(edge.vertices)) in cuts
    arrays = core.coordinates(mesh, layer)
    positions = core.world_positions(obj, unit)
    if anchors is None:
        quad_islands = set(roots) - {roots[face.index] for face in mesh.polygons if face.loop_total != 4}

        def world_area(face):
            a, b, c, d = positions[list(face.vertices)]
            return (np.linalg.norm(np.cross(b - a, c - a)) + np.linalg.norm(np.cross(c - a, d - a))) / 2

        largest = max((face for face in mesh.polygons if roots[face.index] in quad_islands),
                      key=lambda face: (world_area(face), -face.index), default=None)
        if largest is None:
            fail("Rectify needs a complete quad island: " + obj.name, "UNSUPPORTED")
        anchors = [largest.index]
    if any(face >= len(roots) for face in anchors) or len({roots[face] for face in anchors}) != len(anchors):
        fail("Rectify needs one valid active face per selected UV island: " + obj.name, "CONFLICT")
    for anchor in anchors:
        faces = {face for face, root in enumerate(roots) if root == roots[anchor]}
        if any(mesh.polygons[face].loop_total != 4 for face in faces):
            fail("Rectify needs a complete quad island: " + obj.name, "UNSUPPORTED")
        old = arrays.copy()
        seed = mesh.polygons[anchor]
        loops = list(seed.loop_indices)
        a, b, c, d = positions[list(seed.vertices)]
        width = (np.linalg.norm(b - a) + np.linalg.norm(c - d)) / 2
        height = (np.linalg.norm(d - a) + np.linalg.norm(c - b)) / 2
        x, y = (arrays[loops].astype(np.float64) * size).T
        signed_pixel_area = np.dot(x, np.roll(y, -1)) / 2 - np.dot(y, np.roll(x, -1)) / 2
        if min(width, height) <= 0 or not math.isfinite(signed_pixel_area) or abs(signed_pixel_area) <= 0:
            fail("Degenerate Rectify active quad", "VALIDATION_FAILED")
        px_per_m = math.sqrt(abs(signed_pixel_area) / (width * height))
        width_px = width * px_per_m
        height_px = math.copysign(height * px_per_m, signed_pixel_area)
        arrays[loops] = np.asarray([[0, 0], [width_px, 0], [width_px, height_px], [0, height_px]]) / size
        core._write_uv(mesh, layer, arrays)
        if len(faces) > 1:
            bpy.context.view_layer.objects.active = clone
            for target in bpy.context.selected_objects:
                target.select_set(False)
            clone.select_set(True)
            tools = bpy.context.scene.tool_settings
            tools.use_uv_select_sync = False
            tools.mesh_select_mode = (False, False, True)
            try:
                bpy.ops.object.mode_set(mode="EDIT")
                bm = bmesh.from_edit_mesh(mesh)
                bm.faces.ensure_lookup_table()
                bm.select_mode = {"FACE"}
                for f in bm.faces:
                    f.hide_set(False)
                    f.select_set(f.index in faces)
                    f.uv_select_set(f.index in faces)
                    for loop in f.loops:
                        loop.uv_select_vert_set(f.index in faces)
                        loop.uv_select_edge_set(f.index in faces)
                bm.faces.active = bm.faces[anchor]
                bmesh.update_edit_mesh(mesh)
                with uv_area():
                    outcome = bpy.ops.uv.follow_active_quads(mode="LENGTH_AVERAGE")
                if outcome != {"FINISHED"}:
                    fail("Native Follow Active Quads could not rectify " + obj.name, "VALIDATION_FAILED")
            finally:
                bpy.ops.object.mode_set(mode="OBJECT")
        arrays = core.coordinates(mesh, layer)
        held = [loop for polygon in mesh.polygons if polygon.index not in faces for loop in polygon.loop_indices]
        if not np.array_equal(arrays[held], old[held]):
            fail("Rectify moved UV outside the selected island", "VALIDATION_FAILED")
        selected = [loop for face in sorted(faces) for loop in mesh.polygons[face].loop_indices]
        arrays[selected] += old[selected].mean(axis=0) - arrays[selected].mean(axis=0)
        core._write_uv(mesh, layer, arrays)
        if core.islands(clone, layer) != (roots, cuts):
            fail("Rectify changed island membership", "VALIDATION_FAILED")
    return anchors


def _rectify_conform_box(obj, clone, layer, anchors, unit, size):
    """Topology-agnostic headless rectify via pure-NumPy conform_math (preserves island area & center)."""
    from . import conform_math as cm

    mesh = clone.data
    roots, cuts = core.islands(clone, layer)
    arrays = core.coordinates(mesh, layer)
    positions = core.world_positions(obj, unit)
    loop_verts = np.array([l.vertex_index for l in mesh.loops], dtype=np.int64)

    if anchors is None:
        # Select the largest island by world area (any polygon topology)
        mesh.calc_loop_triangles()
        island_area = defaultdict(float)
        island_seed = {}
        for tri in mesh.loop_triangles:
            root = roots[tri.polygon_index]
            a, b, c = positions[list(tri.vertices)]
            island_area[root] += float(np.linalg.norm(np.cross(b - a, c - a))) / 2.0
            if root not in island_seed or tri.polygon_index < island_seed[root]:
                island_seed[root] = tri.polygon_index
        if not island_area:
            fail("Rectify found no valid UV island: " + obj.name, "UNSUPPORTED")
        best_root = max(island_area, key=lambda r: (island_area[r], -island_seed[r]))
        anchors = [island_seed[best_root]]

    if any(face >= len(roots) for face in anchors) or len({roots[face] for face in anchors}) != len(anchors):
        fail("Rectify needs one valid active face per selected UV island: " + obj.name, "CONFLICT")

    for anchor in anchors:
        faces = sorted(face for face, root in enumerate(roots) if root == roots[anchor])
        face_loops = [tuple(mesh.polygons[f].loop_indices) for f in faces]
        old = arrays.copy()
        try:
            plan = cm.prepare_conform_plan(
                arrays, loop_verts, positions, face_loops,
                target_mode="BOUNDS",
                corners="AUTO",
                spacing_mode="LENGTH_3D",
                pin_mode="FULL_BOUNDARY",
                corner_relief=True,
                lock_aspect=True,
            )
            # Preserve original island area & centroid in pixel space
            u0, v0, u1, v1 = plan.target_rect
            cur_area = max(1e-12, (u1 - u0) * (v1 - v0))
            orig_pts = arrays[list(plan.topology.all_loops)].astype(np.float64)
            cx = 0.5 * (float(orig_pts[:, 0].min()) + float(orig_pts[:, 0].max()))
            cy = 0.5 * (float(orig_pts[:, 1].min()) + float(orig_pts[:, 1].max()))
            orig_uv_area = abs(cm._signed_area_2d(plan.topology.uvv_coords[list(plan.topology.outer_cycle)]))
            scale = math.sqrt(max(1e-12, orig_uv_area) / cur_area)
            hw = 0.5 * (u1 - u0) * scale
            hh = 0.5 * (v1 - v0) * scale
            rect = (cx - hw, cy - hh, cx + hw, cy + hh)
            solved, detail = cm.solve_conform_uv(
                arrays, loop_verts, positions, face_loops,
                target_mode="RECT_UV",
                target_rect=rect,
                corners="AUTO",
                relax_method="WARP",
                spacing_mode="LENGTH_3D",
                pin_mode="FULL_BOUNDARY",
                corner_relief=True,
                strength=1.0,
            )
        except ValueError as exc:
            fail("CONFORM_BOX rectify failed on " + obj.name + ": " + str(exc), "VALIDATION_FAILED")
        if detail["inverted_faces"] > 0 or detail["degenerate_faces"] > 0:
            fail("CONFORM_BOX rectify produced invalid faces on " + obj.name, "VALIDATION_FAILED")
        arrays = solved
        face_set = set(faces)
        held = [loop for polygon in mesh.polygons if polygon.index not in face_set for loop in polygon.loop_indices]
        if held and not np.array_equal(arrays[held], old[held]):
            fail("Rectify moved UV outside the selected island", "VALIDATION_FAILED")
        core._write_uv(mesh, layer, arrays)
        if core.islands(clone, layer) != (roots, cuts):
            fail("Rectify changed island membership", "VALIDATION_FAILED")
    return anchors


def _layout(objects, layer, manifest, unit, progress):
    operation = manifest["operation"]
    spec = manifest["udim"]
    size = np.asarray([manifest["width"], manifest["height"]], dtype=np.float64)
    rectified = {}
    if spec.get("rectify"):
        rectify_method = spec.get("rectify_method", "FOLLOW_ACTIVE_QUADS")
        arrays = {}
        with core.scratch(objects) as (_, clones):
            for obj, clone in zip(objects, clones):
                if obj.name in spec["rectify"]:
                    progress("rectify", object=obj.name)
                    if rectify_method == "CONFORM_BOX":
                        rectified[obj.name] = _rectify_conform_box(obj, clone, layer, spec["rectify"][obj.name], unit, size)
                    else:
                        rectified[obj.name] = _rectify(obj, clone, layer, spec["rectify"][obj.name], unit, size)
                arrays[obj.name] = core.coordinates(clone.data, layer)
        for obj in objects:
            core._write_uv(obj.data, layer, arrays[obj.name])
    if operation == "rectify":
        return [], 1.0, rectified
    islands = _collect(objects, layer, size, unit)
    aliases, groups = _stacks(islands, objects, unit, spec.get("symmetry"), spec.get("by", "OBJECT"))
    arrays = {obj.name: core.coordinates(obj.data, layer) for obj in objects}
    if operation == "auto_symmetry_stack" and not aliases:
        fail("No unique whole-island symmetry pair matched the requested plane", "VALIDATION_FAILED")
    points = _equalize(islands, manifest)
    if operation == "equalize_td":
        for island in islands:
            scaled = points[island.key]
            center_shift = (island.points.min(axis=0) + island.points.max(axis=0) - scaled.max(axis=0)) / 2
            arrays[island.obj.name][list(island.loops)] = (scaled + center_shift) / size
        for obj in objects:
            core._write_uv(obj.data, layer, arrays[obj.name])
        return [], 1.0, rectified
    if operation == "auto_symmetry_stack":
        _apply_stacks(islands, aliases, arrays, objects, layer)
        return groups, 1.0, rectified
    pages = _group_pages(islands, aliases, spec)
    if not pages or spec["first_tile"] + len(pages) - 1 > 1099:
        fail("UDIM packing exceeds available 1001..1099 tiles", "RESOURCE_LIMIT")
    dimensions = [{island.key: np.ptp(points[island.key], axis=0) for island in page}
                  for page in pages]
    progress("pack_udim_tiles", tiles=len(pages))
    factor, placements = rectangular.pack_tiles(
        [[(key, *dims) for key, dims in page.items()] for page in dimensions],
        *size, manifest["border_px"], manifest["margin_px"], scale=spec["scale"], rotate=spec["rotate"])
    if placements is None:
        fail("UDIM islands do not fit requested dimensions, margins and locked density", "VALIDATION_FAILED")
    for page_index, (page, placement) in enumerate(zip(pages, placements)):
        offset = tile_offset(spec["first_tile"] + page_index)
        for island in page:
            x, y, rotate = placement[island.key]
            arrays[island.obj.name][list(island.loops)] = (
                rectangular.move(points[island.key], factor, x, y, rotate) / size + offset)
    _apply_stacks(islands, aliases, arrays, objects, layer)
    return groups, factor, rectified


def _apply_stacks(islands, aliases, arrays, objects, layer):
    for island in islands:
        if island.key in aliases:
            source, mapping = aliases[island.key]
            arrays[island.obj.name][list(island.loops)] = arrays[source.obj.name][mapping]
    for obj in objects:
        core._write_uv(obj.data, layer, arrays[obj.name])


def author(scene, objects, state, manifest, unit, progress):
    from .recipes import binding

    key = manifest["candidate"]
    layer = "UVW_" + key
    if key in state["candidates"]:
        fail("Candidate already exists", "CONFLICT")
    core._check_geometry(objects, unit)
    constraints = [core._constraints(obj, manifest) for obj in objects]
    for obj, constraint in zip(objects, constraints):
        require_layer([obj], manifest["source_layers"][obj.name])
        if obj.data.users != 1 or layer in obj.data.uv_layers or len(obj.data.uv_layers) >= 8:
            fail("Candidate requires a local single-user mesh and free UV slot: " + obj.name, "CONFLICT")
        if constraint["fixed"]:
            fail("UDIM packing requires unpinned, unlocked source islands", "CONFLICT")
    before = core.protection(objects)
    active = {obj.name: obj.data.uv_layers.active.name for obj in objects}
    created = []
    try:
        for obj in objects:
            uv = obj.data.uv_layers.new(name=layer, do_init=False)
            created.append(obj)
            if uv.name != layer:
                fail("UV layer name collision", "CONFLICT")
            core._write_uv(obj.data, layer, core.coordinates(obj.data, manifest["source_layers"][obj.name]))
            obj.data.uv_layers.active = obj.data.uv_layers[active[obj.name]]
        groups, factor, rectified = _layout(objects, layer, manifest, unit, progress)
        settings = policies.defaults(binding(objects, manifest, unit))
        settings["reuse_groups"] = groups
        quality = core._quality(objects, layer, manifest, constraints, unit, progress, settings=settings)
        if quality["status"] != "pass":
            fail("UDIM result failed full tile validation: " + str(quality["udim"]), "VALIDATION_FAILED")
        if core.protection(objects, excluded=[layer]) != before:
            fail("Protected source UV data changed", "VALIDATION_FAILED")
        operation = manifest["operation"]
        record = {"objects": manifest["objects"], "layer": layer, "method": operation.upper(),
                  "geometry": {obj.name: core.geometry(obj) for obj in objects},
                  "uv_hash": {obj.name: core._uv_fingerprint(obj.data, layer) for obj in objects},
                  "meshes": {obj.name: obj.data.name for obj in objects}, "constraints": constraints,
                  "manifest": manifest, "settings": settings, "metrics": quality,
                  "previous_active": active, "seam_plan": quality["seams"], "status": "needs_review",
                  "packing": {"scale_factor": factor, "grouping": manifest["udim"].get("by"),
                              "density": manifest["udim"].get("equalize"),
                              "rectified": rectified}}
        state["candidates"][key] = record
        core._store(scene, state)
        status = "candidate_packed_udim" if operation == "udim_pack" else "candidate_" + operation
        return {"status": status, "candidate": key, "record": record,
                "udim": quality["udim"]}
    except Exception:
        for obj in reversed(created):
            if layer in obj.data.uv_layers:
                obj.data.uv_layers.remove(obj.data.uv_layers[layer])
            obj.data.uv_layers.active = obj.data.uv_layers[active[obj.name]]
        raise
