"""Seventeenth replay: the permits transferred are given as one total with its two parts, so that the formalised ones are not left out."""
import sqlite3

from pipeline.tools import core


def _conn():
    c = sqlite3.connect(":memory:")
    c.execute("create table v_actos (tipo_acto text, subtipo text, accion text, cuenta_como_transferencia int)")
    rows = ([("permiso_transporte", "taxi", "transferencia", 1)] * 5 + [("permiso_transporte", "taxi", "formalizacion", 1)] * 2
            + [("permiso_transporte", "taxi", "transferencia", 0), ("permiso_transporte", "remise", "transferencia", 1), ("clausura", None, "clausura", 0)])
    c.executemany("insert into v_actos values (?, ?, ?, ?)", rows)
    return c


def test_transfers_come_as_one_total_with_both_parts():
    sql = "select accion, count(*) from v_actos where cuenta_como_transferencia = 1 or accion = 'revocacion' group by 1"
    note = " ".join(core._looked_up_notes(_conn(), sql, ["accion", "n"], [["transferencia", 6]]))
    assert "taxi 7 (= 5 transferencias autorizadas + 2 transferencias formalizadas)" in note and "remise 1 (= 1 " in note


def test_other_queries_do_not_get_it():
    assert not core._looked_up_notes(_conn(), "select count(*) from v_actos where tipo_acto = 'clausura'", ["n"], [[1]])
