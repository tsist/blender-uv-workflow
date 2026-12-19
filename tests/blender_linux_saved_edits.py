# SPDX-License-Identifier: GPL-3.0-or-later
"""Linux end-to-end verification of installed UV Workflow saved edits."""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent
RECT = (0.18, 0.14, 0.58, 0.46)
BAND = (0.0, 0.5 + 4 / 1024, 1.0, 0.75 - 4 / 1024)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def fixture(bpy, root):
    bpy.ops.object.select_all(action="SELECT")
    bpy.ops.object.delete()
    points = [(0, 0, 0), (2, 0, 0), (2, 1, 0), (0, 1, 0),
              (4, 0, 0), (5, 0, 0), (4, 1, 0)]
    mesh = bpy.data.meshes.new("Triangulated panel")
    mesh.from_pydata(points, [], [(0, 1, 2), (0, 2, 3), (4, 5, 6)])
    mesh.update()
    obj = bpy.data.objects.new("Panel", mesh)
    bpy.context.collection.objects.link(obj)
    bpy.context.view_layer.objects.active = obj
    obj.select_set(True)
    mesh.materials.append(bpy.data.materials.new("Paint"))
    layer = mesh.uv_layers.new(name="SourceUV")
    layer.active_render = True
    per_vertex = [(0.1, 0.2), (0.38, 0.24), (0.4, 0.46), (0.14, 0.42),
                  (0.69, 0.06), (0.93, 0.06), (0.69, 0.3266666667)]
    for loop in mesh.loops:
        layer.data[loop.index].uv = per_vertex[loop.vertex_index]
    layer.data[7].pin_uv = True
    assert bpy.ops.wm.save_as_mainfile(filepath=str(root / "source.blend")) == {"FINISHED"}


def uvs(layer):
    return [list(entry.uv) for entry in layer.data]


def protected(mesh):
    source = mesh.uv_layers["SourceUV"]
    return {"uv": uvs(source), "pins": [entry.pin_uv for entry in source.data],
            "render": source.active_render, "verts": [list(v.co) for v in mesh.vertices],
            "faces": [list(f.vertices) for f in mesh.polygons],
            "material": [material.name for material in mesh.materials]}


def bounds(values):
    u, v = zip(*values)
    return min(u), min(v), max(u), max(v)


def check_mesh(mesh, name, before, limits):
    assert protected(mesh) == before, "Original UV, pins, render mapping or geometry changed"
    saved = uvs(mesh.uv_layers[name])
    assert saved[6:] == before["uv"][6:], "Unselected island changed"
    assert saved[:6] != before["uv"][:6], "Selected island was not edited"
    actual = bounds(saved[:6])
    assert all(math.isclose(a, b, abs_tol=1e-6) for a, b in zip(actual, limits)), (actual, limits)
    for i, j, k in ((0, 1, 2), (3, 4, 5)):
        a, b, c = saved[i], saved[j], saved[k]
        assert (b[0]-a[0])*(c[1]-a[1]) - (b[1]-a[1])*(c[0]-a[0]) > 0
    return saved


def edit(bpy, root):
    import bmesh
    import importlib

    scene, obj = bpy.context.scene, bpy.context.object
    mods = [entry.module for entry in bpy.context.preferences.addons
            if entry.module.endswith(".uv_workflow")]
    assert len(mods) == 1, "Select exactly one installed extension"
    core = importlib.import_module(mods[0] + ".core")
    mesh = obj.data
    before = protected(mesh)
    scene.uvw_width = scene.uvw_height = 1024
    assert bpy.ops.uvw.workflow(operation="copy_uv") == {"FINISHED"}
    key = scene.uvw_candidate
    name = core.state(scene)["candidates"][key]["layer"]
    mesh.uv_layers.active = mesh.uv_layers[name]

    def capture():
        bpy.context.tool_settings.mesh_select_mode = (False, False, True)
        bpy.ops.object.mode_set(mode="EDIT")
        bpy.ops.mesh.select_all(action="DESELECT")
        bm = bmesh.from_edit_mesh(mesh)
        bm.faces.ensure_lookup_table()
        for index in (0, 1):
            bm.faces[index].select_set(True)
        bm.select_flush_mode()
        bmesh.update_edit_mesh(mesh, loop_triangles=False, destructive=False)
        assert bpy.ops.uvw.capture_edit_selection(whole_islands=True) == {"FINISHED"}
        assert bpy.context.mode == "OBJECT"

    record = {"before": before, "layer": name, "candidate": key}
    scene.uvw_edit_action = "conform_box"
    scene.uvw_conform_target_mode = "RECT_UV"
    scene.uvw_conform_rect_uv = RECT
    capture()
    assert bpy.ops.uvw.edit_candidate() == {"FINISHED"}, scene.uvw_status
    record["conform"] = check_mesh(mesh, name, before, RECT)
    assert core.state(scene)["candidates"][key]["metrics"]["status"] == "pass"
    assert bpy.ops.wm.save_as_mainfile(filepath=str(root / "conform.blend"), copy=True) == {"FINISHED"}

    scene.uvw_edit_action = "trim_fit"
    scene.uvw_trim_band_id = "band_03"
    scene.uvw_trim_preserve_aspect = False
    capture()
    try:
        rejected = bpy.ops.uvw.edit_candidate()
    except RuntimeError as exc:
        assert "TRIM_SHEET" in str(exc), str(exc)
    else:
        assert rejected == {"CANCELLED"} and "TRIM_SHEET" in scene.uvw_status
    assert uvs(mesh.uv_layers[name]) == record["conform"], "Rejected Trim edit changed UV"
    scene.uvw_usage_mode = "TRIM_SHEET"
    assert bpy.ops.uvw.settings(change="MODE") == {"FINISHED"}, scene.uvw_status
    capture()
    assert bpy.ops.uvw.edit_candidate() == {"FINISHED"}, scene.uvw_status
    record["trim"] = check_mesh(mesh, name, before, BAND)
    assert core.state(scene)["candidates"][key]["metrics"]["status"] == "pass"
    expected = [{"object": "Panel", "faces": [0, 1], "band_id": "band_03"}]
    assert core.state(scene)["candidates"][key]["settings"]["trim_sheet"]["assignments"] == expected
    record["assignments"] = expected
    assert bpy.ops.wm.save_as_mainfile(filepath=str(root / "trim.blend"), copy=True) == {"FINISHED"}
    assert Path(bpy.data.filepath).samefile(root / "source.blend")
    (root / "expected.json").write_text(json.dumps(record, indent=2), encoding="utf-8")


def cold(bpy, root, mode):
    import importlib

    record = json.loads((root / "expected.json").read_text(encoding="utf-8"))
    mesh = bpy.data.objects["Panel"].data
    assert check_mesh(mesh, record["layer"], record["before"], RECT if mode == "conform" else BAND) == record[mode]
    if mode == "trim":
        module = next(e.module for e in bpy.context.preferences.addons
                      if e.module.endswith(".uv_workflow"))
        core = importlib.import_module(module + ".core")
        settings = core.state(bpy.context.scene)["candidates"][record["candidate"]]["settings"]
        assert settings["trim_sheet"]["assignments"] == record["assignments"]
    print(f"PASS cold {mode}: verified face coordinates and preserved original UV", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--blender", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    blender, root = args.blender.resolve(strict=True), args.output.resolve()
    root.mkdir(parents=True, exist_ok=False, mode=0o700)
    dist = root / "dist"
    subprocess.run([sys.executable, "-B", str(HERE.parent / "scripts/build_release.py"),
                    "--output", str(dist)], check=True, timeout=30)
    env = dict(os.environ, BLENDER_USER_RESOURCES=str(root / "profile"))
    install = [str(blender), "--background", "--offline-mode", "--disable-autoexec",
               "--command", "extension", "install-file", "-r", "user_default", "-e"]
    subprocess.run([*install, str(dist / "uv-workflow-0.9.0.zip")], check=True, env=env, timeout=90)

    def worker(stage, blend=None):
        cmd = [str(blender), "--background", "--offline-mode", "--disable-autoexec",
               "--python-exit-code", "23"]
        if blend:
            cmd.append(str(root / blend))
        cmd.extend(["--python", str(Path(__file__).resolve()), "--", stage, str(root)])
        subprocess.run(cmd, env=env, check=True, timeout=120)

    worker("fixture")
    source = root / "source.blend"
    original = digest(source)
    worker("edit", "source.blend")
    output_hashes = {mode: digest(root / (mode + ".blend")) for mode in ("conform", "trim")}
    for mode, expected in output_hashes.items():
        worker(mode, mode + ".blend")
        assert digest(root / (mode + ".blend")) == expected
    assert digest(source) == original
    print(json.dumps({"source_sha256": original, "candidate_sha256": output_hashes}))


if __name__ == "__main__":
    if "--" in sys.argv:
        import bpy

        stage, folder = sys.argv[sys.argv.index("--")+1:]
        path = Path(folder)
        if stage == "fixture":
            fixture(bpy, path)
        elif stage == "edit":
            edit(bpy, path)
        else:
            cold(bpy, path, stage)
    else:
        main()
