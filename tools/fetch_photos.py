#!/usr/bin/env python3
"""
Fetch a realistic, background-free photo for every produce item.

Saves up to 3 different photos per item (<key>_1.png .. <key>_3.png);
the app has a "صورة ثانية" button to switch between them.

Source: Pixabay API (free key from https://pixabay.com/api/docs/).
For each item it searches "<query> isolated white background", prefers
results whose edges are near-white (studio shots), downloads the large
version, removes the background with rembg, trims and saves:

    app/src/main/assets/photos/<key>_<n>.png
    app/src/main/assets/photos/manifest.json   ({key: number of photos})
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
VARIANTS = 3
GENERIC = {"fruit", "cob", "root", "pod", "leaves", "red", "green", "isolated"}
BAD_TAGS = {"juice", "drink", "glass", "smoothie", "salad", "soup", "cake", "dish", "meal", "cocktail",
            "sauce", "plate", "pizza", "bread", "jam", "dessert", "pie", "wine", "beer", "woman", "man",
            "girl", "boy", "hand", "hands", "person", "people", "market", "cartoon", "illustration",
            "drawing", "flower", "tree", "plant", "field", "garden", "farm", "basket", "knife", "cooking",
            "cooked", "fried", "baked", "grilled", "chips", "fries", "dried", "cat", "dog", "toy"}


def norm(w):
    """Very small singularizer so 'tomatoes'/'tomato', 'cherries'/'cherry', 'grapes'/'grape' match."""
    w = w.strip().lower()
    if len(w) > 4 and w.endswith("ies"):
        return w[:-3] + "y"
    if len(w) > 4 and w.endswith("oes"):
        return w[:-2]
    if len(w) > 4 and w.endswith(("ches", "shes", "xes", "sses")):
        return w[:-2]
    if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
        return w[:-1]
    return w


def required_words(query):
    return [norm(w) for w in query.split() if w.lower() not in GENERIC]


def tags_ok(hit, need):
    tags = [t.strip().lower() for t in hit.get("tags", "").split(",")]
    words = {norm(w) for t in tags for w in t.split()}
    if words & BAD_TAGS or {norm(b) for b in BAD_TAGS} & words:
        return False, 0
    if not all(w in words for w in need):
        return False, 0
    first = {norm(w) for w in tags[0].split()} if tags else set()
    return True, (25 if need and need[-1] in first else 0)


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


def pick(hits, query, n=VARIANTS):
    """Return up to n good hits: tags must name the item, no juice/salad/people..., clean background."""
    need = required_words(query)
    scored, seen = [], set()
    for hit in hits:
        if hit["id"] in seen:
            continue
        seen.add(hit["id"])
        ok, bonus = tags_ok(hit, need)
        if not ok:
            continue
        try:
            prev = Image.open(io.BytesIO(get(hit["previewURL"], 20)))
        except Exception:
            continue
        ratio = hit["imageWidth"] / max(1, hit["imageHeight"])
        score = edge_whiteness(prev) + bonus + min(hit.get("likes", 0), 300) * .05 - abs(1.2 - ratio) * 20
        scored.append((score, hit))
        if len(scored) >= 12:
            break
    scored.sort(key=lambda x: -x[0])
    return [h for _, h in scored[:n]]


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
        if only and pkey not in only:
            continue
        if os.path.exists(os.path.join(OUT, pkey + "_1.png")) and not force and not only:
            print(f"= {pkey}: kept existing"); continue
        try:
            hits = pick(search(key, query), query)
            if not hits:
                print(f"! {pkey}: no matching photo (kept old ones)"); continue
            for f in os.listdir(OUT):  # remove old photos of this item
                if f == pkey + ".png" or (f.startswith(pkey + "_") and f[len(pkey) + 1:-4].isdigit()):
                    os.remove(os.path.join(OUT, f))
            credits[pkey] = []
            for n, hit in enumerate(hits, 1):
                cutout(get(hit["largeImageURL"]), session).save(os.path.join(OUT, f"{pkey}_{n}.png"))
                credits[pkey].append({"pixabay": hit["pageURL"], "tags": hit.get("tags")})
                print(f"+ {pkey}_{n}: {hit['tags']}  {hit['pageURL']}")
                time.sleep(0.3)
        except Exception as e:
            print(f"! {pkey}: {e}")
        time.sleep(0.7)  # stay well inside Pixabay's rate limit

    for f in os.listdir(OUT):  # migrate any old single "<key>.png" to "<key>_1.png"
        if f.endswith(".png") and f[:-4] in QUERIES and not os.path.exists(os.path.join(OUT, f[:-4] + "_1.png")):
            os.rename(os.path.join(OUT, f), os.path.join(OUT, f[:-4] + "_1.png"))
    have = {}
    for f in os.listdir(OUT):
        if f.endswith(".png") and "_" in f:
            k, n = f[:-4].rsplit("_", 1)
            if n.isdigit():
                have[k] = max(have.get(k, 0), int(n))
    json.dump(dict(sorted(have.items())), open(os.path.join(OUT, "manifest.json"), "w"))
    json.dump(credits, open(CREDITS, "w"), indent=2)
    print(f"{len(have)}/{len(QUERIES)} items have photos ({sum(have.values())} photos)")


if __name__ == "__main__":
    main()
