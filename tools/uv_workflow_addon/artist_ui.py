"""Interactive operations for the UV workbench."""
import json
from pathlib import Path
import tempfile
import uuid

import bmesh
import bpy
from bpy.app.handlers import persistent

from . import core
from ._ui_kit import BackgroundJobRunner, apply_node_theme, ensure_object_mode
from .seams_helper import analyze_object_edges

DOMAIN = "uv"
CHECKER_KEY = "blender_ai_uv_checker"
RUNNER = BackgroundJobRunner(DOMAIN)
_VIEWPORT_SHADING = {}


def set_status(scene, text, kind="INFO"):
    scene.uvw_status = text
    scene.uvw_status_kind = kind


def _operator_result(operator, scene, text, kind="OK"):
    set_status(scene, text, kind)
    operator.report({"ERROR"} if kind == "ERROR" else {"INFO"}, text)
    return {"CANCELLED"} if kind == "ERROR" else {"FINISHED"}


def _error(operator, scene, exc):
    message = str(exc)
    known = {
        "Shared mesh needs": "此网格为共享数据，请先使网格成为单用户",
        "Candidate requires a local single-user mesh and free UV slot": "请使用本地单用户网格，并留出一个 UV 层",
        "Not enough UV layer slots": "没有可用的 UV 层，请先整理网格的 UV 层",
        "Geometry repair required before UV": "网格含退化面，请先运行网格诊断",
        "Rectify needs a complete quad island": "拉直需要完整的四边面 UV 岛",
        "UDIM packing requires unpinned": "所选 UV 层含固定点或锁定面，请另选可编辑层",
        "UDIM result failed full tile validation": "候选未通过图边、岛间距、重叠或密度检查，请调整像素密度与留白后重试",
        "UDIM islands do not fit": "UV 岛无法放入指定图幅，请允许缩放或降低密度与留白",
        "Face budget is smaller": "每格面数低于一个完整 UV 岛的面数",
        "Material grouping needs": "按材质分格要求材质边界已切开",
        "UV workflow requires local": "请选择本地可编辑的网格",
    }
    localized = next((text for prefix, text in known.items() if message.startswith(prefix)), None)
    if localized is None and not any("\u4e00" <= char <= "\u9fff" for char in message):
        print(f"[UV] {message}")
        localized = "操作未完成，详情见系统控制台"
    return _operator_result(operator, scene, localized or message, "ERROR")


def _selected_meshes(context):
    meshes = sorted(
        (obj for obj in context.selected_objects if obj.type == "MESH"),
        key=lambda obj: obj.name,
    )
    if not meshes:
        raise ValueError("请先选择要处理的网格")
    return meshes


def _layers(context, objects):
    """Prefer the visible workbench candidate when it is valid for the target."""
    scene = context.scene
    record = core.state(scene)["candidates"].get(scene.uvw_candidate)
    layer_names = {}
    for obj in objects:
        active = obj.data.uv_layers.active
        if record and obj.name in record["objects"] and record["layer"] in obj.data.uv_layers:
            layer_names[obj.name] = record["layer"]
        elif active is not None:
            layer_names[obj.name] = active.name
        else:
            raise ValueError(f"{obj.name} 还没有 UV 层，请先展开")
    return layer_names


def _request(context, objects, operation):
    scene = context.scene
    return {
        "version": "1.0",
        "operation": operation,
        "scene": scene.name,
        "view_layer": context.view_layer.name,
        "objects": [obj.name for obj in objects],
        "candidate": f"{operation}_{uuid.uuid4().hex[:8]}",
        "width": scene.uvw_width,
        "height": scene.uvw_height,
        "border_px": scene.uvw_layout_border,
        "margin_px": scene.uvw_layout_gap,
    }


def checker_modifier(obj):
    if obj is not None:
        return next((modifier for modifier in obj.modifiers
                     if modifier.type == "NODES" and modifier.node_group is not None
                     and modifier.node_group.get(CHECKER_KEY)), None)
    return None


def _check_preview_disabled(objects):
    if any(checker_modifier(obj) for obj in objects):
        raise ValueError("请先关闭所选模型的棋盘预览，再修改 UV")


class UVW_OT_quick_unwrap(bpy.types.Operator):
    bl_idname = "uvw.quick_unwrap"
    bl_label = "自动标缝并展开"
    bl_description = "将建议接缝写入新候选，保留原 UV 层与原网格接缝"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        scene = context.scene
        try:
            with ensure_object_mode(context):
                objects = _selected_meshes(context)
                _check_preview_disabled(objects)
                request = _request(context, objects, "generate")
                request["methods"] = ["ANGLE_BASED"]
                stored = json.loads(scene.get("uvw_constraints", "{}"))
                constraints = {}
                for obj in objects:
                    info = analyze_object_edges(
                        obj, scene.uvw_seam_angle, scene.uvw_seam_include_boundaries
                    )
                    suggested = (
                        info["sharp_edges"] if scene.uvw_quick_seams == "SHARP"
                        else info["angle_edges"]
                    )
                    constraint = stored.get(obj.name, {})
                    # The core represents open boundaries implicitly. The hard
                    # cut constraint is only meaningful between adjacent faces.
                    blocked = set(info["boundary_edges"]) | set(constraint.get("must_not_cut", ()))
                    constraint["must_cut"] = sorted(
                        set(constraint.get("must_cut", ())) | (set(suggested) - blocked)
                    )
                    constraints[obj.name] = constraint
                request["constraints"] = constraints
                result = core.execute(request)
                made = next((row for row in result["candidates"] if row["status"] != "rejected"), None)
                if made is None:
                    raise ValueError("展开未生成候选，请检查网格或已固定的 UV 约束")
                scene.uvw_candidate = made["candidate"]
            passed = made["metrics"]["status"] == "pass"
            text = "候选已展开，可预览棋盘" if passed else "已生成候选，打开体检分区检查异常"
            return _operator_result(self, scene, text, "OK" if passed else "WARN")
        except Exception as exc:
            return _error(self, scene, exc)


class UVW_OT_artist_layout(bpy.types.Operator):
    bl_idname = "uvw.artist_layout"
    bl_label = "生成新布局候选"
    bl_options = {"REGISTER", "UNDO"}

    operation: bpy.props.EnumProperty(items=(
        ("equalize_td", "统一纹素密度", ""),
        ("rectify", "拉直 UV 岛", ""),
        ("udim_pack", "排列 UDIM", ""),
    ))

    def execute(self, context):
        scene = context.scene
        try:
            with ensure_object_mode(context):
                objects = _selected_meshes(context)
                _check_preview_disabled(objects)
                request = _request(context, objects, self.operation)
                request["source_layers"] = _layers(context, objects)
                if self.operation == "equalize_td":
                    request["density_px_m"] = scene.uvw_edit_density
                    request["udim"] = {"equalize": "TARGET"}
                elif self.operation == "rectify":
                    method = getattr(scene, "uvw_rectify_method", "FOLLOW_ACTIVE_QUADS")
                    request["udim"] = {"rectify_method": method}
                elif self.operation == "udim_pack":
                    request["udim"] = {
                        "by": scene.uvw_udim_group_by,
                        "first_tile": scene.uvw_udim_first,
                        "rotate": scene.uvw_pack_rotate,
                        "scale": scene.uvw_pack_scale,
                        "equalize": "AREA_WEIGHTED" if scene.uvw_pack_scale else "TARGET",
                    }
                    if not scene.uvw_pack_scale:
                        request["density_px_m"] = scene.uvw_edit_density
                    if scene.uvw_udim_group_by == "FACE_BUDGET":
                        request["udim"]["faces_per_tile"] = scene.uvw_udim_faces
                result = core.execute(request)
                scene.uvw_candidate = result["candidate"]
            messages = {
                "equalize_td": f"已统一至 {scene.uvw_edit_density:g} 像素/米",
                "rectify": "已拉直目标 UV 岛",
                "udim_pack": f"已排列 {len(result['udim']['tiles'])} 个 UDIM 图格",
            }
            return _operator_result(self, scene, messages[self.operation])
        except Exception as exc:
            return _error(self, scene, exc)


def _checker_material(layer, width, height):
    material = bpy.data.materials.new("UV 棋盘预览")
    material[CHECKER_KEY] = True
    try:
        material.use_nodes = True
        tree = material.node_tree
        tree.nodes.clear()
        uv = tree.nodes.new("ShaderNodeUVMap")
        uv.uv_map = layer
        aspect = tree.nodes.new("ShaderNodeVectorMath")
        aspect.operation = "MULTIPLY"
        span = max(width, height)
        aspect.inputs[1].default_value = (width / span, height / span, 1.0)
        checker = tree.nodes.new("ShaderNodeTexChecker")
        checker.inputs["Scale"].default_value = 24
        checker.inputs["Color1"].default_value = (0.055, 0.12, 0.23, 1.0)
        checker.inputs["Color2"].default_value = (0.76, 0.84, 0.96, 1.0)
        emission = tree.nodes.new("ShaderNodeEmission")
        output = tree.nodes.new("ShaderNodeOutputMaterial")
        for index, node in enumerate(tree.nodes):
            node.location = (index * 190, 0)
            apply_node_theme(node, DOMAIN)
        tree.links.new(uv.outputs["UV"], aspect.inputs[0])
        tree.links.new(aspect.outputs["Vector"], checker.inputs["Vector"])
        tree.links.new(checker.outputs["Color"], emission.inputs["Color"])
        tree.links.new(emission.outputs["Emission"], output.inputs["Surface"])
        return material
    except Exception:
        bpy.data.materials.remove(material)
        raise


def _attach_checker(obj, layer, width, height):
    if obj.library or obj.override_library:
        raise ValueError(f"{obj.name} 是链接对象，请在本地副本中预览")
    material = _checker_material(layer, width, height)
    tree = None
    modifier = None
    try:
        tree = bpy.data.node_groups.new("UV 棋盘覆盖", "GeometryNodeTree")
        tree[CHECKER_KEY] = True
        tree.interface.new_socket(name="几何体", in_out="INPUT", socket_type="NodeSocketGeometry")
        tree.interface.new_socket(name="几何体", in_out="OUTPUT", socket_type="NodeSocketGeometry")
        source = tree.nodes.new("NodeGroupInput")
        override = tree.nodes.new("GeometryNodeSetMaterial")
        override.inputs["Material"].default_value = material
        output = tree.nodes.new("NodeGroupOutput")
        for index, node in enumerate(tree.nodes):
            node.location = (index * 190, 0)
            apply_node_theme(node, DOMAIN)
        tree.links.new(source.outputs[0], override.inputs["Geometry"])
        tree.links.new(override.outputs["Geometry"], output.inputs[0])
        modifier = obj.modifiers.new("棋盘预览", "NODES")
        modifier.node_group = tree
        modifier.show_render = False
        modifier.show_in_editmode = True
        return modifier
    except Exception:
        if modifier is not None:
            obj.modifiers.remove(modifier)
        if tree is not None:
            bpy.data.node_groups.remove(tree)
        bpy.data.materials.remove(material)
        raise


def _remove_checker(obj, modifier):
    tree = modifier.node_group
    materials = [
        node.inputs["Material"].default_value for node in tree.nodes
        if node.bl_idname == "GeometryNodeSetMaterial"
    ]
    obj.modifiers.remove(modifier)
    if tree.users == 0:
        bpy.data.node_groups.remove(tree)
    for material in materials:
        if material is not None and material.users == 0 and material.get(CHECKER_KEY):
            bpy.data.materials.remove(material)


class UVW_OT_toggle_checker(bpy.types.Operator):
    bl_idname = "uvw.toggle_checker"
    bl_label = "切换视口棋盘"
    bl_description = "用棋盘查看 UV 拉伸。原材质、UV 和最终渲染保持原样"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        scene = context.scene
        try:
            with ensure_object_mode(context):
                objects = _selected_meshes(context)
                previews = [(obj, checker_modifier(obj)) for obj in objects]
                shown = [(obj, modifier) for obj, modifier in previews if modifier is not None]
                space = context.space_data
                if shown:
                    for obj, modifier in shown:
                        _remove_checker(obj, modifier)
                    if space is not None and space.type == "VIEW_3D":
                        original = _VIEWPORT_SHADING.pop(space.as_pointer(), None)
                        if original and space.shading.type == "MATERIAL":
                            space.shading.type = original
                    return _operator_result(self, scene, "已关闭所选模型的棋盘")
                layers = _layers(context, objects)
                source = core.state(scene)["candidates"].get(scene.uvw_candidate, {}).get("manifest", {})
                width = source.get("width", scene.uvw_width)
                height = source.get("height", scene.uvw_height)
                attached = []
                try:
                    for obj in objects:
                        attached.append((obj, _attach_checker(obj, layers[obj.name], width, height)))
                    if space is not None and space.type == "VIEW_3D" and space.shading.type != "MATERIAL":
                        _VIEWPORT_SHADING.setdefault(space.as_pointer(), space.shading.type)
                        space.shading.type = "MATERIAL"
                except Exception:
                    for obj, modifier in reversed(attached):
                        _remove_checker(obj, modifier)
                    raise
            return _operator_result(self, scene, f"已预览 {len(objects)} 个网格的棋盘")
        except Exception as exc:
            return _error(self, scene, exc)


def start_rendered_checker(context):
    if RUNNER.running:
        raise ValueError("已有棋盘渲染任务，请等待或取消")
    scene = context.scene
    candidate = scene.uvw_candidate
    if candidate not in core.state(scene)["candidates"]:
        raise ValueError("请先选择一个 UV 候选")
    folder = Path(tempfile.mkdtemp(prefix="blender-ai-uv-"))
    directory = Path(__file__).resolve().parent
    snapshot = folder / "input.blend"
    request = folder / "request.json"
    status = folder / "status.json"
    result = folder / "result.json"
    image = folder / "checker.png"
    scene_pointer = scene.as_pointer()
    with ensure_object_mode(context):
        bpy.ops.wm.save_as_mainfile(filepath=str(snapshot), copy=True)
    request.write_text(json.dumps({
        "scene": scene.name, "view_layer": context.view_layer.name, "candidate": candidate,
        "image": str(image),
    }, ensure_ascii=False), encoding="utf-8")

    def complete(ok, payload):
        destination = next((item for item in bpy.data.scenes if item.as_pointer() == scene_pointer), None)
        if destination is None:
            return
        if ok and image.is_file():
            destination.uvw_checker_file = str(image)
            set_status(destination, "棋盘图已完成，点击「查看棋盘图」", "OK")
        else:
            detail = payload.get("error") or payload.get("stderr_tail")
            if detail:
                print(f"[UV] {detail}")
            set_status(destination, "棋盘渲染失败，详情见系统控制台", "ERROR")

    RUNNER.start(
        [bpy.app.binary_path, "--background", "--factory-startup", "--offline-mode", str(snapshot),
         "--python-exit-code", "1", "--python", str(directory / "checker_worker.py"), "--",
         str(request), str(status), str(result)],
        label="渲染棋盘",
        status_file=status,
        result_file=result,
        on_complete=complete,
    )
    set_status(scene, "正在后台渲染棋盘", "RUNNING")


class UVW_OT_cancel_checker(bpy.types.Operator):
    bl_idname = "uvw.cancel_checker"
    bl_label = "取消棋盘渲染"

    def execute(self, context):
        RUNNER.cleanup()
        return _operator_result(self, context.scene, "已取消棋盘渲染", "WARN")


class UVW_OT_show_checker(bpy.types.Operator):
    bl_idname = "uvw.show_checker"
    bl_label = "查看棋盘图"

    def execute(self, context):
        scene = context.scene
        path = Path(scene.uvw_checker_file)
        if not path.is_file() or context.screen is None:
            return _operator_result(self, scene, "棋盘图尚未生成，请先渲染", "ERROR")
        area = next((item for item in context.screen.areas if item.type == "IMAGE_EDITOR"), None)
        if area is None:
            area = context.area
            area.type = "IMAGE_EDITOR"
            area.ui_type = "IMAGE_EDITOR"
        area.spaces.active.image = bpy.data.images.load(str(path), check_existing=True)
        return {"FINISHED"}


@persistent
def reset_preview_runtime(_):
    RUNNER.cleanup()
    _VIEWPORT_SHADING.clear()


CLASSES = (UVW_OT_quick_unwrap, UVW_OT_artist_layout, UVW_OT_toggle_checker,
           UVW_OT_cancel_checker, UVW_OT_show_checker)
