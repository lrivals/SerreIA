"""Background collection of P3 (tools/collect_backgrounds.py, docs/24 P3), without network."""

import csv
import hashlib
import io
import json

import numpy as np
import pytest

from tools import collect_backgrounds as cb


@pytest.mark.parametrize(
    "code, expected",
    [
        ("cc0", "CC0"),
        ("CC0", "CC0"),
        ("cc-by-4.0", "CC BY 4.0"),
        ("cc-by-2.0", "CC BY 2.0"),
        ("cc-by-3", "CC BY 3"),
        ("cc-by-sa-4.0", None),
        ("cc-by-nc-2.0", None),
        ("cc-by-nd-4.0", None),
        ("pd", None),
        ("gfdl", None),
        ("", None),
        (None, None),
    ],
)
def test_parse_licence_keeps_only_cc0_and_cc_by(code, expected):
    assert cb.parse_licence(code) == expected


def test_strip_html_gives_plain_author():
    raw = '<a href="//commons.wikimedia.org/wiki/User:X">Jean &amp; Marie</a>\n <span>Y</span>'
    assert cb.strip_html(raw) == "Jean & Marie Y"
    assert cb.strip_html(None) == ""


@pytest.mark.parametrize(
    "w, h, mime, lic, motif",
    [
        (1600, 1200, "image/jpeg", "CC0", None),
        (1600, 1200, "image/png", "CC BY 4.0", None),
        (1600, 1200, "image/jpeg", None, "licence"),
        (1600, 1200, "image/tiff", "CC0", "format"),
        (800, 500, "image/jpeg", "CC0", "trop_petite"),
        (3100, 1000, "image/jpeg", "CC0", "proportions"),
        (3000, 1000, "image/jpeg", "CC0", None),
    ],
)
def test_metadata_reject(w, h, mime, lic, motif):
    assert cb.metadata_reject(w, h, mime, lic) == motif


def test_pixel_reject_grey_and_uniform():
    rng = np.random.default_rng(0)
    grey = np.repeat(rng.integers(0, 255, (64, 64, 1), dtype=np.uint8), 3, axis=2)
    assert cb.pixel_reject(grey) == "noir_et_blanc"
    flat = np.zeros((64, 64, 3), np.uint8)
    flat[..., 0], flat[..., 1], flat[..., 2] = 120, 90, 60
    assert cb.pixel_reject(flat) == "uniforme"
    colour = rng.integers(0, 255, (64, 64, 3), dtype=np.uint8)
    assert cb.pixel_reject(colour) is None


def test_close_pairs_needs_both_hashes_close():
    ref_ph = np.array([0, 0xFFFF], np.uint64)
    ref_dh = np.array([0, 0xFFFF], np.uint64)
    ph = np.array([0b111, 0b1111111, 0, 0xFFFF], np.uint64)  # 3 bits, 7 bits, 0, 0 from ref
    dh = np.array([0, 0, 0x1FF, 0xFFFF], np.uint64)  # 0, 0, 9 bits, 0
    assert cb.close_pairs(ph, dh, ref_ph, ref_dh).tolist() == [0, -1, -1, 1]
    assert cb.close_pairs(ph, dh, [], []).tolist() == [-1, -1, -1, -1]


def test_first_of_duplicates_keeps_the_first():
    ph = np.array([0, 0b1, 0xFFFF0000, 0b11], np.uint64)
    dh = np.array([0, 0, 0, 0], np.uint64)
    assert cb.first_of_duplicates(ph, dh) == [-1, 0, -1, 0]


def test_pick_quota_follows_url_hash_order():
    cands = [{"categorie": "serre", "ordre": cb.url_order(f"u{i}"), "i": i} for i in range(5)]
    cands.append({"categorie": "bache", "ordre": "0", "i": 99})
    kept, over = cb.pick_quota(cands, {"serre": 2, "bache": 3})
    order = sorted(range(5), key=lambda i: cb.url_order(f"u{i}"))
    assert [c["i"] for c in kept] == [*order[:2], 99]
    assert sorted(c["i"] for c in over) == sorted(order[2:])


def test_read_reviews_refuses_unknown_motive(tmp_path):
    ok = tmp_path / "a.csv"
    ok.write_text("pageid,motif\n12,personne\n13,gros_plan\n", encoding="utf-8")
    assert cb.read_reviews([ok]) == {12: "personne", 13: "gros_plan"}
    bad = tmp_path / "b.csv"
    bad.write_text("pageid,motif\n14,moche\n", encoding="utf-8")
    with pytest.raises(ValueError, match="motif inconnu"):
        cb.read_reviews([bad])


def _page(pid, lic="cc-by-4.0", w=2000, h=1500):
    return {
        "pageid": pid,
        "title": f"File:{pid}.jpg",
        "index": 1,
        "imageinfo": [
            {
                "url": f"https://upload.example/{pid}.jpg",
                "thumburl": f"https://upload.example/1280px-{pid}.jpg",
                "descriptionurl": f"https://commons.example/File:{pid}.jpg",
                "width": w,
                "height": h,
                "mime": "image/jpeg",
                "sha1": "abc",
                "extmetadata": {
                    "License": {"value": lic},
                    "LicenseShortName": {"value": "CC BY 4.0"},
                    "Artist": {"value": "<b>Auteur</b>"},
                },
            }
        ],
    }


def test_record_of_reads_commons_metadata():
    rec = cb.record_of(_page(7), "serre", "q")
    assert rec["licence"] == "CC BY 4.0"
    assert rec["auteur"] == "Auteur"
    assert rec["thumb_url"].endswith("1280px-7.jpg")
    assert rec["ordre"] == hashlib.sha256(b"https://upload.example/7.jpg").hexdigest()
    assert cb.record_of({"pageid": 1}, "serre", "q") is None
    assert cb.record_of(_page(8, lic="cc-by-sa-4.0"), "serre", "q")["licence"] is None


def test_list_params_list_files_of_one_category():
    p = cb.list_params("Polytunnels", None)
    assert p["gcmtitle"] == "Category:Polytunnels"
    assert p["gcmtype"] == "file"
    assert "gcmcontinue" not in p
    assert cb.list_params("Polytunnels", "file|abc")["gcmcontinue"] == "file|abc"
    assert int(p["iiurlwidth"]) == cb.THUMB_WIDTH


def test_queries_and_quotas_are_the_frozen_ones():
    assert set(cb.QUERIES) == set(cb.QUOTAS) == {"serre", "terreau", "bache", "banquette"}
    assert sum(cb.QUOTAS.values()) == 500
    assert cb.MIN_INTERVAL_S >= 6.0  # 10 requests per minute for an unidentified client
    assert "@" not in cb.USER_AGENT


class _FakeClient:
    def __init__(self, answers):
        self.answers = list(answers)

    def get(self, url):
        return json.dumps(self.answers.pop(0)).encode()


def test_api_json_retries_busy_and_raises_other_errors(monkeypatch):
    monkeypatch.setattr(cb.time, "sleep", lambda s: None)
    busy = {"error": {"code": "cirrussearch-too-busy-error", "info": "busy"}}
    ok = {"query": {"pages": []}}
    assert cb.api_json(_FakeClient([busy, busy, ok]), "u") == ok
    with pytest.raises(cb.ApiError, match="badvalue"):
        cb.api_json(_FakeClient([{"error": {"code": "badvalue", "info": "x"}}]), "u")
    with pytest.raises(cb.ApiError, match="too-busy"):
        cb.api_json(_FakeClient([busy, busy]), "u", tries=2)


def test_decode_untrusted_rejects_garbage_and_shrinks():
    Image = pytest.importorskip("PIL.Image")  # not in the light CI job

    with pytest.raises(Exception):  # noqa: B017 — Pillow's own error type
        cb.decode_untrusted(b"not an image")
    buf = io.BytesIO()
    Image.new("RGB", (2000, 1000), (10, 120, 30)).save(buf, "GIF")
    with pytest.raises(ValueError, match="format"):
        cb.decode_untrusted(buf.getvalue())
    buf = io.BytesIO()
    Image.new("RGB", (2000, 1000), (10, 120, 30)).save(buf, "JPEG")
    assert cb.decode_untrusted(buf.getvalue()).shape == (512, 1024, 3)


def _cand(pid, rejet=None, cat="serre"):
    return {"pageid": pid, "categorie": cat, "rejet": rejet, "page_url": f"p{pid}"}


def test_classify_each_stage_and_review():
    cands = {i: _cand(i) for i in range(1, 8)}
    cands[1]["rejet"] = "licence"
    downloads = {i: {"pageid": i, "rejet": None} for i in range(2, 7)}
    downloads[2]["rejet"] = "illisible"
    ctrl = {i: {"doublon_de": "", "proche_evaluation": ""} for i in range(3, 7)}
    ctrl[3]["doublon_de"] = "4"
    ctrl[4]["proche_evaluation"] = "plantdoc/test/x.jpg"
    accepted, rejects = cb.classify(cands, downloads, ctrl, {5, 6}, {5: "personne"})
    assert [c["pageid"] for c in accepted] == [6]
    motifs = {r[0]: (r[2], r[3]) for r in rejects}
    assert motifs == {
        1: ("metadonnees", "licence"),
        2: ("telechargement", "illisible"),
        3: ("controle", "doublon"),
        4: ("controle", "jeu_evaluation"),
        5: ("revue", "personne"),
    }  # 7 not downloaded: neither kept nor rejected


def test_classify_refuses_an_unreviewed_file():
    cands = {1: _cand(1)}
    ctrl = {1: {"doublon_de": "", "proche_evaluation": ""}}
    with pytest.raises(SystemExit, match="pas encore revu"):
        cb.classify(cands, {1: {"rejet": None}}, ctrl, set(), {})


def test_manifest_and_verify(tmp_path):
    folder = tmp_path / "bg"
    (folder / "serre").mkdir(parents=True)
    img = folder / "serre" / "commons_1.jpg"
    img.write_bytes(b"jpeg bytes")
    row = {f: "" for f in cb.MANIFEST_FIELDS}
    row.update(fichier="serre/commons_1.jpg", sha256=hashlib.sha256(b"jpeg bytes").hexdigest())
    manifest = tmp_path / "m.csv"
    cb.write_manifest([row], manifest)
    with manifest.open(newline="", encoding="utf-8") as f:
        assert list(csv.DictReader(f))[0]["fichier"] == "serre/commons_1.jpg"
    assert cb.verify(manifest, folder) == ([], set())
    img.write_bytes(b"changed")
    (folder / "serre" / "commons_2.jpg").write_bytes(b"x")
    assert cb.verify(manifest, folder) == (["serre/commons_1.jpg"], {"serre/commons_2.jpg"})


def test_licences_md_lists_every_file(tmp_path):
    rows = [
        {"fichier": "serre/a.jpg", "page_url": "https://c/a", "auteur": "A | B", "licence": "CC0"}
    ]
    out = tmp_path / "LICENCES.md"
    cb.write_licences(rows, out)
    text = out.read_text(encoding="utf-8")
    assert "| serre/a.jpg | https://c/a | A / B | CC0 |" in text
