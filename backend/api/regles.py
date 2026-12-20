"""Rules editor (docs/18 U8): `regles.yaml` and the recipes edited as YAML in the UI.

`GET /api/regles/{document}` gives the draft and its reference (last published version,
or the source file before any publication); `PUT …/brouillon` saves the draft, `DELETE`
drops it; `POST …/verifier` checks a text (or the saved draft); `GET …/diff` compares the
draft with the reference; `POST …/publier` refuses a draft with errors (422), otherwise
records a new version, applies it and publishes the configuration like `POST
/api/config/publier` (docs/09 §8). The logic is in `backend/config/regles.py`; the routes
are authenticated like the rest of `/api`.
"""

import subprocess

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select

from ..config import regles as core
from ..config.export import deliver
from ..db import models as m
from ..db.session import utc
from .deps import Db, Now
from .reponses import Route
from .reponses import regles as rep

router = APIRouter(prefix="/regles", tags=["regles"], route_class=Route)

TAILLE_MAX = 200_000  # characters of a document


class Texte(BaseModel):
    contenu: str = Field(max_length=TAILLE_MAX)


class TexteOptionnel(BaseModel):
    contenu: str | None = Field(default=None, max_length=TAILLE_MAX)


def _etat(s, doc: str) -> dict:
    ref = core.reference(s, doc)
    d = core.draft(s, doc)
    text = d.contenu if d is not None else ref.contenu
    return dict(
        document=doc,
        brouillon=text,
        brouillon_ts=utc(d.ts) if d is not None else None,
        reference=ref.contenu,
        de=ref.label,
        version=ref.version,
        hors_editeur=ref.hors_editeur,
        modifie=text != ref.contenu,
    )


@router.get("/{document}", response_model=rep.EtatRegles)
def etat(document: rep.DocumentRegles, s: Db) -> dict:
    return _etat(s, document)


@router.put("/{document}/brouillon", response_model=rep.EtatRegles)
def enregistrer(document: rep.DocumentRegles, body: Texte, s: Db, now: Now) -> dict:
    core.save_draft(s, document, body.contenu, now)
    return _etat(s, document)


@router.delete("/{document}/brouillon", response_model=rep.EtatRegles)
def abandonner(document: rep.DocumentRegles, s: Db) -> dict:
    core.discard_draft(s, document)
    return _etat(s, document)


@router.post("/{document}/verifier", response_model=rep.VerificationRegles)
def verifier(document: rep.DocumentRegles, s: Db, body: TexteOptionnel | None = None) -> dict:
    """Errors (publication refused) and warnings of a text, by default the saved draft."""
    text = body.contenu if body and body.contenu is not None else core.draft_text(s, document)
    v = core.verify(s, document, text)
    return dict(valide=v.valide, erreurs=v.erreurs, avertissements=v.avertissements)


@router.get("/{document}/diff", response_model=rep.DiffRegles)
def diff(document: rep.DocumentRegles, s: Db) -> dict:
    de, a, text = core.diff(s, document)
    return dict(de=de, a=a, identique=not text, diff=text)


@router.get("/{document}/versions", response_model=list[rep.VersionRegles])
def versions(document: rep.DocumentRegles, s: Db) -> list[dict]:
    rows = s.scalars(
        select(m.ReglesVersion)
        .where(m.ReglesVersion.document == document)
        .order_by(m.ReglesVersion.version.desc())
    )
    return [
        dict(version=r.version, ts=utc(r.ts), sha256=r.sha256, config_version=r.config_version)
        for r in rows
    ]


@router.get("/{document}/versions/{version}", response_model=rep.ContenuVersionRegles)
def version(document: rep.DocumentRegles, version: int, s: Db) -> dict:
    r = s.get(m.ReglesVersion, (document, version))
    if r is None:
        raise HTTPException(404, f"version inconnue : {document} v{version}")
    return dict(
        version=r.version,
        ts=utc(r.ts),
        sha256=r.sha256,
        config_version=r.config_version,
        contenu=r.contenu,
    )


@router.post("/{document}/publier", response_model=rep.PublicationRegles)
def publier(document: rep.DocumentRegles, s: Db, now: Now, request: Request) -> dict:
    try:
        pub = core.publish(s, document, now)
    except core.RulesError as e:
        n = len(e.erreurs)
        raise HTTPException(
            422, f"publication refusée, {n} erreur(s) : {' ; '.join(e.erreurs)}"
        ) from e
    st = request.app.state.settings
    try:
        path = deliver(pub.export, st.config_out, st.config_install, st.config_rsync)
    except (OSError, subprocess.CalledProcessError) as e:
        raise HTTPException(502, f"configuration non installée (rien publié) : {e}") from e
    return dict(
        document=document,
        version=pub.version,
        nouvelle=pub.nouvelle,
        config_version=pub.export.version,
        avertissements=pub.avertissements,
        fichier=str(path),
        installee=str(st.config_install) if st.config_install else None,
        rsync=st.config_rsync,
    )
