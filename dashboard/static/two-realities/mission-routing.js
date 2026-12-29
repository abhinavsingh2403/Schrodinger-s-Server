/** Mission Control hardware. Redraw hardware on resize and LED changes. SVG handles packet motion. */
import * as T from './assets/three.esm.min.js';

const ice='#61e9e1',gold='#ffb648';
const names=['SSH client','Cowrie SSH','Gatekeeper','T1 Lite','T2 Hardened','DB Log'];
// Centre x, centre y, bottom of caption, hit area width, hit area height.
const wide=[[119,174,278,212,224],[407,180,278,235,169],[681,145,278,188,244],
  [988,76,162,150,158],[988,241,338,164,165],[1281,169,273,164,193]];
const narrow=[[63,62,126,113,114],[194,65,126,113,103],[325,51,126,111,125],
  [94,223,282,125,107],[296,223,282,127,108],[195,382,451,128,124]];
const routes=[
  ['M187 214 C249 214 245 187 318 187','M497 187 L607 187',
   (x,y)=>'M'+x+' '+y+' C855 '+y+' 837 82 946 82',
   (x,y)=>'M'+x+' '+y+' C855 '+y+' 865 248 945 248',
   'M1020 82 C1142 82 1107 146 1230 146','M1018 248 C1142 248 1107 193 1230 193'],
  ['M86 74 H165','M225 63 H303',
   (x,y)=>'M'+x+' '+y+' C246 '+y+' 261 151 194 151 S94 149 94 185',
   (x,y)=>'M'+x+' '+y+' Q382 '+y+' 382 123 V190 Q382 223 326 223',
   'M71 223 H37 Q18 223 18 253 V339 Q18 377 156 377','M321 223 H354 Q376 223 376 257 V339 Q376 377 233 377']
];

function map(w,h,draw){
  const c=document.createElement('canvas');c.width=w;c.height=h;
  draw(c.getContext('2d'),w,h);
  const tex=new T.CanvasTexture(c);
  tex.colorSpace=T.SRGBColorSpace;
  return tex;
}

function hardware(canvas){
  const renderer=new T.WebGLRenderer({canvas,alpha:true,antialias:true});
  const scene=new T.Scene(), camera=new T.PerspectiveCamera(6,1,4400,6800);
  const room=new T.RoomEnvironment(),pmrem=new T.PMREMGenerator(renderer);
  scene.environment=pmrem.fromScene(room).texture;
  room.dispose?.();pmrem.dispose();
  const key=new T.DirectionalLight(0xf1faff,1.6);
  key.position.set(-2,5,4);
  const rim=new T.DirectionalLight(0x8dccff,2.2);
  rim.position.set(2,4,-5);
  scene.add(key,rim,new T.AmbientLight(0xaad6ff,.42));
  const metal=(color,roughness=.38)=>new T.MeshStandardMaterial({color,roughness,metalness:.7,envMapIntensity:.12});
  const flat=color=>new T.MeshBasicMaterial({color});
  const black=metal(0x101721),steel=metal(0x344658),chrome=metal(0x9badbc,.25);
  const inset=flat(0x020508),teal=flat(ice),amber=flat(gold);
  const vent=new T.MeshBasicMaterial({map:map(256,96,c=>{
    c.fillStyle='#27333d';c.fillRect(0,0,256,96);c.fillStyle='#01050a';
    for(let i=0;i<13;i++)for(let j=0;j<29;j++){
      c.beginPath();c.arc(j*9+i%2*4,i*8,3.8,0,Math.PI*2);c.fill();
    }
  })});
  const blur=map(128,128,c=>{
    const g=c.createRadialGradient(64,64,0,64,64,64);
    g.addColorStop(0,'white');g.addColorStop(.4,'#ffffff70');g.addColorStop(1,'#ffffff00');
    c.fillStyle=g;c.fillRect(0,0,128,128);
  });
  const cache=new Map();
  function mesh(group,shape,material,x,y,z){
    const m=new T.Mesh(shape,material);m.position.set(x,y,z);group.add(m);return m;
  }
  function box(group,m,x,y,z,w,h,d,r=0){
    const id=[w,h,d,r].join('/');
    if(!cache.has(id))cache.set(id,r?new T.RoundedBoxGeometry(w,h,d,2,r):new T.BoxGeometry(w,h,d));
    return mesh(group,cache.get(id),m,x,y,z);
  }
  function haze(g,color,x,y,z,w,h,opacity){
    const m=new T.MeshBasicMaterial({map:blur,color,transparent:true,opacity,depthWrite:false});
    if(color)m.blending=T.AdditiveBlending;
    return mesh(g,new T.PlaneGeometry(w,h),m,x,y,z);
  }
  function led(g,mat,x,y,z,w,h){
    box(g,mat,x,y,z,w,h,1);
    haze(g,mat.color,x,y,z+1,w*3+4,h*4+5,.34);
  }
  const devices=names.map(()=>new T.Group());
  const [pc,sensor,gate,lite,rich,db]=devices;
  const terminal=new T.MeshBasicMaterial({map:map(512,300,c=>{
    const screen=c.createLinearGradient(0,0,390,300);
    screen.addColorStop(0,'#10212d');screen.addColorStop(.45,'#01050a');screen.addColorStop(1,'#06242b');
    c.fillStyle=screen;c.fillRect(0,0,512,300);
    c.font='bold 30px monospace';c.fillStyle='#85d9be';c.fillText('$ ssh lab',22,55);
    c.font='28px monospace';c.fillStyle='#e0ebef';c.fillText('Connected to Cowrie',22,105);
    c.fillText('lab:~$ _',22,155);
  })});
  // Anodized panels with a soft strip-light reflection and fine machining marks.
  function finish(stops,vertical=false){
    return new T.MeshBasicMaterial({map:map(768,256,(c,w,h)=>{
      const grad=c.createLinearGradient(0,0,vertical?0:w,vertical?h:0);
      stops.forEach((color,i)=>grad.addColorStop(i/(stops.length-1),color));
      c.fillStyle=grad;c.fillRect(0,0,w,h);
      for(let i=0;i<3500;i++){
        c.fillStyle=i%2?'#afcce409':'#0000001a';
        c.fillRect(i*137%913-145,i*59%257,50+i%149,1);
      }
    })});
  }
  const graphite=finish(['#455462','#19232e','#0b1016','#121a22','#05080d'],true);
  const lidMetal=finish(['#101821','#1c2936','#394e65','#293748','#121923','#0b1017']);
  const rail=finish(['#1a2330','#8190a1','#344354','#101822']);
  // Recessed keyboard with staggered rows, wide modifiers and a recessed trackpad.
  const aluminum=metal(0x647487,.46);
  box(pc,black,0,-42,0,174,5,109,2.4);
  box(pc,aluminum,0,-39.4,0,175,3.2,110,1.55);
  box(pc,graphite,0,-41,54.6,172,4.6,1.4,.65);
  box(pc,chrome,0,-39,55.25,171,.65,.4);
  box(pc,black,0,-39.3,55.5,29,1.65,.5,.22);
  box(pc,inset,0,-37.7,-14,159,.6,62,.28);
  const keyboard=map(1600,620,c=>{
    c.fillStyle='#05090e';c.fillRect(0,0,1600,620);
    const rows=[
      'esc F1 F2 F3 F4 F5 F6 F7 F8 F9 F10 F11 F12 del',
      '~ 1 2 3 4 5 6 7 8 9 0 - = back:2',
      'tab:1.5 Q W E R T Y U I O P [ ] |:1.5',
      "caps:1.8 A S D F G H J K L ; ' enter:2.2",
      'shift:2.3 Z X C V B N M , . / shift:2.7',
      'ctrl:1.3 fn alt cmd:1.3 _:5.8 alt:1.3 ctrl:1.3 < ^ >'
    ];
    c.textAlign='center';c.textBaseline='middle';
    rows.forEach((row,i)=>{
      const keys=row.split(' ').map(token=>token.split(':'));
      const unit=1576/keys.reduce((sum,[,size])=>sum+Number(size||1),0);
      let x=12;
      const y=i?87+(i-1)*105:10,h=i?93:63;
      for(const [legend,size] of keys){
        const w=unit*Number(size||1)-11;
        const paint=c.createLinearGradient(x,y,x,y+h);
        paint.addColorStop(0,'#36414e');paint.addColorStop(.18,'#1b232e');paint.addColorStop(1,'#090e15');
        c.beginPath();c.roundRect(x,y,w,h,12);
        c.fillStyle=paint;c.fill();c.lineWidth=3;c.strokeStyle='#687b8d';c.stroke();
        c.font=legend.length>1?'bold 26px sans-serif':'bold 40px monospace';
        c.fillStyle='#d8edff';
        if(legend!=='_')c.fillText(legend,x+w/2,y+h*.48);
        x+=w+11;
      }
    });
  });
  keyboard.anisotropy=Math.min(8,renderer.capabilities.getMaxAnisotropy());
  mesh(pc,new T.PlaneGeometry(158,61),new T.MeshBasicMaterial({map:keyboard}),0,-37.25,-14).rotation.x=-Math.PI/2;
  box(pc,inset,0,-37.7,34,62,.48,31,.23);
  box(pc,metal(0x465565,.55),0,-37.48,34,60.9,.38,29.9,.18);
  for(const side of [-1,1]){
    box(pc,graphite,side*57,-36,-50,30,6,8,2);
    box(pc,vent,side*83,-37.65,-14,3,.6,54);
    for(const z of [-32,-20])box(pc,inset,side*87.4,-39.5,z,.5,1.8,8,.22);
  }
  const lid=new T.Group();pc.add(lid);lid.position.set(0,16,-57);lid.rotation.x=-.19;
  box(lid,aluminum,0,0,0,174,110,4,1.9);
  box(lid,inset,0,0,2,172,108,.8,.38);
  mesh(lid,new T.PlaneGeometry(165,97),terminal,0,1,2.5);
  mesh(lid,new T.RingGeometry(0,1.15,16),steel,0,52,2.55);
  mesh(lid,new T.RingGeometry(0,.65,16),inset,0,52,2.65);
  box(lid,graphite,0,-52,2.6,163,3,.55);
  function bolt(g,x,y,z){
    mesh(g,new T.RingGeometry(0,1.85,12),chrome,x,y,z);
    mesh(g,new T.RingGeometry(0,1.25,6),inset,x,y,z+.16);
    box(g,steel,x,y,z+.3,1.8,.45,.12);
  }
  function bay(g,x,y,z,w,mat){
    box(g,inset,x,y,z,w,12,2,1);
    box(g,graphite,x,y,z+1,w-2,10,2,1);
    box(g,vent,x-3,y,z+2,w-14,6,1);
    box(g,rail,x-w/2+4,y,z+2,3,9,2,.6);
    box(g,black,x+w/2-6,y,z+2,7,9,2);
    led(g,mat,x+w/2-6,y+2,z+3,3,1.4);
    led(g,mat,x+w/2-6,y-1,z+3,1.3,1);
  }
  function appliance(g,w,h){
    box(g,black,0,0,0,w,h,95,2);
    box(g,lidMetal,0,h/2,0,w-4,.7,91);
    box(g,graphite,0,0,48,w-3,h-4,4,1);
    box(g,inset,0,0,50,w-26,h-9,1);
    for(const s of [-1,1]){
      box(g,rail,s*(w/2-6),0,51,9,h-3,5,1);
      for(const y of [-1,1]){
        bolt(g,s*(w/2-6),y*(h/2-7),54);
        box(g,black,s*(w/2-9),h/2+.6,y*35,4,1,4);
      }
      box(g,vent,s*w/2,0,0,1,h*.62,64);
    }
    box(g,vent,-w*.24,0,51,w*.35,h*.64,1);
  }
  appliance(sensor,196,40);
  for(let i=0;i<5;i++){
    const x=-4+i*14;
    box(sensor,rail,x,0,51,14,14,3);
    box(sensor,inset,x,0,53,12,10,1);
    for(let k=-3;k<=3;k++)box(sensor,amber,x+k,-4,54,.45,2,.5);
    led(sensor,i%2?amber:teal,x+4,5,54,2,1);
  }
  for(let i=0;i<3;i++)led(sensor,teal,66+i*6,0,52,2,2);
  // Gatekeeper: recessed PCB behind smoked glass, flanked by cooling fins.
  box(gate,black,0,0,-5,133,165,82,5);
  box(gate,vent,0,82,-5,88,1,65);
  box(gate,graphite,0,-89,0,149,14,100,4);
  box(gate,rail,0,-83,0,148,1,98);
  const board=new T.MeshBasicMaterial({map:map(512,800,(c,w,h)=>{
    c.fillStyle='#0b1b20';c.fillRect(0,0,w,h);
    for(let side=0;side<2;side++){
      c.save();
      if(side){c.translate(w,h);c.rotate(Math.PI)}
      for(let i=0;i<23;i++){
        const x=85+i*16,y=180-(i%7)*12;
        c.strokeStyle=i%4?'#354244':'#966b42';c.lineWidth=2;
        c.beginPath();c.moveTo(x,380);c.lineTo(x,260);
        c.lineTo(x-55,205);c.lineTo(x-55,y);c.stroke();
        c.fillStyle='#af996a';c.fillRect(x-58,y-4,6,6);
      }
      for(let j=0;j<6;j++)for(let i=0;i<12;i++){
        const x=32+i*39,y=37+j*58;
        if((i*17+j*7)%5<2)continue;
        c.fillStyle='#849497';c.fillRect(x,y,18,8);
        c.fillStyle='#332d29';c.fillRect(x+4,y,10,8);
      }
      c.restore();
    }
  })});
  box(gate,board,0,0,37,96,151,2);
  for(const side of [-1,1]){
    box(gate,rail,side*56,0,0,17,165,88,3);
    box(gate,black,side*64,0,-1,12,137,87);
    for(let y=-65;y<=65;y+=6.5){
      box(gate,graphite,side*65,y,0,14,3,91,.9);
      box(gate,steel,side*65,y+1,45,13,.7,1);
    }
    for(const y of [-74,74]){
      bolt(gate,side*55,y,45);
      bolt(gate,side*40,y*.92,39);
    }
    bolt(gate,side*60,-89,51);
    for(const x of [-29,-9,23]){
      box(gate,graphite,x,side*41,40,16,12,4,1);
      for(let k=-6;k<=6;k+=3)box(gate,steel,x+k,side*41,39,1,15,1);
    }
    for(let k=0;k<6;k++)box(gate,rail,side*31,k*8-20,40,6,3,3);
    box(gate,black,0,side*78,41,96,5,5,1);
  }
  box(gate,black,0,-6,40,51,53,4,1);
  for(let x=-22;x<=22;x+=4)box(gate,black,x,-6,44,2.5,49,6,.6);
  const glass=new T.MeshBasicMaterial({transparent:true,depthWrite:false,map:map(256,400,(c,w,h)=>{
    const grad=c.createLinearGradient(0,0,w,h);
    grad.addColorStop(0,'#b3d6ff72');grad.addColorStop(.26,'#91badf24');
    grad.addColorStop(.265,'#06101b16');grad.addColorStop(1,'#799ec31c');
    c.fillStyle=grad;c.fillRect(0,0,w,h);
  })});
  mesh(gate,new T.PlaneGeometry(94,151),glass,0,0,48);
  const indicator=new T.Group();gate.add(indicator);
  for(const side of [-1,1]){
    const x=side*32,y=side*57;
    box(gate,inset,x,y,40,7,7,3,1);
    mesh(indicator,new T.RingGeometry(0,2.6,16),teal,x,y,43);
    haze(indicator,ice,x,y,49,23,23,.85);
  }
  haze(indicator,ice,0,-5,39,103,109,.48);
  let upperSocket;
  const ports=[];
  for(const [y,mat] of [[4,teal],[-26,amber]]){
    const socket=new T.Group();gate.add(socket);
    if(mat===teal)upperSocket=socket;
    socket.position.set(74,y,0);socket.rotation.y=1.05;
    ports.push(socket);
    for(const [r,z,m] of [[12,0,rail],[10,1,inset],[4,2,mat]]){
      mesh(socket,new T.RingGeometry(0,r,32),m,0,0,z);
    }
    haze(socket,mat.color,0,0,3,30,30,.5);
  }
  for(const g of [lite,rich]){
    const mat=g===lite?teal:amber;
    box(g,black,0,0,0,63,100,68,3);
    box(g,lidMetal,0,50,0,59,1,64);
    box(g,graphite,0,0,34,59,96,4,2);
    box(g,vent,-31.5,4,0,1,62,43);
    box(g,vent,0,-29,37,48,23,1);
    for(const y of [32,19,6,-7])bay(g,0,y,37,49,mat);
    for(const s of [-1,1]){
      box(g,rail,27*s,0,36,2,89,2);
      for(const y of [-44,44])bolt(g,25*s,y,38);
    }
    mesh(g,new T.RingGeometry(4,5.4,g===rich?6:32,1,Math.PI/2),mat,0,-29,38);
  }
  function disk(r,h,y,mat){
    mesh(db,new T.CylinderGeometry(r,r,h,96),mat,0,y,0);
  }
  // Cylindrical brushed finish and narrow studio reflections on each platter.
  const platter=new T.MeshBasicMaterial({
    map:map(1024,128,(c,w,h)=>{
      const g=c.createLinearGradient(0,0,w,0);
      ['#29343d','#101922','#3d4953','#101921','#223344','#374553','#0c141f','#455563','#9aa6ac','#29343f','#29343d']
        .forEach((color,i)=>g.addColorStop(i/10,color));
      c.fillStyle=g;c.fillRect(0,0,w,h);
      c.fillStyle='#0000001c';
      for(let y=1;y<h;y+=3)c.fillRect(0,y,w,1);
    })});
  for(const y of [-42,0,42]){
    disk(59,33,y,platter);
    disk(59.4,1,y+16,steel);disk(59.4,1,y-16,black);
  }
  disk(58,1,59,rail);
  for(const r of [54])mesh(db,new T.RingGeometry(r,r+1.2,96),steel,0,59.6,0).rotation.x=-Math.PI/2;
  for(const y of [-21,21]){
    disk(56,9,y,black);disk(56.5,4,y,teal);
    haze(db,ice,0,y,61,146,15,.45);
  }
  const angles=[-.19,-.085,-.32,.40,.34,0];
  const bases=[45,19,96,50,50,59];
  devices.forEach((g,i)=>{
    scene.add(g);g.rotation.set(i === 2 ? .16 : i === 0 ? .405 : .265,angles[i]+(wide[i][0]-700)/5500,0);
    const w=[224,278,252,115,155,176][i];
    haze(g,0,0,-bases[i]-3,0,w*1.5,250,1).rotation.x=-Math.PI/2;
    haze(g,i===4?gold:ice,0,-bases[i]-1,54,w*.84,156,.18).rotation.x=-Math.PI/2;
  });
  function render(layout,width,height){
    const mobile=layout===narrow;
    // On phones T1 branches left, below the sensor input.
    upperSocket.position.set(mobile?-74:74,mobile?-55:4,0);
    upperSocket.rotation.y=mobile?-1.05:1.05;
    const depth=5500;
    camera.position.z=depth;
    camera.fov=360/Math.PI*Math.atan(height/(2*depth));
    camera.aspect=width/height;camera.updateProjectionMatrix();
    layout.forEach(([x,y],i)=>{
      devices[i].position.set(x-width/2,height/2-y,0);
      devices[i].scale.setScalar(mobile?[.51,.45,.435,.69,.69,.72][i]:[1.06,1,1,1,1.04,1][i]);
    });
    renderer.setPixelRatio(Math.min(2,Math.max(1.75,canvas.clientWidth*devicePixelRatio/width)));
    renderer.setSize(width,height,false);
    renderer.render(scene,camera);
    // Project each LED center into the SVG viewBox after all transforms.
    return ports.map(port=>{
      const p=port.localToWorld(port.position.clone().set(0,0,2)).project(camera);
      return [(1+p.x)*width/2,(1-p.y)*height/2];
    });
  }
  function evaluate(active){
    if(indicator.visible===active)return;
    indicator.visible=active;
    renderer.render(scene,camera);
  }
  return {render,evaluate};
}

// Steps 3 and 4 use the actual selected tier. No branch is inferred without data.
export function mountRouting(host,steps,onPick){
  const canvas=host.querySelector('canvas'),svg=host.querySelector('svg');
  const {render,evaluate}=hardware(canvas);
  // Only the two socket paths need to cross the visible edge of the case.
  const outlets=svg.cloneNode(false);
  outlets.removeAttribute('id');
  outlets.classList.add('route-outlets');
  canvas.after(outlets);
  let tier,step=0,layout;
  const paths=Array.from({length:6},(_,i)=>{
    const layer=i===2||i===3?outlets:svg;
    const pair=['cable','signal','direction','trail'].map(kind=>{
      const path=document.createElementNS(svg.namespaceURI,'path');
      path.setAttribute('pathLength','100');
      path.classList.add(kind);
      path.style.color=i===3||i===5?gold:ice;
      layer.append(path);return path;
    });
    // Paint the white packet over its colored wake.
    layer.append(pair[1]);
    return pair;
  });
  const labels=names.map((name,i)=>{
    const button=document.createElement('button');
    button.className='device';button.type='button';button.textContent=name;
    button.style.setProperty('--tone',i===4?gold:ice);
    button.title=steps[[0,1,2,3,3,4][i]].dataset.note;
    button.onclick=()=>onPick(i);
    host.append(button);
    return button;
  });
  function resize(){
    const next=host.clientWidth<=680?narrow:wide;
    if(!host.clientWidth)return;
    layout=next;
    const [w,h]=layout===wide?[1400,342]:[390,460];
    const ports=render(layout,w,h);
    for(const layer of [svg,outlets])layer.setAttribute('viewBox','0 0 '+w+' '+h);
    paths.forEach(([line,signal,arrow,trail],i)=>{
      const route=routes[layout===wide?0:1][i];
      const d=typeof route==='function'?route(...ports[i-2]):route;
      line.setAttribute('d',d);
      signal.setAttribute('d',d);
      trail.setAttribute('d',d);
      const length=line.getTotalLength();
      const mid=length*(layout===wide ? .8 : .5);
      const a=line.getPointAtLength(mid),b=line.getPointAtLength(mid+1);
      const angle=Math.atan2(b.y-a.y,b.x-a.x)*180/Math.PI;
      arrow.setAttribute('d','M-6 -6 L2 0 L-6 6');
      arrow.setAttribute('transform','translate('+a.x+' '+a.y+') rotate('+angle+') scale('+(layout===wide?1:.64)+')');
    });
    layout.forEach(([x,,bottom,width,height],i)=>{
      Object.assign(labels[i].style,{left:x/w*100+'%',top:(bottom-height)/h*100+'%',
        width:width/w*100+'%',height:height/h*100+'%'});
    });
  }
  function show(index,running,picked){
    step=index;
    evaluate(index===2 && Boolean(tier));
    const branch=tier==='T1'?2:tier==='T2'?3:null;
    const route=[0,1,branch,branch===null?null:branch+2];
    const current=picked??[0,1,2,branch===null?-1:branch+1,5][index];
    labels.forEach((b,i)=>b.classList.toggle('current',i===current));
    paths.forEach(([line,signal,arrow,trail],i)=>{
      const part=route.indexOf(i);
      line.style.opacity=part<0?'.28':part<=index?'1':'.48';
      arrow.style.opacity=part<0?'0':line.style.opacity;
      signal.classList.toggle('sending',running && part===index);
      trail.classList.toggle('sending',running && part===index);
    });
  }
  host.hidden=false;
  resize();
  const watcher=new ResizeObserver(resize);
  watcher.observe(host);
  canvas.addEventListener('webglcontextlost',()=>{
    watcher.disconnect();host.hidden=true;host.parentElement.classList.remove('has-hardware');
  });
  return {show,select(value){tier=value;show(step,false)}};
}
