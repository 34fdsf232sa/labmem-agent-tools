"""Generate a small product-like test part (rounded enclosure + knob + port slot), export STL in mm.

    D:\\blender.exe -b --factory-startup --python make_test_part.py -- out.stl
"""
import sys

import bpy

out = sys.argv[sys.argv.index("--") + 1] if "--" in sys.argv else "test_part.stl"
bpy.ops.wm.read_factory_settings(use_empty=True)

# Enclosure 80 x 50 x 22 mm with 4 mm edge rounds (modelled in mm, 1 BU = 1 mm)
bpy.ops.mesh.primitive_cube_add(size=1, location=(0, 0, 11))
body = bpy.context.object
body.scale = (80, 50, 22)
bpy.ops.object.transform_apply(scale=True)
bev = body.modifiers.new("round", "BEVEL")
bev.width, bev.segments, bev.limit_method = 4.0, 4, "ANGLE"

# Port slot on the front face (USB-C-like 9 x 3.5 mm)
bpy.ops.mesh.primitive_cube_add(size=1, location=(0, -25, 8))
slot = bpy.context.object
slot.scale = (9, 6, 3.5)
bool_mod = body.modifiers.new("slot", "BOOLEAN")
bool_mod.object, bool_mod.operation = slot, "DIFFERENCE"
bpy.context.view_layer.objects.active = body
for m in list(body.modifiers):
    bpy.ops.object.modifier_apply(modifier=m.name)
bpy.data.objects.remove(slot)

# Knob: 24 mm dia, 10 mm tall, 1 mm chamfer, sits on top
bpy.ops.mesh.primitive_cylinder_add(vertices=64, radius=12, depth=10, location=(18, 0, 27))
knob = bpy.context.object
kb = knob.modifiers.new("chamfer", "BEVEL")
kb.width, kb.segments, kb.limit_method = 1.0, 2, "ANGLE"
bpy.ops.object.modifier_apply(modifier="chamfer")

body.name, knob.name = "Enclosure", "Knob"
for o in (body, knob):
    o.select_set(True)
if out.lower().endswith(".obj"):
    # OBJ keeps separate named objects -> per-part materials via --assign "knob=anodized:#B5432F"
    # default axes (forward -Z, up Y) = OBJ convention; Blender's importer converts back to Z-up
    bpy.ops.wm.obj_export(filepath=out, export_selected_objects=True, export_materials=False)
else:
    # STL has no object structure: everything is merged into ONE mesh on import
    bpy.ops.wm.stl_export(filepath=out, export_selected_objects=True, ascii_format=False)
print("WROTE", out)
