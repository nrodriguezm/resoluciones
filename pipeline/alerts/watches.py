"""The `watches` table and how each kind of watch matches resolutions.

Privacy (docs/catalog/bot-instructions.md, section 8) is enforced when a watch is added:
no watch on an identity card number, no watch on a private person (a person entity is accepted
only when that person signs resolutions, i.e. a public official acting in that role), and a
matricula watch only ever reads the traffic-fine rows, which carry no name.
"""
from __future__ import annotations

import re
import sqlite3

import sqlite_vec

from pipeline import alerts
from pipeline.config.category_aliases import CANONICAL
from pipeline.search import query as q
from pipeline.transforms import acto_classifier
from pipeline.transforms.normalize import norm

KINDS = ("entity", "rut", "padron", "expediente", "matricula", "tema", "tipo_acto", "text", "semantic")
# Calibrated on the live data with short phrases ('cooperativas de vivienda'): true matches score
# 0.56 to 0.68 and unrelated passages reach 0.5x (one 0.67). Semantic watches are approximate by
# nature; every hit prints its similarity so the reader can judge.
DEFAULT_MIN_SIMILARITY = 0.6
_EXPEDIENTE = re.compile(r"^\d{4}-\d{4}-\d{2}-\d{6}$")
_PRIVATE_TIPOS = {"ci"}


class WatchError(Exception):
    """A watch that cannot be added or resolved. The message is safe to show to the user."""


def _digits(value: str) -> str:
    return re.sub(r"\D", "", value or "")


def _resolve_entity(conn, value: str) -> sqlite3.Row:
    value = value.strip()
    if value.isdigit():
        row = conn.execute("select id, tipo, nombre, valor_norm from entities where id = ?", (int(value),)).fetchone()
        if row is None:
            raise WatchError(f"no hay una entidad con id {value}")
        return row
    found = q.find_entities(conn, value, limit=6)
    exact = [e for e in found if e["valor_norm"] == norm(value) or norm(e["nombre"]) == norm(value)]
    if len(exact) == 1 or len(found) == 1:
        chosen = (exact or found)[0]
        return conn.execute("select id, tipo, nombre, valor_norm from entities where id = ?", (chosen["id"],)).fetchone()
    if not found:
        raise WatchError(f"ninguna entidad contiene {value!r}; probá con otra forma del nombre o con su id")
    options = "; ".join(f"{e['id']} = {e['nombre']} ({e['tipo']}, {e['resoluciones']} res.)"
                        for e in found if e["tipo"] not in _PRIVATE_TIPOS)
    raise WatchError(f"{value!r} coincide con varias entidades, elegí una por id: {options}")


def _is_signer(conn, entity_id: int) -> bool:
    group = q.entity_group(conn, entity_id)
    marks = ",".join("?" * len(group))
    return conn.execute(
        f"select 1 from resolucion_entities where rol = 'firmante' and entity_id in ({marks}) limit 1", group
    ).fetchone() is not None


def normalize(conn, kind: str, value: str, min_similarity: float | None = None) -> tuple[str, str, float | None]:
    """(stored value, default label, min_similarity) for a new watch, or WatchError."""
    kind = (kind or "").strip().lower()
    value = (value or "").strip()
    if kind not in KINDS:
        raise WatchError(f"tipo de seguimiento desconocido: {kind!r}. Tipos: {', '.join(KINDS)}")
    if not value:
        raise WatchError("falta el valor a seguir")
    if kind in ("entity", "text", "semantic") and alerts.has_ci(value):
        raise WatchError("no se siguen cédulas de identidad ni personas por su C.I.")
    if kind == "entity":
        entity = _resolve_entity(conn, value)
        canonical = q.canonical_entity_id(conn, entity["id"])
        if canonical != entity["id"]:
            entity = conn.execute("select id, tipo, nombre, valor_norm from entities where id = ?", (canonical,)).fetchone()
        if entity["tipo"] in _PRIVATE_TIPOS or entity["tipo"].startswith("_"):
            raise WatchError("no se siguen cédulas de identidad")
        if entity["tipo"] == "persona" and not _is_signer(conn, entity["id"]):
            raise WatchError(
                "no se siguen personas particulares: solo autoridades que firman resoluciones, "
                "empresas, organismos, padrones, expedientes, normas o temas"
            )
        if entity["tipo"] == "matricula":
            raise WatchError("para una matrícula usá el tipo 'matricula' (informa solo las multas de tránsito)")
        return str(entity["id"]), f"{entity['nombre']} ({entity['tipo']})", None
    if kind == "rut":
        digits = _digits(value)
        if not 11 <= len(digits) <= 12:
            raise WatchError("un RUT tiene 12 dígitos")
        return digits.zfill(12), f"RUT {digits.zfill(12)}", None
    if kind == "padron":
        digits = _digits(value.split("/")[0])
        if not digits or len(digits) > 7:
            raise WatchError("un padrón es un número de hasta 6 o 7 dígitos (sin la unidad)")
        return digits, f"padrón {digits}", None
    if kind == "expediente":
        if not _EXPEDIENTE.match(value):
            raise WatchError("un expediente tiene la forma AAAA-NNNN-98-NNNNNN")
        return value, f"expediente {value}", None
    if kind == "matricula":
        plate = re.sub(r"[^A-Z0-9]", "", norm(value))
        if not 5 <= len(plate) <= 8 or not re.search(r"[A-Z]", plate) or not re.search(r"\d", plate):
            raise WatchError("una matrícula tiene letras y números, por ejemplo SBC1234")
        return plate, f"matrícula {plate} (solo multas de tránsito)", None
    if kind == "tema":
        found = q._resolve_category(conn, "tema", value)
        if len(found) == 1:
            return found[0], f"tema {found[0]}", None
        canonical = CANONICAL["tema"](value)
        if not found:
            raise WatchError(f"no hay ningún tema que coincida con {value!r} (canónico: {canonical}); ver `reso topics`")
        raise WatchError(f"{value!r} coincide con varios temas, elegí uno: {', '.join(found[:12])}")
    if kind == "tipo_acto":
        tipo = value.lower()
        if tipo not in acto_classifier.TIPOS_ACTO:
            raise WatchError(f"tipo_acto desconocido: {value!r}. Valores: {', '.join(acto_classifier.TIPOS_ACTO)}")
        return tipo, f"tipo de acto {tipo}", None
    if kind == "text":
        try:
            conn.execute("select rowid from resoluciones_fts where resoluciones_fts match ? limit 1", (value,)).fetchall()
        except sqlite3.Error as exc:
            raise WatchError(f"expresión de búsqueda inválida (FTS5): {exc}") from None
        return value, f"texto: {value}", None
    floor = DEFAULT_MIN_SIMILARITY if min_similarity is None else float(min_similarity)
    if not 0.3 <= floor <= 1.0:
        raise WatchError("min_similarity debe estar entre 0.3 y 1.0")
    return value, f"semántico: {value} (≥ {floor:.2f})", floor


def add(conn, kind: str, value: str, label: str | None = None, min_similarity: float | None = None) -> dict:
    """Add a watch (or reactivate the same kind + value). Returns the stored row."""
    alerts.ensure_schema(conn)
    kind = (kind or "").strip().lower()
    stored, default_label, floor = normalize(conn, kind, value, min_similarity)
    label = (label or "").strip() or default_label
    if alerts.has_ci(label):
        raise WatchError("la etiqueta no puede llevar una cédula de identidad")
    conn.execute(
        "insert into watches (kind, value, label, min_similarity) values (?, ?, ?, ?) "
        "on conflict (kind, value) do update set active = 1, label = excluded.label, "
        "min_similarity = excluded.min_similarity",
        (kind, stored, label, floor),
    )
    conn.commit()
    return dict(conn.execute("select * from watches where kind = ? and value = ?", (kind, stored)).fetchone())


def list_all(conn, active_only: bool = False) -> list[dict]:
    alerts.ensure_schema(conn)
    rows = conn.execute(
        "select w.*, (select count(*) from watch_hits h where h.watch_id = w.id) as hits "
        "from watches w " + ("where w.active = 1 " if active_only else "") + "order by w.id"
    )
    return [dict(row) for row in rows]


def remove(conn, watch_id: int) -> bool:
    """Delete a watch and the record of its hits."""
    alerts.ensure_schema(conn)
    conn.execute("delete from watch_hits where watch_id = ?", (watch_id,))
    cur = conn.execute("delete from watches where id = ?", (watch_id,))
    conn.commit()
    return cur.rowcount > 0


# ---------------------------------------------------------------- matching

def set_candidates(conn, ids) -> None:
    """The resolutions a digest run looks at (temp table digest_cand)."""
    conn.execute("create temp table if not exists digest_cand (id integer primary key)")
    conn.execute("delete from digest_cand")
    conn.executemany("insert or ignore into digest_cand (id) values (?)", [(int(i),) for i in ids])


def _ids(conn, sql: str, params=()) -> dict[int, str | None]:
    return {row[0]: None for row in conn.execute(sql, params)}


def _fines_detail(conn, plate: str) -> dict[int, str | None]:
    out: dict[int, str | None] = {}
    rows = conn.execute(
        "select m.resolucion_id, m.categoria, count(*) n, sum(m.monto_ur) ur, sum(m.monto_ur is null) sin "
        "from multas_transito m join digest_cand c on c.id = m.resolucion_id "
        "where m.matricula = ? group by 1, 2 order by 1, 3 desc, 2",
        (plate,),
    ).fetchall()
    grouped: dict[int, list] = {}
    for row in rows:
        grouped.setdefault(row[0], []).append(row)
    for rid, items in grouped.items():
        n = sum(item[2] for item in items)
        ur = sum(item[3] or 0 for item in items)
        cats = ", ".join(f"{item[1]} x{item[2]}" for item in items)
        text = f"{n} multa(s) de tránsito a la matrícula {plate}: {cats}"
        if ur:
            text += f"; UR {ur:g}"
        if any(item[4] for item in items):
            text += " (alguna sin monto publicado)"
        out[rid] = text
    return out


def match(conn, watch: dict, embedder=None) -> dict[int, str | None]:
    """{resolucion_id: detail} among the candidates of set_candidates() for one watch."""
    kind, value = watch["kind"], watch["value"]
    if kind == "entity":
        try:
            group = q.entity_group(conn, int(value))
        except ValueError:
            return {}
        marks = ",".join("?" * len(group))
        return _ids(
            conn,
            "select distinct re.resolucion_id from resolucion_entities re join digest_cand c on c.id = re.resolucion_id "
            f"where re.entity_id in ({marks}) and re.rol not like '\\_%' escape '\\' "
            "union select a.resolucion_id from actos a join digest_cand c on c.id = a.resolucion_id "
            f"where a.beneficiario_entity_id in ({marks})",
            [*group, *group],
        )
    if kind == "rut":
        return _ids(
            conn,
            "select distinct re.resolucion_id from resolucion_entities re join entities e on e.id = re.entity_id "
            "join digest_cand c on c.id = re.resolucion_id "
            "where e.tipo = 'rut' and e.valor_norm in (?, ?) and re.rol <> 'propio' "
            "union select a.resolucion_id from actos a join digest_cand c on c.id = a.resolucion_id "
            "where replace(replace(a.beneficiario_rut, '.', ''), ' ', '') in (?, ?)",
            [value, value.lstrip("0")] * 2,
        )
    if kind == "padron":
        return _ids(
            conn,
            "select distinct re.resolucion_id from resolucion_entities re join entities e on e.id = re.entity_id "
            "join digest_cand c on c.id = re.resolucion_id where e.tipo = 'padron' and e.valor_norm = ? "
            "union select u.resolucion_id from acto_urbanismo u join digest_cand c on c.id = u.resolucion_id "
            "where ',' || replace(coalesce(u.padrones, ''), ' ', '') || ',' like ?",
            (value, f"%,{value},%"),
        )
    if kind == "expediente":
        return _ids(
            conn,
            "select r.id from resoluciones r join digest_cand c on c.id = r.id where r.expediente = ? "
            "union select re.resolucion_id from resolucion_entities re join entities e on e.id = re.entity_id "
            "join digest_cand c on c.id = re.resolucion_id where e.tipo = 'expediente' and e.valor_norm = ?",
            (value, value),
        )
    if kind == "matricula":
        return _fines_detail(conn, value)
    if kind == "tema":
        return _ids(conn, "select r.id from resoluciones r join digest_cand c on c.id = r.id where r.tema_norm = ?", (value,))
    if kind == "tipo_acto":
        return _ids(conn, "select a.resolucion_id from actos a join digest_cand c on c.id = a.resolucion_id "
                          "where a.tipo_acto = ?", (value,))
    if kind == "text":
        try:
            return _ids(conn, "select rowid from resoluciones_fts where resoluciones_fts match ? "
                              "and rowid in (select id from digest_cand)", (value,))
        except sqlite3.Error:
            return {}
    if kind == "semantic":
        return _semantic(conn, value, watch.get("min_similarity") or DEFAULT_MIN_SIMILARITY, embedder)
    return {}


def _semantic(conn, phrase: str, floor: float, embedder=None) -> dict[int, str | None]:
    """Candidates with a passage at least `floor` similar to the phrase (exact scan of their chunks)."""
    if conn.execute("select 1 from digest_cand limit 1").fetchone() is None:
        return {}
    if embedder is None:
        from pipeline.transforms import embedder as embedder_mod

        embedder = embedder_mod.get_embedder()
    # Lowercased like the chunks are when embedded (see jobs.embed.embedding_input).
    vector = embedder.embed([phrase.lower()])[0]
    if not vector.any():
        return {}
    blob = sqlite_vec.serialize_float32(vector.tolist())
    rows = conn.execute(
        "select resolucion_id, 1.0 - d as sim from ("
        " select c.resolucion_id as resolucion_id, min(vec_distance_cosine(v.embedding, ?)) as d"
        " from chunks c join chunks_vec v on v.rowid = c.id"
        " where c.resolucion_id in (select id from digest_cand) and c.embedding_model is not null"
        " group by c.resolucion_id) where d is not null and 1.0 - d >= ? order by d",
        (blob, floor),
    )
    return {row[0]: f"similitud {row[1]:.2f}" for row in rows}


def describe(watch: dict) -> str:
    """One line for lists: '#3 tema REITERACION DE GASTO'."""
    label = watch.get("label") or f"{watch['kind']} {watch['value']}"
    state = "" if watch.get("active", 1) else " (inactivo)"
    return f"#{watch['id']} [{watch['kind']}] {label}{state}"
