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
                     "assets/gsap.min.js", "assets/ScrollTrigger.min.js",
                     "assets/LICENSE.txt", "assets/VERSIONS.txt"):
            self.assertGreater((HERE / name).stat().st_size, 0)

    def test_offline(self):
        for tag, link in Story().links:
            if link.startswith("#") or (tag == "a" and link == DASHBOARD):
                continue
            self.assertIn(link, ("main.js", "style.css"))
        for path in HERE.rglob("*"):
            if path.suffix not in {".html", ".css", ".js", ".txt", ".py"}:
                continue
            text = path.read_text(encoding="utf8")
            if path.parent == HERE / "assets":
                # Upstream license notices, diagnostic text and XML namespaces
                # are identifiers. None is a fetched resource.
                text = re.sub(r"/\*!.*?\*/", "", text, flags=re.S)
                if path.name == "LICENSE.txt":
                    text = text.replace("https:" + "//gsap.com/standard-license.", "")
                if path.name == "gsap.min.js":
                    text = text.replace("not found. https:" + "//gsap.com", "")
                    text = re.sub(r"http:" + r"//www\.w3\.org/(?:1999/xhtml|2000/svg)", "", text)
            if path.name == "index.html":
                text = text.replace('href="' + DASHBOARD + '"', "")
            self.assertNotRegex(text, r"https?://", path.name)

    def test_dom(self):
        for js in HERE.glob("*.js"):
            self.assertNotRegex(js.read_text(encoding="utf8"),
                                r"innerHTML|insertAdjacentHTML|document\.write|\beval\s*\(|"
                                r"\bfetch\s*\(|XMLHttpRequest")

    def test_language(self):
        text = " ".join([HTML, (HERE / "main.js").read_text(encoding="utf8")]).lower()
        text = text.replace("no validated gain is claimed.", "")
        text = text.replace("the running prototype was tested on lab traffic only, "
                            "not on real attackers.", "")
        self.assertNotRegex(text, r"\b(saves|cost saving|reduces load|blocks attacks|real attackers|"
                            r"guarantee|ai-powered|novel|first|safety pass|rupees?|validated gain)\b")

    def test_sources(self):
        groups = Story().groups
        self.assertGreaterEqual(len(groups), 6)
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
            for value in number.findall(text):
                self.assertIn(value, number.findall(evidence), (value, paths))
