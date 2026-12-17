---
jupyter:
  jupytext:
    text_representation:
      extension: .md
      format_name: markdown
      format_version: '1.2'
  kernelspec:
    display_name: Python 3
    language: python
    name: python3
---

# Building Saturn in Blender

Use Jupyter `%%there` cells to run `bpy` code inside a live Blender session
and build a miniature Saturn scene.

## Connect to Blender

If you started Blender with a custom connection profile, set `profile` to that
file's path.

```python
import os
from pathlib import Path

config_dir = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
profile = (config_dir / "herethere" / "blender.env").resolve()

%load_ext herethere.magic
%connect-there $profile
```

## Model the planet and its moons

The first cell creates a separate scene and adds three spheres. Blender switches
to the new scene so you can follow along in its viewport.

To start over, rerun this cell to create a fresh scene, then continue in order.
Rerunning the rings or render cell on its own adds another set of rings or
studio objects to the existing scene.

```python
%%there
import bmesh
from math import cos, radians, sin, tau
from mathutils import Vector

scene = bpy.data.scenes.new("Herethere Saturn")
bpy.context.window_manager.windows[0].scene = scene


def material(name, color):
    mat = bpy.data.materials.new(name)
    mat.diffuse_color = (*color, 1)
    mat.use_nodes = True
    surface = mat.node_tree.nodes.get("Principled BSDF")
    surface.inputs["Base Color"].default_value = mat.diffuse_color
    surface.inputs["Roughness"].default_value = 0.55
    return mat


def sphere(name, location, radius, color):
    mesh = bpy.data.meshes.new(name)
    bm = bmesh.new()
    bmesh.ops.create_uvsphere(bm, u_segments=48, v_segments=24, radius=radius)
    bm.to_mesh(mesh)
    bm.free()
    for face in mesh.polygons:
        face.use_smooth = True
    obj = bpy.data.objects.new(name, mesh)
    obj.location = location
    obj.data.materials.append(material(name, color))
    scene.collection.objects.link(obj)
    return obj


planet = sphere("Saturn", (0, 0, 1.35), 1.0, (0.83, 0.30, 0.11))
planet.scale.z = 0.90
moons = [
    sphere("Titan", (-2.25, 0.6, 0.65), 0.36, (0.86, 0.55, 0.20)),
    sphere("Enceladus", (2.15, 0.1, 1.95), 0.22, (0.41, 0.76, 0.86)),
]
```

## Add the rings in the same scene

This cell reuses `scene` and `planet` from the first cell. Each band is a mesh
with an inner and outer edge. A narrow gap separates the inner bands from the
outer ring.

```python
%%there
segments = 96
bands = [
    ("Inner ring", 1.21, 1.36, (0.48, 0.22, 0.13)),
    ("Main ring", 1.36, 1.63, (0.88, 0.62, 0.35)),
    ("Outer ring", 1.71, 1.92, (0.44, 0.65, 0.69)),
]
for name, inner, outer, color in bands:
    vertices = [
        (radius * cos(tau * i / segments), radius * sin(tau * i / segments), 0)
        for radius in (inner, outer)
        for i in range(segments)
    ]
    faces = [
        (i, i + segments, (i + 1) % segments + segments, (i + 1) % segments)
        for i in range(segments)
    ]
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(vertices, [], faces)
    ring = bpy.data.objects.new(name, mesh)
    ring.location = planet.location
    ring.rotation_euler = (radians(18), radians(-16), 0)
    ring.data.materials.append(material(name, color))
    scene.collection.objects.link(ring)
```

## Edit the live scene

Flatten Saturn slightly and move Titan farther out. Watch the same objects
update in Blender as this cell runs. Each run moves Titan another 0.5 Blender
units along the X axis.

```python
%%there
planet.scale.z = 0.85
moons[0].location.x -= 0.5
```

## Check the scene

Check the face count for each mesh and the distance from each moon's center to
Saturn's center in Blender units.

```python
%%there
for obj in scene.objects:
    if obj.type == "MESH":
        print(f"{obj.name}: {len(obj.data.polygons)} faces")

for moon in moons:
    distance = (moon.location - planet.location).length
    print(f"{moon.name}: {distance:.2f} Blender units from Saturn")
```

## Render an optional preview

The last Blender cell adds a studio floor, camera, and lights, then renders a
720 × 480 PNG using Cycles on the CPU. Blender's window may pause while the
foreground cell renders. The next cell retrieves the PNG bytes and displays
them in Jupyter.

```python
%%there
from pathlib import Path
from tempfile import TemporaryDirectory


def place(data, location, target):
    obj = bpy.data.objects.new(data.name, data)
    scene.collection.objects.link(obj)
    obj.location = location
    direction = Vector(target) - obj.location
    obj.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()
    return obj


floor = bpy.data.meshes.new("Studio floor")
corners = [(-200, -200, 0), (200, -200, 0), (200, 200, 0), (-200, 200, 0)]
floor.from_pydata(corners, [], [(0, 1, 2, 3)])
stand = bpy.data.objects.new("Studio floor", floor)
floor.materials.append(material("Deep teal", (0.025, 0.085, 0.10)))
scene.collection.objects.link(stand)

target = (0, 0, 1.15)
camera = bpy.data.cameras.new("Saturn camera")
camera.type = "ORTHO"
camera.ortho_scale = 6.4
scene.camera = place(camera, (4, -10, 5.5), target)

light_specs = [
    ("Warm key", (-3, -4, 6), 680, (1.0, 0.75, 0.55)),
    ("Cool fill", (4, -1, 4), 430, (0.55, 0.75, 1.0)),
    ("Rim", (1, 4, 6), 900, (1.0, 0.87, 0.65)),
]
for name, location, power, color in light_specs:
    light = bpy.data.lights.new(name, "AREA")
    light.energy = power
    light.color = color
    light.size = 4
    place(light, location, target)

scene.world = bpy.data.worlds.new("Saturn studio")
scene.world.color = (0.12, 0.12, 0.12)
scene.render.engine = "CYCLES"
scene.cycles.device = "CPU"
scene.cycles.samples = 32
scene.cycles.use_denoising = True
scene.render.resolution_x = 720
scene.render.resolution_y = 480
scene.render.resolution_percentage = 100
scene.render.image_settings.file_format = "PNG"

original_filepath = scene.render.filepath
with TemporaryDirectory() as folder:
    try:
        preview_path = Path(folder) / "saturn.png"
        scene.render.filepath = str(preview_path)
        bpy.ops.render.render(write_still=True, scene=scene.name)
        preview_png = preview_path.read_bytes()
    finally:
        scene.render.filepath = original_filepath
```

```python
from IPython.display import Image, display

png = %there get preview_png
display(Image(data=png, format="png", width=300))
```
