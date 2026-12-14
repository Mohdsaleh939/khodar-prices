#!/usr/bin/env python3
"""
Fetch a realistic, background-free photo for every produce item.

Source: Pixabay API (free key from https://pixabay.com/api/docs/).
For each item it searches "<query> isolated white background", prefers
results whose edges are near-white (studio shots), downloads the large
version, removes the background with rembg, trims and saves:

    app/src/main/assets/photos/<key>.png
    app/src/main/assets/photos/manifest.json   (list of available keys)
    tools/photo_credits.json                    (Pixabay page per photo)

Existing photos are kept (so you can replace any file by hand);
use --force to refetch, or --only tomato,kiwi to refetch some.

Usage:  PIXABAY_KEY=xxxx python3 tools/fetch_photos.py [--force] [--only a,b]
"""
import io, json, os, sys, time, urllib.parse, urllib.request
from PIL import Image, ImageStat

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "app", "src", "main", "assets", "photos")
QUERIES = json.load(open(os.path.join(ROOT, "tools", "photo_queries.json"), encoding="utf-8"))
CREDITS = os.path.join(ROOT, "tools", "photo_credits.json")
UA = {"User-Agent": "KhodarPrices/1.0"}


def get(url, timeout=60):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
        return r.read()


def search(key, query):
    params = urllib.parse.urlencode({
        "key": key, "q": f"{query} isolated white background", "image_type": "photo",
        "safesearch": "true", "per_page": 30, "order": "popular",
    })
    hits = json.loads(get("https://pixabay.com/api/?" + params)).get("hits", [])
    if len(hits) < 5:  # fall back to a broader search
        params = urllib.parse.urlencode({"key": key, "q": query, "image_type": "photo",
                                         "safesearch": "true", "per_page": 30, "order": "popular"})
        hits += json.loads(get("https://pixabay.com/api/?" + params)).get("hits", [])
    return hits


def edge_whiteness(img):
    """Mean brightness of a 6% frame around the picture (higher = cleaner studio background)."""
    g = img.convert("L"); w, h = g.size; b = max(4, int(min(w, h) * .06))
    parts = [g.crop((0, 0, w, b)), g.crop((0, h - b, w, h)), g.crop((0, 0, b, h)), g.crop((w - b, 0, w, h))]
    m = sum(ImageStat.Stat(p).mean[0] for p in parts) / 4
    sd = sum(ImageStat.Stat(p).stddev[0] for p in parts) / 4
    return m - sd


def pick(hits):
    best, best_score = None, -1e9
    for hit in hits[:15]:
        try:
            prev = Image.open(io.BytesIO(get(hit["previewURL"], 20)))
        except Exception:
            continue
        ratio = hit["imageWidth"] / max(1, hit["imageHeight"])
        score = edge_whiteness(prev) + min(hit.get("likes", 0), 300) * .05 - abs(1.2 - ratio) * 20
        if score > best_score:
            best, best_score = hit, score
    return best


def cutout(raw, session):
    from rembg import remove
    img = Image.open(io.BytesIO(raw)).convert("RGB")
    img.thumbnail((1400, 1400))
    out = remove(img, session=session, post_process_mask=True)
    box = out.getchannel("A").point(lambda a: 255 if a > 20 else 0).getbbox()
    if box:
        out = out.crop(box)
    out.thumbnail((900, 900), Image.LANCZOS)
    return out


def main():
    key = os.environ.get("PIXABAY_KEY")
    if not key:
        sys.exit("Set PIXABAY_KEY (free key: https://pixabay.com/api/docs/)")
    force = "--force" in sys.argv
    only = None
    if "--only" in sys.argv:
        only = set(sys.argv[sys.argv.index("--only") + 1].split(","))
    os.makedirs(OUT, exist_ok=True)
    credits = json.load(open(CREDITS)) if os.path.exists(CREDITS) else {}

    from rembg import new_session
    session = new_session("isnet-general-use")

    for pkey, query in QUERIES.items():
        dest = os.path.join(OUT, pkey + ".png")
        if only and pkey not in only:
            continue
        if os.path.exists(dest) and not force and not only:
            print(f"= {pkey}: kept existing"); continue
        try:
            hit = pick(search(key, query))
            if not hit:
                print(f"! {pkey}: no result"); continue
            out = cutout(get(hit["largeImageURL"]), session)
            out.save(dest)
            credits[pkey] = {"pixabay": hit["pageURL"], "user": hit.get("user")}
            print(f"+ {pkey}: {hit['pageURL']}")
        except Exception as e:
            print(f"! {pkey}: {e}")
        time.sleep(0.7)  # stay well inside Pixabay's rate limit

    have = sorted(f[:-4] for f in os.listdir(OUT) if f.endswith(".png"))
    json.dump(have, open(os.path.join(OUT, "manifest.json"), "w"))
    json.dump(credits, open(CREDITS, "w"), indent=2)
    print(f"{len(have)}/{len(QUERIES)} photos ready")


if __name__ == "__main__":
    main()
