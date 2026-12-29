/** Visualize successive decisions in one SSH session, using the existing replay clock. */
import * as T from './assets/three.esm.min.js';

const vec = (x,y,z) => new T.Vector3(x,y,z);
const clamp = (n,lo,hi) => Math.min(hi,Math.max(lo,n));

function texture(size, draw) {
  const canvas = document.createElement('canvas');
  canvas.width = canvas.height = size;
  draw(canvas.getContext('2d'),size);
  const map = new T.CanvasTexture(canvas);
  map.colorSpace = T.SRGBColorSpace;
  return map;
}

// Brushed hot-swap trays, perforations, release tabs and recessed status lamps.
function face(color){
  return texture(512,c=>{
    c.fillStyle='#010508';c.fillRect(0,0,512,512);
    for(let i=0;i<7;i++){
      const y=4+i*73;
      const g=c.createLinearGradient(0,y,0,y+64);
      ['#718090','#273441','#0a1119','#121b21','#030709'].forEach((v,j)=>g.addColorStop([0,.055,.3,.86,1][j],v));
      c.fillStyle=g;c.fillRect(6,y,500,66);
      c.fillStyle='#020509';c.fillRect(65,y+12,303,43);
      for(let j=0;j<3;j++)for(let x=74;x<360;x+=14){
        c.fillStyle='#24303c';c.fillRect(x+(j%2)*6,y+15+j*13,9,10);
        c.fillStyle='#010306';c.fillRect(x+(j%2)*6,y+15+j*13,9,7);
      }
      c.fillStyle='#34404b';c.fillRect(15,y+10,37,45);
      c.fillStyle='#0b131a';c.fillRect(20,y+11,28,39);
      c.fillStyle='#738287';c.fillRect(80,y+58,100,2);
      c.fillStyle='#020608';c.fillRect(377,y+9,111,48);
      c.shadowBlur=19;c.shadowColor=c.fillStyle=color;
      c.fillRect(448,y+15,14,12);c.fillRect(448,y+36,14,12);
      if(i%3!==1)c.fillRect(393,y+19,9,9);
      c.fillStyle='#faffff';c.fillRect(450,y+17,9,7);
      c.shadowBlur=0;
    }
  });
}

// A procedural floor keeps the fine survey grid sharp as the view rotates.
// Soft contact shadows and elongated LED reflections follow the visible racks.
function ground(){
  const mat=new T.ShaderMaterial({
    uniforms:{
      racks:{value:Array.from({length:5},()=>new T.Vector3())},
      hues:{value:Array.from({length:5},()=>new T.Color())},
      count:{value:0}
    },
    vertexShader:`
      varying vec3 world;
      void main(){
        vec4 pos=modelMatrix*vec4(position,1.);
        world=pos.xyz;
        gl_Position=projectionMatrix*viewMatrix*pos;
      }`,
    fragmentShader:`
      varying vec3 world;
      uniform vec3 racks[5], hues[5];
      uniform int count;
      float hash(vec2 p){
        vec3 q=fract(p.xyx*vec3(.1031,.1030,.0973));
        q+=dot(q,q.yzx+33.33);
        return fract((q.x+q.y)*q.z);
      }
      void main(){
        vec2 p=world.xz;
        vec2 uv=p/1.38;
        vec2 pix=max(fwidth(uv),vec2(.0001));
        vec2 d=abs(fract(uv+.5)-.5)/pix;
        vec2 dash=step(vec2(.78),fract(uv*9.));
        float grid=dot(dash.yx,1.-smoothstep(vec2(.0),vec2(.64),d));
        float fade=1.-smoothstep(4.,17.,length(p));
        float grain=hash(floor(p*vec2(85.,150.)));
        vec3 col=vec3(.0017,.005,.011)+vec3(.001,.006,.011)*fade;
        col+=vec3(.019,.13,.23)*fade*(grid+.7*exp(-dot(d,d)*.22));
        for(int i=0;i<5;i++){
          if(i>=count)break;
          vec2 q=p-racks[i].xz;
          float shadow=length(max(abs(q)-vec2(1.06,.83),0.));
          col*=1.-.96*exp(-shadow*4.);
          // Project the rack's front lights toward the viewer on rough metal.
          vec2 axis=normalize(cameraPosition.xz-racks[i].xz);
          vec2 r=q-vec2(0.,.94);
          float along=dot(r,axis);
          float across=dot(r,vec2(axis.y,-axis.x));
          float scatter=hash(floor(p*vec2(35.,85.)));
          float width=.15+.11*max(along,0.);
          float sheen=exp(-across*across/(width*width*4.)-abs(along)*1.55);
          float streak=exp(-abs(across-.38)*12./(1.+abs(along)));
          col+=hues[i]*(.15+.35*scatter)*(.75*sheen+.62*streak*exp(-abs(along)*.62))
              *smoothstep(-.06,.26,along);
          col+=hues[i]*.035*exp(-shadow*3.)*smoothstep(.72,1.05,q.y);
        }
        gl_FragColor=vec4(col*(.83+.34*grain),1.);
        #include <colorspace_fragment>
      }`
  });
  const floor=new T.Mesh(new T.PlaneGeometry(70,70),mat);
  floor.rotation.x=-Math.PI/2;
  return floor;
}

// A studio reflection band and a brushed finish break up large flat panels.
// Surface normals in view space keep highlights moving with the camera.
function finish(glass=false){
  return new T.ShaderMaterial({
    transparent:glass,depthWrite:!glass,
    uniforms:{glass:{value:glass}},
    vertexShader:`
      varying vec3 n,v;
      varying vec2 coord;
      void main(){
        vec4 pos=modelViewMatrix*vec4(position,1.);
        n=normalMatrix*normal;
        v=-pos.xyz;
        coord=uv;
        gl_Position=projectionMatrix*pos;
      }`,
    fragmentShader:`
      uniform bool glass;
      varying vec3 n,v;
      varying vec2 coord;
      void main(){
        vec3 N=normalize(n),V=normalize(v);
        vec3 R=reflect(-V,N);
        float edge=1.-clamp(dot(V,N),0.,1.);
        float border=min(min(coord.x,1.-coord.x),min(coord.y,1.-coord.y));
        float band=pow(max(0.,1.-abs(R.x+.29*R.y+.28)),14.);
        float glint=pow(max(0.,1.-abs(R.x-.33*R.y-.56)),32.);
        if(glass){
          float opacity=.03+.32*edge+.4*pow(edge,4.)+.24*band+.4*glint;
          vec3 gold=mix(vec3(.97,.31,.015),vec3(1.,.85,.56),glint+pow(edge,4.));
          gl_FragColor=vec4(gold,opacity);
        }else{
          float brush=fract(52.982*fract(dot(floor(coord*vec2(9.,310.)),vec2(.06711,.0058388))));
          float light=max(dot(N,normalize(vec3(-.23,.82,.46))),0.);
          float side=.15+.85*pow(light,3.);
          float trim=.14*exp(-abs(border-.032)*330.);
          vec3 metal=vec3(.023,.045,.074)*side*(.75+.39*brush);
          metal+=vec3(.34,.56,.84)*(trim+.09*band+.17*glint+.23*pow(edge,5.));
          gl_FragColor=vec4(metal,1.);
        }
        #include <colorspace_fragment>
      }`
  });
}

export function mountReplay(host, toolbar, track, select){
  const renderer = new T.WebGLRenderer({alpha:true,antialias:true});
  const canvas=renderer.domElement;
  canvas.setAttribute('aria-hidden','true');
  host.append(canvas);
  const scene=new T.Scene();
  const camera=new T.PerspectiveCamera(25,1,.1,100);
  const pmrem=new T.PMREMGenerator(renderer);
  const room=new T.RoomEnvironment();
  scene.environment=pmrem.fromScene(room).texture;
  room.dispose?.();pmrem.dispose();
  const light=new T.DirectionalLight(0xe5f3ff,1.65);
  light.position.set(-4,8,4);
  const rim=new T.DirectionalLight(0x9dcfff,3.4);
  rim.position.set(3,5,-5);
  scene.add(light,rim,new T.AmbientLight(0xc5dfff,.47));
  const steel=finish();
  const silver=new T.MeshStandardMaterial({color:0xaac2d2,metalness:.5});
  const vent=texture(256,c=>{
    c.fillStyle='#121b25';c.fillRect(0,0,256,256);
    c.fillStyle='#03080d';
    for(let i=0;i<256;i+=10)for(let j=0;j<256;j+=10)c.fillRect(i,j,7,7);
  });
  const grille=new T.MeshBasicMaterial({map:vent});
  const halo=texture(128,c=>{
    const g=c.createRadialGradient(64,64,0,64,64,64);
    g.addColorStop(0,'white');g.addColorStop(.25,'#ffffff66');g.addColorStop(1,'#ffffff00');
    c.fillStyle=g;c.fillRect(0,0,128,128);
  });
  const floor=ground();
  scene.background=new T.Color(0x061321);
  scene.add(floor);
  const chips=new Map();
  const shapes=new Map();
  function box(parent,mat,x,y,z,w,h,d,r=0){
    const key=[w,h,d,r].join('/');
    if(!shapes.has(key)) shapes.set(key,r?new T.RoundedBoxGeometry(w,h,d,2,r):new T.BoxGeometry(w,h,d));
    const mesh=new T.Mesh(shapes.get(key),mat);
    mesh.position.set(x,y,z);parent.add(mesh);return mesh;
  }
  function glow(parent,color,x,y,z,w,h,opacity){
    const mesh=new T.Mesh(new T.PlaneGeometry(w,h),new T.MeshBasicMaterial({
      color,map:halo,transparent:true,depthWrite:false,opacity,blending:T.AdditiveBlending
    }));
    mesh.position.set(x,y,z);parent.add(mesh);return mesh;
  }
  function rack(group,tier,color){
    const lit=new T.MeshBasicMaterial({color});
    const black=new T.MeshBasicMaterial({color:0x030609});
    const bronze=new T.MeshStandardMaterial({color:0x936638,metalness:.82,roughness:.24});
    // Layered base with a relieved seam and a gasket under the chassis.
    box(group,black,0,.048,0,2.32,.09,1.85,.04);
    box(group,steel,0,.262,0,2.38,.44,1.92,.055);
    box(group,steel,0,.481,0,2.36,.042,1.9,.019);
    box(group,black,0,.513,0,1.36,.04,1.28,.018);
    box(group,steel,0,1.42,0,1.18,1.96,1.13,.048);
    box(group,steel,0,2.403,0,1.14,.044,1.1,.018);
    box(group,black,0,2.427,0,.86,.009,.8);
    box(group,grille,0,2.433,0,.8,.006,.75);
    for(const s of [-1,1]){
      box(group,grille,s*.593,1.77,-.025,.009,.79,.8);
      box(group,grille,s*.593,.86,-.025,.009,.43,.8);
      box(group,steel,s*.529,1.42,.571,.07,1.84,.072,.017);
      for(const y of [.56,2.27])box(group,silver,s*.53,y,.612,.037,.038,.024,.009);
      for(const z of [-.78,.78]){
        box(group,black,s*1.03,.506,z,.104,.014,.104,.006);
        box(group,silver,s*1.03,.517,z,.062,.013,.062,.006);
      }
      box(group,steel,0,1.42+s*.887,.574,1,.066,.08,.014);
    }
    if(!chips.has(color))chips.set(color,new T.MeshBasicMaterial({map:face(color)}));
    box(group,chips.get(color),0,1.42,.573,.96,1.7,.025);
    for(let bay=0;bay<7;bay++){
      const y=.695+bay*.243;
      box(group,steel,0,y,.609,.955,.039,.079,.008);
      box(group,steel,-.417,y+.113,.606,.048,.144,.06,.009);
    }
    box(group,silver,-.53,1.34,.657,.035,.36,.047,.015);
    for(const y of [1.17,1.51])box(group,steel,-.53,y,.634,.044,.045,.09,.008);
    glow(group,color,.37,1.4,.66,.35,2.06,.49);
    glow(group,color,0,.51,.53,1.96,.86,.24).rotation.x=-Math.PI/2;
    if(tier!=='T2')return;

    // Bevels reflect the studio lights while the door remains see-through.
    const glass=color===colors.T2?finish(true):new T.MeshBasicMaterial({color,transparent:true,opacity:.06,depthWrite:false});
    box(group,glass,0,1.59,0,1.55,2.2,1.52,.067);
    for(const s of [-1,1]){
      const y=1.59+s*1.065;
      box(group,lit,0,y,.754,1.41,.009,.012);
      box(group,lit,s*.766,1.56,.714,.012,2.09,.012);
      box(group,lit,s*.765,y,0,.011,.012,1.39);
      glow(group,color,s*.742,1.55,.77,.41,3.1,.55);
      glow(group,color,0,y,.769,2.32,.33,.62);
      for(const x of [-.703,.703]){
        box(group,bronze,x,y,.746,.119,.112,.1,.028);
        box(group,steel,x,y,.8,.059,.058,.019,.009);
      }
    }
    glow(group,color,0,.514,0,3.3,2.35,.44).rotation.x=-Math.PI/2;
  }

  // Clones share geometry/materials, including when jumping between sessions.
  const templates=new Map();
  const colors={T1:'#32ffed',T2:'#ffb343'};
  const gap=4.15;
  const path=new T.CatmullRomCurve3([vec(1.18,.25,0),vec(1.59,.21,.06),
    vec(gap-1.59,.34,-.06),vec(gap-1.18,.25,0)]);
  const tube=new T.TubeGeometry(path,32,.013,6,false);
  function model(tier,future){
    const color=future?'#7292a6':colors[tier]||'#a2afbb';
    const key=color+(tier==='T2'?'glass':'');
    if(!templates.has(key)){
      const body=new T.Group(),link=new T.Group();
      rack(body,tier,color);
      const wire=new T.MeshBasicMaterial({color});
      for(const offset of [-.08,0,.08]){
        const strand=new T.Mesh(tube,wire);strand.position.z=offset;link.add(strand);
      }
      glow(link,color,gap/2,.28,0,2.7,.56,.54);
      glow(link,color,gap/2,.02,0,3,1.7,.36).rotation.x=-Math.PI/2;
      templates.set(key,{body,link});
    }
    return templates.get(key);
  }
  const pulse=new T.Group();
  const spark=glow(pulse,'white',0,0,0,.68,.68,1);
  glow(pulse,'white',0,0,0,.22,.22,1);
  scene.add(pulse);
  const trail=Array.from({length:7},(_,i)=>glow(scene,'white',0,0,0,.27,.19,.85-i*.1));
  const reduced=matchMedia('(prefers-reduced-motion: reduce)');
  let rows=[],active=0,objects=[],yaw=-.46,pitch=.43,zoom=1,frame=0;
  let start=0,duration=0,sourceX=0;
  function paint(now){
    frame=0;
    const w=host.clientWidth,h=host.clientHeight;
    if(!w||!h||host.hidden)return;
    const span=Math.max(10.8,(objects.length-1)*gap+3.5);
    const distance=Math.max(11.8,span*h/w*2.38,span*.7+6)/zoom;
    camera.aspect=w/h;
    const offset=Math.sin(yaw)*span*.092;
    camera.position.set(offset+Math.sin(yaw)*Math.cos(pitch)*distance,1.04+distance*Math.sin(pitch),Math.cos(yaw)*Math.cos(pitch)*distance);
    camera.lookAt(offset,1.04,0);camera.updateProjectionMatrix();camera.updateMatrixWorld();
    for(const {body,label} of objects){
      const p=vec(body.position.x,.26,1.01).project(camera);
      const margin=label.offsetWidth/2+2;
      label.style.left=clamp((p.x+1)*w/2,margin,w-margin)+'px';
      label.style.top=(1-p.y)*50+'%';
      label.style.transform='translate(-50%,-45%) rotate('+Math.atan(Math.sin(yaw)*Math.sin(pitch))*.8+'rad)';
    }
    const t=duration?clamp((now-start)/duration,0,1):1;
    pulse.visible=duration>0 && t<1 && !reduced.matches;
    trail.forEach((dot,i)=>{
      const behind=t-.019*(i+1);
      dot.visible=pulse.visible&&behind>=0;
      if(!dot.visible)return;
      dot.position.copy(path.getPoint(behind));dot.position.x+=sourceX;
      dot.quaternion.copy(camera.quaternion);
      dot.material.color.copy(spark.material.color);
    });
    if(pulse.visible){
      pulse.position.copy(path.getPoint(t));pulse.position.x+=sourceX;
      pulse.quaternion.copy(camera.quaternion);request();
    }
    renderer.render(scene,camera);
  }
  function request(){if(!frame)frame=requestAnimationFrame(paint)}
  function rebuild(){
    for(const {body,link,label} of objects){scene.remove(body,link);label.remove()}
    objects=[];
    // Keep labels readable and follow the selected stage for long sessions.
    const count=Math.min(rows.length,clamp(Math.floor(host.clientWidth/215),3,5));
    const u=floor.material.uniforms;
    u.count.value=count;
    const first=clamp(active-Math.floor(count/2),0,rows.length-count);
    for(let n=0;n<count;n++){
      const i=first+n,{tier,stage,time}=rows[i];
      const template=model(tier,i>active);
      const body=template.body.clone(),link=template.link.clone();
      body.position.x=(n-(count-1)/2)*gap;
      u.racks.value[n].copy(body.position);
      u.hues.value[n].set(i>active?0x142430:colors[tier]||0x34454d);
      link.position.x=body.position.x-gap;
      link.visible=n>0;
      scene.add(body,link);
      const label=document.createElement('button');
      label.type='button';label.className='rack-label';
      label.style.setProperty('--tier',colors[tier]||'#bacada');
      label.setAttribute('aria-pressed',String(i===active));
      label.textContent=stage+' · '+tier;
      const small=document.createElement('small');small.textContent=time;label.append(small);
      function focusStage(index){
        select(index);
        objects.find(o=>o.i===index)?.label.focus({preventScroll:true});
      }
      label.onclick=()=>focusStage(i);
      label.onkeydown=e=>{
        if(!['ArrowLeft','ArrowRight'].includes(e.key))return;
        e.preventDefault();
        focusStage(clamp(i+(e.key==='ArrowLeft'?-1:1),0,rows.length-1));
      };
      if(i===active)sourceX=link.position.x;
      host.append(label);objects.push({i,body,link,label});
    }
    request();
  }
  let lost=false;
  function update(index,ms){
    if(lost)return;
    const nodes=Array.from(track.children);
    rows=nodes.map(node=>({tier:node.dataset.tier,stage:node.querySelector('strong').textContent,time:node.querySelector('small').textContent}));
    active=index;duration=ms;start=performance.now();
    rebuild();
    spark.material.color.set(colors[rows[index].tier]||'#bacada');
  }
  function resize(){
    if(!host.clientWidth||!host.clientHeight)return;
    renderer.setPixelRatio(Math.min(Math.max(devicePixelRatio,1.5),2));
    renderer.setSize(host.clientWidth,host.clientHeight,false);
    rebuild();
  }
  const observer=new ResizeObserver(resize);
  observer.observe(host);
  let drag;
  canvas.onpointerdown=e=>{
    canvas.setPointerCapture(e.pointerId);
    drag={x:e.clientX,y:e.clientY,yaw,pitch};
  };
  canvas.onpointermove=e=>{
    if(!drag)return;
    yaw=clamp(drag.yaw+(drag.x-e.clientX)*.005,-.68,.68);
    pitch=clamp(drag.pitch+(e.clientY-drag.y)*.005,.12,.71);request();
  };
  canvas.onlostpointercapture=()=>{drag=null};
  canvas.onpointerup=e=>{
    if(!drag||Math.hypot(e.clientX-drag.x,e.clientY-drag.y)>5)return;
    const rect=canvas.getBoundingClientRect();
    const ray=new T.Raycaster();
    ray.setFromCamera(new T.Vector2(2*(e.clientX-rect.left)/rect.width-1,1-2*(e.clientY-rect.top)/rect.height),camera);
    const hit=ray.intersectObjects(objects.map(o=>o.body),true).find(h=>h.object.material.map!==halo);
    if(!hit)return;
    let target=hit.object;
    while(target.parent!==scene)target=target.parent;
    select(objects.find(o=>o.body===target).i);
  };
  function control(parent,text,name,action){
    const button=document.createElement('button');button.type='button';
    button.className='btn';button.textContent=text;button.setAttribute('aria-label',name);
    button.onclick=()=>{action();request()};parent.append(button);return button;
  }
  const controls=document.createElement('div');controls.className='rack-tools';
  control(controls,'+','Zoom in',()=>zoom=Math.min(1.4,zoom+.1));
  control(controls,'−','Zoom out',()=>zoom=Math.max(.65,zoom-.1));
  control(controls,'Reset view','Reset view',()=>{yaw=-.46;pitch=.43;zoom=1});
  toolbar.append(controls);
  const toggle=control(toolbar,'Graph','Switch replay view',()=>{
    host.hidden=!host.hidden;track.hidden=!host.hidden;controls.hidden=host.hidden;
    toggle.textContent=host.hidden?'3D view':'Graph';
    if(!host.hidden)resize();
  });
  canvas.addEventListener('webglcontextlost',()=>{
    lost=true;
    observer.disconnect();cancelAnimationFrame(frame);host.remove();controls.remove();toggle.remove();track.hidden=false;
  });
  track.hidden=true;host.hidden=false;resize();
  return update;
}
