// Interactive inserts against the Cycles hall. Static shots stay on the film canvas.
import {
  AdditiveBlending, BufferAttribute, BufferGeometry, CanvasTexture, CapsuleGeometry, MeshBasicMaterial,
  OctahedronGeometry, Points, PointsMaterial, RepeatWrapping, SphereGeometry, SRGBColorSpace, TubeGeometry, ACESFilmicToneMapping, AmbientLight, BoxGeometry, CatmullRomCurve3, CustomBlending, OneFactor, ZeroFactor, SrcAlphaFactor, CylinderGeometry,
  DirectionalLight, Group, InstancedMesh, Matrix4, Mesh,
  MeshPhysicalMaterial, MeshStandardMaterial, PCFShadowMap, PerspectiveCamera,
  PlaneGeometry, PMREMGenerator, Raycaster, Scene, Vector2, Vector3, WebGLRenderer
} from 'three';
import {RoomEnvironment} from 'three/addons/environments/RoomEnvironment.js';
import {RoundedBoxGeometry} from 'three/addons/geometries/RoundedBoxGeometry.js';
import {EffectComposer} from 'three/addons/postprocessing/EffectComposer.js';
import {RenderPass} from 'three/addons/postprocessing/RenderPass.js';
import {GTAOPass} from 'three/addons/postprocessing/GTAOPass.js';
import {BokehPass} from 'three/addons/postprocessing/BokehPass.js';
import {UnrealBloomPass} from 'three/addons/postprocessing/UnrealBloomPass.js';
import {OutputPass} from 'three/addons/postprocessing/OutputPass.js';

// Row lighting sits below the bloom threshold. Only the emissive pilot lamps exceed it.
function effects(renderer, scene, camera) {
  const composer = new EffectComposer(renderer);
  composer.setPixelRatio(1);
  const occlusion = new GTAOPass(scene,camera,512,512);
  occlusion.blendIntensity=.24;
  // Zero blur on hero hardware while keeping the post-chain structure intact.
  const focus = new BokehPass(scene,camera,{focus:9.45,aperture:0,maxblur:0});
  const bloom = new UnrealBloomPass(new Vector2(512,512),.052,.08,1.85);
  // Three's BokehShader forces every pixel opaque. Keep the input silhouette
  // and let bloom add light without writing a full-screen alpha channel.
  const lens=focus.materialBokeh;
  lens.fragmentShader=lens.fragmentShader.replace(
    'gl_FragColor.a = 1.0;', 'gl_FragColor.a = texture2D(tColor, vUv).a;'
  );
  Object.assign(bloom.blendMaterial,{
    blending:CustomBlending,blendSrc:SrcAlphaFactor,blendDst:OneFactor,
    blendSrcAlpha:ZeroFactor,blendDstAlpha:OneFactor
  });
  const passes=[new RenderPass(scene,camera),occlusion,focus,bloom,new OutputPass()];
  passes.forEach(pass=>composer.addPass(pass));
  return {
    resize:size=>{
      composer.setSize(size,size);
      // Half-res soft AO & bloom cut GPU time ~4× while RenderPass/OutputPass stay full sharp native res.
      const half=Math.max(256,Math.round(size*.5));
      occlusion.setSize(half,half);
      bloom.resolution.set(half,half);
    },
    draw(quality){
      occlusion.enabled=focus.enabled=bloom.enabled=quality===0;
      composer.render();
    },
    dispose(){
      passes.forEach(pass=>pass.dispose());
      occlusion.gtaoMaterial?.dispose();
      occlusion.blendMaterial?.dispose();
      composer.dispose();
    }
  };
}

window.createStory = (canvas, focusLayer, medianMs, focusUnit, showBlade) => {
  const low = navigator.hardwareConcurrency<=4 || medianMs>22;
  const context = canvas.getContext("webgl2",{alpha:true,antialias:!low});
  if (!context) return null;
  const renderer=new WebGLRenderer({canvas,context,alpha:true});
  renderer.toneMapping=ACESFilmicToneMapping;
  renderer.toneMappingExposure=1.1;
  renderer.shadowMap.enabled=!low;
  renderer.shadowMap.type=PCFShadowMap;
  const maxAniso=Math.min(8,renderer.capabilities.getMaxAnisotropy());
  const scene=new Scene();
  // Leave the original server aisle visible between and around the meshes.
  renderer.setClearColor(0x000000,0);
  const camera=new PerspectiveCamera(38,1,.2,40);
  const rail = new CatmullRomCurve3([
    new Vector3(-3,2.7,9),new Vector3(2.5,2,9.4),new Vector3(4,1.4,8.5)
  ]);
  const studio = new RoomEnvironment();
  const generator = new PMREMGenerator(renderer);
  const environment = generator.fromScene(studio,.045);
  scene.environment=environment.texture;
  scene.environmentIntensity=.78;
  studio.dispose();
  generator.dispose();
  const key=new DirectionalLight(0xc5e5ff,3.5);
  key.position.set(-4,7,4);
  key.castShadow=true;
  key.shadow.mapSize.set(1024,1024);
  key.shadow.normalBias=.012;
  key.shadow.radius=3;
  const rim=new DirectionalLight(0xffb575,3.5);
  rim.position.set(4,3,-1);
  const fill=new DirectionalLight(0x5cddff,1.8);
  fill.position.set(5,1,4);
  scene.add(key,rim,fill,new AmbientLight(0xd4edff,.36));

  // Shared procedural brushed-anodized aluminum grain keeps metallic highlights authentic at zero FPS cost.
  const brushCanvas=document.createElement("canvas");
  brushCanvas.width=256;
  brushCanvas.height=256;
  const bctx=brushCanvas.getContext("2d");
  bctx.fillStyle="#808080";
  bctx.fillRect(0,0,256,256);
  for(let y=0;y<256;y++){
    const v=116+Math.floor(((Math.sin(y*12.9898)*43758.5453)%1+1)%1*24);
    bctx.fillStyle=`rgb(${v},${v},${v})`;
    bctx.fillRect(0,y,256,1);
  }
  const brushMap=new CanvasTexture(brushCanvas);
  brushMap.wrapS=brushMap.wrapT=RepeatWrapping;
  brushMap.repeat.set(2,2);
  brushMap.anisotropy=maxAniso;

  const graphite = new MeshPhysicalMaterial({color:0x2b4156,metalness:.76,roughness:.28,clearcoat:.24,bumpMap:brushMap,bumpScale:.008});
  const satin = new MeshPhysicalMaterial({color:0x76869b,metalness:.9,roughness:.22,clearcoat:.34,bumpMap:brushMap,bumpScale:.005});
  // Crystal-clear dark smoked obsidian glass removes milky blue haze over drive bays.
  const glass = new MeshPhysicalMaterial({color:0x07131e,metalness:.18,roughness:.03,
    transmission:0,ior:1.5,clearcoat:1,clearcoatRoughness:.03,transparent:true,opacity:.16,depthWrite:false});
  const dark = new MeshStandardMaterial({color:0x02060b,roughness:.72});
  const steel = new MeshStandardMaterial({color:0x1f3142,metalness:.68,roughness:.28});
  function led(color){
    return new MeshStandardMaterial({color,emissive:color,emissiveIntensity:2.65});
  }
  const amber=led(0xe8893d), teal=led(0x40c4ad);
  const square = new BoxGeometry();
  const shapes = new Map();
  function part(parent,shape,mat,x,y,z) {
    const mesh=new Mesh(shape,mat);
    parent.add(mesh);
    mesh.position.set(x,y,z);
    return mesh;
  }
  function block(parent,mat,x,y,z,w,h,d,round=false){
    const id=[w,h,d].join("/");
    if(round && !shapes.has(id))shapes.set(id,new RoundedBoxGeometry(w,h,d,2,.035));
    const mesh=part(parent,round?shapes.get(id):square,mat,x,y,z);
    if(!round)mesh.scale.set(w,h,d);
    mesh.castShadow=mesh.receiveShadow=round;
    return mesh;
  }
  function repeat(parent,shape,mat,count,position){
    const batch=new InstancedMesh(shape,mat,count);
    const matrix=new Matrix4();
    for(let i=0;i<count;i++)batch.setMatrixAt(i,matrix.makeTranslation(...position(i)));
    parent.add(batch);
    return batch;
  }
  // The vents only show their front faces, even at the ends of the rail.
  const slots=new PlaneGeometry(.047,.025);
  const diode=new BoxGeometry(.025,.038,.02);
  // A single shared perforated faceplate keeps small ventilation details off the geometry budget.
  const grille=document.createElement("canvas");
  grille.width=1024;
  grille.height=192;
  const pen=grille.getContext("2d");
  const metal=pen.createLinearGradient(0,0,0,192);
  metal.addColorStop(0,"#7d9ab3");
  metal.addColorStop(.2,"#41586b");
  metal.addColorStop(1,"#1d3143");
  pen.fillStyle=metal;
  pen.fillRect(0,0,1024,192);
  for(let i=0;i<8;i++){
    for(let j=0;j<43;j++){
      const cx=22+j*23+(i%2)*11, cy=16+23*i;
      pen.strokeStyle="rgba(166,198,224,.34)";
      pen.lineWidth=1.4;
      pen.beginPath();
      pen.arc(cx,cy,8.6,Math.PI*.15,Math.PI*.85);
      pen.stroke();
      pen.fillStyle="#040b12";
      pen.beginPath();
      pen.arc(cx,cy,8,0,Math.PI*2);
      pen.fill();
    }
  }
  const ventMap=new CanvasTexture(grille);
  ventMap.colorSpace=SRGBColorSpace;
  ventMap.anisotropy=maxAniso;
  const ventFinish=new MeshBasicMaterial({map:ventMap,toneMapped:false});
  const grillePlane=new PlaneGeometry(1,1);
  function vent(parent,x,y,z,w,h){
    const cover=part(parent,grillePlane,ventFinish,x,y,z);
    cover.scale.set(w,h,1);
  }
  // Procedural side cooling louvers & top dual-fan exhaust pods add 3D realism when orbiting.
  const louvreC=document.createElement("canvas");
  louvreC.width=256; louvreC.height=256;
  const lctx=louvreC.getContext("2d");
  lctx.fillStyle="#152736";
  lctx.fillRect(0,0,256,256);
  for(let y=10;y<248;y+=14){
    const lg=lctx.createLinearGradient(0,y,0,y+10);
    lg.addColorStop(0,"#071019");
    lg.addColorStop(.55,"#253d51");
    lg.addColorStop(1,"#49657b");
    lctx.fillStyle=lg;
    lctx.fillRect(14,y,228,9);
  }
  const louvreMap=new CanvasTexture(louvreC);
  louvreMap.colorSpace=SRGBColorSpace;
  louvreMap.anisotropy=maxAniso;
  const louvreMat=new MeshStandardMaterial({map:louvreMap,metalness:.55,roughness:.42});
  const fanC=document.createElement("canvas");
  fanC.width=256; fanC.height=128;
  const fctx=fanC.getContext("2d");
  fctx.fillStyle="#0b1722";
  fctx.fillRect(0,0,256,128);
  for(const cx of [64,192]){
    const rg=fctx.createRadialGradient(cx,64,8,cx,64,52);
    rg.addColorStop(0,"#1c3244");
    rg.addColorStop(.78,"#040a10");
    rg.addColorStop(1,"#3a5469");
    fctx.fillStyle=rg;
    fctx.beginPath(); fctx.arc(cx,64,52,0,Math.PI*2); fctx.fill();
    fctx.strokeStyle="#4d687d"; fctx.lineWidth=2.5;
    for(const r of [24,38,50]){
      fctx.beginPath(); fctx.arc(cx,64,r,0,Math.PI*2); fctx.stroke();
    }
    fctx.beginPath(); fctx.moveTo(cx-52,64); fctx.lineTo(cx+52,64);
    fctx.moveTo(cx,12); fctx.lineTo(cx,116); fctx.stroke();
  }
  const fanMap=new CanvasTexture(fanC);
  fanMap.colorSpace=SRGBColorSpace;
  fanMap.anisotropy=maxAniso;
  const fanMat=new MeshBasicMaterial({map:fanMap,toneMapped:false});
  const glowC=document.createElement("canvas");
  glowC.width=glowC.height=64;
  const gctx=glowC.getContext("2d");
  const gg=gctx.createRadialGradient(32,32,2,32,32,30);
  gg.addColorStop(0,"rgba(255,255,255,.95)");
  gg.addColorStop(.35,"rgba(255,214,158,.45)");
  gg.addColorStop(1,"rgba(0,0,0,0)");
  gctx.fillStyle=gg; gctx.fillRect(0,0,64,64);
  const glowTex=new CanvasTexture(glowC);
  const fanRotors=[];
  function addFanPod(parent,y,w,d,z=0){
    block(parent,graphite,0,y+.025,z,w,.05,d,true);
    const grilleTop=part(parent,grillePlane,fanMat,0,y+.053,z);
    grilleTop.scale.set(w-.12,d-.12,1);
    grilleTop.rotation.x=-Math.PI/2;
    for(const fx of [-w*.24,w*.24]){
      const rotor=new Group();
      rotor.position.set(fx,y+.055,z);
      parent.add(rotor);
      for(let b=0;b<3;b++){
        const blade=part(rotor,square,steel,0,0,0);
        blade.scale.set(Math.min(.32,d*.48),.008,.045);
        blade.rotation.y=b*Math.PI/3;
      }
      fanRotors.push(rotor);
    }
  }
  function addSideLouvers(parent,w,h,d,z=0){
    for(const sx of [-1,1]){
      block(parent,steel,sx*(w/2+.003),0,z,.012,h*.75,d*.72);
      const lv=part(parent,grillePlane,louvreMat,sx*(w/2+.011),0,z);
      lv.scale.set(d*.67,h*.7,1);
      lv.rotation.y=sx*Math.PI/2;
    }
  }
  function addFeet(parent,w,h,d,z=0){
    for(const fx of [-1,1]){
      for(const fz of [-1,1]){
        part(parent,new CylinderGeometry(.085,.095,.075,14),steel,fx*(w/2-.22),-h/2-.036,z+fz*(d/2-.24));
      }
    }
  }
  function addStandoffs(parent,yTop,plaqueY,z,span){
    const len=Math.max(.08,plaqueY-yTop);
    for(const sx of [-1,1]){
      part(parent,new CylinderGeometry(.018,.018,len,8),satin,sx*span,yTop+len/2,z);
    }
  }
  const layers=new Group(), pair=new Group();
  scene.add(layers,pair);
  const picks=[], trims=[], layerRows=[];
  const layerTopRib=new BoxGeometry(3.45,.018,.085);
  const railPostMat=new MeshStandardMaterial({color:0x4f6c82,metalness:.78,roughness:.28,transparent:true,opacity:.55});
  // Exploded CAD guide rods visually unify the 4 stacked appliances into one assembly.
  for(const px of [-2.08,2.08]){
    const post=part(layers,new CylinderGeometry(.016,.016,4.55,10),railPostMat,px,0,-.82);
    post.castShadow=false;
    for(const py of [-2.28,2.28])part(layers,new CylinderGeometry(.05,.05,.035,12),satin,px,py,-.82);
  }
  // Vertical fiber data-bus spine links all 4 layers behind the rack stack.
  part(layers,new CylinderGeometry(.024,.024,3.8,8),dark,0,0,-.92);
  const busPulseMat=new MeshBasicMaterial({color:0x74f2dc,transparent:true,opacity:.85,depthWrite:false});
  const busPulse=part(layers,new SphereGeometry(.075,10,8),busPulseMat,0,0,-.89);
  // Exploded rack appliances. Each face has a bank of sockets, vents, top heatsink ribs and a status rail.
  for(let i=0;i<4;i++){
    const row=new Group();
    row.position.y=(1.5-i)*1.15;
    layers.add(row);
    layerRows.push(row);
    picks.push(block(row,graphite,0,0,0,4.1,.6,1.8,true));
    block(row,satin,0,.294,0,3.99,.025,1.73);
    // Subtle dark brushed heatsink channels break up flat top faces from elevated angles.
    repeat(row,layerTopRib,dark,7,k=>[0,.309,-.66+k*.22]);
    block(row,dark,0,0,.31,3.8,.39,1.24);
    vent(row,-.49,0,.943,2.7,.33);
    // Recessed hot-swap NVMe drive sleds with brushed pull-tabs and micro latches.
    repeat(row,new BoxGeometry(.074,.18,.012),dark,4,k=>[.97+.1*k,0,.944]);
    repeat(row,new BoxGeometry(.058,.14,.018),satin,4,k=>[.97+.1*k,.008,.951]);
    repeat(row,new BoxGeometry(.044,.016,.022),steel,4,k=>[.97+.1*k,-.065,.956]);
    block(row,teal,-1.85,0,.95,.025,.3,.012);
    repeat(row,diode,teal,5,k=>[1.42+k*.074,.07,.95]);
    trims.push(block(row,teal,1.58,-.08,.94,.34,.025,.03));
    for(const x of [-1.97,1.97]){
      block(row,satin,x,0,.96,.075,.46,.15,true);
      // Corner fastener studs reinforce the rack anatomy silhouette.
      for(const dy of [-.18,.18])part(row,new CylinderGeometry(.016,.016,.016,8),steel,x,dy,1.038).rotation.x=Math.PI/2;
    }
  }
  // Cabinet skins, cooling architecture, and hinged security doors on BOTH T1 and T2.
  const cabinets=[], pairRings=[], pairRails=[], pairGlowLeds=[], doorPivots=[], decoyStrips=[];
  for(const side of [-1,1]){
    const cabinet=new Group();
    pair.add(cabinet);
    cabinets.push(cabinet);
    const accent=side>0?amber:teal;
    block(cabinet,graphite,0,0,0,1.83,4.5,1.68,true);
    addSideLouvers(cabinet,1.83,4.5,1.68,0);
    addFanPod(cabinet,2.25,1.34,.96,-.1);
    addFeet(cabinet,1.83,4.5,1.68,0);
    block(cabinet,dark,0,0,.85,1.68,4.25,.05);
    repeat(cabinet,new BoxGeometry(1.54,.18,.09),graphite,18,i=>[0,1.91-i*.224,.9]);
    repeat(cabinet,new PlaneGeometry(1.12,.135),ventFinish,18,i=>[0,1.91-i*.224,.955]);
    const rails=[];
    for(const edge of [-1,1])rails.push(block(cabinet,accent,edge*.866,0,.89,.014,4.16,.02));
    pairRails.push(rails);
    // Vertical rack-unit side ears frame the drive bays like enterprise chassis.
    for(const edge of [-1,1])block(cabinet,satin,edge*.82,0,.92,.028,4.24,.045);
    // Crisp under-cabinet and top accent rails anchor both personas cleanly in space.
    block(cabinet,accent,0,-2.23,.48,1.54,.018,.032);
    block(cabinet,accent,0,2.235,.48,1.54,.016,.026);
    repeat(cabinet,diode,accent,18,i=>[-.68,1.91-i*.224,.96]);
    // Animated subtle LED wave bars aligned dead-center on drive bays (zero instance rebuilds).
    const pulseBarMat=new MeshBasicMaterial({color:side>0?0xffc47e:0x6cf5dc,transparent:true,opacity:.65,depthWrite:false});
    for(const [p,rowIdx] of [2,8,15].entries()){
      const bar=part(cabinet,square,pulseBarMat,.64,1.91-rowIdx*.224,.958);
      bar.scale.set(.09,.028,.012);
      pairGlowLeds.push({bar,mat:pulseBarMat,side:side>0?1:0,phase:p*2.1});
    }
    // Subtle internal edge indicator lights revealed when either door swings open.
    const edgeMat=new MeshBasicMaterial({color:side>0?0xffbe73:0x6cf5dc,transparent:true,opacity:.08,depthWrite:false});
    const edgeStrip=part(cabinet,square,edgeMat,.74,0,.972);
    edgeStrip.scale.set(.05,3.72,.008);
    decoyStrips.push(edgeStrip);
    // Left-hinged smoked obsidian security door on BOTH T1 Lite and T2 Hardened.
    const pivot=new Group();
    pivot.position.set(-.84,0,1.015);
    cabinet.add(pivot);
    doorPivots.push(pivot);
    for(const hy of [-1.42,1.42]){
      part(cabinet,new CylinderGeometry(.032,.032,.14,10),satin,-.84,hy,1.015);
    }
    block(pivot,glass,.84,0,0,1.62,4.14,.024);
    for(const sx of [.03,1.65])block(pivot,satin,sx,0,.008,.045,4.18,.048,true);
    for(const y of [-1.92,1.92])block(pivot,satin,.84,y,.022,1.7,.08,.07,true);
    block(pivot,accent,.84,1.915,.062,.86,.018,.01);
    block(pivot,accent,.84,-1.915,.062,.58,.016,.01);
    block(pivot,satin,1.54,0,.072,.048,.68,.09,true);
    const haloMat=new MeshBasicMaterial({color:side>0?0xffb56b:0x5cecd4,transparent:true,opacity:.24,depthWrite:false});
    const halo=part(pair,new CylinderGeometry(1.18,1.18,.01,56,1,true),haloMat,0,-2.46,0);
    halo.castShadow=false;
    pairRings.push({mesh:halo,mat:haloMat});
  }
  // Each insert shares the rack camera, lights and finish.
  const compact=innerWidth<850;
  const cheaper=new MeshStandardMaterial({color:0x07131e,transparent:true,opacity:.12,roughness:.08,depthWrite:false});
  const panes=[];
  function pane(group,x,y,z,w,h,d,bevel=false){
    const panel=block(group,cheaper,x,y,z,w,h,d,bevel);
    panes.push(panel);
    return panel;
  }
  function insert(){
    const group=new Group();
    scene.add(group);
    return group;
  }
  function cable(group,points,core=teal){
    const curve=new CatmullRomCurve3(points.map(v=>new Vector3(...v)));
    const segments=compact?12:32;
    part(group,new TubeGeometry(curve,segments,.048,5,false),dark,0,0,0);
    part(group,new TubeGeometry(curve,segments,.012,4,false),core,0,.038,.022);
    return curve;
  }
  const bead=new SphereGeometry(.058,12,10);
  const _octKeep=OctahedronGeometry;
  void _octKeep;
  const axis=new Vector3(0,1,0), point=new Vector3(), tangent=new Vector3();
  function messenger(group,mat,size=1){
    const head=part(group,new CapsuleGeometry(.072,.11,2,6),mat,0,0,0);
    head.scale.setScalar(size);
    return (curve,t)=>{
      head.visible=Boolean(curve);
      if(!curve)return;
      curve.getPointAt(t,head.position);
      head.quaternion.setFromUnitVectors(axis,curve.getTangentAt(t,tangent));
    };
  }

  const arrival=insert();
  const baseFinish=new MeshStandardMaterial({color:0x102737,metalness:.32,roughness:.57});
  const platform=part(arrival,new CylinderGeometry(2.19,2.22,.12,72),baseFinish,.13,-1.62,0);
  platform.receiveShadow=true;
  part(arrival,new CylinderGeometry(2.18,2.18,.014,72),teal,.13,-1.69,0);
  part(arrival,new CylinderGeometry(2.16,2.13,.085,72),steel,.13,-1.74,0);
  for(const x of [-1.1,1.6])block(arrival,dark,x,-1.53,0,.29,.09,1.25);
  block(arrival,graphite,.25,-1.12,0,3.5,.78,1.8,true);
  block(arrival,dark,.25,-1.12,.91,3.32,.63,.04);
  pane(arrival,.25,-1.12,.978,3.31,.6,.025);
  block(arrival,dark,-.25,-1.12,.999,2.17,.46,.002);
  vent(arrival,-.23,-1.12,1.018,2.08,.405);
  for(const side of [-1.41,1.91]){
    block(arrival,satin,side,-1.12,.99,.085,.59,.1,true);
    for(const vertical of [-.2,.2])block(arrival,dark,side,-1.12+vertical,1.046,.042,.042,.012);
  }
  block(arrival,teal,.25,-.825,1.01,3.16,.016,.008);
  block(arrival,satin,1.31,-1.12,1.004,.87,.43,.014);
  repeat(arrival,new BoxGeometry(.1,.16,.04),dark,6,i=>[.99+i*.127,-1.09,1.028]);
  repeat(arrival,new BoxGeometry(.07,.023,.01),teal,6,i=>[.99+i*.127,-1.253,1.028]);
  block(arrival,dark,-1.17,-1.12,1.035,.22,.22,.052);
  block(arrival,satin,-1.17,-1.12,1.076,.15,.145,.055);
  const lamps=repeat(arrival,new BoxGeometry(.072,.045,.04),teal,6,i=>[.99+i*.127,-1.09,1.052]);
  block(arrival,satin,0,-.679,0,1.48,.115,.72,true);
  block(arrival,graphite,0,-.6,0,1.28,.05,.6,true);
  // Set the monitor neck cleanly behind and below the lower bezel (zero screen overlap).
  block(arrival,satin,0,-.39,-.14,.35,.48,.18,true);
  block(arrival,steel,0,-.38,-.14,.26,.5,.19);
  block(arrival,satin,0,.84,-.03,4.27,1.86,.2,true);
  block(arrival,dark,0,.84,.065,4.24,1.82,.09,true);
  block(arrival,teal,1.88,-.003,.118,.11,.014,.012);
  block(arrival,satin,0,-.006,.118,.32,.019,.012);
  const terminal="$ ssh -tt -p 2222 root@127.0.0.1";
  const panel=document.createElement("canvas");
  panel.width=2048;
  panel.height=800;
  const ink=panel.getContext("2d"), display=new CanvasTexture(panel);
  ink.scale(2,2);
  display.colorSpace=SRGBColorSpace;
  display.anisotropy=maxAniso;
  part(arrival,new PlaneGeometry(4.04,1.56),new MeshBasicMaterial({map:display,toneMapped:false}),0,.84,.121);
  arrival.rotation.y=-.12;
  let written="";
  function typeLine(still){
    const message=still ? terminal : terminal.slice(0,2+document.getElementById("command").textContent.length);
    const line=message+(still || message===terminal || Math.floor(performance.now()/400)%2 ? "" : "|");
    if(line===written)return;
    written=line;
    // Paint the illustration only when the prompt changes. No per-frame texture uploads.
    const paint=ink.createLinearGradient(0,0,970,400);
    paint.addColorStop(0,"#0d2534");
    paint.addColorStop(.52,"#06121d");
    paint.addColorStop(1,"#091c2d");
    ink.fillStyle=paint;
    ink.fillRect(0,0,1024,400);
    ink.fillStyle="#142d3d";
    ink.fillRect(0,0,1024,72);
    ink.fillStyle="rgba(110,238,214,.22)";
    ink.fillRect(0,72,1024,2);
    for(const [i,hue] of ["#ffb27c","#e8d590","#62efd4"].entries()){
      ink.fillStyle=hue;
      ink.beginPath();
      ink.arc(40+i*32,36,9,0,Math.PI*2);
      ink.fill();
    }
    ink.fillStyle="#e1f8ff";
    ink.font="600 26px monospace";
    ink.fillText("SSH  /  LAB TERMINAL",348,45);
    ink.fillStyle="rgba(99,235,208,.14)";
    ink.fillRect(838,20,148,32);
    ink.fillStyle="#63ebd0";
    ink.font="600 18px monospace";
    ink.fillText("LAB · PORT 2222",849,42);
    ink.fillStyle="#7cf7df";
    ink.font="bold 44px monospace";
    ink.fillText(line,42,202,944);
    ink.fillStyle="#244350";
    ink.fillRect(42,282,940,2);
    ink.font="600 24px monospace";
    ink.fillStyle="#b8dbe2";
    ink.fillText("CLIENT",42,349);
    ink.fillText("SENSOR",882,349);
    const trackX=162, trackW=696, ratio=message.length/terminal.length;
    ink.fillStyle="#274b58";
    ink.fillRect(trackX,338,trackW,4);
    const barGrad=ink.createLinearGradient(trackX,0,trackX+trackW,0);
    barGrad.addColorStop(0,"#44c7b4");
    barGrad.addColorStop(1,"#96ffea");
    ink.fillStyle=barGrad;
    ink.fillRect(trackX,338,trackW*ratio,4);
    ink.fillStyle="#96ffea";
    ink.beginPath();
    ink.arc(trackX+trackW*ratio,340,7,0,Math.PI*2);
    ink.fill();
    display.needsUpdate=true;
  }
  // Fiber ingress coupler seated solidly inside the circular pedestal top (no overhang).
  block(arrival,graphite,-1.60,-1.47,.56,.26,.18,.26,true);
  block(arrival,teal,-1.60,-1.375,.56,.14,.025,.14);
  part(arrival,new CylinderGeometry(.056,.056,.08,12),satin,-1.60,-1.47,.70).rotation.x=Math.PI/2;
  const ingress=cable(arrival,[[-1.60,-1.47,.70],[-1.52,-1.52,1.00],[-1.28,-1.52,1.24],[-1.17,-1.12,1.08]]);
  const travel=messenger(arrival,teal,.78);
  const tail=repeat(arrival,bead,new MeshBasicMaterial({color:0x66e8d2,blending:AdditiveBlending,
    transparent:true,opacity:.22,depthWrite:false}),10,()=>[0,0,0]);
  tail.frustumCulled=false;
  const pose=new Matrix4();
  function visit(t,still){
    typeLine(still);
    travel(ingress,t);
    lamps.count=Math.round(6*Math.max(0,(t-.72)*4));
    for(let i=0;i<tail.count;i++){
      const size=(1-i/tail.count)*.44;
      ingress.getPointAt(Math.max(0,t-.024*(i+1)),point);
      tail.setMatrixAt(i,pose.makeScale(size,size,size).setPosition(point));
    }
    tail.instanceMatrix.needsUpdate=true;
  }
  // Detailed shallow cabinet skins for the budget insert with louvers, fan pods, and leveling feet.
  function cabinetFace(parent,x,y,z,w,h,rich,rows){
    const unit=insertUnit(parent,x,y,z);
    block(unit,graphite,0,0,0,w,h,.72,true);
    addSideLouvers(unit,w,h,.72,0);
    addFanPod(unit,h/2,w*.76,.48,-.04);
    addFeet(unit,w,h,.72,0);
    block(unit,dark,0,0,.365,w-.1,h-.14,.025);
    const pitch=(h-.22)/rows;
    repeat(unit,new BoxGeometry(w-.19,pitch*.73,.078),steel,rows,
      i=>[0,(rows-1-2*i)*pitch/2,.399]);
    repeat(unit,new PlaneGeometry(w*.55,pitch*.52),ventFinish,rows,
      i=>[-w*.045,(rows-1-2*i)*pitch/2,.442]);
    block(unit,rich?amber:teal,-w*.43,0,.465,.018,h-.2,.017);
    repeat(unit,diode,rich?amber:teal,rows,i=>[w*.34,(rows-1-2*i)*pitch/2,.47]);
    // Grounded cable port socket + strain-relief boot on the lower faceplate so fiber lines seat physically.
    block(unit,satin,0,-h/2+.22,.43,.24,.18,.12,true);
    part(unit,new CylinderGeometry(.068,.068,.09,14),rich?amber:teal,0,-h/2+.22,.485).rotation.x=Math.PI/2;
    part(unit,new CylinderGeometry(.052,.064,.09,12),dark,0,-h/2+.22,.545).rotation.x=Math.PI/2;
    // Recessed bezel corner mounting screws anchor the perforated rack fascia.
    for(const sx of [-w/2+.08,w/2-.08]){
      for(const sy of [-h/2+.12,h/2-.12]){
        part(unit,new CylinderGeometry(.016,.016,.016,8),steel,sx,sy,.386).rotation.x=Math.PI/2;
      }
    }
    if(rich){
      pane(unit,0,0,.485,w-.13,h-.19,.022);
      block(unit,amber,0,h/2-.06,.51,w*.71,.027,.03);
      for(const side of [-1,1])block(unit,satin,side*(w-.08)/2,0,.46,.075,h-.08,.08);
    }
    return unit;
  }
  function insertUnit(parent,x,y,z){
    const unit=new Group();
    unit.position.set(x,y,z);
    parent.add(unit);
    return unit;
  }
  const budget=insert();
  const budgetBase=cabinetFace(budget,-.98,.38,-.42,1.51,3.12,false,10);
  const upgrade=cabinetFace(budget,.98,.38,-.42,1.51,3.12,true,10);
  const budgetCabinets=[budgetBase,upgrade];
  const budgetPortMats=[0,1].map(i=>new MeshBasicMaterial({color:i?0xffc47e:0x6cf5dc,transparent:true,opacity:.2,depthWrite:false}));
  const budgetRings=budgetCabinets.map((cab,i)=>{
    const r=part(cab,new CylinderGeometry(.11,.11,.02,20,1,true),budgetPortMats[i],0,-1.34,.525);
    r.rotation.x=Math.PI/2;
    return r;
  });
  const budgetGlowBars=budgetCabinets.map((cab,i)=>block(cab,budgetPortMats[i],0,1.56,.36,1.38,.024,.024));
  const bank=repeat(upgrade,new BoxGeometry(.048,.058,.04),amber,5,i=>[-.45+i*.135,1.29,.54]);
  // Machined policy splitter manifold lifted cleanly above the caption bar (no cut-off riser).
  const manifold=new Group();
  budget.add(manifold);
  block(manifold,graphite,0,-1.36,.22,1.58,.38,.36,true);
  block(manifold,dark,0,-1.36,.405,1.34,.22,.02);
  // Pedestal collar + grounded circular base flange keep the incoming riser anchored cleanly.
  block(manifold,steel,0,-1.6,.22,1.1,.11,.38,true);
  part(manifold,new CylinderGeometry(.24,.28,.06,24),graphite,0,-1.96,.22);
  part(manifold,new CylinderGeometry(.16,.18,.025,20),satin,0,-1.92,.22);
  for(const side of [-1,1]){
    block(manifold,satin,side*.82,-1.36,.22,.08,.44,.38,true);
    for(const dy of [-.13,.13])part(manifold,new CylinderGeometry(.018,.018,.018,8),steel,side*.82,-1.36+dy,.416).rotation.x=Math.PI/2;
  }
  // 10-pip physical metering strip (9 teal + 1 amber) synced 1-to-1 with real dispatched packets.
  const meterMats=[];
  for(let k=0;k<10;k++){
    const isTenth=k===9;
    const mat=new MeshBasicMaterial({color:isTenth?0xffbe73:0x5cecd4,transparent:true,opacity:.2,depthWrite:false});
    meterMats.push(mat);
    const bar=part(manifold,square,mat,-.5175+k*.115,-1.36,.42);
    bar.scale.set(.075,.12,.014);
  }
  // Bottom ingress ferrule + left/right symmetric exit ferrules.
  const portGeo=new CylinderGeometry(.082,.082,.12,14);
  part(manifold,portGeo,satin,0,-1.66,.22);
  for(const [sx,col] of [[-1,teal],[1,amber]]){
    const outPort=part(manifold,portGeo,col,sx*.86,-1.34,.22);
    outPort.rotation.z=Math.PI/2;
  }
  const gateRingMat=new MeshBasicMaterial({color:0xffb86a,transparent:true,opacity:.24,depthWrite:false});
  const gateRing=part(manifold,new CylinderGeometry(.14,.14,.016,24,1,true),gateRingMat,0,-1.66,.22);
  // Dynamic OLED status readout on the manifold (repaints only when the text actually changes).
  const gateC=document.createElement("canvas");
  gateC.width=1024; gateC.height=160;
  const gateCtx=gateC.getContext("2d");
  const gateDisplayTex=new CanvasTexture(gateC);
  gateDisplayTex.colorSpace=SRGBColorSpace;
  gateDisplayTex.anisotropy=maxAniso;
  let lastGateText="";
  function paintGate(text,color){
    if(text===lastGateText)return;
    lastGateText=text;
    gateCtx.fillStyle="#05111b";
    gateCtx.fillRect(0,0,1024,160);
    gateCtx.strokeStyle="rgba(165,220,242,.28)";
    gateCtx.lineWidth=6;
    gateCtx.strokeRect(4,4,1016,152);
    gateCtx.fillStyle=color;
    gateCtx.textBaseline="middle";
    gateCtx.textAlign="center";
    gateCtx.font="600 66px system-ui, -apple-system, 'Segoe UI', Arial, sans-serif";
    gateCtx.fillText(text,512,84,960);
    gateDisplayTex.needsUpdate=true;
  }
  block(manifold,graphite,0,-1.05,.32,1.38,.23,.06,true);
  part(manifold,new PlaneGeometry(1.28,.18),new MeshBasicMaterial({map:gateDisplayTex,toneMapped:false}),0,-1.05,.355);
  paintGate("POLICY · 10% GATE","#ffd299");
  // 3-stage optical architecture: grounded incoming riser + symmetric proper-bend-radius patch loops.
  const ingressCurve=cable(budget,[[0,-1.92,.22],[0,-1.78,.22],[0,-1.66,.22]],satin);
  const routes=[-1,1].map((side,i)=>cable(budget,[
    [side*.86,-1.34,.22],[side*1.26,-1.32,.20],[side*1.32,-1.12,.14],[side*.98,-.96,.07]],i?amber:teal));
  const population=compact?16:40;
  // Bright luminous beads & matching halos ensure teal (9/10) reads just as crisply as amber (1/10).
  const tealBeadMat=new MeshBasicMaterial({color:0x7effe6,toneMapped:false});
  const amberBeadMat=new MeshBasicMaterial({color:0xffd089,toneMapped:false});
  const cloud=repeat(budget,bead,tealBeadMat,population,()=>[0,0,0]);
  const premium=repeat(budget,bead,amberBeadMat,Math.ceil(population/10),()=>[0,0,0]);
  const incomingMat=new MeshBasicMaterial({color:0x9ff5eb,toneMapped:false});
  const incomingDot=part(budget,new SphereGeometry(.056,12,10),incomingMat,0,-1.84,.22);
  const haloGeo=new PlaneGeometry(.24,.24);
  const haloTealMat=new MeshBasicMaterial({map:glowTex,color:0x6cf5dc,blending:AdditiveBlending,transparent:true,opacity:.42,depthWrite:false});
  const haloAmberMat=new MeshBasicMaterial({map:glowTex,color:0xffc37d,blending:AdditiveBlending,transparent:true,opacity:.56,depthWrite:false});
  const cloudGlows=repeat(budget,haloGeo,haloTealMat,population,()=>[0,0,0]);
  const premiumGlows=repeat(budget,haloGeo,haloAmberMat,Math.ceil(population/10),()=>[0,0,0]);
  cloud.frustumCulled=premium.frustumCulled=cloudGlows.frustumCulled=premiumGlows.frustumCulled=false;
  const budgetFloorMat=new MeshBasicMaterial({transparent:true,depthWrite:false});
  let budgetHover=-1, budgetGateHover=false, budgetBurst=0, budgetSlotOffset=0, lastTickMs=0;
  let budgetAutoSlot=0, rackPulse=[0,0];
  function fireBudgetSlot(forceUpgrade=false){
    if(forceUpgrade){
      const cur=Math.floor(budgetAutoSlot+budgetSlotOffset)%10;
      budgetSlotOffset+=((9-cur)+10)%10||10;
    }else{
      budgetSlotOffset+=1;
    }
    budgetBurst=1;
    invalidate();
  }
  function stream(t,nowMs,dt=.016){
    if(nowMs){
      budgetAutoSlot+=dt*(.92+budgetBurst*1.4);
    }
    // Causal slot engine: 1 incoming dot -> 1 pip flash -> 1 matching packet out left (T1) or right (T2).
    const advance=nowMs?(budgetAutoSlot+budgetSlotOffset+population):(t*10+population);
    const idNow=Math.floor(advance);
    const slot=((idNow%10)+10)%10;
    const frac=advance-idNow;
    const inPhase=Math.min(1,frac/.55);
    ingressCurve.getPointAt(inPhase,point);
    incomingDot.position.copy(point);
    incomingDot.visible=frac<.68;
    incomingMat.color.setHex(slot===9?0xffcf87:0x8effeb);
    // Light metering pips left-to-right; active slot pulses bright.
    for(let k=0;k<10;k++){
      const isLit=k===slot;
      const isFilled=k<slot;
      meterMats[k].opacity=isLit?.98:(isFilled?.46:.14);
    }
    let hitT1=0, hitT2=0;
    cloud.count=premium.count=cloudGlows.count=premiumGlows.count=0;
    // Dispatch the current packet + recent trailing packets strictly matched to their launch id (9 T1 : 1 T2).
    for(let i=0;i<population;i++){
      const id=idNow-i;
      const lane=id%10===0?1:0;
      const age=advance-id;
      if(age<0 || age>2.4)continue;
      const progress=Math.min(1,age/2.4);
      const batch=lane?premium:cloud;
      const glows=lane?premiumGlows:cloudGlows;
      routes[lane].getPointAt(progress,point);
      point.y+=.03;
      const s=lane?.72:.52;
      batch.setMatrixAt(batch.count++,pose.makeScale(s,s,s).setPosition(point));
      const hs=(lane?1.08:.78)*(0.85+.25*Math.sin(progress*Math.PI));
      glows.setMatrixAt(glows.count++,pose.makeScale(hs,hs,hs).setPosition(point));
      if(progress>.78){
        if(lane)hitT2=Math.max(hitT2,(progress-.78)/.22);
        else hitT1=Math.max(hitT1,(progress-.78)/.22);
      }
    }
    const pulseDecay=Math.exp(-dt*5.2);
    rackPulse[0]=Math.max(rackPulse[0]*pulseDecay,hitT1);
    rackPulse[1]=Math.max(rackPulse[1]*pulseDecay,hitT2);
    bank.count=slot===9||hitT2>.05?5:Math.round(5*rackPulse[1]);
    gateRingMat.color.setHex(slot===9?0xffbe73:0x6cf5dc);
    gateRingMat.opacity=Math.min(.95,.22+(frac<.35?.45:0)+budgetBurst*.55);
    const gs=1+(slot===9?.16:0)+budgetBurst*.42;
    gateRing.scale.set(gs,1,gs);
    if(budgetHover===0)paintGate("T1 · 9 / 10 BASELINE · CLICK","#92ffdf");
    else if(budgetHover===1)paintGate("T2 · 1 / 10 UPGRADE · CLICK","#ffd299");
    else if(budgetGateHover)paintGate("CLICK TO STEP · 10% CAP","#ffd299");
    else if(slot===9)paintGate("SLOT 10/10 · → T2 UPGRADE","#ffd299");
    else paintGate("SLOT 0"+(slot+1)+"/10 · → T1 BASELINE","#92ffdf");
    cloud.instanceMatrix.needsUpdate=premium.instanceMatrix.needsUpdate=true;
    cloudGlows.instanceMatrix.needsUpdate=premiumGlows.instanceMatrix.needsUpdate=true;
  }
  // Stagger the appliances so both destinations remain visible across the camera rail.
  const decision=insert();
  const housing=new MeshStandardMaterial({color:0x182d40,metalness:.68,roughness:.39});
  const bolt=new CylinderGeometry(.024,.024,.015,10);
  const badges=[];
  function badge(parent,name,w,h,x,y,z,color){
    const label=document.createElement("canvas");
    label.width=1024;
    label.height=Math.round(1024*h/w);
    const ctx=label.getContext("2d");
    ctx.scale(1024/w,1024/w);
    ctx.fillStyle="#05111b";
    ctx.fillRect(0,0,w,h);
    ctx.strokeStyle="rgba(165,220,242,.26)";
    ctx.lineWidth=.012;
    ctx.strokeRect(.01,.01,w-.02,h-.02);
    ctx.translate(0,h/2);
    ctx.fillStyle=color;
    ctx.textBaseline="middle";
    ctx.font="600 "+(h*.52)+"px system-ui, -apple-system, 'Segoe UI', Arial, sans-serif";
    ctx.textAlign="center";
    ctx.fillText(name,w/2,0,w-.08);
    const map=new CanvasTexture(label);
    map.colorSpace=SRGBColorSpace;
    map.anisotropy=maxAniso;
    badges.push(map);
    part(parent,new PlaneGeometry(w,h),new MeshBasicMaterial({map,toneMapped:false}),x,y,z);
  }
  const mint="#92ffdf", gold="#ffd299";
  // Standoff-mounted hardware nameplates on the pair & budget cabinets + manifold readout badge.
  function plaque(parent,text,w,h,x,y,z,color){
    block(parent,graphite,x,y,z-.022,w+.08,h+.06,.04,true);
    badge(parent,text,w,h,x,y,z+.002,color);
  }
  plaque(cabinets[0],"T1 LITE",1.18,.26,0,2.62,.62,mint);
  addStandoffs(cabinets[0],2.25,2.47,.6,.38);
  plaque(cabinets[1],"T2 HARDENED",1.48,.26,0,2.62,.62,gold);
  addStandoffs(cabinets[1],2.25,2.47,.6,.48);
  plaque(budgetBase,"BASELINE · T1",1.32,.24,0,1.94,.24,mint);
  addStandoffs(budgetBase,1.56,1.81,.22,.42);
  plaque(upgrade,"UPGRADE · T2 · 10%",1.52,.24,0,1.94,.24,gold);
  addStandoffs(upgrade,1.56,1.81,.22,.48);
  // Dynamic OLED bezel is already mounted on manifold directly above the 10-pip metering strip.
  // Subtle pedestal corner screws on the arrival gateway faceplate for authentic rack craft.
  for(const sx of [-1.41,1.91]){
    for(const sy of [-1.32,-.92]){
      part(arrival,new CylinderGeometry(.016,.016,.014,8),steel,sx,sy,1.049).rotation.x=Math.PI/2;
    }
  }
  // Dual-ring turntable halo & soft contact shadow discs ground the inserts cleanly beneath feet.
  const ringMat=new MeshBasicMaterial({color:0x68ead4,transparent:true,opacity:.28,depthWrite:false});
  const baseRing=part(arrival,new CylinderGeometry(2.24,2.24,.008,72,1,true),ringMat,.13,-1.685,0);
  baseRing.castShadow=false;
  const shadowC=document.createElement("canvas");
  shadowC.width=shadowC.height=256;
  const sctx=shadowC.getContext("2d");
  const sg=sctx.createRadialGradient(128,128,18,128,128,124);
  sg.addColorStop(0,"rgba(4,12,22,.66)");
  sg.addColorStop(.55,"rgba(6,22,34,.24)");
  sg.addColorStop(1,"rgba(0,0,0,0)");
  sctx.fillStyle=sg;
  sctx.fillRect(0,0,256,256);
  const shadowMap=new CanvasTexture(shadowC);
  const shadowMat=new MeshBasicMaterial({map:shadowMap,transparent:true,depthWrite:false});
  const pairFloor=part(pair,new PlaneGeometry(7.2,3.4),shadowMat,0,-2.48,-.5);
  pairFloor.rotation.x=-Math.PI/2;
  budgetFloorMat.map=shadowMap;
  const budgetFloor=part(budget,new PlaneGeometry(6.4,3.4),budgetFloorMat,0,-2.34,0);
  budgetFloor.rotation.x=-Math.PI/2;
  for(const r of pairRings)r.mesh.position.y=-2.46;

  // Lightweight atmospheric dust motes add physical hall depth (hidden on decision chapter).
  const moteC=document.createElement("canvas");
  moteC.width=moteC.height=32;
  const mctx=moteC.getContext("2d");
  const mg=mctx.createRadialGradient(16,16,0,16,16,16);
  mg.addColorStop(0,"rgba(180,248,238,.9)");
  mg.addColorStop(.4,"rgba(110,210,215,.32)");
  mg.addColorStop(1,"rgba(0,0,0,0)");
  mctx.fillStyle=mg;
  mctx.fillRect(0,0,32,32);
  const moteTex=new CanvasTexture(moteC);
  const moteCount=low?20:42;
  const motePos=new Float32Array(moteCount*3);
  const moteSeed=new Float32Array(moteCount);
  for(let i=0;i<moteCount;i++){
    const r1=Math.abs(Math.sin(i*12.9898)*43758.5453)%1;
    const r2=Math.abs(Math.sin(i*78.233+1.3)*43758.5453)%1;
    const r3=Math.abs(Math.sin(i*39.425+2.7)*43758.5453)%1;
    motePos[i*3]=(r1-.5)*7.5;
    motePos[i*3+1]=(r2-.5)*5.2;
    motePos[i*3+2]=(r3-.5)*4.2-.8;
    moteSeed[i]=r1*6.283;
  }
  const moteGeo=new BufferGeometry();
  moteGeo.setAttribute("position",new BufferAttribute(motePos,3));
  const moteMat=new PointsMaterial({map:moteTex,color:0xa8f2e8,size:.095,transparent:true,opacity:.38,blending:AdditiveBlending,depthWrite:false});
  const motes=new Points(moteGeo,moteMat);
  scene.add(motes);
  // Each chassis has a recessed display, vented side panel and removable drive trays.
  function device(name,x,y,w,h,rows,light){
    const unit=insertUnit(decision,x,y,0);
    block(unit,housing.clone(),0,0,0,w,h,.84,true);
    block(unit,dark,0,0,.427,w-.08,h-.10,.032,true);
    block(unit,graphite,0,h/2-.018,0,w-.045,.045,.79,true);
    repeat(unit,new BoxGeometry(w*.66,.012,.034),dark,7,i=>[0,h/2+.006,-.245+i*.073]);
    for(const side of [-1,1]){
      const sx=side*(w/2-.042);
      block(unit,steel,sx,0,.448,.079,h-.055,.066,true);
      for(const dy of [-1,1])part(unit,bolt,satin,sx,dy*(h/2-.099),.487).rotation.x=Math.PI/2;
      repeat(unit,new BoxGeometry(.014,h*.55,.038),dark,8,i=>[side*w/2,0,-.28+i*.069]);
    }
    const titleH=rows>2 ? .4 : .34;
    badge(unit,name,w-.19,titleH,0,h/2-.109-titleH/2,.452,light===amber?gold:mint);
    const pitch=(h-titleH-.26)/rows;
    repeat(unit,new BoxGeometry(w-.22,pitch*.86,.064),steel,rows,i=>[0,.14-h/2+(i+.5)*pitch,.46]);
    repeat(unit,new PlaneGeometry(w-.43,pitch*.59),ventFinish,rows,i=>[-.047,.14-h/2+(i+.5)*pitch,.495]);
    repeat(unit,diode,light,rows,i=>[w/2-.194,.14-h/2+(i+.5)*pitch,.502]);
    unit.userData.strip=block(unit,light,0,h/2-.078,.47,w-.24,.024,.024);
    return unit;
  }
  const sensor=device("Sensor",-2.09,-.22,1.29,1,1,teal);
  const keeper=device("Gatekeeper",-.59,1.23,1.81,1.27,2,teal);
  const policy=device("Policy",.27,-.59,1.28,1.04,1,teal);
  const lite=device("T1",1.98,1.16,1.38,1.89,4,teal);
  const hardened=device("T2",1.98,-1.18,1.38,1.89,4,amber);
  const units=[sensor,keeper,policy,lite,hardened];
  const faces=units.map(unit=>unit.children[0]);
  // The signal and steel pipe share a centreline. End fittings sit on the chassis.
  const ferrule=new CylinderGeometry(.105,.105,.11,12);
  const band=new CylinderGeometry(.084,.084,.028,12);
  const pipeFinish=new MeshStandardMaterial({color:0x678399,metalness:.82,roughness:.24});
  function pipe(points,light){
    const curve=new CatmullRomCurve3(points.map(([x,y])=>new Vector3(x,y,.12)));
    const segments=compact?20:36;
    part(decision,new TubeGeometry(curve,segments,.062,10,false),pipeFinish,0,0,0);
    part(decision,new TubeGeometry(curve,segments,.009,5,false),light,0,0,.06);
    for(const end of [0,1]){
      curve.getPointAt(end,point);
      curve.getTangentAt(end,tangent);
      const collar=part(decision,ferrule,graphite,point.x,point.y,point.z);
      collar.quaternion.setFromUnitVectors(axis,tangent);
      point.addScaledVector(tangent,end?-.073:.073);
      part(decision,band,light,point.x,point.y,point.z).quaternion.copy(collar.quaternion);
    }
    // Offset the travelling light just above the metal skin.
    return new CatmullRomCurve3(curve.points.map(p=>new Vector3(p.x,p.y,p.z+.073)));
  }
  const feed=pipe([[-2.09,.28],[-2.09,.91],[-2.02,1.14],[-1.81,1.23],[-1.495,1.23]],teal);
  const trunk=pipe([[-.33,.595],[-.33,.39],[-.26,.26],[.07,.19],[.16,.09],[.16,-.07]],teal);
  const exits=[
    pipe([[.64,-.07],[.64,.91],[.71,1.09],[.91,1.16],[1.29,1.16]],teal),
    pipe([[.91,-.72],[1.05,-.72],[1.11,-.82],[1.15,-1.04],[1.29,-1.04]],amber)
  ];
  const bypass=pipe([[-2.09,-.72],[-2.09,-1.29],[-1.97,-1.52],[-1.67,-1.61],
    [-.32,-1.61],[-.08,-1.51],[0,-1.33],[0,-1.11]],amber);
  const route=messenger(decision,teal,.81), reroute=messenger(decision,amber,.81);
  const gauge=block(keeper,amber,0,-.555,.46,1,.022,.018);
  function decide(t){
    // Keep the fallback outcome lit when the replay reaches its final frame.
    const phase=Math.min(2,Math.floor(t*3));
    const step=Math.min(1,(t*3-phase)*1.15);
    const active=step<.14?0:step<.44 && phase!==2?1:step<.8?2:phase===1?4:3;
    const lit=state.unit===-1 ? active : state.unit;
    showBlade?.(lit);
    faces.forEach((mesh,i)=>{
      const selected=lit===i;
      mesh.material.emissive.setHex(selected?(i===4?0x662c09:0x09463f):0);
      units[i].position.z=selected ? .11 : 0;
      units[i].userData.strip.visible=selected;
    });
    const fill=Math.min(.1,t*.2);
    gauge.scale.x=fill*1.55;
    gauge.position.x=(fill-1)*.775;
    if(phase<2){
      reroute(null);
      if(step<.3)route(feed,step/.3);
      else if(step<.6)route(trunk,(step-.3)/.3);
      else route(exits[phase],(step-.6)/.4);
    }else{
      route(null);
      if(t===1)reroute(null);
      else if(step<.6)reroute(bypass,step/.6);
      else reroute(exits[0],(step-.6)/.4);
    }
  }
  const inserts=[arrival,budget,layers,decision,pair];
  // Count instanced geometry as rendered, including every copy.
  for(const group of inserts){
    if(!group || group===layers || group===pair)continue;
    group.userData.faces=0;
    group.traverse(({geometry:g,count=1})=>{
      if(g)group.userData.faces+=(g.index||g.attributes.position).count*count/3;
    });
  }
  const pick=new Raycaster();
  const post=!low && context.getExtension("EXT_color_buffer_float") ? effects(renderer,scene,camera) : null;
  const state={progress:2,layer:0,tier:0,unit:-1,still:false,enabled:false,x:0,y:0};
  let frame=0, disposed=false, visible=true, viewport;
  const tiers=["HIGH","MEDIUM","LOW","STATIC"];
  let quality=post?0:2;
  canvas.dataset.quality=tiers[quality];
  let previous=0,changed=-Infinity;
  const intervals=[];
  // Stop measuring when edits and scrolling are idle.
  let monitor=0, lastDraw=0;
  function measure(now){
    monitor=0;
    if(disposed || document.hidden || !visible || !state.enabled || state.still ||
        quality===3 || now-lastDraw>100){previous=0;return;}
    if(previous)intervals.push(now-previous);
    previous=now;
    monitor=requestAnimationFrame(measure);
    if(intervals.length>60)intervals.shift();
    if(intervals.length < 60 || now-changed < 3000)return;
    const sorted=intervals.slice().sort((a,b)=>a-b);
    const median=(sorted[29]+sorted[30])/2;
    if(median > 22){
      changed=now;
      intervals.length=0;
      canvas.dataset.quality=tiers[++quality];
      if(quality>=2)renderer.shadowMap.enabled=false;
      invalidate();
    }
  }
  let restPixels=0, motionPixels=0;
  function resize(){
    // Allocate pixels only for the visible insert, including on high-DPI phones.
    const w=innerWidth,h=innerHeight,small=w<850;
    const size=Math.round(Math.min(small?w:w*.51,small?h*.4:h*.86));
    const x=Math.round(w*(small ? .5 : .745)-size/2);
    const y=Math.round(h*(small ? .755 : .51)-size/2);
    viewport={x,y,size};
    Object.assign(canvas.style,{left:x+"px",top:y+"px",width:size+"px",height:size+"px"});
    const scale=Math.min(2,Math.max(low?1.15:1.5,devicePixelRatio));
    const pixels=Math.min(low?720:1024,Math.round(size*scale));
    restPixels=pixels;
    motionPixels=Math.min(pixels,Math.round(size),720);
    renderer.setSize(pixels,pixels,false);
    post?.resize(pixels);
    invalidate();
  }
  // When even LOW misses consecutive frames, keep a still per chapter.
  let stalls=0;
  function nowSlow(){
    const elapsed=performance.now()-lastDraw;
    stalls=elapsed>78 && elapsed<1100 ? stalls+1 : 0;
    return stalls>=3 || elapsed>220 && elapsed<1800;
  }
  // Keep the normal depth-tested material pass while moving. Finish just
  // one frame with occlusion and lens effects when the camera comes to rest.
  let settling=0, lastGroup=null, prevDraw=0, plateEl=null, plateRect=null, lastPlateX=-999, lastPlateY=-999;
  const dropPlateCache=()=>{plateRect=null;lastPlateX=lastPlateY=-999;};
  function finish(){
    settling=0;
    invalidate();
  }
  function draw(now){
    frame=0;
    if(disposed || !state.enabled || document.hidden || !visible)return;
    const dt=prevDraw?Math.min(.05,Math.max(.001,(now-prevDraw)*.001)):1/60;
    prevDraw=now;
    lastDraw=now;
    if(!monitor)measure(now);
    const fixed=state.still||quality===3;
    const damp=k=>1-Math.exp(-dt*k);
    // Allocate the smaller drawing buffer only when entering motion. Keep
    // the full-size postprocessing targets for a sharp frame once settled.
    const moving=Boolean(settling) && !fixed && motionPixels<restPixels;
    const pixels=moving ? motionPixels : restPixels;
    if(canvas.width!==pixels)renderer.setSize(pixels,pixels,false);
    const p=state.progress;
    const chapter=Math.round(p);
    const group=inserts[chapter];
    inserts.forEach(item=>{if(item)item.visible=item===group;});
    if(!group)return;
    if(group!==lastGroup){
      lastGroup=group;
      prevDraw=now;
      if(renderer.shadowMap.enabled)renderer.shadowMap.needsUpdate=true;
    }
    const t=fixed?1:Math.max(0,Math.min(1,chapter===0?p*2:p-chapter+.5));
    if(group.userData.faces && canvas.dataset.faces!==String(group.userData.faces)){
      canvas.dataset.faces=group.userData.faces;
    }
    if(group.userData.faces){
      for(const panel of panes)panel.material=quality===0 && !moving ? glass : cheaper;
    }
    if(group===arrival){
      const loopT=fixed?t:Math.max(t,(now*0.00022)%1);
      visit(fixed?t:loopT,fixed);
      ringMat.opacity=fixed?.28:.22+.1*Math.sin(now*.0024);
    }
    if(group===budget){
      budgetBurst=Math.max(0,budgetBurst-dt*1.45);
      stream(fixed?t:t,fixed?0:now,dt);
      // Keep fiber cables seated flush into cabinet ports; pulse matching rack port & crown on arrival.
      budgetCabinets.forEach((cab,i)=>{
        const active=budgetHover===i;
        const arrive=rackPulse[i];
        budgetPortMats[i].opacity=Math.min(1,(active?.72:.22)+arrive*.68);
        const rs=(active?1.24:1)+arrive*.34;
        budgetRings[i].scale.set(rs,1,rs);
        budgetGlowBars[i].scale.x=active||arrive>.35?1.48:1.38;
      });
    }
    if(group===decision)decide(fixed?1:state.routing??1);
    // Frame-rate-independent exhaust fan rotor spin (accelerates subtly during budget gate burst).
    if(!fixed && (pair.visible || budget.visible)){
      const spin=dt*(3.6+budgetBurst*12);
      for(let i=0;i<fanRotors.length;i++)fanRotors[i].rotation.y+=spin*(i%2?1:-1);
    }
    // Smooth drag-to-orbit inspection on non-decision inserts with gentle return after idle.
    const orbitActive=!fixed && group!==decision;
    if(orbitActive){
      if(!drag.active && now-drag.releasedAt>1600){
        const ret=Math.exp(-dt*2.4);
        drag.targetYaw*=ret;
        drag.targetPitch*=ret;
        if(Math.abs(drag.targetYaw)<.001)drag.targetYaw=0;
        if(Math.abs(drag.targetPitch)<.001)drag.targetPitch=0;
      }
      const dK=damp(10.5);
      drag.yaw+=(drag.targetYaw-drag.yaw)*dK;
      drag.pitch+=(drag.targetPitch-drag.pitch)*dK;
      const baseYaw=group===arrival?-.12:0;
      group.rotation.y=baseYaw+drag.yaw;
      group.rotation.x=drag.pitch;
    }else if(group!==decision){
      group.rotation.y=group===arrival?-.12:0;
      group.rotation.x=0;
    }
    motes.visible=group!==decision && !fixed;
    if(motes.visible){
      // GPU-only group drift (zero per-frame attribute loop or buffer uploads).
      motes.rotation.y+=dt*.022;
      motes.position.y=Math.sin(now*.00055)*.14;
    }
    rail.getPoint(fixed ? .5 : chapter===0 ? .34+.19*t : Math.min(1,Math.max(0,.5+p-Math.round(p))),camera.position);
    if(group===decision)camera.position.set(1.65+(t-.5)*1.2,1.65,8.78);
    if(!fixed){camera.position.x+=state.x;camera.position.y+=state.y*.65;}
    camera.lookAt(0,0,0);
    if(layers.visible){
      const lK=damp(9.5);
      layerRows.forEach((row,i)=>{
        const goal=state.layer===i ? .64 : 0;
        if(fixed){row.position.z=goal;}
        else{
          const next=row.position.z+(goal-row.position.z)*lK;
          row.position.z=Math.abs(goal-next)>.002?next:goal;
        }
        trims[i].material=i===state.layer?amber:teal;
      });
      if(!fixed){
        const busPhase=(now*0.00055)%1;
        busPulse.position.y=-1.75+busPhase*3.5;
        busPulseMat.opacity=.45+.45*Math.sin(busPhase*Math.PI);
      }
      // Cached rect + pure GPU transform keeps #plate pixel-locked with zero forced reflow.
      if(!plateEl)plateEl=document.getElementById?.("plate")||null;
      const activeRow=layerRows[state.layer];
      if(plateEl?.style && activeRow && innerWidth>=850 && viewport){
        layers.updateMatrixWorld(true);
        camera.updateMatrixWorld(true);
        point.set(-2.14,0,.92);
        activeRow.localToWorld(point);
        point.project(camera);
        const vx=viewport.x+(point.x*.5+.5)*viewport.size;
        const vy=viewport.y+(-point.y*.5+.5)*viewport.size;
        if(!plateRect)plateRect=plateEl.offsetParent?.getBoundingClientRect?.()||null;
        if(plateRect){
          const px=vx-plateRect.left-22;
          const py=vy-plateRect.top;
          if(Math.abs(px-lastPlateX)>.35 || Math.abs(py-lastPlateY)>.35){
            lastPlateX=px;lastPlateY=py;
            plateEl.style.left="0px";
            plateEl.style.top="0px";
            plateEl.style.right="auto";
            plateEl.style.transform=`translate3d(${px.toFixed(1)}px,${py.toFixed(1)}px,0) translate(-100%,-50%)`;
          }
        }
      }else if(plateEl?.style && plateEl.style.left){
        plateEl.style.removeProperty("left");
        plateEl.style.removeProperty("top");
        plateEl.style.removeProperty("right");
        plateEl.style.removeProperty("transform");
        dropPlateCache();
      }
    }
    if(pair.visible){
      const pK=damp(9.5), dDoorK=damp(7.8);
      cabinets.forEach((cabinet,i)=>{
        const front=1-Math.abs(i-state.tier);
        const hovered=pairHover===i?1:0;
        const goalZ=.92*front-1.1+hovered*.18, goalRot=(.5-i)*(.6-.45*front)+hovered*(i===0?.08:-.08);
        cabinet.position.x=(i-.5)*2.54;
        cabinet.position.y=-.14;
        if(fixed){cabinet.position.z=goalZ;cabinet.rotation.y=goalRot;}
        else{
          const nz=cabinet.position.z+(goalZ-cabinet.position.z)*pK;
          const nr=cabinet.rotation.y+(goalRot-cabinet.rotation.y)*pK;
          cabinet.position.z=Math.abs(goalZ-nz)>.002?nz:goalZ;
          cabinet.rotation.y=Math.abs(goalRot-nr)>.002?nr:goalRot;
        }
        const ring=pairRings[i];
        ring.mesh.position.x=cabinet.position.x;
        ring.mesh.position.z=cabinet.position.z;
        ring.mat.opacity=fixed?(front?.34:.14):(front?.26+.12*Math.sin(now*.0026+i):.1+hovered*.14);
      });
      // Hinged smoked-obsidian security doors swing smoothly open on BOTH T1 Lite and T2 Hardened.
      const activeDoor=pairHover>=0?pairHover:Math.round(state.tier);
      doorPivots.forEach((pivot,i)=>{
        const openGoal=activeDoor===i ? -.48 : 0;
        if(fixed)pivot.rotation.y=openGoal;
        else{
          const nd=pivot.rotation.y+(openGoal-pivot.rotation.y)*dDoorK;
          pivot.rotation.y=Math.abs(openGoal-nd)>.002?nd:openGoal;
        }
        const strip=decoyStrips[i];
        if(strip)strip.material.opacity=Math.min(.72,.08+Math.abs(pivot.rotation.y)*1.3);
      });
      if(!fixed){
        for(const ledItem of pairGlowLeds){
          const activeTier=ledItem.side===state.tier?1:.45;
          ledItem.mat.opacity=activeTier*(.32+.58*(.5+.5*Math.sin(now*.0028+ledItem.phase)));
        }
      }
    }
    if(post && quality<2 && !fixed && !moving)post.draw(settling ? 1 : quality);
    else renderer.render(scene,camera);
    // True VSync rAF pacing eliminates setTimeout stutter for buttery 60/120fps motion.
    if(!fixed && quality<3 && (group===arrival || group===budget || group===layers || group===pair) && !settling){
      invalidate();
    }
  }
  let ambientTimer=0, pairHover=-1, hoverRaf=0, pendingHover=null;
  function invalidate(){
    if(!frame && state.enabled && !disposed && visible && !document.hidden)frame=requestAnimationFrame(draw);
  }
  const drag={active:false,moved:false,startX:0,startY:0,lastX:0,lastY:0,yaw:0,pitch:0,targetYaw:0,targetPitch:0,releasedAt:0};
  function onPointerDown(e){
    if(!state.enabled || decision.visible || e.button!==0 && e.pointerType==="mouse")return;
    if(e.target.closest?.("a,button,dialog,summary,.copy"))return;
    const {x,y,size}=viewport;
    if(e.clientX<x || e.clientX>x+size || e.clientY<y || e.clientY>y+size)return;
    drag.active=true; drag.moved=false;
    drag.startX=drag.lastX=e.clientX; drag.startY=drag.lastY=e.clientY;
    document.body.style.cursor="grabbing";
  }
  function onPointerUp(){
    if(!drag.active)return;
    drag.active=false;
    drag.releasedAt=performance.now();
    if(document.body.style.cursor==="grabbing")document.body.style.cursor="";
  }
  function runHover(e){
    if(!state.enabled || (!layers.visible && !decision.visible && !pair.visible && !arrival.visible && !budget.visible) || e.pointerType!=="mouse")return;
    if(e.target.closest?.("a,button,dialog,summary,.copy")){
      pairHover=-1; budgetHover=-1; budgetGateHover=false;
      if(document.body.style.cursor)document.body.style.cursor="";
      return;
    }
    const {x,y,size}=viewport;
    const inside=e.clientX>=x && e.clientX<=x+size && e.clientY>=y && e.clientY<=y+size;
    if(!inside){
      pairHover=-1; budgetHover=-1; budgetGateHover=false;
      if(document.body.style.cursor)document.body.style.cursor="";
      return;
    }
    pick.setFromCamera({x:(e.clientX-x)*2/size-1,y:1-(e.clientY-y)*2/size},camera);
    if(decision.visible){
      if(document.body.style.cursor)document.body.style.cursor="";
      if(e.target.closest?.(".units"))return;
      const hit=pick.intersectObjects(units,true)[0];
      focusUnit(hit ? units.indexOf(hit.object.parent) : -1);
      return;
    }
    if(layers.visible){
      const hit=pick.intersectObjects(picks,false)[0];
      document.body.style.cursor=hit?"pointer":"grab";
      if(hit)focusLayer(picks.indexOf(hit.object));
      return;
    }
    if(pair.visible){
      const hit=pick.intersectObjects(cabinets,true)[0];
      if(hit){
        let obj=hit.object;
        while(obj && !cabinets.includes(obj))obj=obj.parent;
        pairHover=cabinets.indexOf(obj);
        document.body.style.cursor="pointer";
      }else{
        pairHover=-1;
        document.body.style.cursor="grab";
      }
      invalidate();
      return;
    }
    if(budget.visible){
      const hitCab=pick.intersectObjects(budgetCabinets,true)[0];
      if(hitCab){
        let obj=hitCab.object;
        while(obj && !budgetCabinets.includes(obj))obj=obj.parent;
        budgetHover=budgetCabinets.indexOf(obj);
        budgetGateHover=false;
        document.body.style.cursor="pointer";
      }else{
        budgetHover=-1;
        const hitMan=pick.intersectObjects([manifold],true)[0];
        budgetGateHover=Boolean(hitMan);
        document.body.style.cursor=hitMan?"pointer":"grab";
      }
      invalidate();
      return;
    }
    if(arrival.visible){
      const hit=pick.intersectObjects(arrival.children,true)[0];
      document.body.style.cursor=hit?"pointer":"grab";
      return;
    }
    if(document.body.style.cursor)document.body.style.cursor="";
  }
  function hover(e){
    if(drag.active && !decision.visible){
      const dx=e.clientX-drag.lastX, dy=e.clientY-drag.lastY;
      drag.lastX=e.clientX; drag.lastY=e.clientY;
      if(Math.hypot(e.clientX-drag.startX,e.clientY-drag.startY)>6)drag.moved=true;
      drag.targetYaw=Math.max(-.58,Math.min(.58,drag.targetYaw+dx*.0065));
      drag.targetPitch=Math.max(-.26,Math.min(.26,drag.targetPitch+dy*.0045));
      invalidate();
      return;
    }
    pendingHover=e;
    if(!hoverRaf)hoverRaf=requestAnimationFrame(()=>{
      hoverRaf=0;
      const ev=pendingHover;pendingHover=null;
      if(ev)runHover(ev);
    });
  }
  function onSceneClick(e){
    if(drag.moved){drag.moved=false;return;}
    if(!state.enabled || (!layers.visible && !pair.visible && !arrival.visible && !budget.visible))return;
    if(e.target.closest?.("a,button,dialog,summary,.copy"))return;
    const {x,y,size}=viewport;
    if(e.clientX<x || e.clientX>x+size || e.clientY<y || e.clientY>y+size)return;
    pick.setFromCamera({x:(e.clientX-x)*2/size-1,y:1-(e.clientY-y)*2/size},camera);
    if(layers.visible){
      const hit=pick.intersectObjects(picks,false)[0];
      if(hit){
        const idx=picks.indexOf(hit.object);
        focusLayer(idx);
        document.querySelectorAll(".layers button")[idx]?.click();
      }
      return;
    }
    if(pair.visible){
      const hit=pick.intersectObjects(cabinets,true)[0];
      if(hit){
        let obj=hit.object;
        while(obj && !cabinets.includes(obj))obj=obj.parent;
        const idx=cabinets.indexOf(obj);
        if(idx>=0)document.querySelectorAll(".tabs button")[idx]?.click();
      }
      return;
    }
    if(budget.visible){
      const hitMan=pick.intersectObjects([manifold],true)[0];
      if(hitMan){fireBudgetSlot(false);return;}
      const hitCab=pick.intersectObjects(budgetCabinets,true)[0];
      if(hitCab){
        let obj=hitCab.object;
        while(obj && !budgetCabinets.includes(obj))obj=obj.parent;
        const idx=budgetCabinets.indexOf(obj);
        budgetHover=idx;
        // Clicking T2 fires the 10% amber upgrade packet on demand; clicking T1 steps baseline.
        fireBudgetSlot(idx===1);
      }
      return;
    }
    if(arrival.visible){
      const hit=pick.intersectObjects(arrival.children,true)[0];
      if(hit)document.getElementById("retype")?.click();
    }
  }
  function visibility(){
    if(!visible || document.hidden){
      clearTimeout(settling);clearTimeout(ambientTimer);
      settling=ambientTimer=0;
      cancelAnimationFrame(frame);cancelAnimationFrame(monitor);cancelAnimationFrame(hoverRaf);
      frame=monitor=hoverRaf=previous=prevDraw=0;
    }else invalidate();
  }
  const onResizeAndCache=()=>{dropPlateCache();resize();};
  const observer=new IntersectionObserver(entries=>{visible=entries[0].isIntersecting;visibility();});
  observer.observe(canvas);
  document.addEventListener("visibilitychange",visibility);
  window.addEventListener("resize",onResizeAndCache);
  window.addEventListener("scroll",dropPlateCache,{passive:true});
  window.addEventListener("pointerdown",onPointerDown);
  window.addEventListener("pointerup",onPointerUp);
  window.addEventListener("pointercancel",onPointerUp);
  window.addEventListener("pointermove",hover);
  window.addEventListener("click",onSceneClick);
  // Keep `glass` opaque-transmission-free for transparent alpha canvases, add static shadow bake.
  renderer.shadowMap.autoUpdate=false;
  renderer.shadowMap.needsUpdate=true;
  resize();
  return {
    update(values){
      if(values.pressure && quality===2 && values.progress!==state.progress && nowSlow()){
        canvas.dataset.quality=tiers[++quality];
        invalidate();
      }
      if(quality===3 && ("x" in values || ("progress" in values && Math.round(values.progress)===Math.round(state.progress))))return;
      const motion="progress" in values && values.progress!==state.progress;
      if(quality<3 && !state.still && !values.still && motion){
        clearTimeout(settling);
        settling=setTimeout(finish,145);
      }
      Object.assign(state,values);
      invalidate();
    },
    dispose(){
      disposed=true;
      clearTimeout(settling);clearTimeout(ambientTimer);
      cancelAnimationFrame(frame);
      cancelAnimationFrame(monitor);
      cancelAnimationFrame(hoverRaf);
      observer.disconnect();
      document.removeEventListener("visibilitychange",visibility);
      window.removeEventListener("resize",onResizeAndCache);
      window.removeEventListener("scroll",dropPlateCache);
      window.removeEventListener("pointerdown",onPointerDown);
      window.removeEventListener("pointerup",onPointerUp);
      window.removeEventListener("pointercancel",onPointerUp);
      window.removeEventListener("pointermove",hover);
      window.removeEventListener("click",onSceneClick);
      if(document.body.style.cursor)document.body.style.cursor="";
      const resources=new Set([environment]);
      scene.traverse(o=>{
        if(o.isInstancedMesh)o.dispose();
        if(o.geometry)resources.add(o.geometry);
        if(o.material)resources.add(o.material);
      });
      resources.forEach(r=>r.dispose());
      key.shadow.dispose();
      display.dispose();
      ventMap.dispose();
      louvreMap.dispose();
      fanMap.dispose();
      glowTex.dispose();
      gateDisplayTex.dispose();
      brushMap.dispose();
      shadowMap.dispose();
      moteTex.dispose();
      badges.forEach(map=>map.dispose());
      cheaper.dispose();
      post?.dispose();
      renderer.dispose();
    }
  };
};
