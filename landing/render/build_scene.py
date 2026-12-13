"""Procedural Cycles set. Metres, +Y down the aisle, no imported assets."""
import math
import bpy
from mathutils import Vector


def material(name, tint, metal=0., rough=.35, glow=0.):
    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    shader = mat.node_tree.nodes.get("Principled BSDF")
    shader.inputs["Base Color"].default_value = (*tint, 1)
    shader.inputs["Metallic"].default_value = metal
    shader.inputs["Roughness"].default_value = rough
    if glow:
        shader.inputs["Emission Color"].default_value = (*tint, 1)
        shader.inputs["Emission Strength"].default_value = glow
    return mat


def attach(name, data, point):
    obj = bpy.data.objects.new(name, data)
    bpy.context.collection.objects.link(obj)
    obj.location = point
    return obj


def box(name, center, size, mat, bevel=0.):
    key = (size, mat.name)
    if key not in meshes:
        a,b,c = (s/2 for s in size)
        mesh = bpy.data.meshes.new(name)
        mesh.from_pydata([(x,y,z) for z in (-c,c) for y in (-b,b) for x in (-a,a)], [],
                          [(0,2,3,1),(4,5,7,6),(0,1,5,4),(1,3,7,5),(3,2,6,7),(2,0,4,6)])
        mesh.materials.append(mat)
        meshes[key] = mesh
    obj = attach(name, meshes[key], center)
    if bevel:
        mod = obj.modifiers.new("Edge", "BEVEL")
        mod.width, mod.segments = bevel, 2
    return obj


def strand(points, mat, radius):
    cable = bpy.data.curves.new("Fibre", "CURVE")
    cable.dimensions = "3D"
    cable.bevel_depth = radius
    cable.bevel_resolution = 1
    spline = cable.splines.new("POLY")
    spline.points.add(len(points)-1)
    for pt, xyz in zip(spline.points, points):
        pt.co = (*xyz,1)
    cable.materials.append(mat)
    attach("Fibre", cable, (0,0,0))


def area(point, color, width, length, power, direction=(0,0,-1)):
    lamp = bpy.data.lights.new("Softbox","AREA")
    lamp.shape = "RECTANGLE"
    lamp.size, lamp.size_y, lamp.energy, lamp.color = width,length,power,color
    obj = attach("Light",lamp,point)
    obj.rotation_euler = Vector(direction).to_track_quat("-Z","Y").to_euler()


def fibre(t, side):
    return (.78*side+.05*math.sin(2*t), t, .14+.06*math.cos(1.4*t))


def build():
    global meshes
    meshes = {}
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    scene.world = bpy.data.worlds.new("Ambient")
    scene.world.color = (.014,.022,.035)
    scene.view_settings.view_transform = "AgX"
    iron = material("Powder coat",(.021,.031,.044),.65,.31)
    inset = material("Shadow",(.004,.007,.011),.22,.48)
    satin = material("Anodised trim",(.11,.15,.19),.84,.28)
    floor = material("Raised floor",(.04,.063,.08),.46,.235)
    glass = material("Smoked glass",(.014,.031,.045),.58,.11)
    glass.node_tree.nodes["Principled BSDF"].inputs["Coat Weight"].default_value=.8
    grille = material("Perforated steel",(.05,.07,.1),.55,.4)
    nodes, connect = grille.node_tree.nodes, grille.node_tree.links.new
    holes = nodes.new("ShaderNodeTexVoronoi")
    holes.inputs["Scale"].default_value = 110
    holes.inputs["Randomness"].default_value = 0
    connect(nodes.new("ShaderNodeTexCoord").outputs["Object"], holes.inputs[0])
    ramp = nodes.new("ShaderNodeValToRGB")
    ramp.color_ramp.elements[0].position = .45
    ramp.color_ramp.elements[0].color = (.002,.004,.006,1)
    ramp.color_ramp.elements[1].position = .54
    ramp.color_ramp.elements[1].color = (.072,.094,.12,1)
    connect(holes.outputs["Distance"],ramp.inputs[0])
    connect(ramp.outputs[0], nodes["Principled BSDF"].inputs["Base Color"])
    aqua = material("Link",(.08,.85,.73),glow=3.)
    gold = material("Activity",(1.,.36,.054),glow=4.)
    white = material("Strip",(.58,.8,1.),glow=4.)
    light = material("Pilot",(.28,1.,.9),glow=12.)
    muted = material("Phosphor",(.09,.52,.5),glow=.64)
    box("Ceiling",(0,6,3.52),(8,24,.1),iron)
    box("Subfloor",(0,6,-.08),(8,24,.08),inset)
    for j in range(-5,19):
        for i in (-1,0,1):
            box("Tile",(i,j,-.028),(.994,.994,.056),floor,.004)
    for side in (-1,1):
        for j in range(16):
            y = j*.9
            fortified = side==1 and j in (4,10)
            trim = gold if fortified else aqua
            box("Cabinet",(side*1.94,y,1.25),(1.05,.88,2.5),iron,.024)
            box("Door",(side*1.4,y,1.29),(.04,.79,2.28),glass if j%4==1 else grille,.012)
            box("Handle",(side*1.352,y+.31,1.26),(.057,.026,.35),satin,.007)
            box("Rail",(side*1.37,y-.32,1.29),(.03,.07,2.24),inset)
            for k in range(12):
                z=.32+k*.17
                box("Blade",(side*1.374,y,z),(.012,.69,.014),satin if fortified else inset)
                for x in range(1+(k+j)%3):
                    box("Indicator",(side*1.35,y-.32+x*.029,z+.038),
                        (.009,.013,.01),trim if (k+2*j+x)%4 else muted)
            box("Latch",(side*1.36,y,2.36),(.035,.55,.06),satin)
            if fortified:
                for z in (.29,2.21):
                    box("Reinforced rail",(side*1.35,y,z),(.08,.82,.07),satin,.008)
                    box("Status",(side*1.3,y,z),(.01,.47,.008),gold)
            for k in range(3):
                box("Tray ribs",(side*.88,y+k*.3,2.85),(.63,.036,.058),iron)
            box("Baseboard",(side*1.41,y,.063),(.07,.85,.016),muted)
        for x in (.58,1.19):
            box("Cable tray",(side*x,6.75,2.92),(.045,14.5,.16),satin)
        for x in range(8):
            strand([(side*(.65+.06*x),j,2.94+.018*math.sin(j+x)) for j in range(-1,16)],iron,.026)
        for i in range(5):
            strand([(x+side*i*.016,y,z+i*.008) for x,y,z in
                    (fibre(j/10,side) for j in range(-22,148))],muted if i else aqua,.003)
    for j in range(8):
        y=1.8*j
        box("Fixture",(0,y,3.39),(.54,1.59,.18),inset)
        box("Diffuser",(0,y,3.29),(.28,1.38,.015),white)
        area((0,y,3.23),(.56,.76,1.),.42,1.55,115)
    for y in (3.6,9.0):
        area((.92,y,2.49),(1,.46,.2),.09,1.2,42,(.3,0,-1))
    box("Back wall",(0,14.58,1.65),(7,.25,3.4),iron)
    for j in (-1,0,1):
        box("Monitor",(j*.89,14.4,1.54),(.87,.09,1.15),inset,.02)
        for i in range(12):
            w=.12+((i*7+j)%11)*.052
            box("Ledger bar",(j*.89-.35+w/2,14.34,1.08+i*.082),(w,.007,.019),gold if i==6 else muted)
    mist=bpy.data.materials.new("Haze")
    mist.use_nodes=True
    vol=mist.node_tree.nodes.new("ShaderNodeVolumeScatter")
    vol.inputs["Density"].default_value=.006
    vol.inputs["Anisotropy"].default_value=.28
    out=mist.node_tree.nodes["Material Output"]
    mist.node_tree.links.remove(out.inputs["Surface"].links[0])
    mist.node_tree.links.new(vol.outputs[0],out.inputs["Volume"])
    box("Haze",(0,5,1.6),(6,23,4),mist)
    packet=box("Signal",(0,0,0),(.022,.17,.024),light,.009)
    cam=attach("Dolly",bpy.data.cameras.new("Lens"),(0,0,0))
    scene.camera=cam
    cam.data.dof.use_dof=True
    cam.data.dof.aperture_fstop=2.4
    return scene,cam,packet,aqua


def position(objects,t):
    scene,cam,packet,led=objects
    keys=[(-.45,-1.9,.78,.25,2.,1.15,30,3.7),
          (.15,1.,.57,.12,5.,1.14,26,3.2),
          (-.55,3.7,1.25,.37,6.6,1.33,30,2.6),
          (-.28,6.55,1.14,1.,9.,1.2,32,2.8),
          (-.72,8.46,1.25,1.38,9.36,1.28,27,2.15),
          (.08,11.65,1.55,.04,14.42,1.55,30,2.75),
          (-.18,.9,1.28,0.,8.,1.45,21,5.)]
    i=min(5,int(t))
    u=t-i
    a,b,c,d=[keys[max(0,min(6,k))] for k in range(i-1,i+3)]
    v=[q+.5*u*((r-p)+u*((2*p-5*q+4*r-s)+u*(3*q-3*r+s-p))) for p,q,r,s in zip(a,b,c,d)]
    cam.location=v[:3]
    cam.rotation_euler=(Vector(v[3:6])-cam.location).to_track_quat("-Z","Y").to_euler()
    cam.data.lens,cam.data.dof.focus_distance=v[6:]
    packet.location=fibre(1+t*2.53,1)
    led.node_tree.nodes["Principled BSDF"].inputs["Emission Strength"].default_value=3+.6*math.sin(6*t)
