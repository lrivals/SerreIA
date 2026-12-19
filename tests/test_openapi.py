"""Typed responses (docs/18 A1, U1): every JSON GET route has a response schema, and the
OpenAPI of the front (`frontend/src/api/openapi.json`, `make openapi`) is that of the app."""

import json
from pathlib import Path

from backend.api.app import Settings, create_app
from backend.db.session import make_engine, make_sessions

ROOT = Path(__file__).resolve().parents[1]
# Not JSON: the JPEG or PNG of a capture.
NON_JSON = {"/api/images/{image_id}"}


def _app():
    return create_app(make_sessions(make_engine("sqlite://")), settings=Settings(frontend=None))


def _refs(schema) -> bool:
    if isinstance(schema, dict):
        return "$ref" in schema or any(_refs(v) for v in schema.values())
    if isinstance(schema, list):
        return any(_refs(v) for v in schema)
    return False


def test_get_routes_have_a_response_model():
    spec = _app().openapi()
    missing = []
    for path, ops in spec["paths"].items():
        get = ops.get("get")
        if get is None or path in NON_JSON:
            continue
        schema = get["responses"]["200"].get("content", {}).get("application/json", {})
        if not _refs(schema.get("schema", {})):
            missing.append(path)
    assert not missing, f"routes GET sans modèle de réponse : {missing}"


def test_front_openapi_is_up_to_date():
    current = json.loads((ROOT / "frontend/src/api/openapi.json").read_text())
    assert current == _app().openapi(), "openapi.json périmé : lancer `make openapi`"
