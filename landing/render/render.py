"""Run with Blender in background mode. See --help after the -- separator."""
import argparse
import os
from pathlib import Path
import platform
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_scene import build, position

import bpy

parser=argparse.ArgumentParser()
parser.add_argument("--work",type=Path,required=True,help="Scratch directory outside the repository")
parser.add_argument("--python",required=True,help="Python executable with Pillow")
parser.add_argument("--count",type=int,default=190)
parser.add_argument("--samples",type=int,default=48)
parser.add_argument("--preview",action="store_true")
args=parser.parse_args(sys.argv[sys.argv.index("--")+1:])
root=Path(__file__).resolve().parents[1]/"assets"
work=args.work.resolve()
if work.is_relative_to(root.parents[1]):
    parser.error("Use an external scratch directory")
work.mkdir(parents=True,exist_ok=True)
start=time.perf_counter()
objects=build()
scene=objects[0]
scene.render.engine="CYCLES"
scene.cycles.device="CPU"
scene.cycles.samples=args.samples
scene.cycles.use_adaptive_sampling=True
scene.cycles.adaptive_threshold=.15
scene.cycles.adaptive_min_samples=2
scene.cycles.max_bounces=3
scene.cycles.diffuse_bounces=1
scene.cycles.glossy_bounces=2
scene.cycles.volume_bounces=1
scene.cycles.use_denoising=True
scene.cycles.denoiser="OPENIMAGEDENOISE"
scene.render.use_persistent_data=True
scene.render.resolution_x=1280
scene.render.resolution_y=720
scene.render.resolution_percentage=100
scene.render.image_settings.file_format="PNG"
scene.render.image_settings.color_mode="RGB"
scene.render.image_settings.compression=5
print("HOST",platform.system(),platform.release(),os.cpu_count(),flush=True)
encode="""from PIL import Image
import sys
im=Image.open(sys.argv[1])
im.save(sys.argv[2],quality=74)
im.resize((640,360),Image.Resampling.LANCZOS).save(sys.argv[3],quality=74)
"""
frames=[round(i*(args.count-1)/11) for i in range(12)] if args.preview else range(args.count)
for index in frames:
    stamp=time.perf_counter()
    name=f"{index+1:04d}"
    png=work/(name+".png")
    paths=[root/folder/(name+".webp") for folder in ("seq","seq-m")]
    if not args.preview and all(p.exists() for p in paths):
        continue
    if not png.exists():
        position(objects,6*index/(args.count-1))
        scene.render.filepath=str(png)
        bpy.ops.render.render(write_still=True)
    if not args.preview:
        for p in paths:
            p.parent.mkdir(exist_ok=True)
        subprocess.run([args.python,"-c",encode,str(png),*map(str,paths)],check=True)
    print("FRAME",name,"seconds",round(time.perf_counter()-stamp,2),flush=True)
elapsed=time.perf_counter()-start
print("TOTAL",elapsed,"AVG",elapsed/len(frames),"PROJECTED",args.count*elapsed/len(frames),flush=True)
