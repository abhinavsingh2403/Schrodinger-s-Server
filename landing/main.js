"use strict";

const select = s => document.querySelector(s);
const sections = [...document.querySelectorAll("section")];
const controls = [...document.querySelectorAll(".layers button")];
const tiers = [...document.querySelectorAll(".tabs button")];
const canvas = select("#world");
const reduce = matchMedia("(prefers-reduced-motion: reduce)");
let scene, scroll, current = -1;
const ticks = sections.map(() => select("#track").appendChild(document.createElement("span")));

const diagrams = [...document.querySelectorAll(".drawing")];
function diagram(index) {
  diagrams.forEach((group,i) => group.classList.toggle("active",i===index));
  if (!reduce.matches && canvas.hidden) {
    gsap.fromTo(diagrams[index].querySelectorAll("path,rect,ellipse"),{drawSVG:"0%"},
      {drawSVG:"100%",duration:.72,ease:"power3.out",overwrite:true});
  }
}

function highlight(index) {
  document.querySelectorAll(".slice").forEach((s,i)=>s.classList.toggle("selected", i===index));
  controls.forEach((b,i) => b.setAttribute("aria-pressed", String(index === i)));
  select("#note").textContent = controls[index].dataset.note;
  scene?.update({layer:index});
}
controls.forEach((b,i) => {
  for (const event of ["focus","mouseenter","click"]) b.addEventListener(event, () => highlight(i));
});
highlight(0);
const morph = {tier:0};
tiers.forEach((button,index) => button.addEventListener("click", () => {
  tiers.forEach(b => {
    b.setAttribute("aria-pressed", String(b === button));
    document.getElementById(b.getAttribute("aria-controls")).hidden = b !== button;
  });
  select(".overlay").classList.toggle("selected",index===1);
  if (reduce.matches) scene?.update({tier:index});
  else gsap.to(morph, {tier:index, duration:.55, overwrite:true,
    onUpdate: () => scene?.update({tier:morph.tier})});
}));

function fallback() {
  scene?.dispose();
  scene = null;
  canvas.hidden = true;
  select("#fallback").removeAttribute("hidden");
  diagram(Math.max(0,current));
}
try {
  scene = window.createStory(canvas, highlight);
  if (!scene) fallback();
} catch { fallback(); }
canvas.addEventListener("webglcontextlost", fallback);

let stops, lastPosition=0;
function measure() {
  stops = sections.map(section => section.offsetTop);
}
function position(y) {
  let index = 0;
  while (index < stops.length-1 && stops[index+1] <= y) index++;
  const fraction = index === stops.length-1 ? 0 : (y-stops[index])/(stops[index+1]-stops[index]);
  const p = index + Math.max(0,fraction);
  const chapter = Math.round(p);
  if (chapter !== current) {
    current = chapter;
    if (canvas.hidden) diagram(chapter);
    ticks.forEach((tick,i) => tick.classList.toggle("current", i === current));
    const next = select(".next");
    next.href = "#" + sections[(chapter+1)%sections.length].id;
    next.textContent = chapter === sections.length-1 ? "↑  Back to start" : "↓  Follow the session";
    if (reduce.matches) scene?.update({progress:chapter,still:true});
  }
  if (!reduce.matches) {
    const velocity = Math.max(-1,Math.min(1,(p-lastPosition)*16));
    scene?.update({progress:p,velocity});
    lastPosition=p;
  }
}
measure();
position(scrollY);
window.addEventListener("resize", () => { measure(); position(scrollY); });
reduce.addEventListener("change", () => location.reload());

for (const link of document.querySelectorAll('a[href^="#"]')) {
  link.addEventListener("click", event => {
    event.preventDefault();
    const destination = select(link.hash);
    destination.tabIndex = -1;
    destination.focus({preventScroll:true});
    if (scroll) scroll.scrollTo(destination, {immediate:link.matches(".skip")});
    else window.scrollTo(0,destination.offsetTop);
  });
}

if (reduce.matches) {
  window.addEventListener("scroll", () => position(scrollY), {passive:true});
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
  const intro = gsap.from(".scope",{scale:.78,opacity:0,duration:.8,ease:"expo.out",
    onComplete:()=>{loading.hidden=true;}});
  setTimeout(()=>{loading.hidden=true;},1000);
  if (matchMedia("(hover:hover) and (pointer:fine)").matches) {
    const ring = select("#cursor");
    window.addEventListener("pointermove", e=>{
      if (e.pointerType!=="mouse") return;
      ring.hidden=false;
      gsap.to(ring,{x:e.clientX,y:e.clientY,duration:.13,overwrite:true});
    });
    document.documentElement.addEventListener("pointerleave",()=>{ring.hidden=true;});
    for(const button of document.querySelectorAll(".open,.tabs button,.layers button")){
      button.addEventListener("pointermove", e=>{
        if(e.pointerType!=="mouse")return;
        const r=button.getBoundingClientRect();
        gsap.to(button,{x:(e.clientX-r.left-r.width/2)*.08,y:(e.clientY-r.top-r.height/2)*.13,
          duration:.25,overwrite:true,ease:"power3.out"});
      });
      button.addEventListener("pointerleave",()=>gsap.to(button,{x:0,y:0,duration:.3,overwrite:true}));
    }
  }
  document.fonts.ready.then(()=>ScrollTrigger.refresh());
  scroll = new Lenis({autoRaf:false, duration:.95});
  scroll.on("scroll", ScrollTrigger.update);
  // Stop feeding the scroll integrator at rest. Native scrolling still drives ScrollTrigger.
  const tick = t => {
    scroll.raf(t*1000);
    if (!scroll.isScrolling) gsap.ticker.remove(tick);
  };
  const wake = () => {
    if (!document.hidden) gsap.ticker.add(tick);
  };
  scroll.on("virtual-scroll", wake);
  document.querySelectorAll('a[href^="#"]').forEach(a => a.addEventListener("click", wake));
  gsap.ticker.lagSmoothing(0);
  gsap.ticker.add(tick);
  const playhead = {y:scrollY};
  const end = () => document.documentElement.scrollHeight-innerHeight;
  gsap.fromTo(playhead,{y:0},{y:end,ease:"none",onUpdate:() => position(playhead.y),
    scrollTrigger:{start:0,end, scrub:.32,invalidateOnRefresh:true,onRefreshInit:measure}});
  gsap.to("#progress",{scaleX:1,ease:"none",scrollTrigger:{start:0,end,scrub:true}});
  const line = select("#command"), text = line.textContent;
  const typing = {n:0};
  line.textContent = "";
  gsap.to(typing,{n:text.length,duration:1.65,ease:"none",onUpdate:()=>{
    line.textContent=text.slice(0,Math.round(typing.n));
    scene?.update({intro:typing.n/text.length});
  },scrollTrigger:{trigger:"#arrival",start:"top bottom",end:"bottom top",toggleActions:"play pause resume pause"}});
  sections.forEach(section => {
    const heading = section.querySelector("h1,h2");
    const split = SplitText.create(heading,{type:"lines,words",linesClass:"headline-line"});
    gsap.from(split.words,{y:18,stagger:.07,duration:.7,ease:"power3.out",
      scrollTrigger:{trigger:section,start:"top 80%",once:true}});
  });
  gsap.from(".meter div",{scaleX:0,scrollTrigger:{trigger:"#decision",start:"top 62%",end:"top 12%",scrub:true}});
  const pointer={x:0,y:0};
  window.addEventListener("pointermove", e => {
    if(e.pointerType !== "mouse" || innerWidth<850 || !scene || canvas.dataset.quality==="STATIC")return;
    gsap.to(pointer,{x:e.clientX/innerWidth-.5,y:e.clientY/innerHeight-.5,duration:.42,overwrite:true,
      onUpdate:()=>scene?.update({x:pointer.x,y:pointer.y})});
  });
  document.addEventListener("visibilitychange",()=>{
    if(document.hidden) {
      gsap.ticker.remove(tick);
      scroll.stop();
    } else {
      scroll.start();
      scroll.scrollTo(scrollY,{immediate:true});
      position(scrollY);
      wake();
    }
  });
  window.addEventListener("pagehide",e=>{
    if(!e.persisted){gsap.ticker.remove(tick);scroll.destroy();ScrollTrigger.killAll();}
  });
}
window.addEventListener("pagehide",e=>{if(!e.persisted)scene?.dispose();});
