"""Headless studio product shot / turntable for Blender 5.x (tested on 5.2.2 LTS).

    D:\\blender.exe -b --factory-startup --python product_render.py -- \\
        --input part.stl --output shot.png [options]

Inputs: .stl .obj .ply .fbx .glb .gltf .usd* .abc .blend, and .step/.stp (converted to GLB
with step_to_glb.py through `uv run`, see that file).
Units: glTF/GLB/USD/STEP->GLB are metres. STL/OBJ/PLY are usually mm from CAD: --units auto
(default) scales by 0.001 when the largest dimension is > 2 units.

Options (all optional except --input):
  --material PRESET        brushed_aluminum | anodized | abs_matte | abs_gloss | glass |
                           rubber | chrome | keep (keep imported materials). Default abs_matte.
  --color #RRGGBB          base colour for anodized / abs_* / rubber.
  --assign PAT=PRESET[:#hex]  per-object override, PAT is a case-insensitive substring of the
                           object name; repeatable (multi-part GLB/STEP assemblies).
  --engine cycles|eevee    default cycles.  --samples N (cycles 128 / eevee 64)
  --device auto|cpu|gpu    auto tries OPTIX > CUDA > HIP > ONEAPI > METAL then CPU.
  --res 1600x1200          --lens 70 (mm)  --azimuth 35  --elevation 18 (deg)  --margin 1.15
  --background studio|transparent|dark   studio = white cyclorama, transparent = alpha PNG
                           with shadow catcher (cycles), dark = charcoal cyclorama.
  --turntable N            render N frames around Z into --outdir (frame_0000.png ...).
  --up auto|z|y            auto = rotate STEP-derived GLBs -90 deg about X (cascadio keeps Z-up
                           data but glTF import assumes Y-up); z = no fix; y = force the fix.
  --save-blend path.blend  also save the scene for later tweaking / MCP sessions.
Prints "RENDERED <path> <bytes>" per image.
"""
import argparse
import math
import os
import subprocess
import sys

import bmesh
import bpy
from mathutils import Vector

HERE = os.path.dirname(os.path.abspath(__file__))


# ----------------------------------------------------------------------------- args
def parse_args():
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    ap = argparse.ArgumentParser(prog="product_render.py")
    ap.add_argument("--input", required=True)
    ap.add_argument("--output", default="")
    ap.add_argument("--outdir", default="")
    ap.add_argument("--material", default="abs_matte")
    ap.add_argument("--color", default="")
    ap.add_argument("--assign", action="append", default=[])
    ap.add_argument("--engine", default="cycles", choices=["cycles", "eevee"])
    ap.add_argument("--samples", type=int, default=0)
    ap.add_argument("--device", default="auto", choices=["auto", "cpu", "gpu"])
    ap.add_argument("--res", default="1600x1200")
    ap.add_argument("--lens", type=float, default=70.0)
    ap.add_argument("--azimuth", type=float, default=35.0)
    ap.add_argument("--elevation", type=float, default=18.0)
    ap.add_argument("--margin", type=float, default=1.15)
    ap.add_argument("--background", default="studio", choices=["studio", "transparent", "dark"])
    ap.add_argument("--units", default="auto", choices=["auto", "mm", "m"])
    ap.add_argument("--up", default="auto", choices=["auto", "z", "y"])
    ap.add_argument("--turntable", type=int, default=0)
    ap.add_argument("--smooth-angle", type=float, default=30.0)
    ap.add_argument("--save-blend", default="")
    a = ap.parse_args(argv)
    if not a.output and not a.turntable:
        a.output = os.path.splitext(a.input)[0] + "_render.png"
    if a.turntable and not a.outdir:
        a.outdir = os.path.splitext(a.input)[0] + "_turntable"
    return a


def hex_rgb(h, default):
    if not h:
        return default
    h = h.lstrip("#")
    srgb = [int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4)]
    # sRGB -> linear (Principled colours are scene-linear)
    lin = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in srgb]
    return (*lin, 1.0)


# ----------------------------------------------------------------------------- import
def import_model(path):
    ext = os.path.splitext(path)[1].lower()
    from_step = ext in (".step", ".stp") or path.lower().endswith("_tess.glb")
    if ext in (".step", ".stp"):
        glb = os.path.splitext(path)[0] + "_tess.glb"
        cmd = ["uv", "run", "--no-project", "--python", "3.11", "--with", "cascadio==0.1.1",
               "--with", "numpy==2.3.4", "python", os.path.join(HERE, "step_to_glb.py"), path, glb]
        print("STEP->GLB:", " ".join(cmd))
        subprocess.run(cmd, check=True)
        path, ext = glb, ".glb"
    before = set(bpy.data.objects)
    if ext == ".stl":
        bpy.ops.wm.stl_import(filepath=path)
    elif ext == ".obj":
        bpy.ops.wm.obj_import(filepath=path)
    elif ext == ".ply":
        bpy.ops.wm.ply_import(filepath=path)
    elif ext in (".glb", ".gltf"):
        bpy.ops.import_scene.gltf(filepath=path)
    elif ext == ".fbx":
        bpy.ops.import_scene.fbx(filepath=path)
    elif ext in (".usd", ".usda", ".usdc", ".usdz"):
        bpy.ops.wm.usd_import(filepath=path)
    elif ext == ".abc":
        bpy.ops.wm.alembic_import(filepath=path)
    elif ext == ".blend":
        with bpy.data.libraries.load(path) as (src, dst):
            dst.objects = list(src.objects)
        for ob in dst.objects:
            if ob is not None:
                bpy.context.scene.collection.objects.link(ob)
    else:
        raise SystemExit("unsupported input: " + ext)
    new = [o for o in bpy.data.objects if o not in before]
    meshes = [o for o in new if o.type == "MESH"]
    if not meshes:
        raise SystemExit("no mesh objects imported from " + path)
    return new, meshes, ext, from_step


def world_bounds(objs):
    pts = [o.matrix_world @ Vector(c) for o in objs for c in o.bound_box]
    mn = Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts)))
    mx = Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts)))
    return mn, mx


def normalise(new, meshes, ext, units, up_fix_deg=0.0):
    """Parent everything to one root, fix up-axis, scale mm->m if needed, centre on XY, sit on Z=0."""
    root = bpy.data.objects.new("PRODUCT_ROOT", None)
    bpy.context.scene.collection.objects.link(root)
    for o in new:
        if o.parent is None:
            o.parent = root
    # cascadio writes STEP's Z-up coordinates into the GLB unchanged, and the glTF importer then
    # converts "Y-up" to Z-up a second time -> model tipped 90 deg. Undo with -90 deg about X.
    root.rotation_euler.x = math.radians(up_fix_deg)
    bpy.context.view_layer.update()
    mn, mx = world_bounds(meshes)
    size = max(mx - mn)
    scale = 1.0
    if units == "mm" or (units == "auto" and ext not in (".glb", ".gltf", ".usd", ".usda", ".usdc",
                                                          ".usdz", ".blend") and size > 2.0):
        scale = 0.001
    root.scale = (scale,) * 3
    bpy.context.view_layer.update()
    mn, mx = world_bounds(meshes)
    c = (mn + mx) / 2
    root.location = (-c.x, -c.y, -mn.z)
    bpy.context.view_layer.update()
    mn, mx = world_bounds(meshes)
    print("MODEL size (m): %.4f x %.4f x %.4f  scale=%g" % (*(mx - mn), scale))
    return root, mn, mx


def smooth(meshes, angle_deg):
    for o in meshes:
        bpy.context.view_layer.objects.active = o
        o.select_set(True)
    try:
        bpy.ops.object.shade_smooth_by_angle(angle=math.radians(angle_deg), keep_sharp_edges=True)
    except Exception as ex:  # older/newer API fallback
        print("smooth_by_angle failed:", ex)
        bpy.ops.object.shade_smooth()
    for o in meshes:
        o.select_set(False)


# ----------------------------------------------------------------------------- materials
def _set(node, name, value):
    if name in node.inputs:
        node.inputs[name].default_value = value


def make_material(preset, color=""):
    key = "%s_%s" % (preset, color or "default")
    if key in bpy.data.materials:
        return bpy.data.materials[key]
    m = bpy.data.materials.new(key)
    m.use_nodes = True
    nt = m.node_tree
    p = nt.nodes.get("Principled BSDF")
    links = nt.links

    def bump(scale_xyz, noise_scale, strength, detail=8.0):
        tc = nt.nodes.new("ShaderNodeTexCoord")
        mp = nt.nodes.new("ShaderNodeMapping")
        mp.inputs["Scale"].default_value = scale_xyz
        nz = nt.nodes.new("ShaderNodeTexNoise")
        nz.inputs["Scale"].default_value = noise_scale
        _set(nz, "Detail", detail)
        bp = nt.nodes.new("ShaderNodeBump")
        bp.inputs["Strength"].default_value = strength
        _set(bp, "Distance", 0.0002)
        links.new(tc.outputs["Object"], mp.inputs["Vector"])
        links.new(mp.outputs["Vector"], nz.inputs["Vector"])
        links.new(nz.outputs["Fac"], bp.inputs["Height"])
        links.new(bp.outputs["Normal"], p.inputs["Normal"])

    if preset == "brushed_aluminum":
        _set(p, "Base Color", hex_rgb(color, (0.80, 0.81, 0.82, 1)))
        _set(p, "Metallic", 1.0)
        _set(p, "Roughness", 0.28)
        _set(p, "Anisotropic", 0.75)
        tg = nt.nodes.new("ShaderNodeTangent")
        tg.direction_type = "RADIAL"
        tg.axis = "X"  # brush direction along X
        if "Tangent" in p.inputs:
            links.new(tg.outputs["Tangent"], p.inputs["Tangent"])
        bump((1.0, 400.0, 400.0), 60.0, 0.35)  # stretched noise = brush lines along X
    elif preset == "anodized":
        _set(p, "Base Color", hex_rgb(color, (0.12, 0.13, 0.15, 1)))  # space grey default
        _set(p, "Metallic", 1.0)
        _set(p, "Roughness", 0.38)
        bump((1, 1, 1), 2500.0, 0.05)  # bead-blasted micro texture
    elif preset == "abs_matte":
        _set(p, "Base Color", hex_rgb(color, (0.02, 0.02, 0.022, 1)))
        _set(p, "Metallic", 0.0)
        _set(p, "Roughness", 0.55)
        _set(p, "Specular IOR Level", 0.5)
        bump((1, 1, 1), 1800.0, 0.08)  # ~VDI 3400 Ref 24-27 / MT-11010 style texture
    elif preset == "abs_gloss":
        _set(p, "Base Color", hex_rgb(color, (0.85, 0.85, 0.85, 1)))
        _set(p, "Metallic", 0.0)
        _set(p, "Roughness", 0.12)
        _set(p, "Coat Weight", 0.3)
    elif preset == "rubber":
        _set(p, "Base Color", hex_rgb(color, (0.015, 0.015, 0.015, 1)))
        _set(p, "Roughness", 0.85)
        _set(p, "Specular IOR Level", 0.3)
        _set(p, "Sheen Weight", 0.2)
    elif preset == "chrome":
        _set(p, "Base Color", (0.95, 0.95, 0.95, 1))
        _set(p, "Metallic", 1.0)
        _set(p, "Roughness", 0.04)
    elif preset == "glass":
        _set(p, "Base Color", hex_rgb(color, (1, 1, 1, 1)))
        _set(p, "Roughness", 0.0)
        _set(p, "IOR", 1.5)
        _set(p, "Transmission Weight", 1.0)
        if hasattr(m, "surface_render_method"):
            m.surface_render_method = "DITHERED"  # EEVEE refraction
        if hasattr(m, "use_raytrace_refraction"):
            m.use_raytrace_refraction = True
    else:
        raise SystemExit("unknown material preset: " + preset)
    return m


def assign_materials(meshes, args):
    rules = []
    for r in args.assign:
        pat, _, rest = r.partition("=")
        preset, _, col = rest.partition(":")
        rules.append((pat.lower(), preset, col))
    for o in meshes:
        preset, col = args.material, args.color
        for pat, rp, rc in rules:
            if pat in o.name.lower():
                preset, col = rp, rc
        if preset == "keep":
            continue
        mat = make_material(preset, col)
        o.data.materials.clear()
        o.data.materials.append(mat)


# ----------------------------------------------------------------------------- studio
def cyclorama(size, dark=False, catcher=False, grey=0.55):
    """L-shaped sweep: floor + curved back wall, sized relative to the product."""
    L, H, R, W = size * 6, size * 4, size * 1.5, size * 10
    prof = [(-L, 0.0), (0.0, 0.0)]
    for i in range(1, 13):
        t = (math.pi / 2) * i / 12
        prof.append((R * math.sin(t), R - R * math.cos(t)))
    prof.append((R, H))
    me = bpy.data.meshes.new("Cyclorama")
    bm = bmesh.new()
    left = [bm.verts.new((-W / 2, y + size * 2.0, z)) for y, z in prof]
    right = [bm.verts.new((W / 2, y + size * 2.0, z)) for y, z in prof]
    for i in range(len(prof) - 1):
        bm.faces.new((left[i], right[i], right[i + 1], left[i + 1]))
    bm.normal_update()
    bm.to_mesh(me)
    bm.free()
    for poly in me.polygons:
        poly.use_smooth = True
    ob = bpy.data.objects.new("Cyclorama", me)
    bpy.context.scene.collection.objects.link(ob)
    mat = bpy.data.materials.new("Cyclorama")
    mat.use_nodes = True
    p = mat.node_tree.nodes["Principled BSDF"]
    g = 0.03 if dark else grey
    _set(p, "Base Color", (g, g, g, 1))
    _set(p, "Roughness", 0.6)
    me.materials.append(mat)
    if catcher:
        ob.is_shadow_catcher = True
    return ob


def area_light(name, loc, target, energy, size, color=(1, 1, 1)):
    ld = bpy.data.lights.new(name, "AREA")
    ld.shape = "RECTANGLE"
    ld.size, ld.size_y = size, size * 0.6
    ld.energy = energy
    ld.color = color
    ob = bpy.data.objects.new(name, ld)
    bpy.context.scene.collection.objects.link(ob)
    ob.location = loc
    d = Vector(target) - Vector(loc)
    ob.rotation_euler = d.to_track_quat("-Z", "Y").to_euler()
    return ob


def studio_lights(radius, center, metal=False):
    """Key (large softbox, front-left high), fill (right, low), rim (behind, top), top bounce.
    Metals reflect their surroundings, so they get less fill/top and black flags instead."""
    r = max(radius, 0.01)
    s = r * r  # energy scales with distance^2 so exposure is size independent
    if not metal:
        area_light("Key", (-3.2 * r, -3.0 * r, 3.2 * r), center, 700 * s, 3.0 * r)
        area_light("Fill", (3.8 * r, -2.2 * r, 1.4 * r), center, 200 * s, 3.5 * r, (0.95, 0.97, 1.0))
        area_light("Rim", (1.0 * r, 4.0 * r, 3.0 * r), center, 600 * s, 2.0 * r)
        area_light("Top", (0, 0, 5.0 * r), center, 150 * s, 4.0 * r)
        return
    # Metals: narrow strip softboxes (crisp highlight bands) in a dark surround + black flags.
    strip("KeyStrip", (-3.0 * r, -2.6 * r, 3.4 * r), center, 900 * s, (0.5 * r, 4.0 * r))
    strip("RimStrip", (2.6 * r, 3.2 * r, 2.6 * r), center, 700 * s, (0.4 * r, 3.5 * r))
    area_light("Fill", (3.8 * r, -2.4 * r, 1.0 * r), center, 60 * s, 2.5 * r, (0.95, 0.97, 1.0))
    flag("FlagRight", (4.2 * r, 0.8 * r, 1.2 * r), center, (3.0 * r, 2.4 * r))
    flag("FlagBackTop", (-0.8 * r, 3.2 * r, 3.4 * r), center, (5.0 * r, 2.0 * r))
    flag("FlagTop", (0.6 * r, -0.4 * r, 4.6 * r), center, (4.0 * r, 3.0 * r))


def strip(name, loc, target, energy, size):
    ob = area_light(name, loc, target, energy, size[0])
    ob.data.size, ob.data.size_y = size
    return ob


def flag(name, loc, target, size):
    """Black card (out of frame) that gives metals dark reflections / edge definition."""
    bpy.ops.mesh.primitive_plane_add(size=1, location=loc)
    ob = bpy.context.object
    ob.name = name
    ob.scale = (size[0], size[1], 1)
    d = Vector(target) - Vector(loc)
    ob.rotation_euler = d.to_track_quat("Z", "Y").to_euler()
    mat = bpy.data.materials.get("Flag_Black") or bpy.data.materials.new("Flag_Black")
    mat.use_nodes = True
    p = mat.node_tree.nodes["Principled BSDF"]
    _set(p, "Base Color", (0.005, 0.005, 0.005, 1))
    _set(p, "Roughness", 1.0)
    ob.data.materials.append(mat)
    ob.visible_camera = False  # seen only in reflections, never directly
    ob.visible_shadow = False


def world(dark=False):
    w = bpy.data.worlds.new("Studio")
    bpy.context.scene.world = w
    w.use_nodes = True
    bg = w.node_tree.nodes["Background"]
    v = 0.01 if dark else 0.05
    bg.inputs["Color"].default_value = (v, v, v, 1)
    bg.inputs["Strength"].default_value = 1.0


def camera(center, radius, args):
    cd = bpy.data.cameras.new("Cam")
    cd.lens = args.lens
    cd.sensor_width = 36.0
    cam = bpy.data.objects.new("Cam", cd)
    bpy.context.scene.collection.objects.link(cam)
    pivot = bpy.data.objects.new("CamPivot", None)
    bpy.context.scene.collection.objects.link(pivot)
    pivot.location = center
    cam.parent = pivot
    w, h = (int(x) for x in args.res.lower().split("x"))
    fov = 2 * math.atan(18.0 / args.lens)  # horizontal FOV for 36 mm sensor
    if h > w:
        fov = fov * w / h
    dist = radius * args.margin / math.sin(fov / 2)
    az, el = math.radians(args.azimuth), math.radians(args.elevation)
    cam.location = (dist * math.sin(az) * math.cos(el) * -1,
                    -dist * math.cos(az) * math.cos(el),
                    dist * math.sin(el))
    con = cam.constraints.new("TRACK_TO")
    con.target = pivot
    con.track_axis = "TRACK_NEGATIVE_Z"
    con.up_axis = "UP_Y"
    cd.clip_start = dist / 1000
    cd.clip_end = dist * 100
    bpy.context.scene.camera = cam
    return cam, pivot


# ----------------------------------------------------------------------------- render
def setup_render(args):
    sc = bpy.context.scene
    w, h = (int(x) for x in args.res.lower().split("x"))
    sc.render.resolution_x, sc.render.resolution_y = w, h
    sc.render.resolution_percentage = 100
    sc.render.image_settings.file_format = "PNG"
    sc.render.image_settings.color_mode = "RGBA" if args.background == "transparent" else "RGB"
    sc.render.image_settings.color_depth = "16" if args.background == "transparent" else "8"
    sc.render.film_transparent = args.background == "transparent"
    try:
        sc.view_settings.view_transform = "AgX"
        sc.view_settings.look = "AgX - Medium High Contrast"
    except TypeError:
        pass
    if args.engine == "eevee":
        sc.render.engine = "BLENDER_EEVEE" if bpy.app.version >= (5, 0, 0) else "BLENDER_EEVEE_NEXT"
        sc.eevee.taa_render_samples = args.samples or 64
        if hasattr(sc.eevee, "use_raytracing"):
            sc.eevee.use_raytracing = True
        if hasattr(sc.eevee, "use_shadows"):
            sc.eevee.use_shadows = True
        return "EEVEE"
    sc.render.engine = "CYCLES"
    sc.cycles.samples = args.samples or 128
    sc.cycles.use_denoising = True
    sc.cycles.use_adaptive_sampling = True
    sc.cycles.max_bounces = 12
    sc.cycles.transmission_bounces = 12
    dev = "CPU"
    if args.device in ("auto", "gpu"):
        prefs = bpy.context.preferences.addons["cycles"].preferences
        for backend in ("OPTIX", "CUDA", "HIP", "ONEAPI", "METAL"):
            try:
                prefs.compute_device_type = backend
                prefs.get_devices()
                gpus = [d for d in prefs.devices if d.type == backend]
                if gpus:
                    for d in prefs.devices:
                        d.use = d.type == backend
                    sc.cycles.device = "GPU"
                    dev = backend + ":" + ",".join(d.name for d in gpus)
                    break
            except TypeError:
                continue
        if dev == "CPU" and args.device == "gpu":
            raise SystemExit("no GPU backend available")
    return "CYCLES " + dev


def render_to(path):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    bpy.context.scene.render.filepath = path
    bpy.ops.render.render(write_still=True)
    print("RENDERED", path, os.path.getsize(path) if os.path.exists(path) else 0)


def main():
    args = parse_args()
    bpy.ops.wm.read_factory_settings(use_empty=True)
    new, meshes, ext, from_step = import_model(os.path.abspath(args.input))
    up_fix = {"auto": -90.0 if from_step else 0.0, "z": 0.0, "y": -90.0}[args.up]
    root, mn, mx = normalise(new, meshes, ext, args.units, up_fix)
    if ext in (".stl", ".obj", ".ply", ".glb", ".gltf"):
        smooth(meshes, args.smooth_angle)
    assign_materials(meshes, args)
    center = (mn + mx) / 2
    radius = (mx - mn).length / 2
    presets = {args.material} | {r.partition("=")[2].partition(":")[0] for r in args.assign}
    metal = bool(presets & {"brushed_aluminum", "anodized", "chrome"})
    world(dark=args.background == "dark" or metal)
    cyclorama(max(mx - mn), dark=args.background == "dark", catcher=args.background == "transparent",
              grey=0.18 if metal else 0.55)
    studio_lights(radius, center, metal=metal)
    cam, pivot = camera(center, radius, args)
    print("ENGINE", setup_render(args))
    if args.save_blend:
        bpy.ops.wm.save_as_mainfile(filepath=os.path.abspath(args.save_blend))
    if args.turntable:
        for i in range(args.turntable):
            pivot.rotation_euler.z = 2 * math.pi * i / args.turntable
            render_to(os.path.join(os.path.abspath(args.outdir), "frame_%04d.png" % i))
    else:
        render_to(os.path.abspath(args.output))


if __name__ == "__main__":
    main()
