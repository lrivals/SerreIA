"""Rules editor (docs/18 U8): drafts of regles.yaml and of the recipes, consistency check,
diff, versioned publication exported with serre.yaml (docs/09 §8), authentication."""

from pathlib import Path

import pytest
import yaml

from backend.agent.tools import load_regles
from backend.config.regles import FICHIERS

from .api_utils import make_api

REGLES = Path(FICHIERS["regles"]).read_text()
RECETTES = Path(FICHIERS["recettes"]).read_text()


@pytest.fixture
def api(tmp_path):
    return make_api(tmp_path)


def verifier(c, doc: str, contenu: str) -> dict:
    r = c.post(f"/api/regles/{doc}/verifier", json={"contenu": contenu})
    assert r.status_code == 200, r.text
    return r.json()


def erreurs(c, doc: str, contenu: str) -> str:
    v = verifier(c, doc, contenu)
    assert not v["valide"]
    return " | ".join(v["erreurs"])


def recettes(**changes) -> str:
    """recettes.yaml with some recipes replaced (None: removed)."""
    data = yaml.safe_load(RECETTES)
    for k, v in changes.items():
        if v is None:
            data.pop(k)
        else:
            data[k] = v
    return yaml.safe_dump(data, allow_unicode=True, sort_keys=False)


LAITUE = {
    "espece": "laitue",
    "stades": {
        "croissance": {
            "temperature": {"jour": [16, 22], "nuit": [12, 16]},
            "humidite": [60, 75],
            "photoperiode_h": 14,
        }
    },
}


def test_reference_before_any_publication_is_the_file(api):
    c = api.client
    for doc, text in (("regles", REGLES), ("recettes", RECETTES)):
        e = c.get(f"/api/regles/{doc}").json()
        assert e["de"] == "fichier" and e["version"] is None and not e["hors_editeur"]
        assert e["brouillon"] == e["reference"] == text and not e["modifie"]
        assert e["brouillon_ts"] is None
        v = verifier(c, doc, text)
        assert v["valide"], v["erreurs"]
        assert c.get(f"/api/regles/{doc}/diff").json()["identique"]
        assert c.get(f"/api/regles/{doc}/versions").json() == []
    assert c.get("/api/regles/inconnu").status_code == 422


@pytest.mark.parametrize(
    ("contenu", "attendu"),
    [
        ("classe_conf_min: [0.6\n", "YAML ligne"),
        ("recapture_s: 10\nrecapture_s: 20\n", "clé en double « recapture_s »"),
        ("seuil_inconnu: 3\n", "seuil_inconnu : champ inconnu"),
        ("classe_conf_min: 1.5\n", "classe_conf_min : doit être inférieur ou égal à 1"),
        ("recapture_s: dix\n", "recapture_s : nombre attendu"),
        ("validation: {securite.cuve_vide: oui!}\n", "booléen attendu (true ou false)"),
        ("validation: {maladie.inconnue: true}\n", "validation.maladie.inconnue : règle inconnue"),
        ("recapture_s: 0\n", "recapture_s : doit être > 0"),
        ("hr_min_abaissement: 120\n", "hr_min_abaissement : hors de [0, 100]"),
        ("- 1\n- 2\n", "table de seuils"),
    ],
)
def test_invalid_rules(api, contenu, attendu):
    assert attendu in erreurs(api.client, "regles", contenu)


def test_rules_warnings(api):
    v = verifier(api.client, "regles", "validation: {securite.cuve_vide: true}\n")
    assert v["valide"] and any("règle de sécurité" in w for w in v["avertissements"])
    v = verifier(api.client, "regles", "vision: {decision: absent/config.yaml}\n")
    assert v["valide"] and any("vision.decision" in w for w in v["avertissements"])
    assert "document vide" in verifier(api.client, "regles", "")["avertissements"][0]


def test_invalid_recipes(api):
    c = api.client
    tomate = yaml.safe_load(RECETTES)["tomate-standard"]
    chaud = {**tomate, "stades": {**tomate["stades"]}}
    semis = {**tomate["stades"]["semis"], "temperature": {"jour": [20, 40], "nuit": [18, 20]}}
    chaud["stades"]["semis"] = semis
    assert "tomate-standard.stades.semis.temperature.jour : [20, 40] hors des limites" in erreurs(
        c, "recettes", recettes(**{"tomate-standard": chaud})
    )
    # A recipe or a stage still used by a plant.
    assert "plante tomate-1 : recette tomate-standard absente" in erreurs(
        c, "recettes", recettes(**{"tomate-standard": None})
    )
    sans_stade = {**tomate, "stades": {"semis": tomate["stades"]["semis"]}}
    assert "configuration" in erreurs(c, "recettes", recettes(**{"tomate-standard": sans_stade}))
    croissance = {**LAITUE["stades"]["croissance"], "humidite": [50, 120]}
    humide = {**LAITUE, "stades": {"croissance": croissance}}
    assert "laitue.stades.croissance.humidite : hors de [0, 100]" in erreurs(
        c, "recettes", recettes(laitue=humide)
    )
    assert "identifiant invalide" in erreurs(c, "recettes", recettes(**{"Laitue X": LAITUE}))
    sans_stades = recettes(laitue={"espece": "laitue"})
    assert "laitue.stades : champ obligatoire" in erreurs(c, "recettes", sans_stades)
    double = RECETTES + "\ntomate-standard:\n  espece: tomate\n"
    assert "clé en double « tomate-standard »" in erreurs(c, "recettes", double)
    assert erreurs(c, "recettes", "") == "aucune recette"


def test_draft_diff_and_versioned_publication(api, tmp_path):
    c = api.client
    draft = REGLES.replace("classe_conf_min: 0.6 ", "classe_conf_min: 0.75")
    e = c.put("/api/regles/regles/brouillon", json={"contenu": draft}).json()
    assert e["modifie"] and e["brouillon"] == draft and e["brouillon_ts"]
    d = c.get("/api/regles/regles/diff").json()
    assert (d["de"], d["a"], d["identique"]) == ("fichier", "brouillon", False)
    assert "\n-classe_conf_min: 0.6 " in d["diff"] and "\n+classe_conf_min: 0.75" in d["diff"]

    # A draft with errors is never published.
    c.put("/api/regles/regles/brouillon", json={"contenu": "classe_conf_min: 2\n"})
    r = c.post("/api/regles/regles/publier")
    assert r.status_code == 422 and "publication refusée, 1 erreur(s)" in r.json()["detail"]
    assert c.get("/api/regles/regles/versions").json() == []
    assert c.post("/api/regles/regles/verifier").json()["valide"] is False  # saved draft

    c.put("/api/regles/regles/brouillon", json={"contenu": draft})
    p = c.post("/api/regles/regles/publier").json()
    assert (p["document"], p["version"], p["nouvelle"]) == ("regles", 1, True)
    installed = yaml.safe_load((tmp_path / "serre.yaml").read_text())
    assert installed["config_version"] == p["config_version"]
    assert installed["regles"]["classe_conf_min"] == 0.75
    with api.sessions() as s:
        assert load_regles(s).classe_conf_min == 0.75  # the agent reads the published one
    e = c.get("/api/regles/regles").json()
    assert (e["de"], e["version"], e["modifie"], e["brouillon"]) == ("v1", 1, False, draft)

    # The same text again: same version; a new text: the next one.
    assert c.post("/api/regles/regles/publier").json() == dict(p, nouvelle=False)
    c.put("/api/regles/regles/brouillon", json={"contenu": draft + "recapture_s: 1800\n"})
    assert "clé en double" in c.post("/api/regles/regles/verifier").json()["erreurs"][0]
    c.put("/api/regles/regles/brouillon", json={"contenu": draft.replace("3600 ", "1800 ")})
    p2 = c.post("/api/regles/regles/publier").json()
    assert p2["version"] == 2 and p2["config_version"] == p["config_version"] + 1
    hist = c.get("/api/regles/regles/versions").json()
    assert [(h["version"], h["config_version"]) for h in hist] == [
        (2, p2["config_version"]),
        (1, p["config_version"]),
    ]
    assert c.get("/api/regles/regles/versions/1").json()["contenu"] == draft
    assert c.get("/api/regles/regles/versions/9").status_code == 404

    # A dropped draft goes back to the published version.
    c.put("/api/regles/regles/brouillon", json={"contenu": "recapture_s: 60\n"})
    e = c.delete("/api/regles/regles/brouillon").json()
    assert e["brouillon"] == e["reference"] and e["de"] == "v2" and not e["modifie"]


def test_recipes_publication_writes_the_recipe_table(api, tmp_path):
    c = api.client
    c.put("/api/regles/recettes/brouillon", json={"contenu": recettes(laitue=LAITUE)})
    p = c.post("/api/regles/recettes/publier").json()
    assert p["version"] == 1 and p["nouvelle"]
    assert c.get("/api/recettes/laitue").json()["espece"] == "laitue"
    installed = yaml.safe_load((tmp_path / "serre.yaml").read_text())
    assert "laitue" in installed["recettes"] and "regles" not in installed
    assert c.get("/api/regles/recettes").json()["de"] == "v1"

    # Removed from the document: removed from the table (no plant uses it).
    c.put("/api/regles/recettes/brouillon", json={"contenu": recettes()})
    assert c.post("/api/regles/recettes/publier").json()["version"] == 2
    assert c.get("/api/recettes/laitue").status_code == 404

    # Changed by the builder since: the reference is the database.
    tomate = c.get("/api/recettes/tomate-standard").json()
    tomate["stades"]["semis"]["dli_cible"] = 14
    c.patch("/api/recettes/tomate-standard", json={"stades": tomate["stades"]})
    e = c.get("/api/regles/recettes").json()
    assert (e["de"], e["hors_editeur"], e["version"]) == ("base", True, 2)
    assert "dli_cible: 14" in e["reference"]


def test_routes_need_a_token(tmp_path):
    c = make_api(tmp_path, password="tomate").client
    assert c.get("/api/regles/regles").status_code == 401
    assert c.put("/api/regles/regles/brouillon", json={"contenu": ""}).status_code == 401
    assert c.post("/api/regles/regles/publier").status_code == 401
    jeton = c.post("/api/auth/login", json={"mot_de_passe": "tomate"}).json()["jeton"]
    h = {"Authorization": f"Bearer {jeton}"}
    assert c.get("/api/regles/regles", headers=h).status_code == 200


def test_pydantic_messages_in_french():
    """docs/18 U8: the usual errors in French, others left as pydantic writes them."""
    from backend.config.regles import message_fr

    assert message_fr({"type": "missing", "msg": "Field required"}) == "champ obligatoire"
    err = {"type": "literal_error", "msg": "…", "ctx": {"expected": "'a', 'b' or 'c'"}}
    assert message_fr(err) == "valeur attendue : 'a', 'b' ou 'c'"
    assert message_fr({"type": "greater_than", "msg": "…", "ctx": {"gt": 0.5}}) == (
        "doit être supérieur à 0.5"
    )
    assert message_fr({"type": "value_error", "msg": "Value error, zones en double"}) == (
        "zones en double"
    )
    assert message_fr({"type": "url_parsing", "msg": "Input should be a valid URL"}) == (
        "Input should be a valid URL"
    )
    assert message_fr({"type": "greater_than", "msg": "Input should be > 0", "ctx": {}}) == (
        "Input should be > 0"
    )
