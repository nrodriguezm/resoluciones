"""What is new in a period: hits per watch, then a general section. SQL only, no model call.

"New" is measured two ways, because some offices publish weeks late:

- by fecha: resolutions approved inside the period;
- by first seen: resolutions approved BEFORE the period that entered the local database inside
  it (raw_documents.fetched_at, else discovered_at; UTC). resoluciones.parsed_at is not used:
  it is rewritten when a document is parsed again.

Watch hits are searched in both sets and recorded in `watch_hits`, so the next digest does not
repeat them. Only the hits that were actually shown are recorded: when a watch has more than
`max_per_watch` new hits, the rest stay pending and come out in the next run.
"""
from __future__ import annotations

import datetime as dt
import html
import re
import sqlite3

from pipeline import alerts
from pipeline.alerts import watches as watches_mod

FORMATS = ("md", "html", "telegram")
# (hits per watch, items per general list, summary characters)
LIMITS = {"md": (15, 8, 220), "html": (15, 8, 220), "telegram": (5, 3, 90)}
TELEGRAM_MAX_CHARS = 12000     # about four Telegram messages (the links are long); cut after that


def period(since: str | None = None, days: int | None = None, until: str | None = None,
           today: dt.date | None = None) -> tuple[str, str]:
    """(since, until) as ISO dates, both inclusive. Default: the last 7 days up to today."""
    today = today or dt.date.today()
    end = dt.date.fromisoformat(until) if until else today
    if since:
        start = dt.date.fromisoformat(since)
    else:
        start = end - dt.timedelta(days=max(1, int(days or 7)))
    if start > end:
        raise ValueError(f"--since {start} is after --until {end}")
    return start.isoformat(), end.isoformat()


def _trim(text: str | None, chars: int) -> str:
    text = " ".join(alerts.mask_personal(text).split())
    if len(text) <= chars:
        return text
    cut = text.rfind(" ", 0, chars)
    return text[: cut if cut > chars // 2 else chars] + "…"


def _has_table(conn, name: str) -> bool:
    return conn.execute("select 1 from sqlite_master where name = ?", (name,)).fetchone() is not None


def _candidates(conn, since: str, until: str, by: str) -> tuple[dict[int, bool], int, int]:
    """{resolucion_id: is_late}, count by fecha, count late (independent of `by`)."""
    by_fecha = [row[0] for row in conn.execute(
        "select id from resoluciones where fecha >= ? and fecha <= ?", (since, until))]
    late = [row[0] for row in conn.execute(
        "select r.id from resoluciones r join raw_documents d on d.unid = r.unid "
        "where r.fecha < ? and coalesce(d.fetched_at, d.discovered_at) >= ? "
        "and substr(coalesce(d.fetched_at, d.discovered_at), 1, 10) <= ?",
        (since, since, until))]
    out: dict[int, bool] = {}
    if by in ("fecha", "both"):
        out.update({i: False for i in by_fecha})
    if by in ("seen", "both"):
        out.update({i: True for i in late})
    return out, len(by_fecha), len(late)


def _rows(conn, ids) -> dict[int, sqlite3.Row]:
    out = {}
    ids = list(ids)
    for start in range(0, len(ids), 500):
        part = ids[start:start + 500]
        for row in conn.execute(
            "select id, numero, fecha, resumen, source_url from resoluciones "
            f"where id in ({','.join('?' * len(part))})", part
        ):
            out[row["id"]] = row
    return out


def build(conn, since: str, until: str, *, replay: bool = False, record: bool = True, by: str = "both",
          watch_ids=None, max_per_watch: int = 15, top: int = 8, embedder=None) -> dict:
    """The digest as data. Records the shown hits in watch_hits unless record is False."""
    if by not in ("fecha", "seen", "both"):
        raise ValueError("by must be 'fecha', 'seen' or 'both'")
    alerts.ensure_schema(conn)
    candidates, n_fecha, n_late = _candidates(conn, since, until, by)
    watches_mod.set_candidates(conn, candidates)
    corpus = conn.execute("select count(*), min(fecha), max(fecha) from resoluciones").fetchone()
    out = {
        "since": since, "until": until, "by": by, "replay": replay,
        "generated_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "corpus": {"count": corpus[0], "fecha_min": corpus[1], "fecha_max": corpus[2]},
        "new_by_fecha": n_fecha, "new_late": n_late, "watches": [],
    }
    for watch in watches_mod.list_all(conn, active_only=True):
        if watch_ids and watch["id"] not in watch_ids:
            continue
        found = watches_mod.match(conn, watch, embedder=embedder)
        reported = set() if replay else {
            row[0] for row in conn.execute("select resolucion_id from watch_hits where watch_id = ?", (watch["id"],))
        }
        fresh = [rid for rid in found if rid not in reported]
        rows = _rows(conn, fresh)
        fresh.sort(key=lambda rid: (rows[rid]["fecha"] or "", rows[rid]["numero"] or ""), reverse=True)
        shown = fresh[:max_per_watch]
        hits = []
        for rid in shown:
            row = rows[rid]
            # A plate watch reports the fines only: never the summary of the resolution.
            summary = found[rid] if watch["kind"] == "matricula" else row["resumen"]
            hits.append({
                "resolucion_id": rid, "numero": row["numero"], "fecha": row["fecha"],
                "resumen": alerts.mask_personal(summary), "source_url": row["source_url"],
                "detail": found[rid] if watch["kind"] != "matricula" else None,
                "recorded_detail": found[rid],
                "late": candidates.get(rid, False),
            })
        out["watches"].append({
            "id": watch["id"], "kind": watch["kind"], "value": watch["value"], "label": watch["label"],
            "matched": len(found), "already_reported": len(found) - len(fresh),
            "new": len(fresh), "pending": len(fresh) - len(shown), "hits": hits,
        })
    if record:
        record_hits(conn, out)
    out["general"] = _general(conn, since, until, top)
    out["late"] = _late(conn, since, until) if n_late else {"count": 0, "by_month": []}
    return out


def record_hits(conn, digest: dict) -> int:
    """Mark the hits shown in `digest` as reported. Returns how many were new in watch_hits."""
    rows = [
        (watch["id"], hit["resolucion_id"], digest["since"], digest["until"], hit.get("recorded_detail"))
        for watch in digest["watches"] for hit in watch["hits"]
    ]
    before = conn.total_changes
    conn.executemany(
        "insert or ignore into watch_hits (watch_id, resolucion_id, digest_since, digest_until, detail) "
        "values (?, ?, ?, ?, ?)", rows,
    )
    conn.commit()
    return conn.total_changes - before


def _general(conn, since: str, until: str, top: int) -> dict:
    span = (since, until)
    in_period = "r.fecha >= ? and r.fecha <= ?"
    base = f"from actos a join resoluciones r on r.id = a.resolucion_id where a.duplicado_de is null and {in_period}"
    by_tipo = [tuple(row) for row in conn.execute(
        f"select a.tipo_acto, count(*) {base} group by 1 order by 2 desc, 1", span)]
    unclassified = conn.execute(
        f"select count(*) from resoluciones r where {in_period} "
        "and not exists (select 1 from actos a where a.resolucion_id = r.id)", span).fetchone()[0]
    awards = [dict(row) for row in conn.execute(
        "select r.numero, r.fecha, r.source_url, a.subtipo as procedimiento, a.beneficiario_nombre as empresa, "
        f"a.beneficiario_rut as rut, a.licitacion, a.monto, a.moneda, a.resultado, r.resumen {base} "
        "and a.tipo_acto = 'adjudicacion' and a.monto is not null "
        "order by case a.moneda when 'UYU' then 0 else 1 end, a.monto desc limit ?", (*span, top))]
    awards_n = conn.execute(f"select count(*) {base} and a.tipo_acto = 'adjudicacion'", span).fetchone()[0]
    reit = conn.execute(
        f"select count(*), sum(case when a.moneda = 'UYU' then a.monto end), sum(a.monto is not null) {base} "
        "and a.tipo_acto = 'reiteracion_gasto'", span).fetchone()
    reit_top = [dict(row) for row in conn.execute(
        "select r.numero, r.fecha, r.source_url, a.monto, a.moneda, "
        # a beneficiary is named only when it is a company (has a RUT): staff payments are reiterated too
        "case when a.beneficiario_rut is not null then a.beneficiario_nombre end as empresa, r.resumen "
        f"{base} and a.tipo_acto = 'reiteracion_gasto' order by (a.monto is null), a.monto desc, r.fecha desc limit ?",
        (*span, top))]
    reit_org = [tuple(row) for row in conn.execute(
        f"select coalesce(o.nombre, a.organo_emisor), count(*) from actos a join resoluciones r on r.id = a.resolucion_id "
        f"left join organos o on o.codigo = a.organo_emisor where a.duplicado_de is null and {in_period} and a.tipo_acto = 'reiteracion_gasto' "
        "group by 1 order by 2 desc limit 5", span)]
    urban = [dict(row) for row in conn.execute(
        "select r.numero, r.fecha, r.source_url, a.etapa, a.resultado, u.tipo_modificacion, u.supera_altura, "
        "u.altura_reglamentaria_m, u.altura_propuesta_m, r.resumen "
        f"from actos a join resoluciones r on r.id = a.resolucion_id "
        f"left join acto_urbanismo u on u.resolucion_id = a.resolucion_id where a.duplicado_de is null and {in_period} "
        "and a.tipo_acto = 'excepcion_urbanistica' order by coalesce(u.supera_altura, 0) desc, r.fecha desc, r.numero",
        span)]
    low_by = [tuple(row) for row in conn.execute(
        f"select a.confianza, count(*) {base} and a.confianza <> 'alta' group by 1 order by 1", span)]
    low_examples = [dict(row) for row in conn.execute(
        f"select r.numero, r.fecha, r.source_url, a.tipo_acto, a.confianza, r.resumen {base} "
        "and a.confianza <> 'alta' order by case a.confianza when 'baja' then 0 else 1 end, r.fecha desc, r.numero limit ?",
        (*span, top))]
    knn_low = None
    if _has_table(conn, "cls_labels"):
        knn_low = conn.execute(
            "select count(*) from cls_labels l join resoluciones r on r.id = l.resolucion_id "
            f"where {in_period} and l.method in ('none', 'low')", span).fetchone()[0]
    return {
        "by_tipo": by_tipo, "unclassified": unclassified,
        "awards": awards, "awards_count": awards_n,
        "reiteraciones": {"count": reit[0], "total_uyu": reit[1], "with_amount": reit[2] or 0,
                          "top": reit_top, "by_organo": reit_org},
        "urbanismo": urban,
        "low_confidence": {"by_confianza": low_by, "examples": low_examples, "knn_without_label": knn_low},
    }


def _late(conn, since: str, until: str) -> dict:
    where = ("from resoluciones r join raw_documents d on d.unid = r.unid "
             "where r.fecha < ? and coalesce(d.fetched_at, d.discovered_at) >= ? "
             "and substr(coalesce(d.fetched_at, d.discovered_at), 1, 10) <= ?")
    span = (since, since, until)
    by_month = [tuple(row) for row in conn.execute(
        f"select substr(r.fecha, 1, 7), count(*) {where} group by 1 order by 1 desc", span)]
    return {"count": sum(n for _m, n in by_month), "by_month": by_month}


# ---------------------------------------------------------------- rendering

def _money(amount, currency) -> str:
    if amount is None:
        return "sin monto"
    symbol = {"UYU": "$", "USD": "U$S", "EUR": "€"}.get(currency or "", currency or "")
    whole = f"{amount:,.0f}".replace(",", ".")
    return f"{symbol} {whole}".strip()


def _link(item: dict) -> str:
    numero = item.get("numero") or "s/n"
    url = item.get("source_url")
    return f"[{numero}]({url})" if url else numero


def render_markdown(digest: dict, style: str = "md") -> str:
    """Markdown for a file or a terminal ('md') or the light Markdown the Telegram bot converts
    ('telegram': no headings, shorter lists)."""
    _hits, top, width = LIMITS["telegram" if style == "telegram" else "md"]
    compact = style == "telegram"
    h1 = (lambda t: f"**{t}**") if compact else (lambda t: f"# {t}")
    h2 = (lambda t: f"**{t}**") if compact else (lambda t: f"## {t}")
    h3 = (lambda t: f"**{t}**") if compact else (lambda t: f"### {t}")
    corpus = digest["corpus"]
    lines = [h1(f"Resoluciones IMM: novedades del {digest['since']} al {digest['until']}"), ""]
    lines.append(
        f"En el período: {digest['new_by_fecha']} resoluciones por fecha de aprobación"
        + (f" y {digest['new_late']} de fechas anteriores incorporadas a la base en el período" if digest["new_late"] else "")
        + f". La base tiene {corpus['count']} resoluciones ({corpus['fecha_min'] or '?'} a {corpus['fecha_max'] or '?'})."
    )
    if digest["new_by_fecha"] == 0:
        lines.append("Sin resoluciones aprobadas en el período: puede ser que todavía no se hayan publicado o descargado, "
                     "no que no existan.")
    lines += ["", h2("Seguimientos")]
    if not digest["watches"]:
        lines.append("No hay seguimientos activos (`reso watch add ...` o /watch add ...).")
    for watch in digest["watches"]:
        title = f"#{watch['id']} {watch['label'] or watch['value']}"
        count = f"{watch['new']} nueva(s)" if not digest["replay"] else f"{watch['new']} en el período"
        if watch["already_reported"]:
            count += f", {watch['already_reported']} ya informada(s)"
        lines += ["", h3(f"{title}: {count}")]
        for hit in watch["hits"]:
            late = " (fecha anterior, incorporada ahora)" if hit["late"] else ""
            extra = f" [{hit['detail']}]" if hit.get("detail") else ""
            lines.append(f"- {_link(hit)} · {hit['fecha']}{late} · {_trim(hit['resumen'], width)}{extra}")
        if watch["pending"]:
            lines.append(f"- … y {watch['pending']} más" + (" (`--max-per-watch` para verlas)." if digest["replay"]
                                                               else ", que salen en el próximo digest."))
    general = digest["general"]
    lines += ["", h2("General (por fecha de aprobación)"), "", h3("Por tipo de acto")]
    tipos = general["by_tipo"]
    shown = tipos if not compact else tipos[:10]
    if compact:
        lines.append(", ".join(f"{tipo} {n}" for tipo, n in shown)
                     + (f" y {len(tipos) - len(shown)} tipos más" if len(tipos) > len(shown) else "") if tipos else "Sin actos clasificados.")
    else:
        lines += [f"- {tipo}: {n}" for tipo, n in shown] or ["- Sin actos clasificados."]
    if general["unclassified"]:
        lines.append(f"- sin clasificar todavía (falta `reso facts`): {general['unclassified']}")

    lines += ["", h3(f"Mayores adjudicaciones ({general['awards_count']} adjudicaciones y ampliaciones en el período)")]
    for award in general["awards"][:top]:
        who = award["empresa"] or "adjudicatario no extraído"
        procedure = (award["procedimiento"] or "adjudicación").replace("_", " ")
        tender = f" {award['licitacion']}" if award["licitacion"] else ""
        lines.append(f"- {_link(award)} · {award['fecha']} · {_money(award['monto'], award['moneda'])} · "
                     f"{_trim(who, 60)} · {procedure}{tender}")
    if not general["awards"]:
        lines.append("- Ninguna con monto en el período.")

    reit = general["reiteraciones"]
    lines += ["", h3(f"Reiteraciones de gasto observado por el Tribunal de Cuentas: {reit['count']}")]
    if reit["count"]:
        total = f"{_money(reit['total_uyu'], 'UYU')} en las {reit['with_amount']} que indican monto" if reit["total_uyu"] else "ninguna indica monto en el resumen"
        offices = ", ".join(f"{name} {n}" for name, n in reit["by_organo"])
        lines.append(f"Suma aproximada: {total}. Por órgano: {offices}.")
        for item in reit["top"][:top]:
            who = f" · {_trim(item['empresa'], 50)}" if item["empresa"] else ""
            lines.append(f"- {_link(item)} · {item['fecha']} · {_money(item['monto'], item['moneda'])}{who} · "
                         f"{_trim(item['resumen'], width)}")

    urban = general["urbanismo"]
    lines += ["", h3(f"Excepciones urbanísticas: {len(urban)}")]
    for item in urban[:top]:
        kind = (item["tipo_modificacion"] or "sin tipo").replace("_", " ")
        height = ""
        if item["supera_altura"]:
            height = " · supera la altura reglamentaria"
            if item["altura_propuesta_m"]:
                height += f" ({item['altura_reglamentaria_m'] or '?'} m → {item['altura_propuesta_m']:g} m)"
        lines.append(f"- {_link(item)} · {item['fecha']} · {item['etapa'].replace('_', ' ')} · {kind}{height} · "
                     f"{_trim(item['resumen'], width)}")
    if len(urban) > top:
        lines.append(f"- … y {len(urban) - top} más.")

    low = general["low_confidence"]
    low_total = sum(n for _c, n in low["by_confianza"])
    lines += ["", h3(f"Clasificación con baja confianza: {low_total}")]
    if low_total:
        lines.append("Por confianza: " + ", ".join(f"{c} {n}" for c, n in low["by_confianza"])
                     + (f". Sin etiqueta del clasificador por vecinos: {low['knn_without_label']}." if low["knn_without_label"] else "."))
        for item in low["examples"][: (3 if compact else top)]:
            lines.append(f"- {_link(item)} · {item['fecha']} · {item['tipo_acto']} ({item['confianza']}) · "
                         f"{_trim(item['resumen'], width)}")
    late = digest["late"]
    if late["count"]:
        lines += ["", h3(f"Incorporadas con fecha anterior al período: {late['count']}")]
        months = late["by_month"][:6]
        lines.append("Por mes de aprobación: " + ", ".join(f"{month} {n}" for month, n in months)
                     + (f" y {len(late['by_month']) - len(months)} meses más" if len(late["by_month"]) > len(months) else "") + ".")
    lines += ["", f"Generado {digest['generated_at']}. Una resolución ordena o autoriza; no prueba que se haya ejecutado."]
    text = "\n".join(lines)
    if compact and len(text) > TELEGRAM_MAX_CHARS:
        text = text[:TELEGRAM_MAX_CHARS].rsplit("\n", 1)[0] + "\n… (recortado; `reso digest` da el texto completo)"
    return text


_MD_LINK = re.compile(r"\[([^\]\n]+)\]\((https?://[^\s)]+)\)")
_BOLD = re.compile(r"\*\*([^*\n]+)\*\*")
_CODE = re.compile(r"`([^`\n]+)`")


def _inline(text: str) -> str:
    text = html.escape(text, quote=False)
    text = _MD_LINK.sub(lambda m: '<a href="{}">{}</a>'.format(m.group(2).replace('"', "%22"), m.group(1)), text)
    text = _BOLD.sub(r"<b>\1</b>", text)
    return _CODE.sub(r"<code>\1</code>", text)


def render_html(digest: dict) -> str:
    """A standalone HTML page. Everything is escaped; only the tags written here exist."""
    body, in_list = [], False
    for line in render_markdown(digest, "md").split("\n"):
        bullet = line.startswith("- ")
        if in_list and not bullet:
            body.append("</ul>")
            in_list = False
        if not line.strip():
            continue
        if bullet:
            if not in_list:
                body.append("<ul>")
                in_list = True
            body.append(f"<li>{_inline(line[2:])}</li>")
            continue
        for prefix, tag in (("### ", "h3"), ("## ", "h2"), ("# ", "h1")):
            if line.startswith(prefix):
                body.append(f"<{tag}>{_inline(line[len(prefix):])}</{tag}>")
                break
        else:
            body.append(f"<p>{_inline(line)}</p>")
    if in_list:
        body.append("</ul>")
    title = html.escape(f"Resoluciones IMM: {digest['since']} a {digest['until']}")
    return ("<!doctype html>\n<html lang=\"es\"><head><meta charset=\"utf-8\">"
            f"<title>{title}</title></head>\n<body>\n" + "\n".join(body) + "\n</body></html>\n")


def render(digest: dict, fmt: str = "md") -> str:
    if fmt not in FORMATS:
        raise ValueError(f"format must be one of {FORMATS}")
    if fmt == "html":
        return render_html(digest)
    return render_markdown(digest, fmt)


def run(conn, since: str, until: str, fmt: str = "md", **options) -> tuple[dict, str]:
    """Build and render. `max_per_watch` and `top` default to the limits of the format."""
    hits, top, _width = LIMITS[fmt]
    options.setdefault("max_per_watch", hits)
    options.setdefault("top", top)
    digest = build(conn, since, until, **options)
    return digest, render(digest, fmt)
