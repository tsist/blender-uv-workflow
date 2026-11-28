"""UV Workflow: shared native Blender core and a small editing workbench."""
bl_info = {"name": "UV 工作台", "author": "Blender AI", "version": (0, 8, 8),
           "blender": (5, 2, 0), "location": "三维视图 > 侧栏 > U·UV",
           "description": "创建可编辑的 UV 候选，查看纹素密度、排布与求值表面", "category": "UV"}

def register():
    from . import ui
    ui.register()

def unregister():
    from . import ui
    ui.unregister()
