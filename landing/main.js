"use strict";

const buttons = document.querySelectorAll(".tabs button");
for (const button of buttons) {
  button.addEventListener("click", () => {
    for (const option of buttons) {
      option.setAttribute("aria-pressed", String(option === button));
      document.getElementById(option.getAttribute("aria-controls")).hidden = option !== button;
    }
  });
}

const motion = window.matchMedia("(prefers-reduced-motion: no-preference)");
function enableMotion() {
  if (!motion.matches) return;
  motion.removeEventListener("change", enableMotion);
  // Keep the reduced-motion page entirely static, including the animation engine.
  for (const file of ["gsap.min.js", "ScrollTrigger.min.js"]) {
    const script = document.createElement("script");
    script.async = false;
    script.src = "assets/" + file;
    if (file === "ScrollTrigger.min.js") script.onload = animate;
    document.head.appendChild(script);
  }
}
motion.addEventListener("change", enableMotion);
enableMotion();

function animate() {
  gsap.registerPlugin(ScrollTrigger);
  motion.addEventListener("change", () => gsap.globalTimeline.paused(!motion.matches));
  const command = document.querySelector("#command");
  const line = command.textContent;
  gsap.matchMedia().add("(prefers-reduced-motion: no-preference)", () => {
    gsap.to("#progress", {scaleX: 1, ease: "none", scrollTrigger: {
      trigger: "main", start: "top top", end: "bottom bottom", scrub: true
    }});
    const cursor = {length: 0};
    gsap.to(cursor, {
      length: line.length, duration: 1.6, ease: "none",
      onUpdate: () => {command.textContent = line.slice(0, Math.round(cursor.length));},
      scrollTrigger: {trigger: ".terminal", start: "top 98%", toggleActions: "play pause resume pause"}
    });
    function reveal(target, from) {
      gsap.from(target, {...from, scrollTrigger: {
        trigger: target, start: "top 94%", end: "top 62%", scrub: true
      }});
    }
    reveal(".meter div", {scaleX: 0});
    reveal("#personas .panel", {y: 28});
    reveal(".flow .route", {strokeDasharray: 220, strokeDashoffset: 220});
    reveal("dl div", {x: -14, stagger: .15});
    reveal("article", {y: 24, stagger: .15});
    return () => {command.textContent = line;};
  });
}
