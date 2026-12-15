#!/usr/bin/env python3
"""
Fetch a realistic, background-free photo for every produce item — and VERIFY it.

Why verification: Pixabay tags are written by uploaders, so "cabbage" also
returns broccoli, "mint" returns a lemon with a mint leaf, "melon" returns a
Christmas ball... Tags alone are not enough.

Pipeline per item:
  1. Search Pixabay ("<query> isolated white background"), filter by tags
     and studio-like (white) edges.
  2. Download, remove the background (rembg).
  3. Ask an image AI model (OpenAI CLIP, runs locally on the CPU) which of
     ALL our items (+ common junk like burgers, ornaments, drawings) the
     cut-out looks like. Keep the photo only if OUR item wins clearly.
  4. Save up to 3 photos: app/src/main/assets/photos/<key>_<n>.png

Outputs:
    app/src/main/assets/photos/manifest.json  ({key: number of photos})
    tools/photo_credits.json                  (Pixabay page + id per photo)
    tools/review.jpg                          (contact sheet of ALL photos — open it on GitHub to check)
    tools/review.txt                          (CLIP check of every bundled photo; "??" = suspicious)

Never want a specific Pixabay photo again? Put its id in tools/photo_blocklist.json:
    {"cabbage": [123456]}

Your own photos: drop them in tools/manual/ named after the item key
(e.g. tools/manual/thai-chestnut.jpg, tools/manual/coriander_2.jpg). The next run
removes their background, adds them to the app and moves them to tools/manual/done/.
They are trusted as-is (no CLIP check).

photo_queries.json values may be one search string or a list of alternatives.

Existing photos are kept; --force refetches all, --only tomato,kiwi refetches some.
Usage:  PIXABAY_KEY=xxxx python3 tools/fetch_photos.py [--force] [--only a,b] [--check-only]
"""
import io, json, os, sys, time, urllib.parse, urllib.request
from PIL import Image, ImageDraw, ImageStat

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOLS = os.path.join(ROOT, "tools")
OUT = os.path.join(ROOT, "app", "src", "main", "assets", "photos")
QUERIES = json.load(open(os.path.join(TOOLS, "photo_queries.json"), encoding="utf-8"))
CREDITS = os.path.join(TOOLS, "photo_credits.json")
BLOCK_F = os.path.join(TOOLS, "photo_blocklist.json")
UA = {"User-Agent": "KhodarPrices/1.0"}
VARIANTS = 3
MIN_PROB = 0.45          # CLIP: our item must be top-1 AND at least this probability
MIN_PROB_SIB = 0.30      # ...lower bar when a look-alike sibling item splits the vote (still must be top-1)
SIBLINGS = [
    {"bell-pepper", "green-pepper", "red-pepper", "hot-pepper"},
    {"cabbage", "red-cabbage", "lettuce"},
    {"orange", "mandarin", "clementine", "pomelo", "lemon", "lime"},
    {"onion", "green-onion"},
    {"parsley", "coriander", "mint"},
    {"cherries", "plum", "green-plum"},
    {"cucumber", "zucchini"},
]
HAS_SIBLING = set().union(*SIBLINGS)
GENERIC = {"fruit", "cob", "root", "pod", "leaves", "red", "green", "isolated", "head", "bunch", "fresh", "whole"}
BAD_TAGS = {"juice", "drink", "glass", "smoothie", "salad", "soup", "cake", "dish", "meal", "cocktail",
            "sauce", "plate", "pizza", "bread", "jam", "dessert", "pie", "wine", "beer", "woman", "man",
            "girl", "boy", "hand", "hands", "person", "people", "market", "cartoon", "illustration",
            "drawing", "flower", "tree", "plant", "field", "garden", "farm", "basket", "knife", "cooking",
            "cooked", "fried", "baked", "grilled", "chips", "fries", "dried", "cat", "dog", "toy",
            "christmas", "ornament", "burger", "hamburger", "jar", "tea", "vector", "pattern", "clipart"}

# What CLIP should see for each item (English description of the real thing)
CLIP_LABELS = {
    "tomato": "tomatoes", "cucumber": "cucumbers", "potato": "potatoes", "sweet-potato": "sweet potatoes",
    "onion": "onions", "garlic": "garlic bulbs", "carrot": "carrots", "eggplant": "an eggplant",
    "bell-pepper": "bell peppers", "hot-pepper": "hot chili peppers", "zucchini": "zucchini squash",
    "lettuce": "a head of green lettuce", "cabbage": "a head of white cabbage", "cauliflower": "a cauliflower",
    "broccoli": "broccoli", "corn": "corn on the cob", "mushroom": "fresh mushrooms",
    "peas": "green pea pods", "ginger": "ginger root", "parsley": "a bunch of parsley",
    "mint": "fresh mint leaves", "olive": "olives", "lemon": "yellow lemons", "lime": "green limes",
    "red-apple": "red apples", "green-apple": "green apples", "banana": "bananas", "orange": "oranges",
    "mandarin": "mandarins", "grapes": "a bunch of grapes", "watermelon": "a watermelon",
    "melon": "a cantaloupe melon", "strawberry": "strawberries", "cherries": "cherries",
    "peach": "peaches", "pear": "pears", "pineapple": "a pineapple", "mango": "mangoes",
    "kiwi": "kiwi fruit", "avocado": "avocados", "coconut": "a coconut", "blueberries": "blueberries",
    "green-pepper": "green bell peppers", "red-pepper": "red bell peppers",
    "red-cabbage": "a head of red cabbage", "green-onion": "a bunch of green onions (scallions)",
    "coriander": "a bunch of fresh coriander (cilantro)", "green-plum": "small green unripe plums (greengage)",
    "plum": "purple plums", "clementine": "clementines", "pomelo": "a large pomelo citrus fruit",
    "chestnut": "brown chestnuts", "thai-chestnut": "peeled roasted chestnuts",
}
# Things that are NOT produce, so junk can win instead of a wrong item
DISTRACTORS = ["a burger", "a cake", "a christmas ornament", "a glass jar", "a drink", "a salad on a plate",
               "a cartoon drawing", "a flower", "a papaya", "a person", "a pumpkin", "a radish"]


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
    if words & {norm(b) for b in BAD_TAGS}:
        return False, 0
    if not all(w in words for w in need):
        return False, 0
    first = {norm(w) for w in tags[0].split()} if tags else set()
    return True, (25 if need and need[-1] in first else 0)


def get(url, timeout=60):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
        return r.read()


def search(key, query):
    base = {"key": key, "image_type": "photo", "safesearch": "true", "per_page": 50, "order": "popular"}
    hits = json.loads(get("https://pixabay.com/api/?" + urllib.parse.urlencode(
        dict(base, q=f"{query} isolated white background")))).get("hits", [])
    if len(hits) < 10:  # fall back to a broader search
        hits += json.loads(get("https://pixabay.com/api/?" + urllib.parse.urlencode(dict(base, q=query)))).get("hits", [])
    return hits


def edge_whiteness(img):
    """Mean brightness of a 6% frame around the picture (higher = cleaner studio background)."""
    g = img.convert("L"); w, h = g.size; b = max(4, int(min(w, h) * .06))
    parts = [g.crop((0, 0, w, b)), g.crop((0, h - b, w, h)), g.crop((0, 0, b, h)), g.crop((w - b, 0, w, h))]
    m = sum(ImageStat.Stat(p).mean[0] for p in parts) / 4
    sd = sum(ImageStat.Stat(p).stddev[0] for p in parts) / 4
    return m - sd


def rank(hits, query, blocked):
    """Candidates ordered best-first: tags must name the item, no junk tags, clean background."""
    need = required_words(query)
    scored, seen = [], set()
    for hit in hits:
        if hit["id"] in seen or hit["id"] in blocked:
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
        if len(scored) >= 15:
            break
    scored.sort(key=lambda x: -x[0])
    return [h for _, h in scored]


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


# ---------------- CLIP verification ----------------
class Verifier:
    MODEL = "openai/clip-vit-base-patch16"

    def __init__(self):
        import torch
        from transformers import CLIPModel, CLIPProcessor
        self.torch = torch
        self.model = CLIPModel.from_pretrained(self.MODEL).eval()
        self.proc = CLIPProcessor.from_pretrained(self.MODEL)
        self.keys = list(CLIP_LABELS) + [None] * len(DISTRACTORS)
        texts = [f"a photo of {v}, isolated on white" for v in CLIP_LABELS.values()] + \
                [f"a photo of {d}" for d in DISTRACTORS]
        with torch.no_grad():
            t = self._text_emb(self.proc(text=texts, return_tensors="pt", padding=True))
        self.text = t / t.norm(dim=-1, keepdim=True)
        self.names = list(CLIP_LABELS.values()) + DISTRACTORS

    # Compute CLIP embeddings directly from the sub-models + projections.
    # get_text_features/get_image_features return a tensor in transformers 4.x but a
    # BaseModelOutputWithPooling in 5.x; this path works the same on both.
    def _text_emb(self, inputs):
        out = self.model.text_model(input_ids=inputs["input_ids"], attention_mask=inputs.get("attention_mask"))
        return self.model.text_projection(out.pooler_output)

    def _image_emb(self, inputs):
        out = self.model.vision_model(pixel_values=inputs["pixel_values"])
        return self.model.visual_projection(out.pooler_output)

    def check(self, rgba, key):
        """-> (ok, prob_of_key, best_name)"""
        bg = Image.new("RGB", rgba.size, "white")
        bg.paste(rgba, mask=rgba.getchannel("A") if rgba.mode == "RGBA" else None)
        with self.torch.no_grad():
            f = self._image_emb(self.proc(images=bg, return_tensors="pt"))
            f = f / f.norm(dim=-1, keepdim=True)
            p = (100 * f @ self.text.T).softmax(dim=-1)[0]
        best = int(p.argmax())
        mine = self.keys.index(key) if key in self.keys else -1
        pk = float(p[mine]) if mine >= 0 else 0.0
        need = MIN_PROB_SIB if key in HAS_SIBLING else MIN_PROB
        return (best == mine and pk >= need), pk, self.names[best]


# ---------------- review outputs ----------------
def bundled_files():
    have = {}
    for f in sorted(os.listdir(OUT)):
        if f.endswith(".png") and "_" in f:
            k, n = f[:-4].rsplit("_", 1)
            if n.isdigit():
                have.setdefault(k, []).append(f)
    return have


def renumber_and_manifest():
    have = bundled_files()
    for k, fs in have.items():
        fs.sort(key=lambda f: int(f[:-4].rsplit("_", 1)[1]))
        for i, f in enumerate(fs, 1):
            os.rename(os.path.join(OUT, f), os.path.join(OUT, f"tmp__{k}_{i}.png"))
    for f in os.listdir(OUT):
        if f.startswith("tmp__"):
            os.rename(os.path.join(OUT, f), os.path.join(OUT, f[5:]))
    have = bundled_files()
    json.dump({k: len(v) for k, v in sorted(have.items())}, open(os.path.join(OUT, "manifest.json"), "w"))
    return have


def review(have, verifier):
    lines, marks = [], {}
    for k, fs in have.items():
        for f in fs:
            if verifier and k in CLIP_LABELS:
                ok, pk, best = verifier.check(Image.open(os.path.join(OUT, f)).convert("RGBA"), k)
                marks[f] = ok
                lines.append(f"{'OK' if ok else '??'}  {f:22s} p={pk:.2f}  looks like: {best}")
    missing = [k for k in QUERIES if k not in have]
    lines.append("")
    lines.append("MISSING (app shows a drawing): " + (", ".join(missing) or "none"))
    open(os.path.join(TOOLS, "review.txt"), "w").write("\n".join(lines) + "\n")

    files = [f for fs in have.values() for f in fs]
    T, cols = 180, 8
    rows = (len(files) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * T, max(1, rows) * (T + 20)), "white")
    d = ImageDraw.Draw(sheet)
    for i, f in enumerate(files):
        im = Image.open(os.path.join(OUT, f)).convert("RGBA"); im.thumbnail((T - 8, T - 8))
        x, y = (i % cols) * T, (i // cols) * (T + 20)
        sheet.paste(im, (x + 4, y + 4), im)
        bad = marks.get(f) is False
        d.text((x + 4, y + T), ("?? " if bad else "") + f[:-4], fill="red" if bad else "black")
        if bad:
            d.rectangle((x + 1, y + 1, x + T - 2, y + T + 18), outline="red", width=3)
    sheet.save(os.path.join(TOOLS, "review.jpg"), quality=80)
    print("\n".join(lines))


def query_list(q):
    return q if isinstance(q, list) else [q]


def candidates(key, queries, blocked):
    """Search every alternative query; merge, keeping the best-ranked order and no duplicates."""
    out, seen = [], set()
    for q in query_list(queries):
        try:
            for hit in rank(search(key, q), q, blocked):
                if hit["id"] not in seen:
                    seen.add(hit["id"]); out.append(hit)
        except Exception as e:
            print(f"  ! search '{q}': {e}")
        time.sleep(0.5)
    return out


MANUAL = os.path.join(TOOLS, "manual")


def import_manual(session, credits):
    """Cut out the user's own photos from tools/manual/ and add them to the app."""
    if not os.path.isdir(MANUAL):
        return
    done = os.path.join(MANUAL, "done"); os.makedirs(done, exist_ok=True)
    for f in sorted(os.listdir(MANUAL)):
        stem, ext = os.path.splitext(f)
        if ext.lower() not in (".jpg", ".jpeg", ".png", ".webp"):
            continue
        key = stem.rsplit("_", 1)[0] if stem.rsplit("_", 1)[-1].isdigit() else stem
        n = 1
        while os.path.exists(os.path.join(OUT, f"{key}_{n}.png")):
            n += 1
        try:
            cutout(open(os.path.join(MANUAL, f), "rb").read(), session).save(os.path.join(OUT, f"{key}_{n}.png"))
            credits.setdefault(key, [])
            if not isinstance(credits[key], list):
                credits[key] = []
            credits[key].append({"manual": f})
            os.replace(os.path.join(MANUAL, f), os.path.join(done, f))
            print(f"+ {key}_{n}: your photo {f}")
        except Exception as e:
            print(f"! manual {f}: {e}")


def main():
    force = "--force" in sys.argv
    check_only = "--check-only" in sys.argv
    only = set(sys.argv[sys.argv.index("--only") + 1].split(",")) if "--only" in sys.argv else None
    os.makedirs(OUT, exist_ok=True)
    try:
        credits = json.load(open(CREDITS))
        if not isinstance(credits, dict):
            credits = {}
    except Exception:
        credits = {}
    blocklist = json.load(open(BLOCK_F)) if os.path.exists(BLOCK_F) else {}

    verifier = Verifier()   # fails loudly if the model can't load: never accept unverified photos

    if not check_only:
        key = os.environ.get("PIXABAY_KEY")
        if not key:
            sys.exit("Set PIXABAY_KEY (free key: https://pixabay.com/api/docs/)")
        from rembg import new_session
        session = new_session("isnet-general-use")
        import_manual(session, credits)

        for pkey, query in QUERIES.items():
            if only and pkey not in only:
                continue
            if os.path.exists(os.path.join(OUT, pkey + "_1.png")) and not force and not only:
                print(f"= {pkey}: kept existing"); continue
            try:
                blocked = set(blocklist.get(pkey, []))
                accepted = []
                for hit in candidates(key, query, blocked):
                    if len(accepted) >= VARIANTS:
                        break
                    img = cutout(get(hit["largeImageURL"]), session)
                    ok, pk, best = verifier.check(img, pkey)
                    print(f"  {'✓' if ok else '✗'} {pkey} #{hit['id']} p={pk:.2f} looks like '{best}'")
                    if ok:
                        accepted.append((img, hit))
                    time.sleep(0.3)
                if not accepted:
                    print(f"! {pkey}: no verified photo (kept old ones)"); continue
                for f in os.listdir(OUT):  # remove old photos of this item
                    if f.startswith(pkey + "_") and f[len(pkey) + 1:-4].isdigit():
                        os.remove(os.path.join(OUT, f))
                credits[pkey] = []
                for n, (img, hit) in enumerate(accepted, 1):
                    img.save(os.path.join(OUT, f"{pkey}_{n}.png"))
                    credits[pkey].append({"id": hit["id"], "pixabay": hit["pageURL"], "tags": hit.get("tags")})
                    print(f"+ {pkey}_{n}: #{hit['id']} {hit['pageURL']}")
            except Exception as e:
                print(f"! {pkey}: {e}")
            time.sleep(0.7)  # stay well inside Pixabay's rate limit
        json.dump(credits, open(CREDITS, "w"), indent=2)

    have = renumber_and_manifest()
    review(have, verifier)
    print(f"{len(have)}/{len(QUERIES)} items have photos ({sum(len(v) for v in have.values())} photos)")


if __name__ == "__main__":
    main()
