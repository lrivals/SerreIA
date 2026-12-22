"""Rules editor (docs/18 U8): `regles.yaml` and the recipes edited as YAML in the UI.

Two documents, each a YAML text kept as typed (comments included):

- `regles`: the thresholds of the "classification → action" rules (`ReglesCfg`, the
  content of `edge/controller/regles.yaml`);
- `recettes`: the culture recipes (`Recipe`, the content of `edge/controller/recettes.yaml`).

A draft (`regles_brouillon`) is saved at will; `verify` checks it (YAML with duplicate
keys refused, the controller's own models, known rule ids, bounds against the safety
limits, recipes and stages of the plants, and the whole configuration as it would be
published, through `SerreCfg` and `Greenhouse`). `publish` refuses a draft with errors;
otherwise it records a numbered version (`regles_version`, the number follows the text),
applies it (recipes written to the `recette` table; thresholds inlined in serre.yaml by
`build_config`) and exports the configuration like `POST /api/config/publier` (docs/09 §8).
The caller commits, then delivers the export.

Before any publication, the reference of a document is its file in the repository (or, for
the recipes, the `recette` table when the builder changed it since the seed).
"""

import difflib
import hashlib
import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Literal, get_args

import yaml
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from common.mqtt import Actuator
from common.paths import resolve
from edge.controller.config import Greenhouse, ReglesCfg, SerreCfg
from edge.controller.recipes import Recipe, recipes_only

from ..db import models as m
from .export import Export, build_config, export, to_yaml

log = logging.getLogger(__name__)

Document = Literal["regles", "recettes"]
DOCUMENTS: tuple[str, ...] = get_args(Document)
FICHIERS = {"regles": "edge/controller/regles.yaml", "recettes": "edge/controller/recettes.yaml"}
CATALOGUE = Path(__file__).parents[1] / "agent" / "regles.yaml"  # ids of the rules
RECETTE_ID = r"^[a-z0-9][a-z0-9_-]{0,63}$"  # as the builder (`backend/api/serres.py`)
# Durations of ReglesCfg that must be positive (s or h).
DUREES = (
    "recapture_s",
    "expiration_s",
    "hr_abaissement_h",
    "surface_fenetre_h",
    "brumisation_s",
    "fin_sans_cause_s",
)


class RulesError(ValueError):
    """Draft refused at publication: its errors."""

    def __init__(self, erreurs: list[str]):
        super().__init__(" ; ".join(erreurs))
        self.erreurs = erreurs


@dataclass
class Verification:
    erreurs: list[str] = field(default_factory=list)
    avertissements: list[str] = field(default_factory=list)

    @property
    def valide(self) -> bool:
        return not self.erreurs


@dataclass
class Reference:
    """What a draft is compared with: the last published version, or the source."""

    label: str  # "v3", "fichier", "base"
    contenu: str
    version: int | None  # last published version
    hors_editeur: bool = False  # recipes changed by the builder since that version


@dataclass
class Publication:
    version: int
    nouvelle: bool
    export: Export
    avertissements: list[str]


# --- YAML ------------------------------------------------------------------------------


class _Strict(yaml.SafeLoader):
    """safe_load that refuses a key twice in a mapping (PyYAML keeps the last one)."""

    def construct_mapping(self, node, deep=False):
        if isinstance(node, yaml.MappingNode):
            seen = set()
            for key_node, _ in node.value:
                if key_node.tag == "tag:yaml.org,2002:merge":
                    continue
                key = self.construct_object(key_node, deep=deep)
                try:
                    duplicate = key in seen
                except TypeError:  # unhashable key: the base class says so
                    break
                if duplicate:
                    raise yaml.constructor.ConstructorError(
                        None, None, f"clé en double « {key} »", key_node.start_mark
                    )
                seen.add(key)
        return super().construct_mapping(node, deep)


def load(text: str):
    """Content of a document; `yaml.YAMLError` when unreadable or with a duplicate key."""
    return yaml.load(text, Loader=_Strict)  # noqa: S506 (SafeLoader subclass)


def _yaml_error(e: yaml.YAMLError) -> str:
    mark = getattr(e, "problem_mark", None)
    problem = getattr(e, "problem", None) or str(e)
    where = f"ligne {mark.line + 1}, colonne {mark.column + 1} : " if mark else ""
    return f"YAML {where}{problem}"


# The usual pydantic errors in French, by `type`, formatted with their `ctx` (docs/18 U8).
# Another type keeps the message of pydantic, in English.
MESSAGES_FR = {
    "missing": "champ obligatoire",
    "extra_forbidden": "champ inconnu",
    "string_type": "texte attendu",
    "int_type": "nombre entier attendu",
    "int_parsing": "nombre entier attendu",
    "int_from_float": "nombre entier attendu, sans décimale",
    "float_type": "nombre attendu",
    "float_parsing": "nombre attendu",
    "bool_type": "booléen attendu (true ou false)",
    "bool_parsing": "booléen attendu (true ou false)",
    "dict_type": "dictionnaire attendu (clé : valeur)",
    "model_type": "dictionnaire attendu (clé : valeur)",
    "model_attributes_type": "dictionnaire attendu (clé : valeur)",
    "list_type": "liste attendue",
    "tuple_type": "liste attendue",
    "greater_than": "doit être supérieur à {gt}",
    "greater_than_equal": "doit être supérieur ou égal à {ge}",
    "less_than": "doit être inférieur à {lt}",
    "less_than_equal": "doit être inférieur ou égal à {le}",
    "multiple_of": "doit être un multiple de {multiple_of}",
    "finite_number": "nombre fini attendu",
    "literal_error": "valeur attendue : {expected}",
    "enum": "valeur attendue : {expected}",
    "string_too_short": "au moins {min_length} caractère(s)",
    "string_too_long": "au plus {max_length} caractère(s)",
    "string_pattern_mismatch": "format attendu : {pattern}",
    "too_short": "au moins {min_length} élément(s)",
    "too_long": "au plus {max_length} élément(s)",
    "time_type": "heure attendue (HH:MM)",
    "time_parsing": "heure attendue (HH:MM)",
    "date_type": "date attendue (AAAA-MM-JJ)",
    "date_parsing": "date attendue (AAAA-MM-JJ)",
    "datetime_type": "date et heure attendues (AAAA-MM-JJTHH:MM)",
    "datetime_parsing": "date et heure attendues (AAAA-MM-JJTHH:MM)",
}


def _expected(text: str) -> str:
    """`'a', 'b' or 'c'` of pydantic → `'a', 'b' ou 'c'`."""
    head, sep, last = text.rpartition(" or ")
    return f"{head} ou {last}" if sep else text


def message_fr(err: Mapping) -> str:
    """The message of a pydantic error (`ValidationError.errors()`), in French when known."""
    kind, ctx = err.get("type"), dict(err.get("ctx") or {})
    if kind in ("value_error", "assertion_error"):  # ours, already in French
        return str(err["msg"]).removeprefix("Value error, ").removeprefix("Assertion failed, ")
    gabarit = MESSAGES_FR.get(kind)
    if gabarit is None:
        return str(err["msg"])
    if "expected" in ctx:
        ctx["expected"] = _expected(str(ctx["expected"]))
    for k, v in ctx.items():  # a bound of 1.0 written 1, as in the YAML
        if isinstance(v, float) and v.is_integer():
            ctx[k] = int(v)
    try:
        return gabarit.format(**ctx)
    except (KeyError, IndexError, ValueError):  # a context of another version of pydantic
        return str(err["msg"])


def _pydantic(prefix: str, e: ValidationError) -> list[str]:
    out = []
    for err in e.errors():
        loc = ".".join(str(p) for p in err["loc"])
        msg = message_fr(err)
        out.append(f"{prefix}{loc} : {msg}" if loc else f"{prefix}{msg}".rstrip(". "))
    return out


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


# --- reference and draft -----------------------------------------------------------------


def last_version(s: Session, doc: str) -> m.ReglesVersion | None:
    return s.scalars(
        select(m.ReglesVersion)
        .where(m.ReglesVersion.document == doc)
        .order_by(m.ReglesVersion.version.desc())
        .limit(1)
    ).first()


def _normalized(recipes: dict) -> dict:
    return {
        rid: Recipe.model_validate(r).model_dump(mode="json", exclude_none=True)
        for rid, r in recipes.items()
    }


def _db_recipes(s: Session) -> dict:
    return _normalized(
        {
            r.id: {"espece": r.espece, "stades": r.stades}
            for r in s.scalars(select(m.Recette).order_by(m.Recette.id))
        }
    )


def _same_recipes(s: Session, text: str) -> bool:
    try:
        return _normalized(recipes_only(load(text) or {})) == _db_recipes(s)
    except (yaml.YAMLError, ValidationError, AttributeError, TypeError):
        return False


def reference(s: Session, doc: str) -> Reference:
    last = last_version(s, doc)
    version = last.version if last else None
    if last is not None:
        label, text = f"v{last.version}", last.contenu
    else:
        path = resolve(FICHIERS[doc])
        label, text = "fichier", path.read_text() if path.exists() else ""
    if doc == "recettes" and not _same_recipes(s, text):
        # The builder changed the recipes since: the database is the truth.
        header = "# Recettes de culture (docs/09 §6), reconstruites depuis la base.\n"
        return Reference("base", header + to_yaml(_db_recipes(s)), version, last is not None)
    return Reference(label, text, version)


def draft(s: Session, doc: str) -> m.ReglesBrouillon | None:
    return s.get(m.ReglesBrouillon, doc)


def draft_text(s: Session, doc: str) -> str:
    d = draft(s, doc)
    return d.contenu if d is not None else reference(s, doc).contenu


def save_draft(s: Session, doc: str, text: str, now: datetime) -> m.ReglesBrouillon:
    d = draft(s, doc)
    if d is None:
        d = m.ReglesBrouillon(document=doc, ts=now, contenu=text)
        s.add(d)
    else:
        d.ts, d.contenu = now, text
    s.flush()
    return d


def discard_draft(s: Session, doc: str) -> None:
    d = draft(s, doc)
    if d is not None:
        s.delete(d)
        s.flush()


def diff(s: Session, doc: str) -> tuple[str, str, str]:
    """(from, to, unified diff) between the reference and the draft."""
    ref = reference(s, doc)
    text = draft_text(s, doc)
    lines = difflib.unified_diff(
        ref.contenu.splitlines(keepends=True),
        text.splitlines(keepends=True),
        ref.label,
        "brouillon",
    )
    out = "".join(line if line.endswith("\n") else line + "\n" for line in lines)
    return ref.label, "brouillon", out


# --- verification ----------------------------------------------------------------------


def _simulate(s: Session, v: Verification, **override) -> None:
    """The configuration as it would be published with this document: `SerreCfg` and
    `Greenhouse` (recipe and stage of every plant, zone setpoints), like the export."""
    quiet = logging.getLogger("edge.controller.config")
    level = quiet.level
    quiet.setLevel(logging.ERROR)
    try:
        raw = {**build_config(s), **override}
        cfg = SerreCfg.model_validate({**raw, "config_version": 0})
        gh = Greenhouse(cfg, cfg.load_recipes())
    except ValidationError as e:
        v.erreurs += _pydantic("configuration : ", e)
        return
    except (ValueError, KeyError, RuntimeError) as e:
        v.erreurs.append(f"configuration : {str(e).strip(chr(34) + chr(39))}")
        return
    finally:
        quiet.setLevel(level)
    for zone, sp in gh.setpoints.items():
        if sp is not None and sp.incompatibles:
            v.avertissements.append(
                f"{zone} : recettes incompatibles ({', '.join(sp.incompatibles)})"
            )


def _securite(s: Session) -> SerreCfg | None:
    """Safety limits and actuators of the configuration in the database."""
    try:
        raw = build_config(s)
        return SerreCfg.model_validate({**raw, "config_version": 0})
    except (ValidationError, ValueError, RuntimeError):
        return None


def _verify_regles(s: Session, data, v: Verification) -> None:
    if data is None:
        data = {}
        v.avertissements.append("document vide : seuils par défaut")
    if not isinstance(data, dict):
        v.erreurs.append("le document doit être une table de seuils (clé: valeur)")
        return
    try:
        regles = ReglesCfg.model_validate(data)
    except ValidationError as e:
        v.erreurs += _pydantic("", e)
        return
    for name in DUREES:
        if getattr(regles, name) <= 0:
            v.erreurs.append(f"{name} : doit être > 0")
    if regles.hr_abaissement < 0:
        v.erreurs.append("hr_abaissement : doit être >= 0")
    if not 0 <= regles.hr_min_abaissement <= 100:
        v.erreurs.append("hr_min_abaissement : hors de [0, 100] %")
    catalogue = yaml.safe_load(CATALOGUE.read_text()) or {}
    for rid in regles.validation:
        if rid not in catalogue:
            v.erreurs.append(f"validation.{rid} : règle inconnue (backend/agent/regles.yaml)")
        elif catalogue[rid].get("niveau") == 0:
            v.avertissements.append(f"validation.{rid} : règle de sécurité, jamais proposée")
    if not resolve(regles.vision.decision).exists():
        v.avertissements.append(
            f"vision.decision : {regles.vision.decision} absent, règle par capture par défaut"
        )
    cfg = _securite(s)
    if cfg is not None:
        for a in cfg.actionneurs:
            if a.type == Actuator.BRUMISATEUR and a.marche_max_s is not None:
                if regles.brumisation_s > a.marche_max_s:
                    v.avertissements.append(
                        f"brumisation_s : {regles.brumisation_s:g} s > duree_max_s de {a.id} "
                        f"({a.marche_max_s:g} s), raccourcie par la sécurité"
                    )
    if v.valide:
        _simulate(s, v, regles=data)


def _bounds(rid: str, recipe: Recipe, cfg: SerreCfg | None, v: Verification) -> None:
    """Ranges of every stage against the physics and the safety limits of serre.yaml."""
    sec = cfg.securite if cfg else None
    for stade, st in recipe.stades.items():
        at = f"{rid}.stades.{stade}"
        for moment in ("jour", "nuit"):
            lo, hi = getattr(st.temperature, moment)
            if lo > hi:
                v.erreurs.append(f"{at}.temperature.{moment} : min > max")
            if sec and (lo < sec.t_min or hi > sec.t_max):
                v.erreurs.append(
                    f"{at}.temperature.{moment} : [{lo:g}, {hi:g}] hors des limites de "
                    f"sécurité [{sec.t_min:g}, {sec.t_max:g}] °C"
                )
        for name in ("humidite", "humidite_sol"):
            r = getattr(st, name)
            if r is not None and (r[0] < 0 or r[1] > 100):
                v.erreurs.append(f"{at}.{name} : hors de [0, 100] %")
        if st.ph is not None and sec and (st.ph[0] < sec.ph_min or st.ph[1] > sec.ph_max):
            v.erreurs.append(
                f"{at}.ph : [{st.ph[0]:g}, {st.ph[1]:g}] hors des limites de sécurité "
                f"[{sec.ph_min:g}, {sec.ph_max:g}]"
            )
        # Lowest threshold of the greenhouse: a zone calibrated under the default is wet sooner.
        humide = min(cfg.risque.seuil_humectation(z.id) for z in cfg.zones) if cfg else None
        if humide is not None and st.humidite[1] >= humide:
            v.avertissements.append(
                f"{at}.humidite : max {st.humidite[1]:g} % >= risque.hr_humectation "
                f"({humide:g} %), feuilles humides (mildiou)"
            )


def _verify_recettes(s: Session, data, v: Verification) -> None:
    if not data:
        v.erreurs.append("aucune recette")
        return
    if not isinstance(data, dict):
        v.erreurs.append("le document doit être une table : identifiant → recette")
        return
    data = recipes_only(data)  # without the shared anchors (`_sources`, docs/22 L16)
    if not data:
        v.erreurs.append("aucune recette")
        return
    cfg = _securite(s)
    recipes: dict[str, Recipe] = {}
    for rid, raw in data.items():
        if not isinstance(rid, str) or not re.match(RECETTE_ID, rid):
            v.erreurs.append(f"{rid} : identifiant invalide (minuscules, chiffres, - et _)")
            continue
        try:
            recipes[rid] = Recipe.model_validate(raw)
        except ValidationError as e:
            v.erreurs += _pydantic(f"{rid}.", e)
            continue
        _bounds(rid, recipes[rid], cfg, v)
    for p in s.scalars(select(m.Plante).order_by(m.Plante.id)):
        r = recipes.get(p.recette_id)
        if p.recette_id not in data:
            v.erreurs.append(f"plante {p.id} : recette {p.recette_id} absente du document")
        elif r is not None and r.espece != p.espece:
            v.avertissements.append(
                f"plante {p.id} : espèce {p.espece}, recette {p.recette_id} pour {r.espece}"
            )
    if v.valide:
        _simulate(s, v, recettes=recipes)


def verify(s: Session, doc: str, text: str) -> Verification:
    v = Verification()
    try:
        data = load(text)
    except yaml.YAMLError as e:
        v.erreurs.append(_yaml_error(e))
        return v
    (_verify_regles if doc == "regles" else _verify_recettes)(s, data, v)
    return v


# --- publication -----------------------------------------------------------------------


def _apply_recipes(s: Session, data: dict) -> None:
    """The `recette` table becomes the document (the plants' recipes were checked)."""
    for rid, raw in data.items():
        r = Recipe.model_validate(raw)
        stades = r.model_dump(mode="json", exclude_none=True)["stades"]
        s.merge(m.Recette(id=rid, espece=r.espece, stades=stades))
    for r in s.scalars(select(m.Recette).where(m.Recette.id.not_in(list(data)))):
        s.delete(r)
    s.flush()


def publish(s: Session, doc: str, now: datetime) -> Publication:
    """Version the draft (the same number when its text did not change), apply it and
    export the configuration. `RulesError` when the verification finds errors."""
    text = draft_text(s, doc)
    v = verify(s, doc, text)
    if not v.valide:
        raise RulesError(v.erreurs)
    last = last_version(s, doc)
    sha = sha256(text)
    nouvelle = last is None or last.sha256 != sha
    if nouvelle:
        row = m.ReglesVersion(
            document=doc,
            version=(last.version if last else 0) + 1,
            ts=now,
            sha256=sha,
            contenu=text,
        )
        s.add(row)
    else:
        row = last
    if doc == "recettes":
        _apply_recipes(s, recipes_only(load(text)))
    s.flush()
    exp = export(s, now)
    row.config_version = exp.version
    discard_draft(s, doc)
    s.flush()
    log.info(
        "%s v%d %s, configuration v%d",
        doc,
        row.version,
        "publiée" if nouvelle else "inchangée",
        exp.version,
    )
    return Publication(row.version, nouvelle, exp, v.avertissements)
