#!/usr/bin/env python3
"""পার্বত্য সংবাদ সংগ্রহ: Google News RSS থেকে খবর, মূল পত্রিকার পাতা থেকে বিবরণ ও ছবি।
ফল: data/news.json এবং data/img/*.jpg (GitHub Actions রোজ চালায়)।"""
import hashlib, html, json, os, re, sys, time, urllib.parse, urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from email.utils import parsedate_to_datetime
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
IMG_DIR = os.path.join(ROOT, "data", "img")
OUT = os.path.join(ROOT, "data", "news.json")
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"
MAX_ITEMS = 80        # JSON-এ কয়টি খবর রাখা হবে
MAX_PAGES = 60        # কয়টি খবরের পাতা থেকে ছবি/বিবরণ আনা হবে
SITES = ("(site:prothomalo.com OR site:jugantor.com OR site:kalerkantho.com OR site:samakal.com "
         "OR site:ittefaq.com.bd OR site:bd-pratidin.com OR site:kalbela.com OR site:dhakapost.com "
         "OR site:jagonews24.com)")
QUERIES = [
    "পার্বত্য চট্টগ্রাম OR বান্দরবান OR রাঙামাটি OR খাগড়াছড়ি",
    "বান্দরবান সংবাদ", "রাঙামাটি সংবাদ", "খাগড়াছড়ি সংবাদ",
    "(বান্দরবান OR রাঙামাটি OR খাগড়াছড়ি) " + SITES,
    "সাজেক OR পর্যটন বান্দরবান রাঙামাটি",
]

try:
    from googlenewsdecoder import gnewsdecoder
except Exception:
    gnewsdecoder = None
try:
    from PIL import Image
except Exception:
    Image = None


def get(url, timeout=12, limit=None):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "bn,en;q=0.8"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = r.read(limit) if limit else r.read()
        return data, r.headers.get("Content-Type", "")


def parse_rss(xml_bytes):
    items = []
    root = ET.fromstring(xml_bytes)
    for n in root.iter("item"):
        raw = (n.findtext("title") or "").strip()
        src_el = n.find("source")
        source = (src_el.text or "").strip() if src_el is not None else ""
        title = raw
        if source and raw.endswith(" - " + source):
            title = raw[: -(len(source) + 3)]
        elif " - " in raw:
            title, _, tail = raw.rpartition(" - ")
            source = source or tail.strip()
        try:
            ts = int(parsedate_to_datetime(n.findtext("pubDate")).timestamp() * 1000)
        except Exception:
            ts = 0
        items.append({"t": re.sub(r"\s+", " ", title).strip(), "u": (n.findtext("link") or "").strip(),
                      "s": source or "অনলাইন পোর্টাল", "d": ts, "e": "", "i": ""})
    return items


def fetch_feed(q):
    url = "https://news.google.com/rss/search?q=%s&hl=bn&gl=BD&ceid=BD:bn" % urllib.parse.quote(q + " when:3d")
    for _ in range(2):
        try:
            data, _ = get(url, 20)
            return parse_rss(data)
        except Exception as e:
            print("feed error:", q[:30], e, file=sys.stderr)
            time.sleep(2)
    return []


def dedupe(items):
    seen_u, seen_t, out = set(), set(), []
    for it in items:
        key = re.sub(r"[^\u0980-\u09FFa-zA-Z0-9]", "", it["t"])[:60] + "_" + it["s"]
        if not it["t"] or it["u"] in seen_u or key in seen_t:
            continue
        seen_u.add(it["u"]); seen_t.add(key); out.append(it)
    return out


META = re.compile(r"<meta\b[^>]*>", re.I)


def meta_content(page, names):
    for m in META.finditer(page):
        tag = m.group(0)
        nm = re.search(r'(?:property|name)\s*=\s*["\']([^"\']+)["\']', tag, re.I)
        if nm and nm.group(1).lower() in names:
            c = re.search(r'content\s*=\s*"([^"]*)"|content\s*=\'([^\']*)\'', tag, re.I)
            if c:
                return html.unescape(c.group(1) or c.group(2) or "").strip()
    return ""


def resolve(link):
    if "news.google.com" not in link or not gnewsdecoder:
        return link
    try:
        r = gnewsdecoder(link, interval=1)
        if r.get("status"):
            return r["decoded_url"]
    except Exception as e:
        print("decode error:", e, file=sys.stderr)
    return link


def save_image(img_url, base):
    try:
        data, ctype = get(urllib.parse.urljoin(base, img_url), 15, 6_000_000)
    except Exception:
        return ""
    if "image" not in ctype.lower() and not re.search(r"\.(jpe?g|png|webp)(\?|$)", img_url, re.I):
        return ""
    name = hashlib.sha1(img_url.encode()).hexdigest()[:14] + ".jpg"
    path = os.path.join(IMG_DIR, name)
    try:
        if Image:
            import io
            im = Image.open(io.BytesIO(data)).convert("RGB")
            if im.width < 400:
                return ""
            if im.width > 1080:
                im = im.resize((1080, round(im.height * 1080 / im.width)))
            im.save(path, "JPEG", quality=82, optimize=True)
        else:
            if len(data) < 15_000:
                return ""
            open(path, "wb").write(data)
    except Exception:
        return ""
    return "data/img/" + name


def enrich(it):
    try:
        url = resolve(it["u"])
        if "news.google.com" in url:
            return it                      # মূল পাতা পাওয়া যায়নি; ছবি/বিবরণ ছাড়াই থাকবে
        it["u"] = url
        page = get(url, 12, 400_000)[0].decode("utf-8", "ignore")
        desc = meta_content(page, {"og:description", "description", "twitter:description"})
        desc = re.sub(r"\s+", " ", desc)
        if len(desc) >= 30 and desc[:40] != it["t"][:40]:
            it["e"] = desc[:260]
        img = meta_content(page, {"og:image", "twitter:image"})
        if img:
            it["i"] = save_image(img, url)
    except Exception as e:
        print("enrich error:", it["t"][:30], e, file=sys.stderr)
    return it


def main():
    os.makedirs(IMG_DIR, exist_ok=True)
    items = []
    for q in QUERIES:
        items += fetch_feed(q)
    items = dedupe(items)
    items.sort(key=lambda x: x["d"], reverse=True)
    items = items[:MAX_ITEMS]
    if not items:
        print("কোনো খবর পাওয়া যায়নি; আগের ফাইল অপরিবর্তিত থাকল", file=sys.stderr)
        return 0
    with ThreadPoolExecutor(max_workers=6) as ex:
        head = list(ex.map(enrich, items[:MAX_PAGES]))
    items = head + items[MAX_PAGES:]
    used = {os.path.basename(x["i"]) for x in items if x["i"]}
    for f in os.listdir(IMG_DIR):          # অব্যবহৃত পুরনো ছবি মুছে রিপো ছোট রাখা
        if f.endswith(".jpg") and f not in used:
            os.remove(os.path.join(IMG_DIR, f))
    out = {"generatedAt": datetime.now(timezone.utc).isoformat(), "items": items}
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
    print("খবর: %d, ছবি: %d, বিবরণ: %d" % (len(items), len(used), sum(1 for x in items if x["e"])))
    return 0


if __name__ == "__main__":
    sys.exit(main())
