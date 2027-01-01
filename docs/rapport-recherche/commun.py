"""Aides des tableaux du rapport : lecture stricte des sources, écriture LaTeX.

Bibliothèque standard seulement.
"""

from __future__ import annotations

import csv
import json
import re
from pathlib import Path

ICI = Path(__file__).resolve().parent
GENERE = ICI / "genere"
_SPECIAUX = {
    "&": r"\&",
    "%": r"\%",
    "$": r"\$",
    "#": r"\#",
    "_": r"\_",
    "{": r"\{",
    "}": r"\}",
    "~": r"\textasciitilde{}",
    "^": r"\textasciicircum{}",
    "\\": r"\textbackslash{}",
}
_macros: dict[str, str] = {}


def tex(texte: object) -> str:
    """Échappe un texte brut pour LaTeX."""
    return "".join(_SPECIAUX.get(c, c) for c in str(texte))


def nombre(x: float, decimales: int = 0) -> str:
    """12345.678 -> 12\\,345,7 (virgule décimale, espace fine des milliers)."""
    if x is None or x != x:
        raise ValueError("valeur absente : ne rien inventer, corriger la source ou le script")
    s = f"{x:,.{decimales}f}".replace(",", r"\,").replace(".", "{,}")
    return ("$-$" + s[1:]) if s.startswith("-") else s


def pourcent(part: float, decimales: int = 1) -> str:
    """0.844 -> 84,4 %"""
    return nombre(100 * part, decimales) + r"\,\%"


def lire_json(chemin: Path) -> object:
    return json.loads(Path(chemin).read_text(encoding="utf-8"))


def lire_csv(chemin: Path) -> list[dict[str, str]]:
    with Path(chemin).open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def lire_table_md(chemin: Path, titre: str, rang: int = 0) -> list[dict[str, str]]:
    """Tableau Markdown numéro `rang` après le premier titre (#) contenant `titre`.

    Erreur s'il manque.
    """
    lignes = Path(chemin).read_text(encoding="utf-8").splitlines()
    debut = next((i for i, t in enumerate(lignes) if t.startswith("#") and titre in t), None)
    if debut is None:
        raise KeyError(f"titre « {titre} » absent de {chemin}")
    tables, courant = [], []
    for ligne in [*lignes[debut + 1 :], ""]:
        if ligne.lstrip().startswith("|"):
            courant.append([c.strip() for c in re.split(r"(?<!\\)\|", ligne.strip().strip("|"))])
        elif courant:
            tables.append(courant)
            courant = []
    if rang >= len(tables):
        raise KeyError(f"tableau {rang} absent après « {titre} » dans {chemin}")
    entete, _, *corps = tables[rang]
    return [dict(zip(entete, c, strict=False)) for c in corps]


def macro(nom: str, valeur: str) -> None:
    """Chiffre cité dans le texte : \\nom (lettres seulement). Redéfinition : erreur."""
    if not re.fullmatch(r"[A-Za-z]+", nom):
        raise ValueError(f"nom de macro invalide : {nom}")
    if _macros.setdefault(nom, valeur) != valeur:
        raise ValueError(f"macro {nom} définie deux fois")


def tableau(
    nom: str,
    colonnes: str,
    entete: list[str],
    lignes: list[list[str]],
    legende: str,
    source: str,
    taille: str = r"\small",
) -> None:
    """Écrit genere/<nom>.tex : longtable, label tab:<nom>, source. Cellules en LaTeX."""
    if not lignes:
        raise ValueError(f"tableau {nom} vide")
    for ligne in lignes:
        if len(ligne) != len(entete):
            raise ValueError(
                f"tableau {nom} : {len(ligne)} cellules au lieu de {len(entete)} : {ligne}"
            )
    tete = " & ".join(rf"\textbf{{{e}}}" for e in entete) + r" \\"
    corps = "\n".join(" & ".join(ligne) + r" \\" for ligne in lignes)
    _ecrire(
        nom,
        "\n".join(
            [
                rf"\needspace{{{min(len(lignes), 20) + 8}\baselineskip}}",
                rf"{{{taille}",
                rf"\begin{{longtable}}{{{colonnes}}}",
                rf"\caption{{{legende}}}\label{{tab:{nom}}}\\",
                r"\toprule",
                tete,
                r"\midrule\endfirsthead",
                r"\toprule",
                tete,
                r"\midrule\endhead",
                r"\bottomrule\endfoot",
                corps,
                r"\end{longtable}",
                rf"\vspace{{-0.8em}}\source{{{source}}}\par}}",
                "",
            ]
        ),
    )


def brut(nom: str, contenu: str) -> None:
    """Écrit genere/<nom>.tex tel quel (points d'une figure)."""
    _ecrire(nom, contenu)


def finir() -> None:
    """À appeler en dernier : écrit genere/macros.tex."""
    _ecrire(
        "macros", "".join(f"\\newcommand{{\\{n}}}{{{v}}}\n" for n, v in sorted(_macros.items()))
    )


def _ecrire(nom: str, contenu: str) -> None:
    GENERE.mkdir(exist_ok=True)
    (GENERE / f"{nom}.tex").write_text(contenu, encoding="utf-8")
