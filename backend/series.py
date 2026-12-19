"""Aggregated series of the measurements (docs/18 D4), shared by the API (`GET /mesures`,
dashboard of a zone) and the agent (`get_mesures`). Everything is computed in SQL.

Source, chosen from the window `fin - debut`:
- up to 48 h (`RAW_MAX`), and always on SQLite: the raw table `mesure`;
- up to 90 days (`HOURLY_MAX`): the continuous aggregate `mesure_1h` (revision 0003,
  docs/18 D2), at most 2 160 hourly rows per series;
- beyond: `mesure_1j` (a season or more: the daily cycle no longer shows at that scale,
  and the raw data older than 1 year are gone, the aggregates stay).

Buckets: width `W = max(step, window / max_points)` (one point per bucket, the mean of its
measurements, stamped with its start). On the raw table the grid starts at `debut`, as the
former Python `_resample` did; `step` None with at most `max_points` measurements: the raw
points. On an aggregate, `W` is rounded up to a whole number of source buckets, the grid
starts at `debut` rounded down to the source bucket (UTC), and the window covers the source
buckets that overlap [debut, fin): at most one source bucket more at each end, for the
points and the statistics alike. Means of wider buckets: `sum(somme) / sum(n)` (exact).

Bucket index: `time_bucket(W, ts, origin)` on TimescaleDB; on SQLite, integer arithmetic on
the epoch in microseconds (`strftime('%s')` and the fraction of the stored text), so that a
measurement on a bucket boundary falls in the right bucket.
"""

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import (
    DateTime,
    Integer,
    Interval,
    String,
    and_,
    cast,
    column,
    func,
    literal,
    literal_column,
    or_,
    select,
    table,
)
from sqlalchemy.orm import Session

from .db import models as m
from .db.session import utc

AGREGATS = {"brut": None, "moy_15min": timedelta(minutes=15), "moy_1h": timedelta(hours=1)}
RAW_MAX = timedelta(hours=48)
HOURLY_MAX = timedelta(days=90)
SOURCES = {"mesure": None, "mesure_1h": timedelta(hours=1), "mesure_1j": timedelta(days=1)}
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
US = 1_000_000
Ts = DateTime(timezone=True)

Key = tuple[str, str | None]  # (type, emplacement); emplacement None when merged


@dataclass
class Serie:
    type: str
    emplacement: str | None
    unite: str
    n: int
    min: float
    max: float
    moyenne: float
    points: list[tuple[datetime, float]] = field(default_factory=list)


def source_for(dialect: str, debut: datetime, fin: datetime) -> str:
    """`mesure`, `mesure_1h` or `mesure_1j` (see the module docstring)."""
    span = fin - debut
    if dialect != "postgresql" or span <= RAW_MAX:
        return "mesure"
    return "mesure_1h" if span <= HOURLY_MAX else "mesure_1j"


def width(debut: datetime, fin: datetime, step: timedelta | None, max_points: int,
          grain: timedelta | None = None) -> timedelta:  # fmt: skip
    """Bucket width: `max(step, window / max_points)`, a multiple of `grain` if given."""
    w = max(step or timedelta(0), (fin - debut) / max_points)
    if grain is not None:
        w = max(-(-w // grain), 1) * grain
    return w


def _floor(t: datetime, grain: timedelta) -> datetime:
    return EPOCH + (t - EPOCH) // grain * grain


def _us(t: datetime) -> int:
    return (t - EPOCH) // timedelta(microseconds=1)


def _epoch_us_sqlite(ts):
    """Microseconds since the epoch of a SQLite timestamp, stored by SQLAlchemy as
    `YYYY-MM-DD HH:MM:SS.ffffff` (UTC): whole seconds by `strftime('%s')`, the fraction read
    from the text (`'000000'` appended: a value without fraction, or a shorter one, still
    gives 6 digits)."""
    secs = cast(func.strftime("%s", ts), Integer)
    frac = cast(func.substr(cast(ts, String).concat(literal("000000", String)), 21, 6), Integer)
    return secs * US + frac


class _Source:
    """Columns of the raw table or of an aggregate, under the same names."""

    def __init__(self, name: str, zone: str, types: list[str], emplacement: str | None,
                 debut: datetime, fin: datetime):  # fmt: skip
        self.name, self.grain = name, SOURCES[name]
        if self.grain is None:
            t = m.Mesure.__table__.c
            self.ts, self.emp, self.type = t.ts, t.emplacement, t.type
            self.n, self.total = literal_column("1"), t.valeur
            self.lo, self.hi, self.unite = t.valeur, t.valeur, t.unite
            self.where = [t.zone == zone, t.type.in_(types), t.qualite != "erreur",
                          t.ts >= debut, t.ts < fin]  # fmt: skip
        else:
            a = table(name, column("bucket", Ts), column("zone"), column("type"),
                      column("emplacement"), column("n"), column("somme"), column("min"),
                      column("max"), column("unite"))  # fmt: skip
            self.ts, self.emp, self.type = a.c.bucket, a.c.emplacement, a.c.type
            self.n, self.total = a.c.n, a.c.somme
            self.lo, self.hi, self.unite = a.c.min, a.c.max, a.c.unite
            self.where = [a.c.zone == zone, a.c.type.in_(types),
                          a.c.bucket >= _floor(debut, self.grain), a.c.bucket < fin]  # fmt: skip
        if emplacement:
            self.where.append(self.emp == emplacement)

    def keys(self, merge: bool) -> list:
        return [self.type] if merge else [self.type, self.emp]


def _key(row, merge: bool) -> Key:
    return (row[0], None) if merge else (row[0], row[1])


def series(
    s: Session,
    zone: str,
    types: list[str],
    debut: datetime,
    fin: datetime,
    step: timedelta | None,
    max_points: int,
    emplacement: str | None = None,
    par_emplacement: bool = True,
    source: str | None = None,
) -> list[Serie]:
    """Series of a zone over [debut, fin), one per (type, emplacement) or, with
    `par_emplacement=False`, one per type (all emplacements merged); only the series with
    measurements, sorted by type then emplacement. `source` forces the table (tests)."""
    dialect = s.get_bind().dialect.name
    name = source or source_for(dialect, debut, fin)
    if dialect != "postgresql" and name != "mesure":
        raise ValueError(f"{name} : agrégat continu TimescaleDB, absent sur {dialect}")
    src = _Source(name, zone, types, emplacement, debut, fin)
    merge = not par_emplacement
    keys = src.keys(merge)

    stats = s.execute(
        select(*keys, func.sum(src.n), func.sum(src.total), func.min(src.lo),
               func.max(src.hi), func.min(src.unite))
        .where(*src.where).group_by(*keys)
    ).all()  # fmt: skip
    out = {
        _key(r, merge): Serie(type=r[0], emplacement=None if merge else r[1], unite=r[-1],
                              n=int(r[-5]), min=r[-3], max=r[-2],
                              moyenne=float(r[-4]) / int(r[-5]))
        for r in stats
    }  # fmt: skip
    if not out:
        return []

    raw = [k for k, v in out.items() if src.grain is None and step is None and v.n <= max_points]
    if raw:
        _raw_points(s, src, merge, raw, out)
    if len(raw) < len(out):
        _bucket_points(s, src, merge, set(out) - set(raw), out, debut, fin, step, max_points,
                       dialect)  # fmt: skip
    return [out[k] for k in sorted(out, key=lambda k: (k[0], k[1] or ""))]


def _match(src: _Source, merge: bool, keys: list[Key]):
    if merge:
        return src.type.in_([k[0] for k in keys])
    return or_(*(and_(src.type == t, src.emp.is_(None) if e is None else src.emp == e)
                 for t, e in keys))  # fmt: skip


def _raw_points(s, src: _Source, merge: bool, keys: list[Key], out: dict) -> None:
    q = select(*src.keys(merge), src.ts, src.total).where(*src.where, _match(src, merge, keys))
    for r in s.execute(q.order_by(src.ts)):
        out[_key(r, merge)].points.append((utc(r[-2]), r[-1]))


def _bucket_points(s, src: _Source, merge: bool, keys: set[Key], out: dict, debut: datetime,
                   fin: datetime, step, max_points: int, dialect: str) -> None:  # fmt: skip
    w = width(debut, fin, step, max_points, src.grain)
    origin = debut if src.grain is None else _floor(debut, src.grain)
    # W = num / den µs, exactly (window / max_points is rarely a whole number of µs).
    num, den = (w.days * 86400 + w.seconds) * US + w.microseconds, 1
    if src.grain is None and (step is None or step < (fin - debut) / max_points):
        num, den = _us(fin) - _us(debut), max_points
    pg = dialect == "postgresql"
    if pg:  # bucket start (width rounded to the µs), turned back into an index below
        b = func.time_bucket(literal(w, Interval), src.ts, literal(origin, Ts))
    else:  # index of the bucket, exact: ((t - origin) * den) // num
        b = (_epoch_us_sqlite(src.ts) - _us(origin)) * den // num
    inner = (
        select(*src.keys(merge), b.label("b"), src.n.label("n"), src.total.label("total"))
        .where(*src.where, _match(src, merge, sorted(keys, key=str)))
        .subquery()
    )
    ik = [inner.c.type] if merge else [inner.c.type, inner.c.emplacement]
    q = (
        select(*ik, inner.c.b, func.sum(inner.c.n), func.sum(inner.c.total))
        .group_by(*ik, inner.c.b)
        .order_by(inner.c.b)
    )
    for r in s.execute(q):
        i = round((utc(r[-3]) - origin) / w) if pg else int(r[-3])
        t = origin + timedelta(microseconds=i * num / den)
        out[_key(r, merge)].points.append((t, float(r[-1]) / int(r[-2])))
