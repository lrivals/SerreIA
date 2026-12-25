"""Background images of ablation C, collected from Wikimedia Commons (docs/24 P3, docs/03 §3.2).

python -I tools/collect_backgrounds.py <stage> [options]

Stages, run in this order; each one reads and writes files in data/backgrounds_candidats/
and can be run again after an interruption (the PC may be on battery):
  search    fixed categories -> candidats.jsonl ; licence, format and size read in the metadata
  download  thumbnails in the order of the quotas -> <cat>/commons_<pageid>.jpg, technical
            checks and hashes -> telecharges.jsonl (--per-cat: how many to have per category)
  check     duplicates, closeness to an evaluation image, faces -> controle.csv
  sheets    numbered contact sheets of what remains to review -> planches/
  select    reviews (revue/*.csv) and quotas -> data/backgrounds/, LICENCES.md,
            tools/backgrounds_manifest.csv, tools/backgrounds_rejets.csv
  verify    SHA-256 of data/backgrounds/ against the manifest

The criteria are frozen in docs/24 P3 and must not be changed for P3. Downloaded bytes are
untrusted: they are only decoded by Pillow (pixel limit kept) and written again as JPEG.
"""

import argparse
import csv
import hashlib
import html
import io
import json
import re
import shutil
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:  # run with `python -I`, which leaves the script dir out
    sys.path.insert(0, str(ROOT))

WORK = ROOT / "data" / "backgrounds_candidats"
OUT = ROOT / "data" / "backgrounds"
MANIFEST = ROOT / "tools" / "backgrounds_manifest.csv"
REJECTS = ROOT / "tools" / "backgrounds_rejets.csv"

API = "https://commons.wikimedia.org/w/api.php"
# Generic client name, no contact: Commons treats it as an unidentified client (10 requests
# per minute), hence one request every 7 s, one at a time.
USER_AGENT = "bg-image-collector/0.1 (CC0/CC-BY image set builder; python-urllib)"
MIN_INTERVAL_S = 7.0
THUMB_WIDTH = 1280
PAGE_SIZE = 50
MAX_RESULTS = 200  # per category

# Frozen Commons categories (docs/24 P3), in this order: files listed directly in each one (no
# subcategory walk), MAX_RESULTS at most, in the category's own order; a file listed twice
# counts in the first category. The full-text search was refused to anonymous clients on
# 25/12/2026 (cirrussearch-too-busy-error), hence the category listing, decided before any
# download.
QUERIES: dict[str, list[str]] = {
    "serre": [
        "Indoor views of greenhouses",
        "Polytunnels",
        "Polytunnels in Germany",
        "Polytunnels in the United Kingdom",
        "Strawberry polytunnels",
        "Hydroponics",
        "Hydroponics in France",
        "Greenhouse heating",
        "Greenhouse horticulture",
    ],
    "terreau": [
        "Compost",
        "Compost piles",
        "Peat",
        "Humus",
        "Soil samples",
        "Vermicomposting",
    ],
    "bache": [
        "Plastic mulch",
        "Tarpaulins",
        "Blue tarpaulins",
        "Sheet mulching",
        "Canvas mulching",
        "Horticultural fleece",
        "Mulch",
        "Bark chips",
    ],
    "banquette": [
        "Groups of flowerpots",
        "Seed pots",
        "Plant nurseries",
        "Retail plant nurseries",
        "Garden centres",
    ],
}
QUOTAS = {"serre": 200, "terreau": 120, "bache": 90, "banquette": 90}

MIMES = {"image/jpeg", "image/png"}
MIN_SHORT_SIDE = 600
MAX_ASPECT = 3.0
MIN_CHANNEL_SPREAD = 4.0  # mean |R-G|, |G-B|, |R-B| on 0-255: below, the image is grey
MIN_LUMA_STD = 12.0
MAX_LONG_SIDE = 1024
JPEG_QUALITY = 92
MAX_PHASH, MAX_DHASH = 6, 8  # same as vision.datasets.build_index
# Review motives (docs/24 P3): a reviewed image is kept unless listed with one of them.
MOTIFS = {"personne", "gros_plan", "malade", "hors_sujet", "filigrane", "illisible"}


# --- pure helpers (tested without network, tests/test_collect_backgrounds.py) -----------------


def parse_licence(code: str | None) -> str | None:
    """'CC0' or 'CC BY x.y' from the Commons `License` field, None for anything else.

    BY-SA, NC, ND, public domain marks, GFDL and an empty field are all refused.
    """
    c = (code or "").strip().lower()
    if c in {"cc0", "cc-zero", "cc0-1.0"}:
        return "CC0"
    m = re.fullmatch(r"cc-by-(\d(?:\.\d)?)", c)
    return f"CC BY {m.group(1)}" if m else None


def strip_html(text: str | None) -> str:
    """Plain text of an extmetadata value (Artist is HTML)."""
    t = re.sub(r"<[^>]+>", "", text or "")
    return re.sub(r"\s+", " ", html.unescape(t)).strip()


def url_order(url: str) -> str:
    """Order of the quotas: SHA-256 of the image URL."""
    return hashlib.sha256(url.encode()).hexdigest()


def metadata_reject(width: int, height: int, mime: str, licence: str | None) -> str | None:
    """Motive of rejection read in the metadata alone, None when the file may be downloaded."""
    if licence is None:
        return "licence"
    if mime not in MIMES:
        return "format"
    if min(width, height) < MIN_SHORT_SIDE:
        return "trop_petite"
    if max(width, height) > MAX_ASPECT * min(width, height):
        return "proportions"
    return None


def pixel_reject(rgb) -> str | None:
    """Motive for a grey or uniform image (uint8 H×W×3 array), None when it passes."""
    import numpy as np

    a = rgb.astype(np.float32)
    r, g, b = a[..., 0], a[..., 1], a[..., 2]
    spread = (np.abs(r - g).mean() + np.abs(g - b).mean() + np.abs(r - b).mean()) / 3
    if spread <= MIN_CHANNEL_SPREAD:
        return "noir_et_blanc"
    luma = 0.299 * r + 0.587 * g + 0.114 * b
    if luma.std() < MIN_LUMA_STD:
        return "uniforme"
    return None


def close_pairs(ph, dh, ref_ph, ref_dh, block: int = 256):
    """For each (ph, dh), index of the first close reference or -1 (pHash ≤ 6 and dHash ≤ 8)."""
    import numpy as np

    ph, dh = np.asarray(ph, np.uint64), np.asarray(dh, np.uint64)
    ref_ph, ref_dh = np.asarray(ref_ph, np.uint64), np.asarray(ref_dh, np.uint64)
    out = np.full(len(ph), -1, dtype=np.int64)
    if not len(ref_ph):
        return out
    for i in range(0, len(ph), block):
        dp = np.bitwise_count(ph[i : i + block, None] ^ ref_ph[None, :])
        dd = np.bitwise_count(dh[i : i + block, None] ^ ref_dh[None, :])
        ok = (dp <= MAX_PHASH) & (dd <= MAX_DHASH)
        hit = ok.any(axis=1)
        out[i : i + block][hit] = ok[hit].argmax(axis=1)
    return out


def first_of_duplicates(ph, dh) -> list[int]:
    """For each image, the index of an earlier near-duplicate, or -1 (keep the first one)."""
    import numpy as np

    ph, dh = np.asarray(ph, np.uint64), np.asarray(dh, np.uint64)
    out = [-1] * len(ph)
    for i in range(1, len(ph)):
        out[i] = int(close_pairs(ph[i : i + 1], dh[i : i + 1], ph[:i], dh[:i])[0])
    return out


def pick_quota(cands: list[dict], quotas: dict[str, int]) -> tuple[list[dict], list[dict]]:
    """Accepted candidates kept per category in URL-hash order, up to the quota; and the rest."""
    kept, over = [], []
    for cat, n in quotas.items():
        mine = sorted((c for c in cands if c["categorie"] == cat), key=lambda c: c["ordre"])
        kept += mine[:n]
        over += mine[n:]
    return kept, over


def read_reviews(paths) -> dict[int, str]:
    """pageid -> motive, from the review files (columns pageid,motif); unknown motives fail."""
    out: dict[int, str] = {}
    for p in paths:
        with open(p, newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                motif = row["motif"].strip()
                if motif not in MOTIFS:
                    raise ValueError(f"{p} : motif inconnu {motif!r} (attendus : {sorted(MOTIFS)})")
                out[int(row["pageid"])] = motif
    return out


# --- network ---------------------------------------------------------------------------------


@dataclass
class Client:
    """One request at a time, MIN_INTERVAL_S apart, Retry-After honoured on 429 and 503."""

    interval: float = MIN_INTERVAL_S
    _last: float = 0.0

    def get(self, url: str, tries: int = 6) -> bytes:
        delay = 10.0
        for attempt in range(tries):
            wait = self._last + self.interval - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            try:
                with urllib.request.urlopen(req, timeout=60) as r:
                    return r.read(40_000_000)
            except urllib.error.HTTPError as e:
                if e.code not in (429, 500, 502, 503, 504) or attempt == tries - 1:
                    raise
                ra = e.headers.get("Retry-After", "")
                pause = min(float(ra), 900.0) if ra.isdigit() else delay
                print(f"  HTTP {e.code}, pause {pause:.0f} s", flush=True)
                time.sleep(pause)
                delay = min(delay * 2, 600.0)
            except (urllib.error.URLError, TimeoutError) as e:
                if attempt == tries - 1:
                    raise
                print(f"  réseau : {e}, pause {delay:.0f} s", flush=True)
                time.sleep(delay)
                delay = min(delay * 2, 600.0)
        raise RuntimeError("unreachable")


# API errors sent with HTTP 200 that only mean "later": search engine or replicas busy.
RETRYABLE_API_ERRORS = {"cirrussearch-too-busy-error", "maxlag", "ratelimited", "readonly"}


class ApiError(RuntimeError):
    pass


def api_json(client: Client, url: str, tries: int = 8, pause: float = 60.0) -> dict:
    """JSON of an API call; a busy error is retried with a growing pause, any other raises."""
    for attempt in range(tries):
        data = json.loads(client.get(url))
        err = data.get("error")
        if not err:
            return data
        if err.get("code") not in RETRYABLE_API_ERRORS or attempt == tries - 1:
            raise ApiError(f"{err.get('code')}: {err.get('info')}")
        print(f"  API {err.get('code')}, pause {pause:.0f} s", flush=True)
        time.sleep(pause)
        pause = min(pause * 2, 900.0)
    raise RuntimeError("unreachable")


def list_params(category: str, cont: str | None) -> dict[str, str]:
    """Files of one Commons category with their image info, 50 per request."""
    p = {
        "action": "query",
        "format": "json",
        "formatversion": "2",
        "maxlag": "5",
        "generator": "categorymembers",
        "gcmtitle": f"Category:{category}",
        "gcmtype": "file",
        "gcmlimit": str(PAGE_SIZE),
        "prop": "imageinfo",
        "iiprop": "url|size|mime|extmetadata|sha1",
        "iiurlwidth": str(THUMB_WIDTH),
        "iiextmetadatafilter": "License|LicenseShortName|LicenseUrl|Artist",
    }
    if cont:
        p["gcmcontinue"] = cont
    return p


def record_of(page: dict, cat: str, query: str) -> dict | None:
    """Candidate record of one search result page, None without image info."""
    infos = page.get("imageinfo") or []
    if not infos:
        return None
    ii = infos[0]
    meta = ii.get("extmetadata") or {}
    licence = parse_licence((meta.get("License") or {}).get("value"))
    image_url = ii.get("url", "")
    return {
        "pageid": int(page["pageid"]),
        "titre": page.get("title", ""),
        "categorie": cat,
        "requete": query,
        "page_url": ii.get("descriptionurl", ""),
        "image_url": image_url,
        "thumb_url": ii.get("thumburl") or image_url,
        "largeur": int(ii.get("width", 0)),
        "hauteur": int(ii.get("height", 0)),
        "mime": ii.get("mime", ""),
        "licence": licence,
        "licence_commons": (meta.get("LicenseShortName") or {}).get("value", ""),
        "licence_url": (meta.get("LicenseUrl") or {}).get("value", ""),
        "auteur": strip_html((meta.get("Artist") or {}).get("value")) or "inconnu",
        "sha1_commons": ii.get("sha1", ""),
        "ordre": url_order(image_url),
    }


# --- stages ----------------------------------------------------------------------------------


def _jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def stage_search(client: Client) -> None:
    WORK.mkdir(parents=True, exist_ok=True)
    out = WORK / "candidats.jsonl"
    done = {(r["categorie"], r["requete"]) for r in _jsonl(WORK / "requetes.jsonl")}
    seen = {r["pageid"] for r in _jsonl(out)}
    for cat, queries in QUERIES.items():
        for q in queries:
            if (cat, q) in done:
                continue
            n_new, n_seen, cont = 0, 0, None
            batch: list[dict] = []
            while n_seen < MAX_RESULTS:
                url = f"{API}?{urllib.parse.urlencode(list_params(q, cont))}"
                data = api_json(client, url)
                # formatversion 2 keeps no order: the pageid gives a stable one.
                pages = sorted(data.get("query", {}).get("pages", []), key=lambda p: p["pageid"])
                for p in pages[: MAX_RESULTS - n_seen]:
                    n_seen += 1
                    rec = record_of(p, cat, q)
                    if rec is None or rec["pageid"] in seen:
                        continue
                    seen.add(rec["pageid"])
                    rec["rejet"] = metadata_reject(
                        rec["largeur"], rec["hauteur"], rec["mime"], rec["licence"]
                    )
                    batch.append(rec)
                    n_new += 1
                cont = data.get("continue", {}).get("gcmcontinue")
                if cont is None:
                    break
            # One query is written at once: an interrupted query is simply run again.
            # (api_json raises on an API error, so a query is never marked done by mistake.)
            with out.open("a", encoding="utf-8") as f:
                for rec in batch:
                    f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            with (WORK / "requetes.jsonl").open("a", encoding="utf-8") as f:
                f.write(json.dumps({"categorie": cat, "requete": q, "nouveaux": n_new}) + "\n")
            ok = sum(r["rejet"] is None for r in batch)
            print(f"{cat:10s} {q:35s} {n_new} nouveaux, {ok} retenus", flush=True)


def decode_untrusted(data: bytes):
    """RGB array of downloaded bytes, long side ≤ MAX_LONG_SIDE; raises on a bad file."""
    import numpy as np
    from PIL import Image, ImageOps

    with Image.open(io.BytesIO(data)) as im:
        if im.format not in {"JPEG", "PNG"}:
            raise ValueError(f"format {im.format}")
        im.load()
        im = ImageOps.exif_transpose(im).convert("RGB")
    im.thumbnail((MAX_LONG_SIDE, MAX_LONG_SIDE), Image.Resampling.LANCZOS)
    return np.asarray(im)


def stage_download(client: Client, per_cat: dict[str, int]) -> None:
    import imagehash
    from PIL import Image

    log = WORK / "telecharges.jsonl"
    done = {r["pageid"] for r in _jsonl(log)}
    cands = [c for c in _jsonl(WORK / "candidats.jsonl") if c["rejet"] is None]
    for cat in QUERIES:
        mine = sorted((c for c in cands if c["categorie"] == cat), key=lambda c: c["ordre"])
        target = per_cat.get(cat, 0)
        todo = [c for c in mine[:target] if c["pageid"] not in done]
        print(
            f"{cat}: {len(mine)} candidats, {target} visés, {len(todo)} à télécharger", flush=True
        )
        (WORK / cat).mkdir(parents=True, exist_ok=True)
        for c in todo:
            rec = {"pageid": c["pageid"], "categorie": cat}
            try:
                raw = client.get(c["thumb_url"])
                rec["sha256_brut"] = hashlib.sha256(raw).hexdigest()
                rgb = decode_untrusted(raw)
                rec["rejet"] = pixel_reject(rgb)
            except Exception as e:  # noqa: BLE001 — any bad file is a rejection, not a crash
                rec["rejet"], rec["erreur"] = "illisible", f"{type(e).__name__}: {e}"[:200]
            if rec["rejet"] is None:
                path = WORK / cat / f"commons_{c['pageid']}.jpg"
                im = Image.fromarray(rgb)
                im.save(path, "JPEG", quality=JPEG_QUALITY)
                rec["fichier"] = str(path.relative_to(WORK))
                rec["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
                rec["largeur"], rec["hauteur"] = im.size
                rec["phash"] = int(str(imagehash.phash(im)), 16)
                rec["dhash"] = int(str(imagehash.dhash(im)), 16)
            with log.open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec) + "\n")
            done.add(c["pageid"])
            print(f"  {cat} {c['pageid']} {rec['rejet'] or 'ok'}", flush=True)


def reference_hashes():
    """pHash and dHash of every evaluation image (index, PlantDoc scenes, data/yolo), cached."""
    import imagehash
    import numpy as np
    import pandas as pd
    from PIL import Image

    cache = WORK / "hashes_evaluation.npz"
    if cache.exists():
        z = np.load(cache, allow_pickle=False)
        return z["phash"], z["dhash"], list(z["path"])
    idx = pd.read_parquet(ROOT / "data" / "index.parquet", columns=["path", "phash", "dhash"])
    ph, dh, paths = list(idx["phash"]), list(idx["dhash"]), list(idx["path"])
    dirs = ["plantdoc/train", "plantdoc/test", "PlantDoc-Object-Detection-Dataset-master", "yolo"]
    exts = {".jpg", ".jpeg", ".png"}
    for d in dirs:
        for f in sorted((ROOT / "data" / d).rglob("*")):
            if f.suffix.lower() not in exts:
                continue
            try:
                with Image.open(f) as im:
                    im = im.convert("RGB")
                    ph.append(int(str(imagehash.phash(im)), 16))
                    dh.append(int(str(imagehash.dhash(im)), 16))
                    paths.append(str(f.relative_to(ROOT / "data")))
            except Exception as e:  # noqa: BLE001
                print(f"  référence illisible {f}: {e}", flush=True)
    ph_a, dh_a = np.array(ph, np.uint64), np.array(dh, np.uint64)
    np.savez(cache, phash=ph_a, dhash=dh_a, path=np.array(paths))
    return ph_a, dh_a, paths


def count_faces(path: Path) -> int:
    """Frontal faces found by the Haar detector of OpenCV; -1 when this OpenCV has none
    (OpenCV 5 dropped it): the visual review then decides alone (docs/24 P3)."""
    import cv2

    if not hasattr(cv2, "CascadeClassifier"):
        return -1
    det = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    gray = cv2.cvtColor(cv2.imread(str(path)), cv2.COLOR_BGR2GRAY)
    return len(det.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=5, minSize=(20, 20)))


def _downloaded_in_order() -> list[dict]:
    """Downloaded and technically valid files, in collection order (candidats.jsonl)."""
    order = {c["pageid"]: i for i, c in enumerate(_jsonl(WORK / "candidats.jsonl"))}
    ok = [r for r in _jsonl(WORK / "telecharges.jsonl") if r.get("rejet") is None]
    return sorted(ok, key=lambda r: order[r["pageid"]])


def stage_check() -> None:
    import numpy as np

    recs = _downloaded_in_order()
    ph = np.array([r["phash"] for r in recs], np.uint64)
    dh = np.array([r["dhash"] for r in recs], np.uint64)
    dup = first_of_duplicates(ph, dh)
    ref_ph, ref_dh, ref_paths = reference_hashes()
    near = close_pairs(ph, dh, ref_ph, ref_dh)
    with (WORK / "controle.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["pageid", "categorie", "fichier", "doublon_de", "proche_evaluation", "visages"])
        for r, d, n in zip(recs, dup, near, strict=True):
            w.writerow([
                r["pageid"], r["categorie"], r["fichier"],
                recs[d]["pageid"] if d >= 0 else "",
                ref_paths[n] if n >= 0 else "",
                count_faces(WORK / r["fichier"]),
            ])  # fmt: skip
    print(
        f"{len(recs)} fichiers ; doublons {sum(d >= 0 for d in dup)} ; "
        f"proches d'une image d'évaluation {int((near >= 0).sum())} ; "
        f"références {len(ref_ph)}"
    )


def _controle() -> list[dict]:
    with (WORK / "controle.csv").open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def _sheeted() -> set[int]:
    seen: set[int] = set()
    for p in sorted((WORK / "planches").glob("planche_*.csv")):
        with p.open(newline="", encoding="utf-8") as f:
            seen |= {int(r["pageid"]) for r in csv.DictReader(f)}
    return seen


def stage_sheets(cols: int = 6, rows: int = 5, tile: int = 240) -> None:
    """Contact sheets of the files not yet shown (no automatic rejection), faces flagged in red."""
    from PIL import Image, ImageDraw, ImageFont

    seen = _sheeted()
    todo = [
        r for r in _controle()
        if not r["doublon_de"] and not r["proche_evaluation"] and int(r["pageid"]) not in seen
    ]  # fmt: skip
    out = WORK / "planches"
    out.mkdir(parents=True, exist_ok=True)
    start = len(list(out.glob("planche_*.png")))
    font = ImageFont.load_default(size=20)
    per = cols * rows
    for k in range(0, len(todo), per):
        batch = todo[k : k + per]
        n = start + k // per
        sheet = Image.new("RGB", (cols * tile, rows * (tile + 26)), "white")
        draw = ImageDraw.Draw(sheet)
        for i, r in enumerate(batch):
            x, y = (i % cols) * tile, (i // cols) * (tile + 26)
            with Image.open(WORK / r["fichier"]) as im:
                im = im.convert("RGB")
                im.thumbnail((tile - 4, tile - 4))
                sheet.paste(im, (x + 2, y + 2))
            faces = int(r["visages"]) > 0
            label = r["pageid"] + (" VISAGE?" if faces else "")
            draw.text((x + 4, y + tile), label, fill="red" if faces else "black", font=font)
        sheet.save(out / f"planche_{n:03d}.png")
        with (out / f"planche_{n:03d}.csv").open("w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["pageid", "categorie", "fichier", "visages"])
            for r in batch:
                w.writerow([r["pageid"], r["categorie"], r["fichier"], r["visages"]])
    print(f"{len(todo)} fichiers à revoir sur {(len(todo) + per - 1) // per} planches")


MANIFEST_FIELDS = [
    "fichier", "categorie", "source", "titre", "auteur", "licence", "licence_url",
    "page_url", "image_url", "sha256", "largeur", "hauteur",
]  # fmt: skip


def classify(
    cands: dict[int, dict],
    downloads: dict[int, dict],
    controle: dict[int, dict],
    sheeted: set[int],
    reviews: dict[int, str],
) -> tuple[list[dict], list[tuple]]:
    """Accepted candidates and rejects (pageid, categorie, etape, motif, page_url)."""
    rejects: list[tuple] = []
    accepted: list[dict] = []
    for pid, c in cands.items():
        where = (pid, c["categorie"])
        if c["rejet"]:
            rejects.append((*where, "metadonnees", c["rejet"], c["page_url"]))
            continue
        d = downloads.get(pid)
        if d is None:
            continue  # beyond what was downloaded: neither kept nor rejected
        if d["rejet"]:
            rejects.append((*where, "telechargement", d["rejet"], c["page_url"]))
            continue
        k = controle.get(pid)
        if k is None:
            raise SystemExit(f"{pid} téléchargé mais absent de controle.csv : relancer check")
        if k["doublon_de"]:
            rejects.append((*where, "controle", "doublon", c["page_url"]))
        elif k["proche_evaluation"]:
            rejects.append((*where, "controle", "jeu_evaluation", c["page_url"]))
        elif pid in reviews:
            rejects.append((*where, "revue", reviews[pid], c["page_url"]))
        elif pid not in sheeted:
            raise SystemExit(f"{pid} pas encore revu : relancer sheets et revoir les planches")
        else:
            accepted.append({**c, **d})
    return accepted, rejects


def stage_select() -> None:
    cands = {c["pageid"]: c for c in _jsonl(WORK / "candidats.jsonl")}
    downloads = {r["pageid"]: r for r in _jsonl(WORK / "telecharges.jsonl")}
    controle = {int(r["pageid"]): r for r in _controle()}
    reviews = read_reviews(sorted((WORK / "revue").glob("*.csv")))
    accepted, rejects = classify(cands, downloads, controle, _sheeted(), reviews)
    kept, over = pick_quota(accepted, QUOTAS)
    rejects += [(c["pageid"], c["categorie"], "quota", "hors_quota", c["page_url"]) for c in over]

    wanted = {f"{c['categorie']}/commons_{c['pageid']}.jpg" for c in kept}
    existing = (
        {p.relative_to(OUT).as_posix() for p in OUT.rglob("*.jpg")} if OUT.exists() else set()
    )
    if not existing <= wanted:
        raise SystemExit(f"{OUT} contient des fichiers hors sélection : rien n'est effacé")
    rows = []
    for c in sorted(kept, key=lambda c: (c["categorie"], c["pageid"])):
        rel = f"{c['categorie']}/commons_{c['pageid']}.jpg"
        (OUT / c["categorie"]).mkdir(parents=True, exist_ok=True)
        shutil.copy2(WORK / c["fichier"], OUT / rel)
        rows.append({
            "fichier": rel, "categorie": c["categorie"], "source": "Wikimedia Commons",
            "titre": c["titre"], "auteur": c["auteur"], "licence": c["licence"],
            "licence_url": c["licence_url"], "page_url": c["page_url"],
            "image_url": c["image_url"], "sha256": c["sha256"],
            "largeur": c["largeur"], "hauteur": c["hauteur"],
        })  # fmt: skip
    write_manifest(rows, MANIFEST)
    shutil.copy2(MANIFEST, OUT / "manifest.csv")
    write_licences(rows, OUT / "LICENCES.md")
    with REJECTS.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["pageid", "categorie", "etape", "motif", "page_url"])
        w.writerows(sorted(rejects))
    counts = {cat: sum(r["categorie"] == cat for r in rows) for cat in QUOTAS}
    print(f"{len(rows)} fonds gardés {counts} ; {len(rejects)} rejets")


def write_manifest(rows: list[dict], path: Path) -> None:
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=MANIFEST_FIELDS, lineterminator="\n")
        w.writeheader()
        w.writerows(rows)


def write_licences(rows: list[dict], path: Path) -> None:
    lines = [
        "# Fonds de l'ablation C : licences",
        "",
        "Images de Wikimedia Commons, sous CC0 ou CC BY, réduites (côté long ≤ 1 024 px) et",
        "réenregistrées en JPEG. Critères de choix : docs/24 P3 du dépôt. Liste complète, avec",
        "les empreintes SHA-256 : `manifest.csv`.",
        "",
        "| fichier | source | auteur | licence |",
        "|---|---|---|---|",
    ]
    for r in rows:
        auteur = r["auteur"].replace("|", "/")
        lines.append(f"| {r['fichier']} | {r['page_url']} | {auteur} | {r['licence']} |")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def verify(manifest: Path, folder: Path) -> tuple[list[str], set[str]]:
    """Files of the manifest missing or changed in `folder`, and images of `folder` not listed."""
    with manifest.open(newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    bad = [
        r["fichier"] for r in rows
        if not (folder / r["fichier"]).exists()
        or hashlib.sha256((folder / r["fichier"]).read_bytes()).hexdigest() != r["sha256"]
    ]  # fmt: skip
    listed = {r["fichier"] for r in rows}
    extra = {p.relative_to(folder).as_posix() for p in folder.rglob("*.jpg")} - listed
    return bad, extra


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("stage", choices=["search", "download", "check", "sheets", "select", "verify"])
    ap.add_argument(
        "--per-cat",
        default=",".join(f"{c}={2 * n}" for c, n in QUOTAS.items()),
        help="download : candidats voulus par catégorie, dans l'ordre des quotas (cat=n,…)",
    )
    a = ap.parse_args(argv)
    if a.stage == "search":
        stage_search(Client())
    elif a.stage == "download":
        per = {k: int(v) for k, v in (kv.split("=") for kv in a.per_cat.split(","))}
        stage_download(Client(), per)
    elif a.stage == "check":
        stage_check()
    elif a.stage == "sheets":
        stage_sheets()
    elif a.stage == "select":
        stage_select()
    else:
        bad, extra = verify(MANIFEST, OUT)
        print(f"{len(bad)} fonds absents ou modifiés, {len(extra)} en trop")
        return 1 if bad or extra else 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
