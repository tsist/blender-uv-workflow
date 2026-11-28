"""Render a UV checker in a disposable Blender process."""
import importlib
import json
from pathlib import Path
import sys


def _write_json(path, payload):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    temporary.replace(path)


def main():
    import bpy

    request_path, status_path, result_path = map(Path, sys.argv[sys.argv.index("--") + 1:])
    package = Path(__file__).resolve().parent
    sys.path.insert(0, str(package.parent))
    try:
        _write_json(status_path, {"progress": 0.15, "detail": "正在读取候选和求值网格"})
        request = json.loads(request_path.read_text(encoding="utf-8"))
        diagnostics = importlib.import_module(f"{package.name}.diagnostics")
        scene = bpy.data.scenes[request["scene"]]
        bpy.context.window.scene = scene
        bpy.context.window.view_layer = scene.view_layers[request["view_layer"]]
        _write_json(status_path, {"progress": 0.35, "detail": "正在渲染棋盘"})
        report = diagnostics.render(scene, request["candidate"], request["image"])
        _write_json(result_path, {"ok": True, "report": report})
    except Exception as error:
        _write_json(result_path, {"ok": False, "error": str(error)})
        raise


if __name__ == "__main__":
    main()
