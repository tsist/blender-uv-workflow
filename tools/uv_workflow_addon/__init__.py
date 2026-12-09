"""UV Workflow: shared native Blender core and a small editing workbench."""
bl_info = {"name": "UV 工作台", "author": "Blender AI", "version": (0, 9, 0),
           "blender": (5, 2, 0), "location": "三维视图 > 侧栏 > U·UV",
           "description": "创建可编辑的 UV 候选，支持无头矩形化、Trim Sheet 条带贴合、纹素密度与求值表面检查", "category": "UV"}

def register():
    from . import ui
    ui.register()

def unregister():
    from . import ui
    ui.unregister()
