// Interactive inserts against the Cycles hall. Static shots stay on the film canvas.
import {
  AdditiveBlending, CanvasTexture, CapsuleGeometry, MeshBasicMaterial,
  OctahedronGeometry, SRGBColorSpace, TubeGeometry, ACESFilmicToneMapping, AmbientLight, BoxGeometry, CatmullRomCurve3, CustomBlending, OneFactor, ZeroFactor, SrcAlphaFactor, CylinderGeometry,
  DirectionalLight, Group, InstancedMesh, Matrix4, Mesh,
  MeshPhysicalMaterial, MeshStandardMaterial, PCFSoftShadowMap, PerspectiveCamera,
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
  const occlusion = new GTAOPass(scene,camera,320,320);
  occlusion.blendIntensity=.38;
  const focus = new BokehPass(scene,camera,{focus:9.45,aperture:.00009,maxblur:.0005});
  const bloom = new UnrealBloomPass(new Vector2(320,320),.105,.17,1.45);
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
    resize:size=>composer.setSize(size,size),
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
  renderer.shadowMap.type=PCFSoftShadowMap;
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

  const graphite = new MeshPhysicalMaterial({color:0x344d64,metalness:.68,roughness:.29,clearcoat:.16});
  const satin = new MeshPhysicalMaterial({color:0x677486,metalness:.87,roughness:.27,clearcoat:.24});
  const glass = new MeshPhysicalMaterial({color:0x91a7b6,metalness:.04,roughness:.058,
    transmission:low?0:.86,thickness:.032,ior:1.45,clearcoat:.42,transparent:true,opacity:low ? .25 : .52});
  const dark = new MeshStandardMaterial({color:0x03070c,roughness:.78});
  const steel = new MeshStandardMaterial({color:0x233748,metalness:.65,roughness:.31});
  function led(color){
    return new MeshStandardMaterial({color,emissive:color,emissiveIntensity:4.1});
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
      pen.fillStyle="#08131c";
      pen.beginPath();
      pen.arc(22+j*23+(i%2)*11,16+23*i,8,0,Math.PI*2);
      pen.fill();
    }
  }
  const ventMap=new CanvasTexture(grille);
  ventMap.colorSpace=SRGBColorSpace;
  const ventFinish=new MeshBasicMaterial({map:ventMap,toneMapped:false});
  const grillePlane=new PlaneGeometry(1,1);
  function vent(parent,x,y,z,w,h){
    const cover=part(parent,grillePlane,ventFinish,x,y,z);
    cover.scale.set(w,h,1);
  }
  const layers=new Group(), pair=new Group();
  scene.add(layers,pair);
  const picks=[], trims=[];
  // Exploded rack appliances. Each face has a bank of sockets, vents and a status rail.
  for(let i=0;i<4;i++){
    const row=new Group();
    row.position.y=(1.5-i)*1.15;
    layers.add(row);
    picks.push(block(row,graphite,0,0,0,4.1,.6,1.8,true));
    block(row,satin,0,.294,0,3.99,.025,1.73);
    block(row,dark,0,0,.31,3.8,.39,1.24);
    vent(row,-.49,0,.943,2.7,.33);
    repeat(row,new BoxGeometry(.065,.14,.018),satin,4,k=>[.97+.1*k,0,.947]);
    block(row,teal,-1.85,0,.95,.025,.3,.012);
    repeat(row,diode,teal,5,k=>[1.42+k*.074,.07,.95]);
    trims.push(block(row,teal,1.58,-.08,.94,.34,.025,.03));
    for(const x of [-1.97,1.97])block(row,satin,x,0,.96,.075,.46,.15,true);
  }
  // Cabinet skins and the reinforced rails move with the selected persona.
  const cabinets=[];
  for(const side of [-1,1]){
    const cabinet=new Group();
    pair.add(cabinet);
    cabinets.push(cabinet);
    block(cabinet,graphite,0,0,0,1.83,4.5,1.68,true);
    block(cabinet,dark,0,0,.85,1.68,4.25,.05);
    repeat(cabinet,new BoxGeometry(1.54,.18,.09),graphite,18,i=>[0,1.91-i*.224,.9]);
    repeat(cabinet,new PlaneGeometry(1.12,.135),ventFinish,18,i=>[0,1.91-i*.224,.955]);
    for(const edge of [-1,1])block(cabinet,side>0?amber:teal,edge*.866,0,.89,.014,4.16,.02);
    repeat(cabinet,diode,teal,18,i=>[-.68,1.91-i*.224,.96]);
    if(side>0){
      block(cabinet,glass,0,0,1,1.6,4.14,.026);
      for(const y of [-1.88,1.88])block(cabinet,satin,0,y,1.04,1.71,.08,.07,true);
      block(cabinet,amber,0,1.875,1.08,.82,.018,.01);
    }
    block(cabinet,satin,.72,0,1.09,.045,.65,.085,true);
  }
  // Each insert shares the rack camera, lights and finish.
  const compact=innerWidth<850;
  const cheaper=new MeshStandardMaterial({color:glass.color,transparent:true,opacity:.34,roughness:.2});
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
  const bead=new OctahedronGeometry(.072);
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
  block(arrival,satin,0,-.35,0,.37,.63,.21,true);
  block(arrival,steel,0,-.34,0,.28,.67,.22);
  block(arrival,satin,0,.79,-.03,4.27,1.86,.2,true);
  block(arrival,dark,0,.79,.065,4.24,1.82,.09,true);
  block(arrival,teal,1.88,-.053,.118,.11,.014,.012);
  block(arrival,satin,0,-.056,.118,.32,.019,.012);
  const terminal="$ ssh -tt -p 2222 root@127.0.0.1";
  const panel=document.createElement("canvas");
  panel.width=1024;
  panel.height=400;
  const ink=panel.getContext("2d"), display=new CanvasTexture(panel);
  display.colorSpace=SRGBColorSpace;
  display.anisotropy=Math.min(4,renderer.capabilities.getMaxAnisotropy());
  part(arrival,new PlaneGeometry(4.04,1.56),new MeshBasicMaterial({map:display,toneMapped:false}),0,.79,.121);
  arrival.rotation.y=-.12;
  let written="";
  function typeLine(still){
    const message=still ? terminal : terminal.slice(0,2+document.getElementById("command").textContent.length);
    const line=message+(still || message===terminal || Math.floor(performance.now()/400)%2 ? "" : "|");
    if(line===written)return;
    written=line;
    // Paint the illustration only when the prompt changes. No per-frame texture uploads.
    const paint=ink.createLinearGradient(0,0,970,400);
    paint.addColorStop(0,"#102b39");
    paint.addColorStop(.58,"#071521");
    paint.addColorStop(1,"#0b2134");
    ink.fillStyle=paint;
    ink.fillRect(0,0,1024,400);
    ink.fillStyle="#193748";
    ink.fillRect(0,0,1024,72);
    for(const [i,hue] of ["#ffb27c","#e8d590","#62efd4"].entries()){
      ink.fillStyle=hue;
      ink.beginPath();
      ink.arc(40+i*32,36,9,0,Math.PI*2);
      ink.fill();
    }
    ink.fillStyle="#e1f8ff";
    ink.font="600 27px monospace";
    ink.fillText("SSH  /  LAB TERMINAL",333,46);
    ink.fillStyle="#6deed6";
    ink.font="bold 45px monospace";
    ink.fillText(line,38,201,950);
    ink.fillStyle="#335664";
    ink.fillRect(38,278,948,2);
    ink.font="600 26px monospace";
    ink.fillStyle="#b2d7df";
    ink.fillText("CLIENT",38,350);
    ink.fillText("SENSOR",888,350);
    ink.fillStyle="#376574";
    ink.fillRect(170,338,670,4);
    ink.fillStyle="#63ebd0";
    ink.fillRect(170,338,670*message.length/terminal.length,4);
    ink.fillRect(164+670*message.length/terminal.length,332,16,16);
    display.needsUpdate=true;
  }
  const ingress=cable(arrival,[[-2.23,-1.32,.7],[-2.05,-1.73,1.23],[-1.46,-1.86,1.88],[-1.17,-1.12,1.08]]);
  const travel=messenger(arrival,teal);
  const tail=repeat(arrival,bead,new MeshBasicMaterial({color:0x87eeda,blending:AdditiveBlending,
    transparent:true,opacity:.44,depthWrite:false}),16,()=>[0,0,0]);
  tail.frustumCulled=false;
  const pose=new Matrix4();
  function visit(t,still){
    typeLine(still);
    travel(ingress,t);
    lamps.count=Math.round(6*Math.max(0,(t-.8)*5));
    for(let i=0;i<tail.count;i++){
      const size=(1-i/tail.count)*.86;
      ingress.getPointAt(Math.max(0,t-.016*(i+1)),point);
      tail.setMatrixAt(i,pose.makeScale(size,size,size).setPosition(point));
    }
    tail.instanceMatrix.needsUpdate=true;
  }
  // Shallow versions of the two cabinet skins keep the small inserts cheap.
  function cabinetFace(parent,x,y,z,w,h,rich,rows){
    const unit=insertUnit(parent,x,y,z);
    block(unit,graphite,0,0,0,w,h,.72,true);
    block(unit,dark,0,0,.365,w-.1,h-.14,.025);
    const pitch=(h-.22)/rows;
    repeat(unit,new BoxGeometry(w-.19,pitch*.73,.078),steel,rows,
      i=>[0,(rows-1-2*i)*pitch/2,.399]);
    repeat(unit,new PlaneGeometry(w*.55,pitch*.52),ventFinish,rows,
      i=>[-w*.045,(rows-1-2*i)*pitch/2,.442]);
    block(unit,rich?amber:teal,-w*.43,0,.465,.018,h-.2,.017);
    repeat(unit,diode,rich?amber:teal,rows,i=>[w*.34,(rows-1-2*i)*pitch/2,.47]);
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
  cabinetFace(budget,-.91,.39,-.42,1.51,3.12,false,10);
  const upgrade=cabinetFace(budget,1,.39,-.42,1.51,3.12,true,10);
  const bank=repeat(upgrade,new BoxGeometry(.048,.058,.04),amber,5,i=>[-.45+i*.135,1.29,.54]);
  for(const y of [-1.54,-.96])pane(budget,0,y,1.38,1.26,.42,.24);
  for(const side of [-1,1])block(budget,satin,side*.62,-1.25,1.38,.07,1.04,.25);
  const routes=[-1,1].map((side,i)=>cable(budget,[
    [0,-1.25,2.36],[0,-1.25,1.38],[side*.68,-1.31,.87],
    [side*1.32,-1.13,.45],[side*1.32,-.79,.14]],i?amber:teal));
  const population=compact?16:40;
  const cloud=repeat(budget,bead,teal,population,()=>[0,0,0]);
  const premium=repeat(budget,bead,amber,Math.ceil(population/10),()=>[0,0,0]);
  cloud.frustumCulled=premium.frustumCulled=false;
  function stream(t){
    const advance=t*20+population-.05;
    let near=0;
    cloud.count=premium.count=0;
    for(let i=0;i<population;i++){
      // Index by launch order, even across a mobile window of sixteen.
      const id=Math.floor(advance)-i;
      const lane=id%10===0?1:0;
      const progress=(advance-id)/population;
      const batch=lane?premium:cloud;
      routes[lane].getPointAt(progress,point);
      point.y+=.064;
      batch.setMatrixAt(batch.count++,pose.makeScale(.62,.62,.62).setPosition(point));
      if(lane)near=Math.max(near,progress);
    }
    bank.count=Math.round(5*Math.max(0,(near-.85)/.15));
    cloud.instanceMatrix.needsUpdate=premium.instanceMatrix.needsUpdate=true;
  }
  // Stagger the appliances so both destinations remain visible across the camera rail.
  const decision=insert();
  const housing=new MeshStandardMaterial({color:0x182d40,metalness:.68,roughness:.39});
  const bolt=new CylinderGeometry(.024,.024,.015,10);
  const badges=[];
  function badge(parent,name,w,h,x,y,z,color){
    const label=document.createElement("canvas");
    label.width=768;
    label.height=Math.round(768*h/w);
    const ctx=label.getContext("2d");
    ctx.scale(768/w,768/w);
    ctx.fillStyle="#06131f";
    ctx.fillRect(0,0,w,h);
    ctx.translate(0,h/2);
    ctx.fillStyle=color;
    ctx.textBaseline="middle";
    ctx.font="600 "+(h*.53)+"px Arial";
    ctx.textAlign="center";
    ctx.fillText(name,w/2,0,w-.06);
    const map=new CanvasTexture(label);
    map.colorSpace=SRGBColorSpace;
    badges.push(map);
    part(parent,new PlaneGeometry(w,h),new MeshBasicMaterial({map,toneMapped:false}),x,y,z);
  }
  const mint="#92ffdf", gold="#ffd299";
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
  let settling=0;
  function finish(){
    settling=0;
    invalidate();
  }
  function draw(now){
    frame=0;
    if(disposed || !state.enabled || document.hidden || !visible)return;
    lastDraw=now;
    if(!monitor)measure(now);
    const fixed=state.still||quality===3;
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
    const t=fixed?1:Math.max(0,Math.min(1,chapter===0?p*2:p-chapter+.5));
    if(group.userData.faces && canvas.dataset.faces!==String(group.userData.faces)){
      canvas.dataset.faces=group.userData.faces;
    }
    if(group.userData.faces){
      for(const panel of panes)panel.material=quality===0 && !moving ? glass : cheaper;
    }
    if(group===arrival)visit(t,fixed);
    if(group===budget)stream(t);
    if(group===decision)decide(fixed?1:state.routing??1);
    rail.getPoint(fixed ? .5 : chapter===0 ? .34+.19*t : Math.min(1,Math.max(0,.5+p-Math.round(p))),camera.position);
    if(group===decision)camera.position.set(1.65+(t-.5)*1.2,1.65,8.78);
    if(!fixed){camera.position.x+=state.x;camera.position.y+=state.y*.65;}
    camera.lookAt(0,0,0);
    if(layers.visible)layers.children.forEach((row,i)=>{
      row.position.z=state.layer===i ? .64 : 0;
      trims[i].material=i===state.layer?amber:teal;
    });
    if(pair.visible)cabinets.forEach((cabinet,i)=>{
      const front=1-Math.abs(i-state.tier);
      cabinet.position.set((i-.5)*2.48,-.25,.9*front-1.1);
      cabinet.rotation.y=(.5-i)*(.6-.45*front);
    });
    if(post && quality<2 && !fixed && !moving)post.draw(settling ? 1 : quality);
    else renderer.render(scene,camera);
  }
  function invalidate(){
    if(!frame && state.enabled && !disposed && visible && !document.hidden)frame=requestAnimationFrame(draw);
  }
  function hover(e){
    if(!state.enabled || (!layers.visible && !decision.visible) || e.pointerType!=="mouse")return;
    const {x,y,size}=viewport;
    pick.setFromCamera({x:(e.clientX-x)*2/size-1,y:1-(e.clientY-y)*2/size},camera);
    if(decision.visible){
      if(e.target.closest?.(".units"))return;
      const hit=pick.intersectObjects(units,true)[0];
      focusUnit(hit ? units.indexOf(hit.object.parent) : -1);
      return;
    }
    const hit=pick.intersectObjects(picks,false)[0];
    if(hit)focusLayer(picks.indexOf(hit.object));
  }
  function visibility(){
    if(!visible || document.hidden){
      clearTimeout(settling);
      settling=0;
      cancelAnimationFrame(frame);cancelAnimationFrame(monitor);
      frame=monitor=previous=0;
    }else invalidate();
  }
  const observer=new IntersectionObserver(entries=>{visible=entries[0].isIntersecting;visibility();});
  observer.observe(canvas);
  document.addEventListener("visibilitychange",visibility);
  window.addEventListener("resize",resize);
  window.addEventListener("pointermove",hover);
  resize();
  return {
    update(values){
      if(values.pressure && quality===2 && values.progress!==state.progress && nowSlow()){
        canvas.dataset.quality=tiers[++quality];
        invalidate();
      }
      if(quality===3 && ("x" in values || ("progress" in values && Math.round(values.progress)===Math.round(state.progress))))return;
      const motion=("progress" in values && values.progress!==state.progress) ||
        ("x" in values && (values.x!==state.x || values.y!==state.y));
      if(quality<3 && !state.still && !values.still && motion){
        clearTimeout(settling);
        settling=setTimeout(finish,145);
      }
      Object.assign(state,values);
      invalidate();
    },
    dispose(){
      disposed=true;
      clearTimeout(settling);
      cancelAnimationFrame(frame);
      cancelAnimationFrame(monitor);
      observer.disconnect();
      document.removeEventListener("visibilitychange",visibility);
      window.removeEventListener("resize",resize);
      window.removeEventListener("pointermove",hover);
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
      badges.forEach(map=>map.dispose());
      cheaper.dispose();
      post?.dispose();
      renderer.dispose();
    }
  };
};
