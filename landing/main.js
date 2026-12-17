"use strict";

const select = s => document.querySelector(s);
// Reuse the inline project mark without a separate favicon request.
const mark = select(".brand svg").cloneNode(true);
mark.setAttribute("fill","none");
mark.setAttribute("stroke","#7ce1cc");
mark.setAttribute("stroke-width","3");
const icon = document.createElement("link");
icon.rel = "icon";
icon.href = "data:image/svg+xml," + encodeURIComponent(new XMLSerializer().serializeToString(mark));
document.head.append(icon);
const sections = [...document.querySelectorAll("section")];
const controls = [...document.querySelectorAll(".layers button")];
const tiers = [...document.querySelectorAll(".tabs button")];
const canvas = select("#world");
const reduce = matchMedia("(prefers-reduced-motion: reduce)");
let scene, current = -1;
// The still sequence also works on file: origins. Decode a bounded moving window.
const FRAME_COUNT = 190;
const film = select("#film");
const ctx = film.getContext("2d", {alpha:false});
const narrow = matchMedia("(max-width: 849px)");
const cache = new Map(), loadingFrames = new Set(), missing = new Set();
let wanted = 1, painted = 0, direction = 1, drawRequest = 0, generation = 0, active = true;
let lastDrawnFrame = 0, lastDrawnWidth = 0, lastDrawnHeight = 0;
// Detect pressure during actual scrubbing, not just on an idle display.
// Stay on the lighter set until reload to avoid repeatedly discarding the cache.
let lastScroll=scrollY, lightFrames=false, previousSeek=0, slowTicks=0;
let scheduledAt=0, lastScrollAt=0, warmUntil=0;
const decodeStart=performance.now();
const entrances=[];
function lighten(){
  lightFrames=true;
  if(!narrow.matches)clearFrames();
  // Under pressure spend the frame budget on the story instead of word tweens.
  for(const animation of entrances){
    animation.scrollTrigger?.kill(false,true);
    animation.progress(1).kill();
  }
  entrances.length=0;
}
function watchScrub(cost=0){
  if(lightFrames || reduce.matches || document.hidden)return;
  const now=performance.now();
  if(now<warmUntil){previousSeek=now;slowTicks=0;return;}
  if(!cost || cost>500){
    if(now-previousSeek>300)slowTicks=0;
    return;
  }
  const gap=now-previousSeek;
  previousSeek=now;
  if(gap>300){slowTicks=0;return;}
  if(cost>48)slowTicks+=cost>90?2:1;
  else slowTicks=Math.max(0,slowTicks-1);
  if(slowTicks>=5){
    lighten();
    fill();
  }
}
const pathFor = (n,small=narrow.matches || lightFrames) => "assets/" + (small ? "seq-m" : "seq") + "/" + String(n).padStart(4,"0") + ".webp";

// Project the moving optical signals through the exact dolly in build_scene.py.
// Drawing these after WebP decoding preserves sub-pixel light trails in both sets.
const lensKeys = [
  [-.45,-1.9,.78,.25,2,1.15,30],[.15,1,.57,.12,5,1.14,26],
  [-.55,3.7,1.25,.37,6.6,1.33,30],[-.28,6.55,1.14,1,9,1.2,32],
  [-.72,8.46,1.25,1.38,9.36,1.28,27],[.08,11.65,1.55,.04,14.42,1.55,30],
  [-.18,.9,1.28,0,8,1.45,21]
];

function signals(t,w,h){
  if(t>1.5)return;
  const i=Math.floor(t), u=t-i;
  const [a,b,c,d]=[-1,0,1,2].map(k=>lensKeys[Math.max(0,i+k)]);
  const [x,y,z,tx,ty,tz,mm]=b.map((q,j)=>{
    const p=a[j],r=c[j],s=d[j];
    return q+.5*u*(r-p+u*(2*p-5*q+4*r-s+u*(3*q-3*r+s-p)));
  });
  const az=Math.atan2(tx-x,ty-y), pitch=Math.atan2(tz-z,Math.hypot(tx-x,ty-y));
  function project([px,py,pz]){
    const along=(px-x)*Math.sin(az)+(py-y)*Math.cos(az);
    const depth=along*Math.cos(pitch)+(pz-z)*Math.sin(pitch);
    const scale=w*mm/(36*Math.max(.1,depth));
    return [w/2+scale*((px-x)*Math.cos(az)-(py-y)*Math.sin(az)),
      h/2-scale*((pz-z)*Math.cos(pitch)-along*Math.sin(pitch))];
  }
  const fibre=(distance,side)=>[side*.78+.05*Math.sin(2*distance),distance,.14+.06*Math.cos(1.4*distance)];
  ctx.save();
  ctx.translate((film.width-w)/2,(film.height-h)/2);
  ctx.globalCompositeOperation="lighter";
  const unit=w/1280;
  function light(point, amber=false, strength=1){
    const [cx,cy]=project(point);
    const radius=unit*(amber?18:13);
    const glow=ctx.createRadialGradient(cx,cy,0,cx,cy,radius);
    glow.addColorStop(0,"#fff");
    glow.addColorStop(.14,amber?"#ffad52c9":"#88fff1cb");
    glow.addColorStop(1,amber?"#ff923100":"#59e2e000");
    ctx.globalAlpha=strength;
    ctx.fillStyle=glow;
    ctx.fillRect(cx-radius,cy-radius,2*radius,2*radius);
  }
  if(t<.55){
    for(let j=0;j<8;j++)light(fibre(1+t*2.53-j*.042,1),false,.85-j*.1);
  }else{
    const rack=3.6;
    const k=Math.min(1, Math.max(0, (t-.55)/.82));
    const origin=fibre(rack-.7,1), port=[1.3,rack,.29];
    const path=f=>[origin[0]+(port[0]-origin[0])*f,origin[1]+.7*Math.sin(f*Math.PI/2),
      origin[2]+(port[2]-origin[2])*f*f];
    light(path(k),true);
    for(let j=0;j<9;j++)light(fibre(3.1+j*.58+1.8*k,j%2?1:-1),false,.42);
  }
  ctx.restore();
}

function targetCanvasSize(bitmap){
  const sourceScale=bitmap
    ? Math.max(bitmap.width/innerWidth,bitmap.height/innerHeight)
    : 1;
  // Cap backing buffer at 1x CSS pixels and never exceed the 1280x720 source ceiling.
  const scale=Math.min(1,sourceScale,1280/innerWidth,720/innerHeight);
  return [
    Math.max(1,Math.round(innerWidth*scale)),
    Math.max(1,Math.round(innerHeight*scale))
  ];
}

function paint(){
  const start=performance.now();
  const rafLag=scheduledAt?start-scheduledAt:0;
  scheduledAt=0;
  drawRequest=0;
  if(!active || document.hidden || !cache.size)return;
  let nearest=wanted;
  if(!cache.has(nearest)){
    if(reduce.matches && !missing.has(wanted))return;
    for(const n of cache.keys()){
      if(!cache.has(nearest) || Math.abs(wanted-n)<Math.abs(wanted-nearest))nearest=n;
    }
  }
  const bitmap=cache.get(nearest);
  const [width,height]=targetCanvasSize(bitmap);
  if(nearest===lastDrawnFrame && width===lastDrawnWidth && height===lastDrawnHeight)return;
  drawImage(bitmap,nearest,width,height);
  const drawCost=performance.now()-start;
  if(start-lastScrollAt<200){
    watchScrub(Math.max(rafLag,drawCost));
  }
  if(lightFrames && !narrow.matches && nearest===wanted){
    clearTimeout(refine);
    refine=setTimeout(()=>restoreDetail(nearest,generation),220);
  }
}

// Keep the lighter stream under pressure but restore the full desktop still at rest.
let refine=0;
async function restoreDetail(n,version){
  if(!active || document.hidden || n!==wanted || version!==generation)return;
  const image=new Image();
  image.decoding="async";
  image.src=pathFor(n,false);
  try { await image.decode(); } catch { return; }
  if(active && !document.hidden && n===wanted && version===generation){
    const [width,height]=targetCanvasSize(image);
    drawImage(image,n,width,height);
  }
}
function drawImage(bitmap,nearest,width,height){
  if(width===undefined || height===undefined)[width,height]=targetCanvasSize(bitmap);
  if(film.width!==width || film.height!==height){
    film.width=width;
    film.height=height;
  }
  const k=Math.max(film.width/bitmap.width,film.height/bitmap.height);
  const w=bitmap.width*k, h=bitmap.height*k;
  ctx.drawImage(bitmap,(film.width-w)*.5,(film.height-h)*.5,w,h);
  signals((nearest-1)*6/(FRAME_COUNT-1),w,h);
  painted=nearest;
  lastDrawnFrame=nearest;
  lastDrawnWidth=width;
  lastDrawnHeight=height;
  film.dataset.frame=String(nearest);
  if(!film.classList.contains("ready")){
    film.classList.add("ready");
    performance.mark("story-frame");
    warmUntil=performance.now()+1800;
    // A stalled poster decode should not queue a full desktop window.
    if(!reduce.matches && !document.hidden && performance.now()-decodeStart>4500 && !lightFrames){
      lighten();
    }
    fill();
    position(scrollY);
  }
}

function schedule(){
  if(!drawRequest && active && !document.hidden){
    scheduledAt=performance.now();
    drawRequest=requestAnimationFrame(paint);
  }
}

async function decode(n, version){
  loadingFrames.add(n);
  try {
    const image=new Image();
    image.decoding="async";
    const small=narrow.matches || lightFrames;
    image.src=pathFor(n,small);
    try {
      await image.decode();
    } catch {
      if(version!==generation)return;
      image.src=pathFor(n,!small);
      await image.decode();
    }
    if(version!==generation)return;
    const bitmap=!lightFrames && window.createImageBitmap ? await createImageBitmap(image).catch(()=>image) : image;
    if(version!==generation){bitmap.close?.();return;}
    // Fallback renditions can mix desktop and mobile frames in one cache.
    const bytes=frame=>frame.width*frame.height*4;
    let total=bytes(bitmap);
    for(const frame of cache.values())total+=bytes(frame);
    while(cache.size>=36 || (cache.size && total>48*1024*1024)) {
      let farthest;
      for(const id of cache.keys())
        if(farthest===undefined || Math.abs(id-wanted)>Math.abs(farthest-wanted)) farthest=id;
      total-=bytes(cache.get(farthest));
      cache.get(farthest).close?.();
      cache.delete(farthest);
    }
    cache.set(n,bitmap);
    film.dataset.decodedBytes=String(total);
    if(painted!==wanted)schedule();
  } catch {
    if(version===generation){
      missing.add(n);
      if(n===wanted)schedule();
    }
  } finally {
    if(version===generation){
      loadingFrames.delete(n);
      fill();
    }
  }
}
function fill(){
  if(document.hidden || !active || loadingFrames.size>=(lightFrames?1:4))return;
  // If both renditions fail, a nearby still can start the story even on reduced motion.
  if(missing.has(wanted)){
    for(const n of [wanted+1,wanted-1,wanted+2,wanted-2]){
      if(n<1 || n>FRAME_COUNT || missing.has(n))continue;
      if(!cache.has(n) && !loadingFrames.has(n))decode(n,generation);
      return;
    }
    return;
  }
  if(lightFrames && canvas.dataset.quality==="STATIC"){
    if(!loadingFrames.size && !cache.has(wanted) && !missing.has(wanted))decode(wanted,generation);
    return;
  }
  if(cache.has(wanted) && reduce.matches)return;
  // Give the target priority on fast jumps. Stop as soon as the queue is full.
  function enqueue(n){
    if(n>0 && n<=FRAME_COUNT && !cache.has(n) && !loadingFrames.has(n) && !missing.has(n))
      decode(n,generation);
    return loadingFrames.size>=(lightFrames?1:4);
  }
  if(enqueue(wanted))return;
  if(!reduce.matches && film.classList.contains("ready")){
    for(let i=1;i<=(lightFrames?2:3);i++){
      if(enqueue(wanted+direction*i))break;
      if(i===1 && enqueue(wanted-direction))break;
    }
  }
}
function seek(p) {
  if(scrollY!==lastScroll)lastScrollAt=performance.now();
  lastScroll=scrollY;
  const next=1+Math.round((FRAME_COUNT-1)*Math.min(1,Math.max(0,p/(sections.length-1))));
  if(next!==wanted){
    clearTimeout(refine);
    direction=Math.sign(next-wanted)||direction;
    wanted=next;
    schedule();
    fill();
  }
}
function clearFrames(){
  clearTimeout(refine);
  generation++;
  cache.forEach(b=>b.close?.());
  cache.clear();loadingFrames.clear();missing.clear();
  painted=0;
  lastDrawnFrame=0;
}
function fit(){
  painted=0;
  lastDrawnFrame=0;
  lastDrawnWidth=0;
  lastDrawnHeight=0;
  schedule();
  fill();
}
narrow.addEventListener("change",()=>{clearFrames();fit();});
window.addEventListener("resize",fit);
document.addEventListener("visibilitychange",()=>{previousSeek=slowTicks=scheduledAt=0;if(!document.hidden){schedule();fill();}});
window.addEventListener("pagehide",e=>{if(!e.persisted){active=false;clearFrames();}});
fit();

const track=select("#track");
const chapterMap=select("#chapter-map");
const chapters=select("#chapters");
const chapterCount=select("#chapter-count");
const chapterTitle=sections.map(section=>section.querySelector("h1,h2").textContent.trim());
const chapterLinks=sections.map((section,index)=>{
  const link=document.createElement("a");
  link.href="#"+section.id;
  const number=document.createElement("span");
  number.textContent=String(index+1).padStart(2,"0");
  link.append(number,chapterTitle[index]);
  return chapterMap.querySelector("nav").appendChild(link);
});
chapters.hidden=false;
chapters.onclick=()=>{
  chapterMap.showModal();
  chapterLinks[current]?.focus();
};
select("#close-map").onclick=()=>chapterMap.close();
chapterMap.addEventListener("click",event=>{
  if(event.target===chapterMap)chapterMap.close();
});
const ticks=sections.map(section=>{
  const link=document.createElement("a");
  link.href="#"+section.id;
  link.setAttribute("aria-label",section.querySelector(".eyebrow").textContent.trim());
  return track.appendChild(link);
});

const diagrams = [...document.querySelectorAll(".drawing")];
function diagram(index) {
  diagrams.forEach((group,i) => group.classList.toggle("active",i===index));
  if (!reduce.matches && canvas.hidden) {
    gsap.fromTo(diagrams[index].querySelectorAll("path,rect,ellipse"),{drawSVG:"0%"},
      {drawSVG:"100%",duration:.72,ease:"power3.out",overwrite:true});
  }
}

// Hardware previews never open or replace the reader's explanation.
let layer=0, unit=-1;
function highlight(index) {
  if(layer===index)return;
  layer=index;
  document.querySelectorAll(".slice").forEach((s,i)=>s.classList.toggle("selected",i===index));
  const plate=select("#plate");
  plate.textContent=controls[index].textContent;
  plate.style.setProperty("--rack",index);
  scene?.update({layer:index});
}
function focusUnit(index){
  if(index<0)index=units.findIndex(b=>b.getAttribute("aria-expanded")==="true");
  if(index===unit)return;
  unit=index;
  scene?.update({unit:index});
}
const units=[...document.querySelectorAll(".units button")];
let litBlade=-1;
function showBlade(index){
  if(litBlade===index)return;
  units[litBlade]?.classList.remove("lit");
  units[index]?.classList.add("lit");
  litBlade=index;
}
const replayRoute=select("#route-play");
const routeCaption=select("#route-caption");
const routes=["Keep T1","Upgrade to T2","Fallback · new session stays at T1"];
select(".route-notes").addEventListener("toggle",()=>{
  measure();
  updateScrollRange();
  if(!reduce.matches)ScrollTrigger.refresh();
});
let routingTween;
function playRoute(){
  routingTween?.kill();
  if(!scene || reduce.matches || canvas.dataset.quality==="STATIC")return;
  unit=-1;
  scene.update({unit});
  const pulse={routing:0};
  routingTween=gsap.to(pulse,{routing:1,duration:8.4,ease:"none",
    onUpdate:()=>{
      const caption=routes[Math.min(2,Math.floor(pulse.routing*3))];
      if(routeCaption.textContent!==caption)routeCaption.textContent=caption;
      scene?.update({routing:pulse.routing});
    }});
}
replayRoute.onclick=playRoute;
const morph={tier:0};
function compareTier(index){
  select(".overlay").classList.toggle("selected",index===1);
  if(reduce.matches || canvas.dataset.quality==="STATIC"){
    morph.tier=index;
    scene?.update({tier:index});
  }else gsap.to(morph,{tier:index,duration:.42,overwrite:true,
    onUpdate:()=>scene?.update({tier:morph.tier})});
}

function disclosures(buttons,preview){
  const section=buttons[0].closest("section");
  const panels=buttons.map(b=>document.getElementById(b.getAttribute("aria-controls")));
  let open=-1;
  function toggle(i){
    const height=section.offsetHeight;
    if(open!==-1){
      panels[open].hidden=true;
      buttons[open].setAttribute("aria-expanded","false");
    }
    open=i===open?-1:i;
    if(open!==-1){
      panels[i].hidden=false;
      buttons[i].setAttribute("aria-expanded","true");
      preview(i);
    }
    if(section.offsetHeight!==height){
      measure();
      updateScrollRange();
      if(!reduce.matches)ScrollTrigger.refresh();
    }
  }
  buttons.forEach((button,i)=>{
    button.addEventListener("click",()=>toggle(i));
    button.addEventListener("keydown",event=>{
      if(event.key==="Escape" && open!==-1)toggle(open);
    });
    if(buttons!==tiers){
      for(const event of ["mouseenter","focus"])button.addEventListener(event,()=>preview(i));
    }
  });
}
disclosures(controls,highlight);
disclosures(units,i=>focusUnit(i));
disclosures(tiers,compareTier);

function fallback() {
  routingTween?.kill();
  replayRoute.hidden=true;
  scene?.dispose();
  scene = null;
  canvas.hidden = true;
  select("#fallback").removeAttribute("hidden");
  diagram(Math.max(0,current));
}
// Defer WebGL until the interaction approaches the viewport.
let measuredMedian = Infinity;
if (!reduce.matches) {
  const samples=[];
  let last=0, warmup=8, skips=0;
  requestAnimationFrame(function sample(t){
    if(document.hidden){
      last=0;
      requestAnimationFrame(sample);
      return;
    }
    if(warmup>0){
      warmup--;
      last=t;
      requestAnimationFrame(sample);
      return;
    }
    if(last){
      const dt=t-last;
      if(dt<120 || skips>=6)samples.push(dt);
      else skips++;
    }
    last=t;
    if(samples.length<12) requestAnimationFrame(sample);
    else {
      samples.sort((a,b)=>a-b);
      measuredMedian=(samples[5]+samples[6])*.5;
      position(scrollY);
    }
  });
}
function inspect() {
  if(scene || canvas.hidden)return;
  try {
    scene = window.createStory(canvas, highlight, lightFrames ? Infinity : measuredMedian, focusUnit, showBlade);
    if (!scene) fallback();
    else scene.update({
      unit,layer,tier:morph.tier
    });
  } catch { fallback(); }
}
canvas.addEventListener("webglcontextlost", fallback);

let stops;
function measure() {
  stops = sections.map(section => section.offsetTop);
}
function position(y) {
  let index = 0;
  while (index < stops.length-1 && stops[index+1] <= y) index++;
  const fraction = index === stops.length-1 ? 0 : (y-stops[index])/(stops[index+1]-stops[index]);
  const p = index + Math.max(0,fraction);
  const chapter = Math.round(p);
  seek(reduce.matches || Math.abs(p-chapter)<.002 ? chapter : p);
  const inspecting = chapter<5 && (reduce.matches || (measuredMedian!==Infinity && (film.classList.contains("ready") || missing.size)));
  const chapterChanged=chapter !== current || (inspecting && !canvas.classList.contains("inspect"));
  if (chapterChanged) {
    if(inspecting) inspect();
    canvas.classList.toggle("inspect",inspecting);
    select("#fallback").style.visibility=inspecting?"visible":"hidden";
    current = chapter;
    if (canvas.hidden) diagram(chapter);
    track.querySelector("[aria-current]")?.removeAttribute("aria-current");
    ticks[chapter].setAttribute("aria-current","step");
    chapterMap.querySelector("[aria-current]")?.removeAttribute("aria-current");
    chapterLinks[chapter].setAttribute("aria-current","step");
    chapterCount.textContent=String(chapter+1).padStart(2,"0")+" / "+String(sections.length).padStart(2,"0");
    const next = select(".next");
    next.href = "#" + sections[(chapter+1)%sections.length].id;
    next.textContent = chapter === sections.length-1 ? "↑  Back to start" : "↓  "+ticks[chapter+1].getAttribute("aria-label");
    scene?.update({enabled:inspecting});
    routingTween?.kill();
    if(chapter===3 && inspecting && scene && !reduce.matches)playRoute();
    if (reduce.matches && inspecting) scene?.update({progress:chapter,still:true});
  }
  if(!reduce.matches && inspecting && !canvas.hidden){
    const hideReplay=canvas.dataset.quality==="STATIC";
    if(replayRoute.hidden!==hideReplay){
      replayRoute.hidden=hideReplay;
      measure();
      updateScrollRange();
    }
    // Fade across a narrow band around the cut, tied to scroll in both directions.
    const distance=Math.abs(p-chapter);
    const opacity=distance<.39?"1":String(Math.round((.5-distance)*900)/100);
    if(canvas.style.opacity!==opacity)canvas.style.opacity=opacity;
  }else if(canvas.style.opacity)canvas.style.removeProperty("opacity");
  if (!reduce.matches && inspecting && (canvas.dataset.quality!=="STATIC" || chapterChanged)) {
    scene?.update({progress:p,pressure:lightFrames && p>0 && p<4.5});
  }
}

const progress=select("#progress");
let scrollRange=1;
function updateScrollRange(){
  scrollRange=Math.max(1,document.documentElement.scrollHeight-innerHeight);
}
function updateProgress(y){
  if(progress)progress.style.transform=`scaleX(${Math.min(1,Math.max(0,y/scrollRange))})`;
}

measure();
updateScrollRange();
position(scrollY);
updateProgress(scrollY);
reduce.addEventListener("change", () => location.reload());

for (const link of document.querySelectorAll('a[href^="#"]')) {
  link.addEventListener("click", event => {
    event.preventDefault();
    if(chapterMap.open)chapterMap.close();
    const destination = select(link.hash);
    const heading = destination.querySelector("h1,h2") || destination;
    heading.tabIndex = -1;
    heading.focus({preventScroll:true});
    const behavior = (reduce.matches || link.matches(".skip")) ? "auto" : "smooth";
    window.scrollTo({top: destination.offsetTop, behavior});
  });
}

if (reduce.matches) {
  window.addEventListener("scroll", () => {
    position(scrollY);
  }, {passive:true});
  window.addEventListener("resize", () => {
    measure();
    updateScrollRange();
    position(scrollY);
  });
} else {
  gsap.registerPlugin(ScrollTrigger, SplitText, DrawSVGPlugin);
  const loading = select("#loading");
  loading.hidden = false;
  const complete = () => {
    loading.hidden = true;
    intro.progress(1);
  };
  loading.addEventListener("click",complete);
  select(".skip").addEventListener("click",complete);
  const intro = gsap.from(".veil",{opacity:0,duration:.8,ease:"expo.out",
    onComplete:()=>{loading.hidden=true;}});
  setTimeout(()=>{loading.hidden=true;},1000);
  if (matchMedia("(hover:hover) and (pointer:fine)").matches) {
    for(const button of document.querySelectorAll(".open")){
      button.addEventListener("pointermove", e=>{
        if(e.pointerType!=="mouse")return;
        const r=button.getBoundingClientRect();
        gsap.to(button,{x:(e.clientX-r.left-r.width/2)*.08,y:(e.clientY-r.top-r.height/2)*.13,
          duration:.25,overwrite:true,ease:"power3.out"});
      });
      button.addEventListener("pointerleave",()=>gsap.to(button,{x:0,y:0,duration:.3,overwrite:true}));
    }
  }
  document.fonts.ready.then(()=>{updateScrollRange();ScrollTrigger.refresh();});

  // Single lightweight playhead loop driven strictly by native window.scrollY.
  // Native scrolling already interpolates wheel, touch and chapter navigation.
  // Follow the actual scroll position without chasing it after input stops.
  let scrollRaf=0;
  function stepScroll(){
    scrollRaf=0;
    if(document.hidden)return;
    const y=scrollY;
    position(y);
    updateProgress(y);
  }
  function wakeScroll(){
    if(!document.hidden && !scrollRaf){
      scrollRaf=requestAnimationFrame(stepScroll);
    }
  }
  window.addEventListener("scroll",wakeScroll,{passive:true});
  window.addEventListener("resize",()=>{
    measure();
    updateScrollRange();
    wakeScroll();
  });

  const line = select("#command"), text = line.textContent;
  const typing = {n:0};
  line.textContent = "";
  const commandTween=gsap.to(typing,{n:text.length,duration:1.65,ease:"none",onUpdate:()=>{
    const next=text.slice(0,Math.round(typing.n));
    if(line.textContent!==next){line.textContent=next;if(current===0 && canvas.dataset.quality!=="STATIC")scene?.update({});}
  },scrollTrigger:{trigger:"#arrival",start:"top bottom",end:"bottom top",toggleActions:"play pause resume pause"}});
  const retype=select("#retype");
  retype.hidden=false;
  retype.onclick=()=>commandTween.restart();
  sections.forEach(section => {
    const heading = section.querySelector("h1,h2");
    const split = SplitText.create(heading,{type:"lines,words",linesClass:"headline-line"});
    entrances.push(gsap.from(split.words,{y:18,stagger:.07,duration:.7,ease:"power3.out",
      scrollTrigger:{trigger:section,start:"top 80%",once:true}}));
  });
  gsap.from(".meter div",{scaleX:0,scrollTrigger:{trigger:"#decision",start:"top 62%",end:"top 12%",scrub:true}});
  const reveals=new IntersectionObserver(entries=>{
    for(const {target,isIntersecting} of entries){
      if(!isIntersecting)continue;
      if(!lightFrames)target.classList.add("revealed");
      reveals.unobserve(target);
    }
  },{rootMargin:"0px 0px -8% 0px"});
  document.querySelectorAll(".ledger-key, .findings article").forEach(el=>reveals.observe(el));
  const pointer={x:0,y:0};
  window.addEventListener("pointermove", e => {
    if(performance.now()-lastScrollAt<120 || !canvas.classList.contains("inspect") || e.pointerType !== "mouse" || innerWidth<850 || !scene || canvas.dataset.quality==="STATIC")return;
    gsap.to(pointer,{x:e.clientX/innerWidth-.5,y:e.clientY/innerHeight-.5,duration:.42,overwrite:true,
      onUpdate:()=>scene?.update({x:pointer.x,y:pointer.y})});
  });
  document.addEventListener("visibilitychange",()=>{
    if(document.hidden){
      if(scrollRaf){cancelAnimationFrame(scrollRaf);scrollRaf=0;}
    }else{
      wakeScroll();
    }
  });
  window.addEventListener("pagehide",e=>{
    if(!e.persisted){
      reveals.disconnect();
      if(scrollRaf){cancelAnimationFrame(scrollRaf);scrollRaf=0;}
      ScrollTrigger.killAll();
    }
  });
}
window.addEventListener("pagehide",e=>{if(!e.persisted)scene?.dispose();});
