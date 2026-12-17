"""Offline, content and source checks for the standalone story."""
from html.parser import HTMLParser
from pathlib import Path
import re
import unittest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
HTML = (HERE / "index.html").read_text(encoding="utf8")
DASHBOARD = "http:" + "//127.0.0.1:8080"


class Story(HTMLParser):
    """Pair visible text with its next source note, excluding layout attributes."""

    def __init__(self):
        super().__init__()
        self.groups = []
        self.pending = []
        self.links = []
        self.feed(HTML)

    def handle_starttag(self, tag, attrs):
        for key, value in attrs:
            if key in ("src", "href"):
                self.links.append((tag, value))

    def handle_data(self, data):
        if data.startswith("Source:"):
            paths = [p.strip() for p in data.removeprefix("Source:").split("·")]
            self.groups.append((" ".join(self.pending), paths))
            self.pending.clear()
        else:
            self.pending.append(data)


class TestStory(unittest.TestCase):
    def test_files(self):
        for name in ("index.html", "style.css", "main.js", "test_landing.py",
                     "src/scene.js", "assets/scene.bundle.js", "assets/SplitText.min.js",
                     "assets/lenis.min.js", "assets/lenis-LICENSE.txt", "assets/three-LICENSE.txt",
                     "assets/DrawSVGPlugin.min.js", "assets/manrope.woff2",
                     "assets/manrope-LICENSE.txt", "assets/CREDITS.txt", "assets/gsap.min.js", "assets/ScrollTrigger.min.js",
                     "assets/LICENSE.txt", "assets/VERSIONS.txt"):
            self.assertGreater((HERE / name).stat().st_size, 0)

    def test_offline(self):
        for tag, link in Story().links:
            if link.startswith("#") or (tag == "a" and link == DASHBOARD):
                continue
            self.assertIn(link, ("main.js", "style.css", "assets/DrawSVGPlugin.min.js", "assets/gsap.min.js",
                                 "assets/SplitText.min.js", "assets/ScrollTrigger.min.js",
                                 "assets/scene.bundle.js", "assets/lenis.min.js"))
        for path in HERE.rglob("*"):
            if path.suffix not in {".html", ".css", ".js", ".txt", ".py"}:
                continue
            text = path.read_text(encoding="utf8")
            if path.name == "manrope-LICENSE.txt":
                text = text.replace("http:" + "//scripts.sil.org/OFL", "")
            if path.name in ("DrawSVGPlugin.min.js", "gsap.min.js", "ScrollTrigger.min.js", "SplitText.min.js",
                             "LICENSE.txt"):
                header = re.match(r"/\*![\s\S]*?\*/", text)
                self.assertIsNotNone(header)
                site = "https:" + "//gsap.com"
                terms = site + "/standard-license."
                self.assertEqual(re.findall(r"https?://\S+", header.group()), [site, terms])
                text = text[header.end():]
                if path.name == "LICENSE.txt":
                    self.assertEqual(text.strip(), "Standard 'no charge' license: " + terms)
                    continue
            if path.name == "index.html":
                text = text.replace('href="' + DASHBOARD + '"', "")
            self.assertNotRegex(text, r"https?://", path.name)

    def test_chapter_navigation_and_replay(self):
        script = (HERE / "main.js").read_text(encoding="utf8")
        self.assertIn('aria-controls="chapter-map"', HTML)
        self.assertIn('<dialog id="chapter-map" aria-labelledby="map-title">', HTML)
        self.assertIn('id="map-title"', HTML)
        self.assertIn('chapterLinks[chapter].setAttribute("aria-current","step")', script)
        self.assertIn('aria-label="Replay typing animation"', HTML)
        self.assertIn('commandTween.restart()', script)

    def test_dom(self):
        for js in (HERE / "main.js", HERE / "src/scene.js", HERE / "index.html"):
            self.assertNotRegex(js.read_text(encoding="utf8"),
                                r"innerHTML|insertAdjacentHTML|document\.write|\beval\s*\(|"
                                r"\bfetch\s*\(|XMLHttpRequest")

    def test_language(self):
        text = " ".join([HTML, (HERE / "main.js").read_text(encoding="utf8")]).lower()
        text = text.replace("no validated gain is claimed.", "")
        text = text.replace("the running prototype was tested on lab traffic only, "
                            "not on real attackers.", "")
        self.assertNotRegex(text, r"\b(saves|cost saving|reduces load|blocks attacks|real attackers|"
                            r"guarantee|ai-powered|novel|first|safety pass|rupees?|stunning|revolutionary|validated gain)\b")

    def test_sources(self):
        groups = Story().groups
        self.assertGreaterEqual(len(groups), 7)
        for _, paths in groups:
            for path in paths:
                source = (ROOT / path).resolve()
                self.assertTrue(source.is_relative_to(ROOT) and source.is_file(), path)

    def test_numbers(self):
        story = Story()
        number = re.compile(r"(?<![\d.])\d+(?:\.\d+)*%?(?!\d)")
        self.assertFalse(number.findall(" ".join(story.pending)))
        for text, paths in story.groups:
            evidence = "\n".join((ROOT / p).read_text(encoding="utf8") for p in paths)
            if "Illustration:" in text:
                from fractions import Fraction
                part, total = number.findall(text)
                rate = re.search(r"max_escalation_fraction:\s*([\d.]+)", evidence)[1]
                self.assertEqual(Fraction(int(part),int(total)), Fraction(rate))
                self.assertEqual((part,total), ("1","10"))
                continue
            for value in number.findall(text):
                self.assertIn(value, number.findall(evidence), (value, paths))

    def test_film(self):
        js = (HERE / "main.js").read_text(encoding="utf8")
        count = int(re.search(r"const FRAME_COUNT = (\d+);", js)[1])
        self.assertGreater(count, 12)
        self.assertIn("cache.size>=36", js)
        for folder, budget, dimensions in [("seq", 12_000_000, (1280,720)),
                                           ("seq-m", 4_000_000, (640,360))]:
            frames = sorted((HERE / "assets" / folder).iterdir())
            self.assertEqual([p.name for p in frames], [f"{i:04d}.webp" for i in range(1,count+1)])
            self.assertLessEqual(sum(p.stat().st_size for p in frames), budget)
            for frame in frames:
                data = frame.read_bytes()
                self.assertEqual(data[:4], b"RIFF")
                self.assertEqual(data[8:16], b"WEBPVP8 ")
                self.assertEqual(int.from_bytes(data[4:8],"little")+8, len(data))
                self.assertEqual(tuple(int.from_bytes(data[i:i+2],"little") for i in (26,28)), dimensions)
        self.assertIn("createImageBitmap", js)
        self.assertIn("new Image()", js)

    def test_slow_scroll_uses_light_frames(self):
        js = (HERE / "main.js").read_text(encoding="utf8")
        self.assertIn("if(slowTicks>=5)", js)
        self.assertIn("narrow.matches || lightFrames", js)
        self.assertIn("if(!narrow.matches)clearFrames()", js)
        self.assertIn("lightFrames ? Infinity : measuredMedian", js)
        self.assertIn("if(version!==generation){bitmap.close?.();return;}", js)

    def test_no_build_artifacts(self):
        import subprocess
        tracked = subprocess.check_output(["git","ls-files","--","."], cwd=HERE, text=True)
        self.assertNotRegex(tracked, r"__pycache__|\.blend|\.pyc|node_modules|\.cache")

    def test_distribution(self):
        assets = HERE / "assets"
        versions = (assets / "VERSIONS.txt").read_text(encoding="utf8")
        credits = (assets / "CREDITS.txt").read_text(encoding="utf8")
        self.assertLess((assets / "manrope.woff2").stat().st_size, 120_000)
        for asset in assets.iterdir():
            if asset.is_dir():
                self.assertIn(asset.name, ("seq","seq-m"))
                continue
            self.assertIn(asset.name, credits)
            self.assertIn(asset.name, versions)
        files = [f for f in HERE.rglob("*") if f.is_file() and "__pycache__" not in f.parts]
        self.assertLess(sum(f.stat().st_size for f in files), 20_000_000)
        self.assertLess(sum(f.stat().st_size for f in files if assets not in f.parents), 300_000)
        bundle = assets / "scene.bundle.js"
        self.assertLess(bundle.stat().st_size, 800_000)
        code = bundle.read_text(encoding="utf8")
        self.assertNotRegex(code, r"(?m)^\s*(?:import|export)\s")
        self.assertTrue(code.startswith("(()=>{"))
        self.assertNotIn('type="module"', HTML)

    def test_story_structure(self):
        self.assertEqual(HTML.count("<canvas "), 2)
        self.assertIn('id="fallback"', HTML)
        self.assertEqual(HTML.count("<section "), 7)
        self.assertEqual(HTML.count("<h1>"), 1)
        self.assertEqual(HTML.count("<h2>"), 6)
        self.assertIn('href="#research"', HTML)
        self.assertIn('lang="en"', HTML)

    def test_svg_fallback_removes_hidden_attribute(self):
        script = (HERE / "main.js").read_text(encoding="utf8")
        self.assertIn('if (!scene) fallback()', script)
        self.assertIn('select("#fallback").removeAttribute("hidden")', script)
        self.assertIn('canvas.addEventListener("webglcontextlost", fallback)', script)

    def test_diagrams_and_font(self):
        self.assertEqual(HTML.count('class="drawing"'), 7)
        self.assertIn("SIL OPEN FONT LICENSE", (HERE / "assets/manrope-LICENSE.txt").read_text().upper())
        self.assertIn("manrope.woff2", (HERE / "style.css").read_text())

    def test_motion_uses_smaller_buffer_then_restores_detail(self):
        code = (HERE / "src/scene.js").read_text(encoding="utf8")
        self.assertIn("moving ? motionPixels : restPixels", code)
        self.assertIn("if(canvas.width!==pixels)", code)
        self.assertIn("settling=setTimeout(finish", code)
        player = (HERE / "main.js").read_text(encoding="utf8")
        step = player.split("function stepScroll(){")[1].split("function wakeScroll")[0]
        self.assertIn("position(y)", step)
        self.assertNotIn("requestAnimationFrame", step)

    def test_scroll_pressure(self):
        js = (HERE / "main.js").read_text(encoding="utf8")
        self.assertIn("scrollY!==lastScroll", js)
        self.assertIn("loadingFrames.size>=(lightFrames?1:4)", js)
        self.assertIn("quality===2 && values.progress!==state.progress", (HERE / "src/scene.js").read_text(encoding="utf8"))

    def test_collapsed_theory(self):
        ids = re.findall(r'<button aria-expanded="false" aria-controls="([a-z-]+)">', HTML)
        self.assertEqual(len(ids), 11)
        self.assertEqual(len(set(ids)), len(ids))
        for name in ids:
            self.assertEqual(HTML.count(f'<p id="{name}" hidden>'), 1)
        self.assertNotIn("data-note=", HTML)
        player = (HERE / "main.js").read_text(encoding="utf8")
        self.assertIn('button.addEventListener("click",()=>toggle(i))', player)
        self.assertIn('event.key==="Escape"', player)
        self.assertNotIn("aria-pressed", player)

    def test_frame_recovery_and_chapters(self):
        player = (HERE / "main.js").read_text(encoding="utf8")
        self.assertIn("image.src=pathFor(n,!small)", player)
        self.assertIn("if(missing.has(wanted))", player)
        self.assertIn("if(enqueue(wanted))return", player)
        self.assertIn('<nav id="track" aria-label="Story chapters">', HTML)
        self.assertIn('link.href="#"+section.id', player)
        self.assertIn('setAttribute("aria-current","step")', player)
        for section in HTML.split("<section ")[1:]:
            self.assertIn('class="eyebrow"', section.split("</section>")[0])

    def test_routing_replay_and_chapter_focus(self):
        player = (HERE / "main.js").read_text(encoding="utf8")
        source = (HERE / "src/scene.js").read_text(encoding="utf8")
        self.assertIn('heading.focus({preventScroll:true})', player)
        self.assertNotIn('ctx.lineTo', player.split("function signals(")[1].split("function targetCanvasSize")[0])
        self.assertNotIn("cable(decision", source)
        self.assertIn('id="route-play"', HTML)
        self.assertIn("replayRoute.onclick=playRoute", player)
        self.assertIn('if(!scene || reduce.matches || canvas.dataset.quality==="STATIC")return', player)

    def test_routing_units(self):
        source = (HERE / "src/scene.js").read_text(encoding="utf8")
        self.assertIn("const decision=insert()", source)
        self.assertIn("showBlade?.(lit)", source)
        self.assertIn("const phase=Math.min(2,Math.floor(t*3))", source)
        self.assertIn('class="route-notes"', HTML)
        self.assertIn('The <em>decision</em>', HTML)
        for name in ("Sensor", "Gatekeeper", "Policy", "T1", "T2"):
            self.assertIn(f'device("{name}",', source)
        self.assertIn("Math.min(.1,t*.2)", source)
        self.assertIn("const bypass=pipe(", source)
        self.assertIn("reroute(bypass,step/.6)", source)
        self.assertIn("collar.quaternion.setFromUnitVectors(axis,tangent)", source)
        self.assertIn("reroute(exits[0]", source)
        controls = HTML.split('class="units"')[1].split("</div>")[0]
        self.assertEqual(controls.count("<button"), 5)
        self.assertIn("focusUnit(i)", (HERE / "main.js").read_text(encoding="utf8"))

    def test_studio_textures_are_scoped_to_the_renderer(self):
        source = (HERE / "src/scene.js").read_text(encoding="utf8")
        self.assertNotIn("scene.background=", source)
        self.assertIn("renderer.setClearColor(0x000000,0)", source)
        self.assertIn("texture2D(tColor, vUv).a", source)
        self.assertIn("blendSrcAlpha:ZeroFactor,blendDstAlpha:OneFactor", source)
        self.assertNotIn("#world{mask-image:", (HERE / "style.css").read_text(encoding="utf8"))
        for texture in ("display", "ventMap"):
            self.assertIn(texture + ".dispose()", source)
        self.assertIn("map:display,toneMapped:false", source)
        self.assertIn("if(line===written)return;", source)

    def test_packet_budget(self):
        code = (HERE / "src/scene.js").read_text(encoding="utf8")
        self.assertIn("population=compact?16:40", code)
        self.assertIn("lane=id%10===0?1:0", code)
        self.assertIn("Illustration: 1 in 10 packets shown in the upgrade lane.", HTML)

    def test_gateway_line(self):
        source = (HERE / "src/scene.js").read_text(encoding="utf8")
        prompt = re.search(r'<code><b>(.*?)</b> <span id="command">(.*?)</span>', HTML)
        self.assertEqual(re.search(r'const terminal="(.*?)";', source)[1],
                         " ".join(prompt.groups()))
        for piece in ("new CanvasTexture", "new TubeGeometry", "new CapsuleGeometry",
                      "display.dispose()", "display.needsUpdate"):
            self.assertIn(piece, source)

    def test_procedural_camera_and_streams(self):
        source = (HERE / "src/scene.js").read_text(encoding="utf8")
        self.assertIn("new CatmullRomCurve3", source)
        self.assertIn("new InstancedMesh", source)
        self.assertIn("new MeshPhysicalMaterial", source)
        self.assertIn("PMREMGenerator", source)
        self.assertIn("RoomEnvironment", source)

    def test_native_insert_and_scroll_rendering(self):
        code = (HERE / "src/scene.js").read_text(encoding="utf8")
        self.assertIn("renderer.setSize(pixels,pixels,false)", code)
        self.assertIn("post?.resize(pixels)", code)
        player = (HERE / "main.js").read_text(encoding="utf8")
        self.assertIn("image.src=pathFor(n,false)", player)
        self.assertIn("Math.max(bitmap.width/innerWidth,bitmap.height/innerHeight)", player)
        self.assertIn('canvas.dataset.quality!=="STATIC" || chapterChanged', player)
        self.assertIn("n===wanted && version===generation", player)
        self.assertIn("Math.min(low?720:1024", code)
        self.assertIn("post.draw(settling ? 1 : quality)", code)
        self.assertIn("y:1-(e.clientY-y)*2/size", code)
        self.assertIn("clearTimeout(settling)", code)

    def test_post_chain_is_bounded(self):
        code = (HERE / "src/scene.js").read_text(encoding="utf8")
        self.assertIn("medianMs>22", code)
        self.assertIn("occlusion.enabled=focus.enabled=bloom.enabled=quality===0", code)
        self.assertIn("post?.dispose()", code)
        self.assertIn("EXT_color_buffer_float", code)

    def test_quality_and_visibility_guards(self):
        code = (HERE / "src/scene.js").read_text(encoding="utf8")
        for guard in ("intervals.length < 60", "now-changed < 3000", "median > 22",
                      "IntersectionObserver", "document.hidden", "quality===3"):
            self.assertIn(guard, code)
