"use strict";

const select = s => document.querySelector(s);
const sections = [...document.querySelectorAll("section")];
const controls = [...document.querySelectorAll(".layers button")];
const tiers = [...document.querySelectorAll(".tabs button")];
const canvas = select("#world");
const reduce = matchMedia("(prefers-reduced-motion: reduce)");
let scene, scroll, current = -1;
const ticks = sections.map(() => select("#track").appendChild(document.createElement("span")));

function highlight(index) {
  controls.forEach((b,i) => b.setAttribute("aria-pressed", String(index === i)));
  select("#note").textContent = controls[index].dataset.note;
  scene?.update({layer:index});
}
controls.forEach((b,i) => {
  for (const event of ["focus","mouseenter","click"]) b.addEventListener(event, () => highlight(i));
});
const morph = {tier:0};
tiers.forEach((button,index) => button.addEventListener("click", () => {
  tiers.forEach(b => {
    b.setAttribute("aria-pressed", String(b === button));
    document.getElementById(b.getAttribute("aria-controls")).hidden = b !== button;
  });
  if (reduce.matches) scene?.update({tier:index});
  else gsap.to(morph, {tier:index, duration:.55, overwrite:true,
    onUpdate: () => scene?.update({tier:morph.tier})});
}));

function fallback() {
  scene?.dispose();
  scene = null;
  canvas.hidden = true;
  select("#fallback").removeAttribute("hidden");
}
try {
  scene = window.createStory(canvas, highlight);
  if (!scene) fallback();
} catch { fallback(); }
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
  if (chapter !== current) {
    current = chapter;
    ticks.forEach((tick,i) => tick.classList.toggle("current", i === current));
    const next = select(".next");
    next.href = "#" + sections[(chapter+1)%sections.length].id;
    next.textContent = chapter === sections.length-1 ? "↑  Back to start" : "↓  Follow the session";
    if (reduce.matches) scene?.update({progress:chapter,still:true});
  }
  if (!reduce.matches) scene?.update({progress:p});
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
  gsap.registerPlugin(ScrollTrigger, SplitText);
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
    scrollTrigger:{start:0,end, scrub:true,invalidateOnRefresh:true,onRefreshInit:measure}});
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
    const split = SplitText.create(heading,{type:"words"});
    gsap.from(split.words,{y:18,stagger:.07,duration:.7,ease:"power3.out",
      scrollTrigger:{trigger:section,start:"top 80%",once:true}});
  });
  gsap.from(".meter div",{scaleX:0,scrollTrigger:{trigger:"#decision",start:"top 62%",end:"top 12%",scrub:true}});
  const pointer={x:0,y:0};
  window.addEventListener("pointermove", e => {
    if(e.pointerType !== "mouse" || innerWidth<850 || !scene)return;
    gsap.to(pointer,{x:e.clientX/innerWidth-.5,y:e.clientY/innerHeight-.5,duration:.42,overwrite:true,
      onUpdate:()=>scene?.update({x:pointer.x,y:pointer.y})});
  });
  document.addEventListener("visibilitychange",()=>{
    if(document.hidden) gsap.ticker.remove(tick);
    else gsap.ticker.add(tick);
  });
  window.addEventListener("pagehide",e=>{
    if(!e.persisted){gsap.ticker.remove(tick);scroll.destroy();ScrollTrigger.killAll();}
  });
}
window.addEventListener("pagehide",e=>{if(!e.persisted)scene?.dispose();});
