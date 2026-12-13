// One local renderer. The page drives the camera and asks for frames only on change.
import {
  AdditiveBlending, Fog, HalfFloatType, ShaderMaterial, Vector2, WebGLRenderTarget, AmbientLight, BoxGeometry, BufferGeometry, Color, DirectionalLight, EdgesGeometry,
  CatmullRomCurve3, DynamicDrawUsage, InstancedMesh, Matrix4, PlaneGeometry, Group, Line, LineBasicMaterial, LineSegments, Mesh,
  MeshBasicMaterial, MeshStandardMaterial, PerspectiveCamera,
  Raycaster, Scene, Vector3, WebGLRenderer
} from 'three';

import {EffectComposer} from 'three/addons/postprocessing/EffectComposer.js';
import {RenderPass} from 'three/addons/postprocessing/RenderPass.js';
import {ShaderPass} from 'three/addons/postprocessing/ShaderPass.js';
import {UnrealBloomPass} from 'three/addons/postprocessing/UnrealBloomPass.js';
import {OutputPass} from 'three/addons/postprocessing/OutputPass.js';

// Surface grid follows local coordinates. Grazing faces pick up the brightest edge.
function hologram() {
  return new ShaderMaterial({
    uniforms:{selected:{value:0}},
    vertexShader:`
      varying vec3 local, normalV, eye;
      void main(){
        local=position;
        vec4 view=modelViewMatrix*vec4(position,1.);
        normalV=normalMatrix*normal;
        eye=-view.xyz;
        gl_Position=projectionMatrix*view;
      }`,
    fragmentShader:`
      uniform float selected;
      varying vec3 local, normalV, eye;
      void main(){
        vec3 n=normalize(normalV);
        float rim=pow(1.-abs(dot(n,normalize(eye))),2.);
        vec2 lattice=abs(n.y)>.7?local.xz:vec2(local.x+local.z,local.y*.13);
        vec2 coord=lattice*vec2(18.,12.);
        vec2 lines=abs(fract(coord-.5)-.5)/max(fwidth(coord),vec2(.001));
        float grid=1.-smoothstep(.0,.85,min(lines.x,lines.y));
        vec3 tint=mix(vec3(.04,.72,.64),vec3(1.,.61,.2),selected);
        gl_FragColor=vec4(vec3(.005,.022,.038)+tint*(.04+rim*.48+grid*.21+selected*.13),1.);
        #include <colorspace_fragment>
      }`
  });
}

function pulse(color) {
  return new ShaderMaterial({
    transparent:true,depthWrite:false,blending:AdditiveBlending,
    uniforms:{tint:{value:new Color(color)},phase:{value:0}},
    vertexShader:`
      uniform float phase;
      varying vec2 disc;
      varying float power;
      void main(){
        disc=uv*2.-1.;
        vec4 center=modelViewMatrix*instanceMatrix*vec4(0.,0.,0.,1.);
        power=.65+.35*sin(phase*8.+float(gl_InstanceID)*.8);
        center.xy+=position.xy*(.9+power);
        gl_Position=projectionMatrix*center;
      }`,
    fragmentShader:`
      uniform vec3 tint;
      varying vec2 disc;
      varying float power;
      void main(){
        float mask=max(0.,1.-dot(disc,disc))*0.82;
        gl_FragColor=vec4(tint*1.45,mask*mask*power);
        #include <colorspace_fragment>
      }`
  });
}

// Limit the post chain to a square target. Bloom's bright pass downsamples by two.
function effects(renderer, scene, camera) {
  const composer = new EffectComposer(renderer,new WebGLRenderTarget(1,1,{type:HalfFloatType}));
  const bloom = new UnrealBloomPass(new Vector2(1,1),.38,.36,.58);
  const finish = new ShaderPass({
    uniforms:{tDiffuse:{value:null},velocity:{value:0},phase:{value:0}},
    vertexShader:`
      varying vec2 coord;
      void main(){coord=uv;gl_Position=projectionMatrix*modelViewMatrix*vec4(position,1.);}`,
    fragmentShader:`
      uniform sampler2D tDiffuse;
      uniform float velocity,phase;
      varying vec2 coord;
      void main(){
        float v=clamp(velocity,-1.,1.);
        vec2 uv=coord;
        uv.x+=.003*v*sin(uv.y*16.+phase);
        vec3 c=texture2D(tDiffuse,uv).rgb;
        float peak=max(max(c.r,c.g),c.b);
        float edge=max(abs(coord.x-.5),abs(coord.y-.5));
        float fade=1.-smoothstep(.40,.5,edge);
        float coverage=smoothstep(.0001,.016,peak)*fade;
        c*=fade;
        float grain=fract(52.982*fract(dot(gl_FragCoord.xy,vec2(.06711,.00584))+phase));
        c+=(grain-.5)*(.001+.004*abs(v))*coverage;
        gl_FragColor=vec4(max(vec3(0.),c),coverage);
      }`
  });
  const passes=[new RenderPass(scene,camera),bloom,finish,new OutputPass()];
  passes.forEach(pass=>composer.addPass(pass));
  return {
    resize:size=>composer.setSize(size,size),
    draw(state,quality){
      bloom.enabled=quality===0;
      finish.uniforms.velocity.value=state.velocity;
      finish.uniforms.phase.value=state.progress*3;
      composer.render();
    },
    dispose(){passes.forEach(pass=>pass.dispose());composer.dispose();}
  };
}

const mint = 0x78f5d2, brass = 0xffce85, steel = 0x295964, dark = 0x102837;
const clamp = n => Math.max(0, Math.min(n, 1));
const smooth = n => clamp(n) ** 2 * (3 - 2 * clamp(n));

window.createStory = (canvas, focusLayer) => {
  const low = navigator.hardwareConcurrency <= 4;
  const mobile = innerWidth < 850;
  const context = canvas.getContext('webgl2', {alpha: true, antialias: !low});
  if (!context) return null;
  const renderer = new WebGLRenderer({canvas, context, alpha: true});
  const scene = new Scene();
  const camera = new PerspectiveCamera(42, 1, .1, 80);
  const rail = new CatmullRomCurve3([
    [0,1,12.6],[3,1.6,12.5],[-1,2,12],[-3,3,12],[0,1.6,12.5],
    [3,2.4,12],[-.6,2,12.8],[1.6,1.6,13],[-1.5,2,12],
    [1.8,1.4,13],[0,1,12.2],[2,.8,13],[0,1,13.8]
  ].map(v=>new Vector3(...v)));
  scene.fog = new Fog(0x0a1420, 12, 26);
  const post = context.getExtension("EXT_color_buffer_float") ? effects(renderer, scene, camera) : null;
  const sun = new DirectionalLight(0xc9ffff, 2.6);
  sun.position.set(4, 8, 6);
  scene.add(sun, new AmbientLight(0xd2eeff, 1.2));
  const cube = new BoxGeometry(), outline = new EdgesGeometry(cube);
  const materials = new Map();
  function material(type, color) {
    const key = type.name + color;
    if (!materials.has(key)) materials.set(key, new type({color}));
    return materials.get(key);
  }
  function place(root, item, x=0, y=0, z=0) {
    root.add(item);
    item.position.set(x, y, z);
    return item;
  }
  function box(root, x, y, z, w, h, d, color=dark, edge=steel) {
    const item = place(root, new Mesh(cube, material(edge ? MeshStandardMaterial : MeshBasicMaterial, color)), x,y,z);
    item.scale.set(w,h,d);
    if (edge) item.add(new LineSegments(outline, material(LineBasicMaterial, edge)));
    return item;
  }
  function wire(root, coords, color=steel) {
    const geometry = new BufferGeometry().setFromPoints(coords.map(v => new Vector3(...v)));
    return place(root, new Line(geometry, material(LineBasicMaterial, color)));
  }
  function tray(root, y, width=4.4, depth=3, edge=steel) {
    const group = place(root, new Group(),0,y);
    group.userData.body = box(group,0,0,0,width,.42,depth,dark,edge);
    box(group,0,-.26,0,width-.26,.1,depth-.26,0x071923,null);
    for(let i=0;i<6;i++) box(group,-width/2+.28+i*.15,0,depth/2+.01,.065,.17,.025,i<2?mint:steel,null);
    box(group,width/2-.55,0,depth/2+.01,.66,.08,.025,brass,null);
    for(let i=0;i<4;i++) {
      const x = i*.18-width*.38;
      wire(group,[[x,.22,depth*.46],[x,.22,.45],[x+.45,.22,0],[width*.32,.22,0]],steel);
    }
    return group;
  }
  const groups = Array.from({length:7},()=>place(scene,new Group()));
  const [terminal, lanes, stack, route, personas, ledger, end] = groups;

  // Terminal bezel with a drawn cat insignia and a stream entering from the left.
  tray(terminal,-1.65,5.5,3.5);
  const screen = place(terminal,new Group(),0,.35,-.48);
  screen.rotation.x = -.14;
  box(screen,0,0,0,5.4,3.4,.42,dark,mint);
  box(screen,0,0,.23,5.02,3.02,.08,0x06151e,steel);
  for(let i=0;i<3;i++) box(screen,-2.2+i*.2,1.26,.28,.1,.1,.02,i===0?brass:mint,null);
  wire(screen,[[-2.5,1,.29],[2.5,1,.29]]);
  const cat = [[-1,.78],[-.45,.42],[.45,.42],[1,.78],[1.07,-.27],[.84,-.72],[.36,-.94],[-.36,-.94],[-.84,-.72],[-1.07,-.27],[-1,.78]];
  wire(screen,cat.map(([x,y])=>[x,y,.29]),mint);
  for(const side of [-1,1]) {
    wire(screen,[[side*.64,-.08,.3],[side*.34,-.21,.3]],brass);
    for(const y of [-.4,-.58]) wire(screen,[[side*.55,y,.3],[side*1.62,y-.1,.3]],mint);
  }
  wire(screen,[[-.12,-.39,.3],[0,-.5,.3],[.12,-.39,.3]],mint);
  for(let i=0;i<4;i++) box(terminal,.18,-1.4,.1+i*.28,3.6,.04,.15,steel,null);

  // Deterministic packet field, shared across the opening and budget views.
  function cloud(root, count, color) {
    const field = place(root,new InstancedMesh(new PlaneGeometry(.055,.055),
      pulse(color),count));
    field.instanceMatrix.setUsage(DynamicDrawUsage);
    field.frustumCulled=false;
    return field;
  }
  const count = low || mobile ? 280 : 1100;
  const stream = cloud(terminal,count,mint);
  const regular = cloud(lanes,count*.9,mint), upgraded = cloud(lanes,count*.1,brass);
  const pose = new Matrix4();
  function packets(field, t, branch) {
    field.material.uniforms.phase.value=t;
    for(let i=0;i<field.count;i++) {
      const u=(i*.61803399+t)%1, a=i*2.4, r=(.1+(i%19)/19)*.42;
      if(!branch) pose.makeTranslation( -4.5+u*4, Math.sin(a+u*5)*r*(2-u)-.95, 3-u*2+Math.cos(a)*r);
      else pose.makeTranslation(-3.8+u*6,branch*smooth((u-.32)*2.4)+Math.sin(a)*r*.65,Math.cos(a)*r);
      field.setMatrixAt(i,pose);
    }
    field.instanceMatrix.needsUpdate=true;
  }
  for(const side of [-1,1]) {
    const group=tray(lanes,side*1.55,1.8,1.8,side>0?brass:mint);
    group.position.x=2.75;
    if(side>0) tray(group,.6,1.6,1.6,brass);
  }

  const layers = Array.from({length:4},(_,i)=>tray(stack,(1.5-i)*1.25,4.6,3.2));
  layers.forEach(l=>{l.userData.body.material=hologram();});
  const pick = new Raycaster();
  const targets = layers.map(l=>l.userData.body);
  for(const x of [-1.9,1.9]) wire(stack,[[x,-2,-1.25],[x,2,-1.25]],mint);

  const path = [[-2.6,1.7,0],[0,0,0],[2.6,-1.7,0]];
  path.forEach(([x,y],i)=>{
    const g=tray(route,y,2.1,1.6,i===1?brass:mint);
    g.position.x=x;
    return g;
  });
  wire(route,path,mint);
  wire(route,[path[0],[-2.6,-1.7,0],path[2]],brass);
  const packet=box(route,0,0,0,.29,.29,.29,brass,null);

  const base=tray(personas,-.85,5,3.5,mint);
  const enhanced=tray(personas,.65,4.7,3.3,brass);
  for(let i=0;i<5;i++) box(enhanced,-1.5+i*.75,.48,0,.48,.55,1.4,steel,brass);
  const rows=Array.from({length:5},(_,i)=>{
    const row=place(ledger,new Group(),0,(2-i)*.88);
    box(row,0,0,0,5.4,.66,.2,dark,steel);
    box(row,-2.28,0,.11,.22,.22,.02,mint,null);
    for(let j=0;j<6;j++) box(row,-1.7+j*.26,0,.11,.13,.12,.02,steel,null);
    box(row,1.67,0,.11,1.3,.09,.02,brass,null);
    return row;
  });
  for(let i=0;i<3;i++) {
    const ring=wire(end,Array.from({length:97},(_,j)=>{
      const a=j*Math.PI/48;
      return [3*Math.cos(a),1.35*Math.sin(a),0];
    }),i===1?brass:mint);
    ring.rotation.z=i*Math.PI/3;
  }
  box(end,0,0,0,1.1,1.1,1.1,dark,mint).rotation.set(.5,.5,.2);

  let viewport, visible=true, frame=0, disposed=false;
  const state={progress:0, velocity:0, x:0, y:0, layer:0, tier:0, intro:0, still:false};
  // Sample only consecutive rendered frames. Idle time must not look like GPU load.
  const tiers = ['HIGH','MEDIUM','LOW','STATIC'];
  let quality = post ? 0 : 2;
  let monitor = 0, lastDraw = 0;
  let previous = null, changed = -Infinity, phase = 0;
  const intervals = [];
  function applyQuality() {
    canvas.dataset.quality = tiers[quality];
    const factor = quality >= 2 ? .5 : 1;
    for(const field of [stream, regular, upgraded]) {
      field.count = Math.floor(field.instanceMatrix.count * factor);
    }
  }
  applyQuality();
  function sample(now) {
    const elapsed = previous === null ? 0 : now-previous;
    previous = now;
    if(elapsed <= 0 || elapsed>250 || quality===3) return;
    phase = (phase + Math.min(50,elapsed)*.00013)%1;
    intervals.push(elapsed);
    if(intervals.length > 60) intervals.shift();
    if(intervals.length < 60 || now-changed < 3000) return;
    const sorted = intervals.slice().sort((a,b)=>a-b);
    const median = (sorted[29]+sorted[30])/2;
    if(median > 22) {
      quality++;
      invalidate();
      changed=now;
      intervals.length=0;
      applyQuality();
    }
  }
  // Sample display cadence during motion, not time between on-demand draws.
  function measure(now) {
    monitor=0;
    if(disposed || document.hidden || !visible || state.still || quality===3 || now-lastDraw>100) {
      previous=null;
      return;
    }
    sample(now);
    monitor=requestAnimationFrame(measure);
  }
  function resize() {
    const w=innerWidth,h=innerHeight, small=w<850;
    renderer.setPixelRatio(Math.min(devicePixelRatio,low || small ? 1 : 1.5));
    renderer.setSize(w,h,false);
    const size=Math.min(small ? w : w*.52, small ? h*.39 : h*.88);
    viewport={x:(small?w*.5:w*.741)-size/2,y:(small?h*.245:h*.49)-size/2,size};
    post?.resize(Math.min(small ? 360 : 600, Math.round(size*renderer.getPixelRatio())));
    renderer.setViewport(viewport.x,viewport.y,size,size);
    renderer.setScissor(viewport.x,viewport.y,size,size);
    renderer.setScissorTest(true);
    invalidate();
  }
  function draw(now) {
    frame=0;
    if(disposed || document.hidden || !visible) return;
    lastDraw=now;
    if (!state.still && !monitor && quality<3) measure(now);
    const staticView=state.still || quality===3;
    const p=staticView?Math.round(state.progress):state.progress;
    const drift=staticView?0:phase;
    groups.forEach((g,i)=>{
      const gap=p-i;
      const scale=1-smooth((Math.abs(gap)-.16)/.69);
      g.visible=scale>.001;
      if(!g.visible)return;
      g.scale.setScalar(scale);
      g.position.y=gap*4;
      g.rotation.y=.46+gap*.55;
      g.rotation.x=.29+state.y*.09;
    });
    rail.getPoint(clamp(p/6),camera.position);
    camera.position.x-=state.x*1.3;
    camera.lookAt(0,0,0);
    if(terminal.visible)packets(stream,p*.7+state.intro+drift,0);
    if(lanes.visible) {
      packets(regular,p*1.4+drift,-1.55);
      packets(upgraded,p*1.4+drift,1.55);
    }
    if(stack.visible) layers.forEach((l,i)=>{
      l.position.z=state.layer === i ? .48 : 0;
      l.userData.body.material.uniforms.selected.value=Number(state.layer===i);
      l.userData.body.children[0].material=material(LineBasicMaterial,state.layer===i?brass:steel);
    });
    const travel=staticView?1:clamp((p-2.57)/.76);
    packet.position.set(-2.6+5.2*travel,1.7-3.4*travel,.94);
    base.position.y=-.25-state.tier*.6;
    enhanced.scale.setScalar(.36+state.tier*.64);
    enhanced.position.y=.45+state.tier*.5;
    enhanced.position.x=1.9*(1-state.tier);
    if(ledger.visible)rows.forEach((row,i)=>{ row.position.x=4*(1-smooth((p-4.42-i*.055)*3)); });
    if(post && quality<2 && !staticView) post.draw(state,quality);
    else renderer.render(scene,camera);
    if(!staticView && (terminal.visible || lanes.visible)) invalidate();
    else if(staticView) previous=null;
  }
  function invalidate() {
    if(!frame && !disposed && !document.hidden && visible) frame=requestAnimationFrame(draw);
  }
  function hover(e) {
    if(Math.abs(state.progress-2)>.35 || e.pointerType!=='mouse')return;
    const {x,y,size}=viewport;
    pick.setFromCamera({x:(e.clientX-x)*2/size-1,y:(innerHeight-e.clientY-y)*2/size-1},camera);
    const hit=pick.intersectObjects(targets,false)[0];
    if(hit)focusLayer(targets.indexOf(hit.object));
  }
  function visibility() {
    if(document.hidden || !visible){cancelAnimationFrame(frame);cancelAnimationFrame(monitor);frame=monitor=0;previous=null;}
    else invalidate();
  }
  const observer=new IntersectionObserver(entries=>{
    visible=entries[0].isIntersecting;
    visibility();
  });
  observer.observe(canvas);
  document.addEventListener('visibilitychange',visibility);
  window.addEventListener('resize',resize);
  window.addEventListener('pointermove',hover);
  resize();
  return {
    update(values){
      if(quality===3) {
        if('progress' in values && Math.round(values.progress)===Math.round(state.progress))return;
        if('x' in values || 'intro' in values)return;
      }
      Object.assign(state,values);
      invalidate();
    },
    dispose(){
      disposed=true;
      cancelAnimationFrame(frame);
      cancelAnimationFrame(monitor);
      observer.disconnect();
      document.removeEventListener('visibilitychange',visibility);
      window.removeEventListener('resize',resize);
      window.removeEventListener('pointermove',hover);
      const resources=new Set(materials.values());
      scene.traverse(o=>{if(o.isInstancedMesh)o.dispose();if(o.geometry)resources.add(o.geometry);if(o.material)resources.add(o.material);});
      resources.forEach(r=>r.dispose());
      post?.dispose();
      renderer.dispose();
    }
  };
};
