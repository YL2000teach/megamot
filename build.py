#!/usr/bin/env python3
"""
Builds the booklet website from a Google Docs export (Web page, zipped).

Usage:
  python build.py --doc-id <GOOGLE_DOC_ID>      # downloads the export (doc must be "anyone with the link")
  python build.py --zip booklet.zip              # uses a zip you downloaded yourself

Output goes to ./_site (index.html + images/).

How the document is read (no special markup needed in the doc):
  * Content before the first page title  -> cover (home page hero)
  * A page title = large (>= 20pt) orange text on its own line
  * First page (table of contents): the short lines right after its title are the TOC.
    If more text follows the TOC, it becomes its own page, named after the first TOC line.
  * The page that holds the trend banners (wide images) -> trends page.
    Each banner starts a trend page; names come from the short lines under that page's title, in order.
  * The logo (the first image in the doc) is removed where it repeats at page ends.
  * The orange "back to trends" image is replaced by a real button.
"""
import argparse, difflib, hashlib, html, io, json, os, re, shutil, sys, tempfile, urllib.parse, urllib.request, zipfile
from bs4 import BeautifulSoup, NavigableString, Tag
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
TITLE_MIN_PT = 20
BANNER_RATIO = (2.5, 4.5)
BACK_BUTTON_MIN_RATIO = 5.0
BODY_PT = 12.0


# ---------------------------------------------------------------- input
def fetch_zip(doc_id):
    url = f"https://docs.google.com/document/d/{doc_id}/export?format=zip"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=120) as r:
        data = r.read()
    if not data.startswith(b"PK"):
        sys.exit("ERROR: the download is not a zip. Check that the document is shared as 'Anyone with the link'.")
    return data


def extract(zip_bytes, dest):
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as z:
        z.extractall(dest)
    htmls = [os.path.join(r, f) for r, _, fs in os.walk(dest) for f in fs if f.lower().endswith(".html")]
    if not htmls:
        sys.exit("ERROR: no .html file in the zip")
    return htmls[0]


# ---------------------------------------------------------------- css helpers
def parse_css(css):
    rules = {}
    for sel, body in re.findall(r"([^{}]+)\{([^}]*)\}", css):
        sel = sel.strip()
        if re.fullmatch(r"\.c\d+", sel):
            props = {}
            for decl in body.split(";"):
                if ":" in decl:
                    k, v = decl.split(":", 1)
                    props[k.strip()] = v.strip()
            rules[sel[1:]] = props
    return rules


class Styles:
    def __init__(self, rules):
        self.rules = rules

    def of(self, el):
        props = {}
        for c in el.get("class", []) or []:
            props.update(self.rules.get(c, {}))
        for decl in (el.get("style") or "").split(";"):
            if ":" in decl:
                k, v = decl.split(":", 1)
                props[k.strip()] = v.strip()
        return props


def pt(v):
    m = re.match(r"([\d.]+)pt", v or "")
    return float(m.group(1)) if m else None


def hex_to_rgb(h):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4)) if len(h) == 6 else None


def is_orange(color):
    rgb = hex_to_rgb(color or "")
    if not rgb:
        return False
    r, g, b = rgb
    return r > 180 and 60 < g < 190 and b < 110 and r - b > 120


EMAIL_URL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+|https?://\S+")


def ltr_isolate(text):
    return EMAIL_URL.sub(lambda m: f'<bdi dir="ltr">{m.group(0)}</bdi>', text)


HEB = re.compile(r"[\u0590-\u05ff\u0600-\u06ff]")
LATIN = re.compile(r"[A-Za-z]")


def first_strong_rtl(text):
    for ch in text:
        if HEB.match(ch):
            return True
        if LATIN.match(ch):
            return False
    return None


def plain(fragment):
    return html.unescape(re.sub(r"<[^>]+>", "", fragment))


def clean_text(s):
    return re.sub(r"\s+", " ", s).strip()


def norm(s):
    s = clean_text(s).lower()
    s = re.sub(r"[\"'׳״“”‘’.,:!?\-–]", "", s)
    return s.replace("ה", "")  # tolerate "תעודה"/"תעודת" style differences a little


def similar(a, b):
    a, b = norm(a), norm(b)
    if not a or not b:
        return 0
    if a in b or b in a:
        return 0.95
    return difflib.SequenceMatcher(None, a, b).ratio()


def slugify(s):
    s = clean_text(s)
    s = re.sub(r"[\"'׳״“”‘’?!.,:()/\\]", "", s)
    return re.sub(r"\s+", "-", s).strip("-") or "page"


# ---------------------------------------------------------------- the converter
class Converter:
    def __init__(self, html_path, out_dir):
        self.src_dir = os.path.dirname(html_path)
        self.out_dir = out_dir
        raw = open(html_path, encoding="utf-8").read()
        self.soup = BeautifulSoup(raw, "lxml")
        css = "\n".join(s.string or "" for s in self.soup.find_all("style"))
        self.st = Styles(parse_css(css))
        self.img_info = {}
        self.logo_hash = None
        self.list_counters = {}
        self.warnings = []
        self.link_targets = []  # (text, placeholder) resolved after sections are known
        self.used_images = set()
        self.banner_srcs = set()

    # ---- images
    def info(self, src):
        if src not in self.img_info:
            p = os.path.join(self.src_dir, src)
            try:
                with Image.open(p) as im:
                    w, h = im.size
                digest = hashlib.md5(open(p, "rb").read()).hexdigest()
            except Exception:
                w, h, digest = 1, 1, src
            self.img_info[src] = {"w": w, "h": h, "ratio": w / max(h, 1), "hash": digest}
        return self.img_info[src]

    def img_kind(self, img):
        i = self.info(img.get("src", ""))
        if self.logo_hash and i["hash"] == self.logo_hash:
            return "logo"
        if i["ratio"] >= BACK_BUTTON_MIN_RATIO:
            return "back"
        if BANNER_RATIO[0] <= i["ratio"] <= BANNER_RATIO[1] and i["w"] >= 900:
            return "banner"
        return "image"

    # ---- block level analysis
    def runs(self, p):
        out = []
        for sp in p.find_all("span", recursive=True):
            if sp.find("img"):
                continue
            t = sp.get_text()
            if t.strip():
                out.append((t, self.st.of(sp)))
        return out

    def is_title(self, p):
        if p.name != "p":
            return False
        rs = self.runs(p)
        text = clean_text("".join(t for t, _ in rs))
        if not text or len(text) > 60:
            return False
        sizes = [pt(s.get("font-size")) or 0 for _, s in rs]
        colors = [s.get("color", "") for _, s in rs]
        return max(sizes) >= TITLE_MIN_PT and any(is_orange(c) for c in colors)

    def text(self, el):
        return clean_text(el.get_text(" "))

    # ---- flatten body: split paragraphs that start with a banner into [banner, rest]
    def blocks(self):
        body = self.soup.body
        first_img = body.find("img")
        if first_img:
            self.logo_hash = self.info(first_img["src"])["hash"]
        out = []
        for el in body.children:
            if not isinstance(el, Tag) or el.name == "hr":
                continue
            if el.name == "p":
                imgs = el.find_all("img")
                banners = [im for im in imgs if self.img_kind(im) == "banner"]
                if banners:
                    for im in banners:
                        out.append(("banner", im))
                        wrapper = im.find_parent("span")
                        (wrapper or im).extract()
                    if self.text(el) or el.find("img"):
                        out.append(("block", el))
                    continue
            out.append(("block", el))
        return out

    # ---- inline rendering
    def render_inline(self, node):
        parts = []
        for child in node.children:
            if isinstance(child, NavigableString):
                parts.append(html.escape(str(child)))
            elif child.name == "span":
                img = child.find("img")
                if img:
                    parts.append(self.render_img(img))
                    continue
                parts.append(self.render_span(child))
            elif child.name == "a":
                parts.append(self.render_link(child))
            elif child.name == "img":
                parts.append(self.render_img(child))
            elif child.name == "br":
                parts.append("<br>")
            elif child.name == "sup" or child.name == "sub":
                parts.append(f"<{child.name}>{self.render_inline(child)}</{child.name}>")
            else:
                parts.append(self.render_inline(child))
        return "".join(parts)

    def span_style(self, s, in_link=False):
        css, cls = [], []
        color = s.get("color", "").lower()
        if color and color not in ("#000000", "inherit") and not in_link:
            css.append(f"color:{color}")
        if s.get("font-weight") == "700":
            css.append("font-weight:700")
        if s.get("font-style") == "italic":
            css.append("font-style:italic")
        if "underline" in s.get("text-decoration", "") and not in_link:
            css.append("text-decoration:underline")
        size = pt(s.get("font-size"))
        if size and abs(size - BODY_PT) > 0.6:
            em = round(size / BODY_PT, 3)
            css.append(f"--fs:{em}em;--fsn:{em}")
            cls.append("fs")
        bg = s.get("background-color")
        if bg and bg.lower() not in ("#ffffff", "transparent"):
            css.append(f"background-color:{bg}")
        return css, cls

    def render_span(self, sp, in_link=False):
        inner = ""
        for child in sp.children:
            if isinstance(child, NavigableString):
                inner += ltr_isolate(html.escape(str(child)))
            elif child.name == "a":
                inner += self.render_link(child)
            elif child.name == "br":
                inner += "<br>"
            else:
                inner += self.render_inline(child)
        if not inner:
            return ""
        if not html.unescape(inner).strip():
            return inner
        css, cls = self.span_style(self.st.of(sp), in_link)
        if not css and not cls:
            return inner
        a = f' class="{" ".join(cls)}"' if cls else ""
        b = f' style="{";".join(css)}"' if css else ""
        return f"<span{a}{b}>{inner}</span>"

    def render_link(self, a):
        href = a.get("href", "")
        if href.startswith("https://www.google.com/url?"):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(href).query).get("q", [href])[0]
            href = urllib.parse.unquote(q)
        inner = "".join(self.render_span(c, in_link=True) if isinstance(c, Tag) and c.name == "span"
                        else html.escape(str(c)) if isinstance(c, NavigableString) else self.render_inline(c)
                        for c in a.children)
        if not clean_text(plain(inner)):
            return inner
        if href.startswith("#"):
            key = f"@@LINK{len(self.link_targets)}@@"
            self.link_targets.append((a.get_text(" "), key))
            return f'<a href="{key}">{inner}</a>'
        ext = ' target="_blank" rel="noopener"' if href.startswith("http") else ""
        d = ' dir="ltr"' if re.fullmatch(r"[\x00-\x7f\s]+", a.get_text()) else ""
        return f'<a href="{html.escape(href, quote=True)}"{ext}{d}>{inner}</a>'

    def render_img(self, img):
        kind = self.img_kind(img)
        if kind in ("logo", "back"):
            return ""
        src = img.get("src", "")
        self.used_images.add(src)
        m = re.search(r"width:\s*([\d.]+)px", img.get("style", ""))
        w = f' style="width:{float(m.group(1)):.0f}px"' if m else ""
        cls = "banner" if kind == "banner" else "doc-img"
        if kind == "banner":
            self.banner_srcs.add(src)
        load = ' fetchpriority="high"' if kind == "banner" else ' loading="lazy"'
        i = self.info(src)
        dims = f' width="{i["w"]}" height="{i["h"]}"'  # reserves the space before the picture loads
        return f'<img class="{cls}" src="{html.escape(src)}" alt="{html.escape(img.get("alt", ""))}"{dims}{load}{w}>'

    # ---- block rendering
    def align(self, el):
        s = self.st.of(el)
        a = s.get("text-align", "")
        rtl = el.get("dir") == "rtl" or bool(first_strong_rtl(el.get_text()))
        if a == "center":
            return "center"
        if a == "justify":
            return "justify"
        if rtl:
            return "right"
        return {"left": "left", "right": "right"}.get(a, "")

    def render_block(self, el):
        if el.name == "p":
            inner = self.render_inline(el).strip()
            if not plain(inner).strip() and "<img" not in inner:
                return ""
            al = self.align(el)
            cls = f' class="al-{al}"' if al else ""
            return f"<p{cls}>{inner}</p>"
        if el.name in ("ul", "ol"):
            return self.render_list(el)
        if el.name == "table":
            return self.render_table(el)
        if el.name in ("h1", "h2", "h3", "h4", "h5", "h6"):
            return f"<{el.name}>{self.render_inline(el)}</{el.name}>"
        if el.name == "div":
            return "".join(self.render_block(c) for c in el.children if isinstance(c, Tag))
        return ""

    def render_list(self, el):
        cls = " ".join(el.get("class", []))
        m = re.search(r"lst-kix_(\w+)-(\d+)", cls)
        lid, lvl = (m.group(1), int(m.group(2))) if m else ("x", 0)
        items = []
        for li in el.find_all("li", recursive=False):
            inner = self.render_inline(li).strip()
            inner = re.sub(r"^(·|•|●|o)(\s|&nbsp;|\xa0)+", "", inner)
            if plain(inner).strip():
                al = self.align(li)
                items.append(f'<li class="al-{al}">{inner}</li>' if al else f"<li>{inner}</li>")
        if not items:
            return ""
        key = (lid, lvl)
        start = self.list_counters.get(key, 0)
        self.list_counters[key] = start + len(items)
        tag = el.name
        st = f' start="{start + 1}"' if tag == "ol" and start else ""
        return f'<{tag} class="lvl-{lvl}"{st}>{"".join(items)}</{tag}>'

    def render_table(self, el):
        rows = []
        longest = 0
        for tr in el.find_all("tr"):
            if tr.find_parent("table") is not el:
                continue
            cells = []
            for td in tr.find_all("td", recursive=False):
                inner = "".join(self.render_block(c) for c in td.children if isinstance(c, Tag))
                text_len = len(plain(inner).strip())
                longest = max(longest, text_len)
                span = ""
                if td.get("colspan", "1") != "1":
                    span += f' colspan="{td["colspan"]}"'
                if td.get("rowspan", "1") != "1":
                    span += f' rowspan="{td["rowspan"]}"'
                cells.append((inner, span))
            if any(plain(c).strip() or "<img" in c for c, _ in cells):
                rows.append("<tr>" + "".join(f"<td{s}>{c}</td>" for c, s in cells) + "</tr>")
        if not rows:
            return ""
        stack = " stack" if longest > 120 else ""
        return f'<div class="table-wrap{stack}"><table>{"".join(rows)}</table></div>'

    # ---- segmentation
    def build(self):
        blocks = self.blocks()
        cover, pages, cur = [], [], None
        for kind, el in blocks:
            if kind == "block" and self.is_title(el):
                cur = {"title": self.text(el), "items": []}
                pages.append(cur)
                continue
            (cur["items"] if cur else cover).append((kind, el))

        result = {"cover": "", "logo": None, "pages": []}
        logo = self.soup.body.find("img")
        if logo:
            result["logo"] = logo["src"]
            self.used_images.add(logo["src"])
        result["cover"] = self.render_cover(cover)

        toc_entries = []
        for idx, pg in enumerate(pages):
            items = pg["items"]
            banners = [i for i, (k, _) in enumerate(items) if k == "banner"]
            if idx == 0 and not banners:
                entries, rest, cut = self.split_short_lines(items, min_count=3)
                if entries:
                    toc_entries = entries
                    intro = items[:cut]
                    intro_html = "".join(self.render_item(k, e) for k, e in intro if k == "block" and not self.is_short_line(e))
                    result["pages"].append({"type": "toc", "title": pg["title"], "html": intro_html, "entries": entries})
                    if self.has_content(rest):
                        name = self.pick_untitled_name(entries, [p["title"] for p in pages])
                        result["pages"].append({"type": "page", "title": name,
                                                "html": "".join(self.render_item(k, e) for k, e in rest)})
                    continue
            if banners:
                head = items[:banners[0]]
                names, head_rest, _ = self.split_short_lines(head, min_count=1)
                trends = []
                bounds = banners + [len(items)]
                for n, b in enumerate(banners):
                    chunk = items[b:bounds[n + 1]]
                    banner_img = chunk[0][1]
                    name = names[n] if n < len(names) else (banner_img.get("alt") or f"מגמה {n + 1}")
                    trends.append({"title": name,
                                   "banner": self.render_img(banner_img),
                                   "html": "".join(self.render_item(k, e) for k, e in chunk[1:])})
                if len(names) != len(banners):
                    self.warnings.append(f"Trends page: {len(names)} names in the list but {len(banners)} banners. "
                                         "Names were matched by order.")
                result["pages"].append({"type": "trends", "title": pg["title"],
                                        "html": "".join(self.render_item(k, e) for k, e in head_rest),
                                        "trends": trends})
                continue
            result["pages"].append({"type": "page", "title": pg["title"],
                                    "html": "".join(self.render_item(k, e) for k, e in items)})

        # ids
        used = set()
        def uid(t):
            s = slugify(t); base = s; i = 2
            while s in used:
                s = f"{base}-{i}"; i += 1
            used.add(s); return s
        for p in result["pages"]:
            p["id"] = uid(p["title"])
            for t in p.get("trends", []):
                t["id"] = uid(t["title"])
        # toc entry targets
        for p in result["pages"]:
            if p["type"] == "toc":
                p["links"] = [{"text": e, "id": self.best_target(e, result)} for e in p["entries"]]
        # internal links
        out = json.dumps(result, ensure_ascii=False)
        for text, key in self.link_targets:
            out = out.replace(key, "#/" + (self.best_target(text, result) or ""))
        result = json.loads(out)
        result["warnings"] = self.warnings
        return result

    def is_short_line(self, el):
        return el.name == "p" and 0 < len(self.text(el)) <= 40 and not el.find("img")

    def split_short_lines(self, items, min_count):
        """Leading run of short one-line paragraphs (TOC / trend list). Empty paragraphs are skipped."""
        entries, i, started = [], 0, False
        while i < len(items):
            k, el = items[i]
            if k != "block":
                break
            if el.name == "p" and not self.text(el) and not el.find("img"):
                i += 1
                continue
            if el.name == "p" and el.find("img") and not self.text(el):
                if started:
                    break
                i += 1
                continue
            if self.is_short_line(el) and not self.looks_like_sentence(el):
                entries.append(self.text(el)); started = True; i += 1
                continue
            break
        if len(entries) < min_count:
            return [], items, 0
        return entries, items[i:], i

    def looks_like_sentence(self, el):
        t = self.text(el)
        return bool(re.search(r"[.\"”]$", t)) and len(t) > 25

    def has_content(self, items):
        return any(k == "banner" or self.text(e) or e.find("img") for k, e in items)

    def pick_untitled_name(self, entries, titles):
        for e in entries:
            if max((similar(e, t) for t in titles), default=0) < 0.8:
                return e
        return entries[0]

    def best_target(self, text, result):
        best, score = None, 0
        for p in result["pages"]:
            for cand in [p] + p.get("trends", []):
                s = similar(text, cand["title"])
                if s > score:
                    best, score = cand["id"], s
        if score < 0.55:
            self.warnings.append(f"Link '{clean_text(text)}' does not match any page")
            return None
        return best

    def render_item(self, kind, el):
        if kind == "banner":
            return self.render_img(el)
        return self.render_block(el)

    def render_cover(self, items):
        out, first_img_skipped = [], False
        for kind, el in items:
            if kind == "block" and el.name == "p" and el.find("img") and not first_img_skipped:
                if self.info(el.find("img")["src"])["hash"] == self.logo_hash:
                    first_img_skipped = True
                    continue
            out.append(self.render_item(kind, el))
        return "".join(out)


# ---------------------------------------------------------------- output
def trim_image(src, dst, pad=6):
    """Crop empty (white or transparent) margins around a banner image."""
    try:
        im = Image.open(src).convert("RGBA")
        px = im.load()
        w, h = im.size
        def empty(x, y):
            r, g, b, a = px[x, y]
            return a < 16 or (r > 245 and g > 245 and b > 245)
        rows = [y for y in range(h) if any(not empty(x, y) for x in range(0, w, 4))]
        cols = [x for x in range(w) if any(not empty(x, y) for y in range(0, h, 4))]
        if rows and cols:
            box = (max(cols[0] - pad, 0), max(rows[0] - pad, 0), min(cols[-1] + pad + 1, w), min(rows[-1] + pad + 1, h))
            im = im.crop(box)
        if im.width > 1400:
            im = im.resize((1400, round(im.height * 1400 / im.width)), Image.LANCZOS)
        fmt = "PNG" if dst.lower().endswith(".png") else "JPEG"
        (im if fmt == "PNG" else im.convert("RGB")).save(dst, fmt)
    except Exception as e:
        print("WARNING: could not trim", src, e)
        shutil.copy(src, dst)


def write_site(data, conv, out_dir, site_title):
    if os.path.exists(out_dir):
        shutil.rmtree(out_dir)
    os.makedirs(os.path.join(out_dir, "images"))
    # Output names are based on the image content, so a browser can never show
    # an old cached picture under a reused name (Google renumbers images on every export).
    rename = {}
    for src in conv.used_images:
        s = os.path.join(conv.src_dir, src)
        if not os.path.exists(s):
            conv.warnings.append(f"Image {src} is referenced but missing from the export")
            continue
        ext = os.path.splitext(src)[1].lower() or ".png"
        new = f"images/{conv.info(src)['hash'][:12]}{ext}"
        rename[src] = new
        if src in conv.banner_srcs:
            trim_image(s, os.path.join(out_dir, new))
        else:
            shutil.copy(s, os.path.join(out_dir, new))

    def fix(v):
        if isinstance(v, str):
            return re.sub(r'(src=")([^"]+)(")', lambda m: m.group(1) + rename.get(m.group(2), m.group(2)) + m.group(3), v)
        if isinstance(v, list):
            return [fix(x) for x in v]
        if isinstance(v, dict):
            return {k: fix(x) for k, x in v.items()}
        return v
    data = fix(data)
    if data.get("logo"):
        data["logo"] = rename.get(data["logo"], data["logo"])
    tpl_dir = os.path.join(HERE, "template")
    for f in ("style.css", "app.js"):
        shutil.copy(os.path.join(tpl_dir, f), os.path.join(out_dir, f))
    tpl = open(os.path.join(tpl_dir, "index.html"), encoding="utf-8").read()
    payload = json.dumps({k: v for k, v in data.items() if k != "warnings"}, ensure_ascii=False)
    payload = payload.replace("</", "<\\/")
    page = (tpl.replace("{{TITLE}}", html.escape(site_title))
               .replace("{{LOGO}}", html.escape(data["logo"] or ""))
               .replace("{{DATA}}", payload))
    open(os.path.join(out_dir, "index.html"), "w", encoding="utf-8").write(page)
    open(os.path.join(out_dir, ".nojekyll"), "w").close()
    info = {
        "zip_files": sorted(os.path.relpath(os.path.join(r, f), conv.src_dir)
                            for r, _, fs in os.walk(conv.src_dir) for f in fs),
        "images": {src: {"in_zip": os.path.exists(os.path.join(conv.src_dir, src)), "file": rename.get(src),
                         "size": [conv.info(src)["w"], conv.info(src)["h"]],
                         "banner": src in conv.banner_srcs}
                   for src in sorted(conv.used_images)},
        "trends": [{"title": t["title"], "banner": re.findall(r'src="([^"]+)"', t["banner"]),
                    "alt": re.findall(r'alt="([^"]*)"', t["banner"])}
                   for p in data["pages"] for t in p.get("trends", [])],
        "warnings": data.get("warnings", []),
    }
    with open(os.path.join(out_dir, "build-info.json"), "w", encoding="utf-8") as f:
        json.dump(info, f, ensure_ascii=False, indent=1)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--doc-id")
    ap.add_argument("--zip")
    ap.add_argument("--out", default=os.path.join(HERE, "_site"))
    ap.add_argument("--title", default=os.environ.get("SITE_TITLE", "חוברת מגמות"))
    a = ap.parse_args()
    if not a.doc_id and not a.zip:
        ap.error("give --doc-id or --zip")
    data = open(a.zip, "rb").read() if a.zip else fetch_zip(a.doc_id)
    with tempfile.TemporaryDirectory() as tmp:
        html_path = extract(data, tmp)
        conv = Converter(html_path, a.out)
        result = conv.build()
        if len(result["pages"]) < 2:
            sys.exit("ERROR: found fewer than 2 pages in the export. The site was not updated. "
                     "Check that page titles are still large orange text and that the export includes all tabs.")
        write_site(result, conv, a.out, a.title)
    print("Pages:")
    for p in result["pages"]:
        print(f"  [{p['type']}] {p['title']}")
        for t in p.get("trends", []):
            print(f"      - {t['title']}")
    for w in result["warnings"]:
        print("WARNING:", w)
    print("Site written to", a.out)


if __name__ == "__main__":
    main()
