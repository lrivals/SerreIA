"""Response models of the API (docs/18 A1), one module per domain.

They describe the JSON the routes already returned as plain dicts, key for key:

- `Sortie` forbids unknown keys: a key returned by a route and missing from its model is an
  error (500, and a failure of the tests), not a key silently dropped;
- the routes are built by `Route`, that serializes with `exclude_unset`: a key the route did
  not return stays absent. A field that is sometimes absent has a default; `= None` on a
  field whose type is not nullable means "absent or a value, never null";
- `Horodatage` and `Jour` keep the text that FastAPI wrote for a `datetime` or a `date`
  (`isoformat()`, `+00:00`; a string is kept as it is), where Pydantic would write `Z`;
- `Nombre` keeps an `int` an `int` (`3`, not `3.0`).

The schema of these models is in the OpenAPI (`make openapi`), from which the front takes its
types (`frontend/src/api/schema.d.ts`, `types.ts`).
"""

from datetime import date, datetime
from typing import Annotated

from fastapi.routing import APIRoute
from pydantic import BaseModel, BeforeValidator, ConfigDict, WithJsonSchema


def _iso(v):
    return v.isoformat() if isinstance(v, date | datetime) else v


Horodatage = Annotated[
    str, BeforeValidator(_iso), WithJsonSchema({"type": "string", "format": "date-time"})
]
Jour = Annotated[str, BeforeValidator(_iso), WithJsonSchema({"type": "string", "format": "date"})]
Nombre = Annotated[int | float, WithJsonSchema({"type": "number"})]
# [x, y, w, h] normalised to [0, 1]
Bbox = tuple[Nombre, Nombre, Nombre, Nombre]


class Sortie(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Route(APIRoute):
    """Route whose response model leaves out the keys the route did not return."""

    def __init__(self, *args, **kwargs):
        kwargs["response_model_exclude_unset"] = True
        super().__init__(*args, **kwargs)
