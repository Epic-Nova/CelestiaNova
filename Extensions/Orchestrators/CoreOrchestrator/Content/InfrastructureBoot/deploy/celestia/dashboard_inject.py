"""Static opt-in links for newly extracted, unpublished website releases.

Never pass through a session or make an outgoing request. The browser navigates
only after a deliberate click. Portal cookies and login remain on the portal.
"""
from html import escape
from html.parser import HTMLParser
from pathlib import Path
import re
from urllib.parse import urlsplit


LABELS = {"legal": "Inject Nova Legal Framework banner", "account": "Add Nova login"}
PAGE = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_ .@+-]{0,126}")
HOST = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}")
BLOCKED = {"head", "title", "script", "style", "template", "textarea", "iframe", "noscript", "xmp",
           "plaintext", "svg", "math", "object", "a", "button", "select", "option", "noembed", "noframes"}
MAX_PAGE = 2 * 1024 * 1024


def check(ok):
    if not ok:
        raise ValueError("Invalid Nova integration, destination or HTML insert point")


def destination(key, value):
    check(isinstance(value, str) and len(value) <= 512 and value.isascii() and value.isprintable()
          and not any(c in value for c in " \\<>\"'"))
    url = urlsplit(value)
    check(url.scheme == "https" and url.netloc == url.hostname and HOST.fullmatch(url.netloc)
          and url.geturl() == value and not url.fragment)
    if key == "account":
        check(url.path == "/network/" and url.query == "account-settings=open")
    return value


def fields(cfg):
    integrations = cfg.get("integrations", {})
    result = []
    for key, label in LABELS.items():
        name = key + "_url"
        if name in integrations:
            destination(key, integrations[name])
            result.extend([
                dict(id=key, label=label, type="select", required=True, options=["Off", "On"], value="Off"),
                dict(id=key + "_page", label=("Legal" if key == "legal" else "Login") + " page (blank for auto)",
                     type="text", required=False, max=240, value=""),
            ])
    return result


def selection(cfg, fields):
    integrations = cfg.get("integrations", {})
    enabled = {}
    for key in LABELS:
        choice = fields.get(key, "Off")
        check(choice in ("Off", "On"))
        if choice == "On":
            page = fields.get(key + "_page", "")
            check(isinstance(page, str) and len(page) <= 240)
            if page:
                parts = page.split("/")
                check(0 < len(parts) <= 12 and all(PAGE.fullmatch(p) and not p.endswith((".", " ")) for p in parts)
                      and Path(page).suffix.lower() in (".html", ".htm"))
            enabled[key] = {"url": destination(key, integrations.get(key + "_url")), "page": page}
    return enabled


def snippet(key, url):
    href = escape(url, quote=True)
    attrs = f'href="{href}" target="_blank" rel="noopener noreferrer" referrerpolicy="no-referrer"'
    if key == "account":
        return (f'<a data-nova="account" {attrs} style="display:inline-flex;align-items:center;gap:.45em;'
                'padding:.75em 1.15em;border-radius:99px;background:#171630;color:#fff;'
                'font:600 1rem/1.35 system-ui,sans-serif;text-decoration:none">'
                '<span aria-hidden="true" style="color:#ac9cff">✦</span> Sign in with Nova ID</a>')
    return ('<aside data-nova="legal" aria-label="Nova Legal Framework" style="display:flex;flex-wrap:wrap;'
            'align-items:center;justify-content:space-between;gap:1em;padding:1.2em 1.4em;background:#14152b;'
            'color:#fff;border-radius:14px;font:500 1rem/1.5 system-ui,sans-serif">'
            '<strong><span aria-hidden="true" style="color:#ac9cff">✦</span> Nova Legal Framework</strong>'
            f'<a {attrs} style="color:#c8bfff;text-decoration:underline">View legal information ↗</a></aside>')


class InsertPoints(HTMLParser):
    """Use actual comment tokens, never string replacements in attributes or script text."""

    def __init__(self, source):
        super().__init__(convert_charrefs=False)
        self.starts = [0] + [m.end() for m in re.finditer("\n", source)]
        self.source = source
        self.end = len(source)
        self.markers = {}
        self.blocked = []
        self.feed(source)
        self.close()

    def position(self):
        line, offset = self.getpos()
        return self.starts[line - 1] + offset

    def handle_starttag(self, tag, attrs):
        if tag in BLOCKED:
            self.blocked.append(tag)

    def handle_endtag(self, tag):
        if self.blocked and self.blocked[-1] == tag:
            self.blocked.pop()
        if tag in {"body", "html"} and not self.blocked:
            self.end = min(self.end, self.position())

    def handle_comment(self, data):
        key = data.strip().removeprefix("nova:")
        if key in LABELS and data.strip() == "nova:" + key:
            start = self.position()
            token = "<!--" + data + "-->"
            check(not self.blocked and key not in self.markers and self.source.startswith(token, start))
            self.markers[key] = (start, start + len(token))


def inject(data, choices):
    check(len(data) <= MAX_PAGE)
    source = data.decode("utf-8")
    points = InsertPoints(source)
    edits = []
    for key, choice in choices.items():
        if key in points.markers:
            start, end = points.markers[key]
        else:
            check(not points.blocked)
            start = end = points.end
        edits.append((start, end, snippet(key, choice["url"])))
    for start, end, text in sorted(edits, reverse=True):
        source = source[:start] + text + source[end:]
    return source.encode("utf-8")


def apply(cfg, fields, output: Path):
    choices = selection(cfg, fields)
    if not choices:
        return
    check(output.is_dir() and not output.is_symlink())
    pages = {}
    marked = {key: [] for key in choices}
    for path in output.rglob("*"):
        check(not path.is_symlink())
        if path.suffix.lower() not in (".html", ".htm") or not path.is_file():
            continue
        check(path.stat().st_nlink == 1)
        name = path.relative_to(output).as_posix()
        pages[name] = path
        raw = path.read_bytes()
        for key, choice in choices.items():
            if choice["page"] and name != choice["page"]:
                continue
            count = len(re.findall(rb"<!--\s*nova:" + key.encode() + rb"\s*-->", raw))
            if count:
                check(count == 1 and len(raw) <= MAX_PAGE and key in InsertPoints(raw.decode("utf-8")).markers)
                marked[key].append(name)
    edits = {}
    for key, choice in choices.items():
        fallback = "impressum.html" if key == "legal" and "impressum.html" in pages else "index.html"
        targets = [choice["page"]] if choice["page"] else marked[key] or [fallback]
        for name in targets:
            check(name in pages)
            edits.setdefault(name, {})[key] = choice
    # Validate all target documents first. This tree is private until atomic promotion.
    changed = {pages[name]: inject(pages[name].read_bytes(), selected) for name, selected in edits.items()}
    for path, data in changed.items():
        path.write_bytes(data)
