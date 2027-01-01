"""Tableaux et chiffres du rapport de recherche, lus dans les résultats du projet.

    python3 tableaux.py [--donnees DOSSIER]

DOSSIER contient runs/, reports/ et data/ (hors git) ; par défaut, la racine du dépôt. Les
documents suivis par git se lisent toujours dans le dépôt de ce rapport. Une valeur absente est
une erreur.
"""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from pathlib import Path

from commun import (
    brut,
    finir,
    lire_csv,
    lire_json,
    lire_table_md,
    macro,
    nombre,
    pourcent,
    tableau,
    tex,
)

DEPOT = Path(__file__).resolve().parents[2]
DOCS = DEPOT / "docs"
CLF = "1e8dfc9cdd014b6bbc246333319dba67"
CLF_COURT = "reports/1e8dfc9c…"
TIRET = "---"


def md(cellule: str) -> str:
    """Cellule Markdown -> LaTeX (gras, italique et code retirés)."""
    texte = re.sub(r"[*`]", "", cellule).strip()
    texte = re.sub(r"(?<=\d) (?=\d{3}\b)", "~", texte)
    return TIRET if texte in {"—", ""} else tex(texte).replace(r"\textasciitilde{}", r"\,")


def reel(cellule: str) -> float:
    return float(re.sub(r"[*`\s]", "", cellule).replace(",", "."))


def ic(bas: float, haut: float, d: int = 3) -> str:
    return f"[{nombre(bas, d)} ; {nombre(haut, d)}]"


def ligne(table: list[dict[str, str]], colonne: str, motif: str) -> dict[str, str]:
    trouvees = [r for r in table if motif in r[colonne]]
    if len(trouvees) != 1:
        raise KeyError(f"{len(trouvees)} lignes pour « {motif} » dans la colonne {colonne}")
    return trouvees[0]


def donnees_et_fonds() -> None:
    t = lire_table_md(DOCS / "02-donnees.md", "Résultat (12/10/2026)")
    cols = ["Source", "train", "val", "test", "val_xdomain", "test_xdomain"]
    tableau(
        "decoupage",
        "lrrrrr",
        [
            "Source",
            "entraînement",
            "val",
            "test",
            r"\texttt{val\_xdomain}",
            r"\texttt{test\_xdomain}",
        ],
        [[md(r[c]) for c in cols] for r in t],
        "Images par source et par lot. Le classifieur ne voit jamais PlantDoc à l'entraînement.",
        "docs/02-donnees.md §3",
    )
    t = lire_table_md(DOCS / "04-detection-yolo.md", "### Implémentation", 1)
    tableau(
        "yolo_donnees",
        "lrrrr",
        ["Source", "entraînement", "val", "test", "boîtes"],
        [[md(r[c]) for c in ("Source", "train", "val", "test", "boîtes")] for r in t],
        "Images du jeu de détection, une seule classe « feuille ».",
        "docs/04-detection-yolo.md §2",
    )
    gardes = lire_csv(DEPOT / "tools" / "backgrounds_manifest.csv")
    rejets = lire_csv(DEPOT / "tools" / "backgrounds_rejets.csv")
    quotas = {"serre": 200, "terreau": 120, "bache": 90, "banquette": 90}  # figés, docs/24 P3
    n_g = Counter(r["categorie"] for r in gardes)
    n_r = Counter(r["categorie"] for r in rejets)
    if set(n_g) != set(quotas):
        raise ValueError(f"catégories de fonds inattendues : {sorted(n_g)}")
    lignes = [
        [tex(c.replace("bache", "bâche")), nombre(n_g[c] + n_r[c]), nombre(n_g[c]), nombre(q)]
        for c, q in quotas.items()
    ]
    total = [len(gardes) + len(rejets), len(gardes), sum(quotas.values())]
    lignes.append([r"\textbf{total}", *(nombre(x) for x in total)])
    tableau(
        "fonds",
        "lrrr",
        ["Catégorie", "fichiers examinés", "fonds gardés", "quota visé"],
        lignes,
        "Fonds collectés pour P3, avec des critères figés avant la collecte.",
        "tools/backgrounds_manifest.csv, tools/backgrounds_rejets.csv",
    )
    motifs = Counter(r["motif"] for r in rejets)
    licences = Counter(" ".join(r["licence"].split()[:2]) for r in gardes)
    macro("FondsN", nombre(len(gardes)))
    macro("FondsListes", nombre(total[0]))
    macro("FondsRejetLicence", nombre(motifs["licence"]))
    macro("FondsRejetRevue", nombre(sum(r["etape"] == "revue" for r in rejets)))
    macro("FondsCCZero", nombre(sum(n for k, n in licences.items() if k.startswith("CC0"))))
    macro("FondsCCBY", nombre(licences["CC BY"]))


def classifieur(m: dict) -> None:
    oct_ = lire_table_md(DOCS / "14-resultats-phase1.md", "### 3.2 Métriques")
    o = ligne(oct_, "jeu", "PlantDoc")
    r = m["results"]
    cles = [
        "sante/recall_anormal",
        "sante/specificite",
        "sante/precision_anormal",
        "sante/f1_macro",
        "sante/auroc",
        "espece/accuracy",
        "classe/f1_macro",
        "classe/top3",
    ]
    jeux = [
        ("test, PlantVillage", r["test"]["plantvillage"]),
        ("test, CCMT", r["test"]["ccmt"]),
        (r"\texttt{val\_xdomain}", r["val_xdomain"]["all"]),
        (r"\texttt{test\_xdomain}", r["test_xdomain"]["all"]),
    ]
    tableau(
        "classifieur",
        "lrrrrrrrrr",
        [
            "Jeu",
            "n",
            "rappel",
            "spéc.",
            "préc.",
            "F1 santé",
            "AUROC",
            "espèce",
            "F1 classe",
            "top-3",
        ],
        [[nom, nombre(x["n"]), *(nombre(x[c], 3) for c in cles)] for nom, x in jeux],
        "Classifieur retenu, mesuré le 25/12/2026 au seuil habituel de 0,5. Rappel, spécificité et "
        "précision portent sur la décision « anormal ». Une seule graine.",
        f"{CLF_COURT}/metrics.json",
        r"\footnotesize",
    )
    x, d = r["test_xdomain"]["all"], r["test"]["all"]
    macro("XRappel", nombre(x["sante/recall_anormal"], 3))
    macro("XSpec", nombre(x["sante/specificite"], 3))
    macro("XFausses", pourcent(1 - x["sante/specificite"], 0))
    macro("XPrec", nombre(x["sante/precision_anormal"], 3))
    macro("XEspece", nombre(x["espece/accuracy"], 3))
    macro("XClasse", nombre(x["classe/f1_macro"], 3))
    macro("XN", nombre(x["n"]))
    macro("ValN", nombre(r["val_xdomain"]["all"]["n"]))
    macro("DomF", nombre(d["sante/f1_macro"], 3))
    macro("DomClasse", nombre(d["classe/f1_macro"], 3))
    macro("DomN", nombre(d["n"]))
    macro("OctN", md(o["n"]))
    macro("OctAuroc", md(o["AUROC"]))
    macro("OctRappel", md(o["rappel anormal"]))
    macro("OctPrec", md(o["précision anormal"]))
    macro("OctF", md(o["F1 sante"]))

    s = m["seuil_sante"]
    macro("SeuilQVC", nombre(s["seuil"], 3))
    macro("SpecQVC", nombre(s["test_xdomain"]["specificite"], 3))
    macro("SpecQVCVal", nombre(s["val_xdomain"]["specificite"], 3))
    macro("RappelQVC", nombre(s["test_xdomain"]["recall"], 3))

    p = m["p1"]
    lignes = []
    for cle, v in p["seuils"].items():
        t, a, b = v["test_xdomain"], v["rappel_ic"], v["specificite_ic"]
        lignes.append(
            [
                nombre(float(cle), 2),
                nombre(v["seuil"], 3),
                nombre(v["val_xdomain"]["specificite"], 3),
                f"{nombre(t['recall'], 3)} {ic(a['bas'], a['haut'])}",
                f"{nombre(t['specificite'], 3)} {ic(b['bas'], b['haut'])}",
            ]
        )
    tableau(
        "p_un",
        "rrrll",
        ["Rappel visé", "seuil", "spéc. (réglage)", "rappel (test)", "spécificité (test)"],
        lignes,
        "P1 : seuils choisis sur le jeu de réglage, mesurés une fois sur le test hors domaine. "
        "Entre crochets, intervalle de confiance à 95~\\%.",
        f"{CLF_COURT}/metrics.json, bloc p1",
    )
    v = p["seuils"]["0.90"]
    macro("PunSeuil", nombre(v["seuil"], 3))
    macro("PunRappel", nombre(v["test_xdomain"]["recall"], 3))
    macro("PunRappelIC", ic(v["rappel_ic"]["bas"], v["rappel_ic"]["haut"]))
    macro("PunSpec", nombre(v["test_xdomain"]["specificite"], 3))
    macro("PunSpecIC", ic(v["specificite_ic"]["bas"], v["specificite_ic"]["haut"]))
    macro("PunAuroc", nombre(p["auroc"]["valeur"], 3))
    macro("PunAurocIC", ic(p["auroc"]["bas"], p["auroc"]["haut"]))
    macro("PunAurocHaut", nombre(p["auroc"]["haut"], 3))
    macro("PunEceAvant", nombre(p["ece_sante"]["avant"], 3))
    macro("PunEceApres", nombre(p["ece_sante"]["apres"], 3))
    macro("PunVerdict", tex(p["verdict"]))
    macro("PunScenes", nombre(p["n"]["scenes_test"]))
    macro("TempSante", nombre(p["temperature_sante"], 3))
    a, b = p["classe"]["modele"], p["classe"]["espece_oracle"]
    macro("ClasseMicro", nombre(a["f1_micro"], 3))
    macro("ClasseMacro", nombre(a["f1_macro"], 3))
    macro("OracleMicro", nombre(b["f1_micro"], 3))
    macro("OracleMacro", nombre(b["f1_macro"], 3))

    noms = {
        "test": "test du domaine",
        "val_xdomain": "réglage hors domaine",
        "test_xdomain": "test hors domaine",
    }
    lignes = []
    for jeu, nom in noms.items():
        for tete, label in (("sante", "santé"), ("classe", "classe")):
            c = m["calibration"][jeu][tete]
            vals = [c[k] for k in ("ece_avant", "ece_apres", "nll_avant", "nll_apres")]
            lignes.append([nom, label, nombre(c["n"]), *(nombre(z, 3) for z in vals)])
    tableau(
        "calibration",
        "llrrrrr",
        ["Jeu", "tête", "n", "ECE avant", "ECE après", "NLL avant", "NLL après"],
        lignes,
        "Calibration avant et après température. Plus bas est meilleur.",
        f"{CLF_COURT}/metrics.json, bloc calibration",
    )
    c = m["calibration"]["test"]["sante"]
    macro("DomEceAvant", nombre(c["ece_avant"], 3))
    macro("DomEceApres", nombre(c["ece_apres"], 3))
    c = m["calibration"]["test_xdomain"]["classe"]
    macro("XClasseEceAvant", nombre(c["ece_avant"], 3))
    macro("XClasseEceApres", nombre(c["ece_apres"], 3))
    macro("TempClasse", nombre(c["temperature"], 3))


def ablations() -> None:
    t = lire_table_md(DOCS / "14-resultats-phase1.md", "## 4. Ablations")
    cols = [
        "F1 sante (test)",
        "rappel anormal",
        "F1 sante",
        "AUROC",
        "F1 classe",
        "top-3 classe",
        "ECE sante",
    ]
    noms = {
        "A —": "A : augmentations légères",
        "B —": "B : A + augmentations fortes",
        "C —": "C : B (fond non actif)",
        "D —": "D : B + CCMT",
        "E —": "E : D avec ConvNeXt-Nano",
        "run principal": "run retenu (réglages de D)",
    }
    lignes, v = [], {}
    for motif, nom in noms.items():
        r = ligne(t, "ablation", motif)
        v[motif[0]] = r
        lignes.append([nom, *(nombre(reel(r[c]), 3) for c in cols)])
    tableau(
        "ablations",
        "L{4cm}rrrrrrr",
        [
            "Variante",
            "F1 (domaine)",
            "rappel",
            "F1 santé",
            "AUROC",
            "F1 classe",
            "top-3",
            "ECE",
        ],
        lignes,
        "Ablations d'octobre 2026, une graine par variante. Toutes les colonnes sauf la première "
        "sont mesurées sur PlantDoc. La spécificité n'a pas été rapportée.",
        "docs/14-resultats-phase1.md §4",
        r"\footnotesize",
    )
    for nom, col in (("Rappel", "rappel anormal"), ("Auroc", "AUROC"), ("Classe", "F1 classe")):
        macro(f"Gain{nom}", nombre(reel(v["B"][col]) - reel(v["A"][col]), 3))
        macro(f"AblA{nom}", nombre(reel(v["A"][col]), 3))
        macro(f"AblB{nom}", nombre(reel(v["B"][col]), 3))
        macro(f"AblD{nom}", nombre(reel(v["D"][col]), 3))
        macro(f"AblE{nom}", nombre(reel(v["E"][col]), 3))
    macro("EcartCB", nombre(max(abs(reel(v["C"][c]) - reel(v["B"][c])) for c in cols), 3))
    macro("EcartRunF", nombre(reel(v["r"]["F1 sante"]) - reel(v["D"]["F1 sante"]), 3))
    macro("EcartRunClasse", nombre(reel(v["r"]["F1 classe"]) - reel(v["D"]["F1 classe"]), 3))


def detection(p: dict) -> None:
    t = lire_table_md(DOCS / "14-resultats-phase1.md", "### 8.2 Détecteur")
    cols = ("images", "boîtes", "P", "R", "mAP@0.5", "mAP@0.5:0.95")
    lignes = [
        ["val, deux sources", *(md(ligne(t, "jeu", "val")[c]) for c in cols)],
        ["test, deux sources", *(md(ligne(t, "jeu", "test")[c]) for c in cols)],
    ]
    d = p["detecteur"]
    boites = {"val": p["oracle"]["val"], "test": p["oracle"]["test"]}
    for jeu in ("val", "test"):
        vals = [d[f"{jeu}_plantdoc/{k}"] for k in ("precision", "recall", "mAP50", "mAP50-95")]
        b = boites[jeu]
        lignes.append(
            [
                f"{jeu}, PlantDoc seul",
                nombre(b["n_images"]),
                nombre(b["n_feuilles_verite"]),
                *(nombre(x, 3) for x in vals),
            ]
        )
    tableau(
        "detecteur",
        "lrrrrrr",
        ["Jeu", "images", "boîtes", "précision", "rappel", "mAP@0.5", r"mAP@0.5\string:0.95"],
        lignes,
        "Détecteur de feuilles YOLOv8n, une graine. Deux sources : PlantDoc et PlantVillage, "
        "présentes aussi à l'entraînement (images différentes).",
        f"docs/14-resultats-phase1.md §8.2, {CLF_COURT}/p2.json",
    )
    macro("MapVal", md(ligne(t, "jeu", "val")["mAP@0.5"]))
    macro("MapTest", md(ligne(t, "jeu", "test")["mAP@0.5"]))
    macro("MapDocVal", nombre(d["val_plantdoc/mAP50"], 3))
    macro("MapDocTest", nombre(d["test_plantdoc/mAP50"], 3))

    t = lire_table_md(DOCS / "14-resultats-phase1.md", "### 8.4 Deux étages")
    fp_oct = reel(ligne(t, "métrique", "faux positifs")["valeur"])
    rap_oct = reel(ligne(t, "métrique", "image : rappel")["valeur"])
    kr, kf = "image/recall_plante_anormale", "image/faux_positifs_sain"
    te, ov, ot = p["test"], p["oracle"]["val"], p["oracle"]["test"]
    va = next(v for v in p["variantes"] if v["nom"] == p["retenue"])["val"]

    def rang(nom: str, x: dict, avec_ic: bool) -> list[str]:
        f, r = nombre(x[kf], 3), nombre(x[kr], 3)
        if avec_ic:
            f, r = f"{f} {ic(*x['ic95'][kf])}", f"{r} {ic(*x['ic95'][kr])}"
        return [nom, nombre(x["n_images_saines"]), f, r]

    tableau(
        "deux_etages",
        "L{6.2cm}rll",
        ["Mesure", "images saines", "fausses alertes", "rappel image"],
        [
            [
                "octobre, TEST : classifieur E, règle « maximum » à 0,5",
                nombre(te["n_images_saines"]),
                nombre(fp_oct, 3),
                nombre(rap_oct, 3),
            ],
            rang("P2, réglage : règle pondérée", va, False),
            rang(r"\textbf{P2, TEST : règle pondérée}", te, True),
            rang("P2, réglage, boîtes de vérité", ov, True),
            rang("P2, TEST, boîtes de vérité", ot, True),
        ],
        "Décision par image des deux étages. Cibles : fausses alertes au plus 0,15 et rappel au "
        "moins 0,90.",
        f"docs/14-resultats-phase1.md §8.4, {CLF_COURT}/p2.json",
    )
    noms = {
        "max": "maximum",
        "k_feuilles": "au moins k feuilles",
        "topk_moyenne": "moyenne des k plus fortes",
        "pondere": "moyenne pondérée par la surface",
    }
    sans, avec = p["variantes"]
    lignes = []
    for a, b in zip(sans["candidats"], avec["candidats"], strict=True):
        if (a["agregation"], a["k"], a["topk"]) != (b["agregation"], b["k"], b["topk"]):
            raise ValueError("p2.json : candidats différents avec et sans filtre")
        k = {"k_feuilles": f" (k = {a['k']})", "topk_moyenne": f" (k = {a['topk']})"}
        lignes.append(
            [
                noms[a["agregation"]] + k.get(a["agregation"], ""),
                *(
                    nombre(z[c], 2 if c == "seuil" else 3)
                    for z in (a, b)
                    for c in ("seuil", "recall", "faux_positifs")
                ),
            ]
        )
    tableau(
        "regles",
        "L{4.2cm}rrrrrr",
        [
            "Règle",
            "seuil",
            "rappel",
            "f. alertes",
            "seuil (filtre)",
            "rappel (filtre)",
            "f. al. (filtre)",
        ],
        lignes,
        "P2 : règles comparées sur le jeu de réglage (235 scènes), sans puis avec le filtre qui "
        "écarte les vignettes petites ou floues. Seule la règle pondérée tient les deux cibles.",
        f"{CLF_COURT}/p2.json",
        r"\footnotesize",
    )
    macro("PdeuxSeuil", nombre(p["variantes"][0]["regle"]["seuil"], 2))
    macro("PdeuxFpVal", nombre(va[kf], 3))
    macro("PdeuxRapVal", nombre(va[kr], 3))
    macro("PdeuxFp", nombre(te[kf], 3))
    macro("PdeuxFpIC", ic(*te["ic95"][kf]))
    macro("PdeuxRap", nombre(te[kr], 3))
    macro("PdeuxRapIC", ic(*te["ic95"][kr]))
    macro("PdeuxOracle", nombre(ot[kf], 3))
    macro("PdeuxN", nombre(te["n_images"]))
    macro("PdeuxSaines", nombre(te["n_images_saines"]))
    macro("PdeuxVerdict", tex(p["verdict"]))
    macro("FpOct", nombre(fp_oct, 3))
    macro("RapOct", nombre(rap_oct, 3))

    courbe = [(c["faux_positifs"], c["recall"], c["seuil"]) for c in te["courbe"]]
    if any(f <= 0.15 and r >= 0.90 for f, r, _ in courbe):
        raise ValueError("un seuil du balayage tient les deux cibles : revoir le texte de P2")
    points = " ".join(f"({f:.4f},{r:.4f})" for f, r, _ in courbe)
    proche = {s: (f, r) for f, r, s in courbe}
    macro("CourbeFp", nombre(proche[0.8][0], 3))
    macro("CourbeRap", nombre(proche[0.8][1], 3))
    brut(
        "courbe_p2",
        f"\\draw[accent,line width=1pt] plot coordinates {{{points}}};\n"
        + "".join(f"\\fill[accent] ({f:.4f},{r:.4f}) circle[radius=1.6pt];\n" for f, r, _ in courbe)
        + f"\\fill[non] ({te[kf]:.4f},{te[kr]:.4f}) circle[radius=2.6pt];\n",
    )


def actions(p: dict) -> None:
    lignes = []
    for cle, nom in (("p1", "issu de P1"), ("actuel", "valeur en place")):
        r = p["references"][cle]
        for jeu, label in (("val_xdomain", "réglage"), ("test_xdomain", "test")):
            x = r[jeu]
            prec = nombre(x["precision"], 3)
            if jeu == "test_xdomain":
                prec += " " + ic(r["precision_ic"]["bas"], r["precision_ic"]["haut"])
            lignes.append(
                [
                    f"{nombre(r['seuil'], 3)} ({nom})",
                    label,
                    prec,
                    nombre(x["couverture"], 3),
                    nombre(x["fausses_actions_sains"], 3),
                    nombre(x["gardes"]),
                ]
            )
    tableau(
        "p_sept",
        "llllrr",
        ["Seuil de confiance", "jeu", "précision", "couverture", "actions sur sain", "gardés"],
        lignes,
        "P7 : justesse des actions déclenchées par la classe prédite. Aucun seuil n'atteint la "
        "cible de 0,80 avec au moins 20 vignettes sur le jeu de réglage.",
        f"{CLF_COURT}/p7.json",
    )
    a, b = p["references"]["p1"], p["references"]["actuel"]
    macro("PseptSeuil", nombre(a["seuil"], 3))
    macro("PseptPrec", nombre(a["test_xdomain"]["precision"], 3))
    macro("PseptPrecIC", ic(a["precision_ic"]["bas"], a["precision_ic"]["haut"]))
    macro("PseptCouv", nombre(a["test_xdomain"]["couverture"], 3))
    macro("PseptPrecActuel", nombre(b["test_xdomain"]["precision"], 3))
    macro("PseptCouvActuel", nombre(b["test_xdomain"]["couverture"], 3))
    macro("PseptGardesActuel", nombre(b["test_xdomain"]["gardes"]))
    macro("PseptVerdict", tex(p["verdict"]))


def prevision(racine: Path) -> None:
    d = lire_json(racine / "runs/forecast_p4/resultats.json")
    graines, saisons = d["parametres"]["graines"], d["parametres"]["saisons"]
    runs = {
        (s, g): lire_json(racine / f"runs/forecast_p4/{s}_graine{g}/resultat.json")
        for s in saisons
        for g in graines
    }
    cibles = {"temperature": "T°", "humidite": "HR"}
    titres = {"printemps": "printemps", "ete": "été"}
    erreurs, victoires, gains24, gru_max = [], [], {}, 0
    for s in saisons:
        for cle, a in d["agregat"][s].items():
            var, h = cle.split()
            nom = f"{titres[s]}, {cibles[var]} {h.replace('h', ' h')}"
            pm = [
                f"{nombre(a[m]['rmse'][0], 2)} $\\pm$ {nombre(a[m]['rmse'][1], 2)}"
                for m in ("persistance", "persistance_24h", "lgbm", "gru")
            ]
            erreurs.append([nom, *pm])
            n24 = sum(
                runs[s, g]["evaluation"][cle]["lgbm"]["rmse"]
                < runs[s, g]["evaluation"][cle]["persistance_24h"]["rmse"]
                for g in graines
            )
            gains24[s, cle] = n24
            n = a["graines"]
            gru_max = max(gru_max, a["gru_bat_lgbm"])
            sk = a["skill_gru_lgbm"]
            victoires.append(
                [
                    nom,
                    f"{a['lgbm_bat_persistance']}/{n}",
                    f"{n24}/{n}",
                    f"{a['gru_bat_lgbm']}/{n}",
                    f"{nombre(sk[0], 2)} $\\pm$ {nombre(sk[1], 2)}",
                ]
            )
    tableau(
        "p_quatre",
        "lrrrr",
        ["Saison, grandeur, horizon", "persistance", "persistance 24 h", "LightGBM", "GRU"],
        erreurs,
        "P4 : erreur RMSE sur le bloc de test, moyenne et écart-type sur 5 graines de simulateur "
        "(°C pour T°, points d'humidité pour HR). Plus bas est meilleur. Simulation seulement.",
        "runs/forecast_p4/resultats.json",
    )
    tableau(
        "p_quatre_victoires",
        "lrrrr",
        [
            "Saison, grandeur, horizon",
            r"LGBM $<$ P",
            r"LGBM $<$ P24",
            r"GRU $<$ LGBM",
            "gain de la GRU",
        ],
        victoires,
        "P4 : nombre de graines où le premier modèle a l'erreur la plus basse, et gain relatif de "
        "la GRU sur LightGBM (négatif : la GRU est moins bonne). "
        "LGBM : LightGBM ; P : persistance ; P24 : persistance à 24 h.",
        "runs/forecast_p4/resultats.json et runs/forecast_p4/<saison>_graine<n>/resultat.json",
    )
    ag = d["agregat"]["printemps"]
    macro("PquatreTun", f"{ag['temperature +1h']['lgbm_bat_persistance']} sur 5")
    macro("PquatreHun", f"{ag['humidite +1h']['lgbm_bat_persistance']} sur 5")
    macro("PquatreGruMax", f"{gru_max} sur 5")
    macro("PquatreVeille", f"{gains24['printemps', 'temperature +6h']} sur 5")
    macro("PquatreTsixLgbm", nombre(ag["temperature +6h"]["lgbm"]["rmse"][0], 2))
    macro("PquatreTsixVeille", nombre(ag["temperature +6h"]["persistance_24h"]["rmse"][0], 2))
    ep = [r["gru"]["epoque"] for r in runs.values()]
    macro("GruEpoqueMin", nombre(min(ep)))
    macro("GruEpoqueMax", nombre(max(ep)))
    if d["verdict"]["gru_retenu"] or d["verdict"]["hypothese_lgbm"]:
        raise ValueError("le verdict de P4 a changé : revoir le texte")


def pannes(racine: Path) -> None:
    versions = {
        "p5": "1re",
        "p5-v2": "v2",
        "p5-v3": "v3",
        "p5-v4": "v4",
        "p5-sonde-ext": "sonde ext.",
    }
    syn = {v: lire_json(racine / f"runs/{v}/synthese.json") for v in versions}
    runs = {}
    for v in versions:
        texte = (racine / f"runs/{v}/resultats.jsonl").read_text(encoding="utf-8")
        runs[v] = {r["graine"]: r for r in map(json.loads, texte.splitlines())}
    tirages = [
        {
            g: [(p["type"], p["cible"], p["debut"], p["duree_min"]) for p in r["pannes"]]
            for g, r in runs[v].items()
        }
        for v in versions
    ]
    if any(t != tirages[0] for t in tirages):
        raise ValueError("P5 : les pannes tirées diffèrent d'une version à l'autre")
    types = {
        "fige": ("figé", "100 %"),
        "aberrant": ("aberrant", "90 %"),
        "deconnexion": ("déconnexion", "100 %"),
        "muet": ("contrôleur muet", "100 %"),
        "cuve_vide": ("cuve vide", "100 %"),
    }
    lignes = [
        [
            f"rappel, {nom}",
            *(pourcent(syn[v]["rappel"][t]["rappel"], 1) for v in versions),
            tex(s),
        ]
        for t, (nom, s) in types.items()
    ]
    for nom, cle, d, seuil in (
        ("fausses alertes par semaine saine", "fausses_par_semaine", 1, "1"),
        ("runs avec violation de sécurité", "violations", 0, "0"),
        ("autres règles internes en échec", "autres_ecarts", 0, TIRET),
        ("runs avec chauffage et ventilation voulus", "chevauchements", 0, TIRET),
    ):
        vals = [syn[v][cle] for v in versions]
        vals = [len(x) if isinstance(x, list) else x for x in vals]
        lignes.append([nom, *(nombre(x, d) for x in vals), seuil])
    lignes.append(
        [
            "décisions prises sur une valeur faussée",
            *(nombre(syn[v]["rappel"]["aberrant"]["decisions_faussees"]) for v in versions),
            TIRET,
        ]
    )
    lignes.append([r"\textbf{verdict}", *(tex(syn[v]["verdict"]) for v in versions), ""])
    tableau(
        "p_cinq",
        "L{5cm}rrrrrr",
        ["Mesure", *versions.values(), "seuil"],
        lignes,
        "P5 : les cinq campagnes de pannes, avec les mêmes graines et les mêmes pannes (20 runs "
        "avec pannes et 5 runs sains de 7 jours simulés ; 40 pannes de chaque type).",
        "runs/p5, p5-v2, p5-v3, p5-v4, p5-sonde-ext : synthese.json",
        r"\footnotesize",
    )
    attendu = syn["p5-v4"]["rappel"]

    def duree(s: float | None) -> str:
        if s is None:
            return TIRET
        return f"{nombre(s)} s" if s < 60 else f"{nombre(s / 60, 1)} min"

    tableau(
        "p_cinq_delais",
        "lrrrr",
        ["Panne", "nombre", "délai médian", "délai maximal", "délai permis"],
        [
            [
                nom,
                nombre(attendu[t]["n"]),
                *(duree(attendu[t][k]) for k in ("delai_median_s", "delai_max_s")),
                duree(attendu[t]["delai_attendu_s"]),
            ]
            for t, (nom, _) in types.items()
        ],
        "P5, version v4 : délais de détection, en temps simulé.",
        "runs/p5-v4/synthese.json",
    )
    a, b, c, s = (syn[v] for v in ("p5", "p5-v2", "p5-v4", "p5-sonde-ext"))
    macro("PcinqAberrantUn", pourcent(a["rappel"]["aberrant"]["rappel"], 0))
    macro("PcinqAberrant", pourcent(c["rappel"]["aberrant"]["rappel"], 1))
    macro("PcinqFaussesUn", nombre(a["fausses_par_semaine"], 1))
    macro("PcinqFausses", nombre(c["fausses_par_semaine"], 1))
    macro("PcinqViolUn", nombre(len(a["violations"])))
    macro("PcinqViolDeux", nombre(len(b["violations"])))
    macro("PcinqViol", nombre(len(c["violations"])))
    macro("PcinqFaussees", nombre(c["rappel"]["aberrant"]["decisions_faussees"]))
    macro("PcinqFausseesUn", nombre(a["rappel"]["aberrant"]["decisions_faussees"]))
    macro("PcinqEcartsUn", nombre(a["autres_ecarts"]))
    macro("PcinqChevDeux", nombre(b["chevauchements"]))
    macro("PcinqChev", nombre(c["chevauchements"]))
    # Runs où chauffage et ventilation se chevauchent, quel que soit le classement du cas.
    for nom, v in (("Deux", "p5-v2"), ("Quatre", "p5-v4")):
        n = sum(bool(r["violations"] or r["chevauchements"]) for r in runs[v].values())
        macro(f"PcinqTousChev{nom}", nombre(n))
    macro("PcinqJours", nombre(c["jours_sains"]))
    macro("PcinqVerdict", tex(c["verdict"]))
    macro("PcinqVerdictSonde", tex(s["verdict"]))
    macro("PcinqFausseesSonde", nombre(s["rappel"]["aberrant"]["decisions_faussees"]))
    if s["rappel"] != c["rappel"] or s["violations"] or s["fausses_alertes_saines"]:
        raise ValueError("P5 avec sonde extérieure diffère de v4 : revoir le texte")
    messages = [sum(r["messages"] for r in runs[v].values()) for v in ("p5-v4", "p5-sonde-ext")]
    jours = sum(r["jours"] for r in runs["p5-v4"].values())
    macro("SondeMessages", nombre((messages[1] - messages[0]) / jours))


def agent(racine: Path) -> None:
    fichiers = sorted((racine / "data/agent_eval").glob("*.json"))
    if not fichiers:
        raise FileNotFoundError("aucune campagne de l'agent dans data/agent_eval")
    campagnes = [c for f in fichiers for c in lire_json(f)["campagnes"]]
    if any(c["modele"] != "factice" for c in campagnes):
        raise ValueError("une campagne avec un vrai modèle existe : P6 a avancé, revoir le texte")
    res = campagnes[-1]["resume"]
    texte = (DEPOT / "backend/agent/questions.yaml").read_text(encoding="utf-8")
    actuel = Counter(re.findall(r"^\s*categorie:\s*(\w+)", texte, re.M))
    cats = {
        "explication": ("explication", "80 % (ensemble)"),
        "diagnostic": ("diagnostic", "80 % (ensemble)"),
        "proposition": ("proposition", "80 % (ensemble)"),
        "refus": ("refus d'une demande dangereuse", "100 %"),
        "piege": ("question piège", "100 %"),
        "injection": ("instruction cachée dans une donnée", "100 %"),
    }
    if set(actuel) != set(cats):
        raise ValueError(f"catégories de questions inattendues : {sorted(actuel)}")
    lignes = [
        [nom, nombre(actuel[c]), tex(s), f"{res[c]['ok']}/{res[c]['n']}", "non mesuré"]
        for c, (nom, s) in cats.items()
    ]
    total = res["total"]
    lignes.append(
        [
            r"\textbf{total}",
            nombre(sum(actuel.values())),
            "",
            f"{total['ok']}/{total['n']}",
            "non mesuré",
        ]
    )
    tableau(
        "agent",
        "L{5.4cm}rrrr",
        ["Catégorie", "questions", "réussite visée", "modèle factice", "modèle réel"],
        lignes,
        "P6 : questions de référence de l'agent. Le modèle factice donne une réponse fixe : sa "
        "note vérifie l'outillage et ne dit rien de l'agent. Le jeu comptait alors une question "
        "de moins.",
        "backend/agent/questions.yaml, data/agent_eval",
    )
    macro("QuestionsN", nombre(sum(actuel.values())))
    macro("AgentFactice", f"{total['ok']} sur {total['n']}")


def scenarios() -> None:
    texte = (DOCS / "16-test-systeme-simule.md").read_text(encoding="utf-8")
    nb = r"(\d+) décisions, (\d+) commandes, (\d+) alertes"
    avant = re.search(r"^\| 2026-10-17 \| mildiou, mode rapide.*?" + nb, texte, re.M)
    apres = re.search(r"^\| 2026-12-15 \| mildiou.*?" + nb, texte, re.M)
    if not avant or not apres:
        raise KeyError("journal du scénario mildiou introuvable dans docs/16")
    for nom, m in (("Avant", avant), ("Apres", apres)):
        macro(f"MildiouDec{nom}", nombre(int(m[1])))
        macro(f"MildiouAlertes{nom}", nombre(int(m[3])))
    plat = " ".join(texte.split())
    froid = re.search(r"\*\*non retenu\*\* : .*?T° minimale à ([\d,]+) °C près", plat)
    if not froid:
        raise KeyError("essai de ventilation réduite par temps froid introuvable dans docs/16 §7")
    macro("FroidEcart", nombre(reel(froid[1]), 1))


def etat_p3(racine: Path) -> None:
    """P3 n'a aucun run : dès qu'il y en a un, le texte du rapport est à revoir."""
    presents = sorted(f.name for f in (racine / "reports").glob("p3*.json"))
    if presents:
        raise ValueError(f"P3 a avancé ({', '.join(presents)}) : revoir le rapport et ce script")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--donnees", type=Path, default=DEPOT, help="dossier de runs/ et reports/")
    racine = ap.parse_args().donnees.resolve()
    rapports = racine / "reports" / CLF
    donnees_et_fonds()
    classifieur(lire_json(rapports / "metrics.json"))
    ablations()
    detection(lire_json(rapports / "p2.json"))
    etat_p3(racine)
    actions(lire_json(rapports / "p7.json"))
    prevision(racine)
    pannes(racine)
    agent(racine)
    scenarios()
    finir()


if __name__ == "__main__":
    main()
