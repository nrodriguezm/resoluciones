"""Canonical values for the source's own categories (`departamento`, `tema`).

The site writes the same category in several ways. Two layers, both applied by
`canonical_departamento` / `canonical_tema` and stored in resoluciones.departamento_norm /
tema_norm (the raw value is kept untouched in departamento / tema):

1. Automatic: uppercase, accents removed, whitespace collapsed (`normalize.norm`). This alone
   merges 'ASESORÍA JURÍDICA' with 'ASESORIA JURIDICA', 'AYUDA ECONÓMICA' with 'AYUDA ECONOMICA'.
2. The reviewed alias maps below, for values that are still different after step 1 but are the
   same category. Keys and values are in the step-1 form. Every entry was checked against the
   resolutions filed under it and says why it is a merge.

Rule for adding an entry: only a spelling, number (singular/plural) or punctuation variant of
the same label, or labels whose resolutions are the same kind of act. Categories that merely
look similar stay apart (see NOT_MERGED, kept so the decision is not re-litigated).

After editing this file run `reso parse` (any run refreshes the stored canonical columns; no
re-parse is needed).
"""
from __future__ import annotations

from pipeline.transforms.normalize import norm

# No departamento needs more than step 1 so far. 'ADMINISTRACION DE PERSONAL',
# 'ADMINISTRACION DE RECURSOS HUMANOS' and 'GESTION HUMANA Y RECURSOS MATERIALES' are different
# offices (two services and their department), not spellings of one.
DEPARTAMENTO_ALIASES: dict[str, str] = {}

TEMA_ALIASES: dict[str, str] = {
    # Reiteración de gasto, three spellings. All three hold the same act: "se reitera el gasto /
    # el pago ..." after an observation of the Tribunal de Cuentas.
    "REITERACION DE GASTOS": "REITERACION DE GASTO",             # plural
    "REITERACIONES PAGO/GASTOS": "REITERACION DE GASTO",         # newer label, same acts
    # "Se autoriza el pago ..." under three number variants of one label.
    "AUTORIZACION DE PAGO": "AUTORIZACIONES DE PAGO",            # singular
    "AUTORIZACIONES DE PAGOS": "AUTORIZACIONES DE PAGO",         # double plural
    # Singular / plural of the same label.
    "PAGO": "PAGOS",
    "CONVENIO": "CONVENIOS",
    "LICENCIA": "LICENCIAS",
    "LICENCIA EXTRAORDINARIA": "LICENCIAS EXTRAORDINARIAS",
    "LICENCIA-INTERINATO": "LICENCIAS INTERINATOS",              # hyphen + singular, same office
    # Typo in the source ('EONCÓMICA'). A correction, not a merge with 'AYUDA ECONOMICA'.
    "AYUDA EONCOMICA - PAGOS": "AYUDA ECONOMICA - PAGOS",
}

# Looked at and deliberately kept apart: (a, b, why).
NOT_MERGED: list[tuple[str, str, str]] = [
    ("AUTORIZACIONES PAGO/GASTOS", "AUTORIZACIONES DE PAGO",
     "the first also holds purchases and refunds, not only payments"),
    ("AUTORIZACIONES", "AUTORIZACIONES DE PAGO", "permits of any kind vs payments"),
    ("CONVENIOS/CONTRATOS", "CONVENIOS", "contracts are not agreements"),
    ("HORAS EXTRAS (175.6)", "HORAS EXTRAS", "a specific regime (art. R.175.6) vs exceptions to the cap"),
    ("COMISIONES/GRUPOS DE TRABAJO", "GRUPO DE TRABAJO", "the first also holds commissions and task assignments"),
    ("MULTAS CGM", "MULTAS", "traffic-management fines are their own series"),
    ("MULTAS PATENTES", "MULTAS", "vehicle-tax fines are their own series"),
    ("LICENCIA CON GOCE DE SUELDO", "LICENCIAS", "a specific kind of leave"),
    ("LICENCIA ANUAL REGLAMENTARIA", "LICENCIAS", "a specific kind of leave"),
    ("LICENCIAS EXTRAORDINARIAS", "LICENCIAS", "a specific kind of leave"),
    ("LICENCIAS INTERINATOS", "LICENCIAS", "leave of an office holder plus the interim appointment"),
    ("AYUDA ECONOMICA - PAGOS", "AYUDA ECONOMICA", "payments of aid to third parties vs aid to staff"),
    ("APOYO ECONOMICO", "AYUDA ECONOMICA", "support to institutions vs aid to staff"),
    ("PERMISOS QUIOSCOS RODANTES", "PERMISOS QUIOSCOS", "different permit regimes"),
    ("RECURSO DE REPOSICION", "RECURSOS", "one kind of appeal vs all appeals"),
    ("AMPLIACIONES", "ADJUDICACIONES", "extension of a contract vs its award"),
]

# Header labels of the page that end up as a value when the real one is empty: not categories.
_NOT_A_VALUE = frozenset({"RESUMEN:", "TEMA:", "RESUMEN", "TEMA"})


def _canonical(value, aliases: dict[str, str]) -> str | None:
    key = norm(value)
    if not key or key in _NOT_A_VALUE:
        return None
    return aliases.get(key, key)


def canonical_departamento(value) -> str | None:
    """Canonical departamento for a raw value (None when there is none)."""
    return _canonical(value, DEPARTAMENTO_ALIASES)


def canonical_tema(value) -> str | None:
    """Canonical tema for a raw value (None when there is none)."""
    return _canonical(value, TEMA_ALIASES)


CANONICAL = {"departamento": canonical_departamento, "tema": canonical_tema}
