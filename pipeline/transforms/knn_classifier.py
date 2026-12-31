"""Kind-of-act labels and the local ways of assigning them without an LLM.

One closed label set (`LABELS`), shared by every approach compared in
docs/classification/report.md:

- `tema_label`       the source's own departamento / tema, normalized and mapped by hand
- `knn_predict`      nearest labelled neighbours among the chunk-0 embeddings
- `combine`          rules, then tema, then neighbours; neighbours confirm or flag
- `zero_shot_texts`  label descriptions in the IMM's own wording, to embed and compare

A label says what the act is ABOUT, not which stage it is at: a "proyecto de decreto" that
asks the Junta to exonerate a tax is an `exoneracion`, and so is the later "promulgación".
`proyecto_decreto` and `promulgacion` are only for decrees with no more specific label.
A resolution that corrects, extends or revokes an earlier one keeps the label of that one.

Only numpy is needed. Vectors are unit length (see transforms/embedder.py), so the dot
product is the cosine similarity.
"""
from __future__ import annotations

import re
import unicodedata
from collections import defaultdict

import numpy as np

VERSION = "cls-v1"
OTROS = "otros"

# label -> description in the vocabulary the IMM uses (docs/catalog/catalog.md).
LABELS: dict[str, str] = {
    "excepcion_urbanistica": (
        "Se autoriza desde el punto de vista urbanístico exceder la altura reglamentaria, "
        "apartamientos normativos, modificación cualificada o simple del Plan de Ordenamiento "
        "Territorial, mayor aprovechamiento, tolerancia, implantación urbana de un edificio."
    ),
    "viabilidad_uso": (
        "Viabilidad de uso. Se autoriza con carácter temporal, precario y revocable la "
        "viabilidad de uso de un establecimiento en un padrón; se aprueba el estudio de "
        "impacto territorial de un establecimiento."
    ),
    "permiso": (
        "Permiso o autorización a un particular: uso de espacio público, puesto de feria, "
        "escaparate, quiosco, venta callejera, permiso de taxi, inicio anticipado de obras; "
        "otorgar, transferir, regularizar, dar de baja o declarar caduco el permiso."
    ),
    "territorio": (
        "Proyecto de modificación de alineaciones, expropiación de un padrón, "
        "designar con un nombre una calle o espacio público, fraccionamiento."
    ),
    "exoneracion": (
        "Exoneración. Se exonera del pago de la contribución inmobiliaria, tributos, tasas, "
        "patente de rodados o del costo de uso de una sala."
    ),
    "deuda_prescripcion": (
        "Se declara la prescripción de adeudos, remisión de deuda, convenio de pago, "
        "facilidades, refinanciación, plazos de pago de tributos."
    ),
    "adjudicacion": (
        "Adjudicación de una licitación pública o abreviada o compra directa a una empresa, "
        "ampliación de la licitación, se adjudica el pedido, se autoriza la compra."
    ),
    "reiteracion_gasto": (
        "Se reitera el gasto observado por el Tribunal de Cuentas a favor de un proveedor."
    ),
    "pago": (
        "Se autoriza o convalida un pago, gasto, transferencia, partida, apoyo o ayuda "
        "económica a favor de una empresa, institución o persona."
    ),
    "multa": (
        "Se aplica una multa en unidades reajustables a una empresa o persona por una "
        "infracción: residuos, ruidos, obras, eventos, violación de clausura."
    ),
    "multas_transito_lote": (
        "Aplicar a los propietarios de los vehículos cuya matrícula se detalla en la planilla "
        "las multas de tránsito o de patente."
    ),
    "clausura": "Se clausura un establecimiento comercial, o se levanta la clausura.",
    "recurso": (
        "Recurso de reposición o apelación, o petición administrativa: se hace lugar o no se "
        "hace lugar al recurso interpuesto contra una resolución."
    ),
    "acceso_informacion": (
        "Se accede o no se accede a la solicitud de acceso a la información pública."
    ),
    "accion_judicial": (
        "Se encomienda promover acciones judiciales, una denuncia penal o ante el juzgado, "
        "obtener una orden de allanamiento."
    ),
    "designacion": (
        "Se designa o se contrata a una persona como funcionario, se prorroga la contratación, "
        "pasantía de estudiantes, presupuestación, resultado de un concurso."
    ),
    "asignacion_tareas": (
        "Se asignan tareas y responsabilidades de un puesto, interinato, designación interina, "
        "encargatura o subrogación de una dirección."
    ),
    "retribucion": (
        "Compensación especial o adicional a un funcionario, horas extras, extensión horaria, "
        "viático, descanso compensatorio."
    ),
    "licencia": (
        "Licencia anual, médica o extraordinaria de un funcionario, misión de servicio, "
        "licencia de un director y designación de su subrogante."
    ),
    "traslado": "Traslado de un funcionario a otra dependencia, pase en comisión.",
    "cese": (
        "Se acepta la renuncia de un funcionario, baja por edad o fallecimiento, renuncia "
        "tácita, cese."
    ),
    "disciplina": (
        "Sumario administrativo, investigación administrativa, sanción o suspensión sin goce "
        "de sueldo a un funcionario, destitución."
    ),
    "convenio": (
        "Se aprueba el texto de un convenio o contrato a suscribirse con una institución, "
        "comodato, arrendamiento, se acepta una donación."
    ),
    "declaracion_interes": (
        "Se declara de interés de esta Intendencia un evento o actividad, auspicio."
    ),
    "concurso_llamado": (
        "Llamado a concurso o convocatoria, se aprueban las bases, lista de prelación, se "
        "homologa el fallo del jurado, premios."
    ),
    "comision_grupo": (
        "Se crea una comisión o grupo de trabajo, se designan sus integrantes, representantes "
        "o miembros de un jurado o tribunal."
    ),
    "reglamentacion": (
        "Se aprueba una reglamentación, reglamento, protocolo o tarifas de alcance general."
    ),
    "proyecto_decreto": (
        "Se remite a consideración de la Junta Departamental un proyecto de decreto "
        "(sin otro asunto más específico)."
    ),
    "promulgacion": (
        "Se promulga un decreto sancionado por la Junta Departamental "
        "(sin otro asunto más específico)."
    ),
    OTROS: "Ninguna de las anteriores.",
}

# Labels people ask counts for (catalog entries 1, 8, 10, 11, 13, 15, 22).
KEY_LABELS = (
    "excepcion_urbanistica", "exoneracion", "adjudicacion", "reiteracion_gasto",
    "recurso", "designacion", "multa",
)


def norm(value: str | None) -> str:
    """Uppercase, no accents, punctuation collapsed: 'Asesoría Jurídica' -> 'ASESORIA JURIDICA'."""
    text = unicodedata.normalize("NFKD", value or "").encode("ascii", "ignore").decode().upper()
    return re.sub(r"\s+", " ", re.sub(r"[^A-Z0-9 /]", " ", text)).strip()


# --- A. the source's own taxonomy ------------------------------------------------------

# Normalized tema -> label. Temas that say nothing about the act map to 'otros'.
TEMA_MAP: dict[str, str] = {
    "LICENCIAS": "licencia", "LICENCIA": "licencia", "LICENCIA ANUAL REGLAMENTARIA": "licencia",
    "LICENCIA CON GOCE DE SUELDO": "licencia", "LICENCIAS EXTRAORDINARIAS": "licencia",
    "LICENCIA EXTRAORDINARIA": "licencia", "LICENCIA INTERINATO": "licencia",
    "LICENCIAS INTERINATOS": "licencia", "MISION DE SERVICIO": "licencia",
    "INTERINATO POR LICENCIA": "licencia",
    "HORAS EXTRAS": "retribucion", "HORAS EXTRAS 175 6": "retribucion",
    "DESCANSOS COMPENSATORIOS": "retribucion", "COMPENSACIONES ADICIONALES": "retribucion",
    "EXTENSIONES HORARIAS": "retribucion", "VIATICOS": "retribucion",
    "PARTIDAS ESPECIALES": "retribucion",
    "PASANTIAS": "designacion", "CONTRATACIONES": "designacion", "DESIGNACIONES": "designacion",
    "PRESUPUESTACIONES": "designacion",
    "ASIGNACION DE TAREAS": "asignacion_tareas", "ENCARGATURA": "asignacion_tareas",
    "RECURSOS": "recurso", "RECURSO DE REPOSICION": "recurso", "NO HACER LUGAR": "recurso",
    "DENUNCIA PENAL": "accion_judicial", "ORDEN DE ALLANAMIENTO": "accion_judicial",
    "ACCIONES JUDICIALES": "accion_judicial",
    "SANCIONES/SUSPENSIONES": "disciplina", "SUMARIOS": "disciplina",
    "INVESTIGACIONES ADMINISTRATIVAS": "disciplina",
    "PASE A UNIDAD DE INSTRUCCION ESPECIALIZADA": "disciplina",
    "ESPACIO PUBLICO": "permiso", "FERIAS": "permiso", "PERMISOS ESCAPARATES": "permiso",
    "PERMISOS QUIOSCOS": "permiso", "PERMISOS QUIOSCOS RODANTES": "permiso",
    "VENTA CALLEJERA": "permiso", "JUEGOS PARQUES": "permiso", "PERMISOS DE TAXI": "permiso",
    "AUTORIZACIONES": "permiso",
    "PAGO": "pago", "PAGOS": "pago", "AUTORIZACIONES PAGO/GASTOS": "pago",
    "AUTORIZACIONES DE PAGO": "pago", "AUTORIZACIONES DE PAGOS": "pago",
    "AUTORIZACION DE PAGO": "pago", "APOYO ECONOMICO": "pago", "AYUDA ECONOMICA": "pago",
    "AYUDA EONCOMICA PAGOS": "pago",
    "CONVENIOS/CONTRATOS": "convenio", "CONVENIOS": "convenio", "CONVENIO": "convenio",
    "CONTRATOS DE COMODATO": "convenio", "DONACION": "convenio",
    "REITERACION DE GASTO": "reiteracion_gasto", "REITERACION DE GASTOS": "reiteracion_gasto",
    "REITERACIONES PAGO/GASTOS": "reiteracion_gasto",
    "LLAMADOS": "concurso_llamado", "APROBAR BASES": "concurso_llamado",
    "HOMOLOGAR": "concurso_llamado", "TRIBUNALES DE CONCURSOS": "concurso_llamado",
    "TRASLADOS": "traslado", "PASES EN COMISION": "traslado",
    "REGLAMENTOS": "reglamentacion",
    "MULTAS": "multa", "MULTAS CGM": "multas_transito_lote",
    "MULTAS PATENTES": "multas_transito_lote",
    "ADJUDICACIONES": "adjudicacion", "AMPLIACIONES": "adjudicacion",
    "PROYECTOS DE DECRETO": "proyecto_decreto", "PROMULGACIONES DE DECRETO": "promulgacion",
    "VIABILIDAD DE USO": "viabilidad_uso",
    "REFINANCIACION": "deuda_prescripcion",
    "PLAZOS CONTRIBUCION INMOBILIARIA": "deuda_prescripcion",
    "RENUNCIAS": "cese", "BAJAS": "cese", "RENUNCIA TACITA POR D 47": "cese",
    "COMISIONES/GRUPOS DE TRABAJO": "comision_grupo", "GRUPO DE TRABAJO": "comision_grupo",
    "ALINEACIONES": "territorio",
    "EXONERACIONES": "exoneracion",
    "ACCESO A LA INFORMACION": "acceso_informacion",
    "DECLARAR DE INTERES": "declaracion_interes",
    "CLAUSURAS": "clausura",
}
# The same tema means different things in different departamentos.
DEPTO_TEMA_MAP: dict[tuple[str, str], str] = {
    ("RECURSOS FINANCIEROS", "AUTORIZACIONES"): "pago",
}
# Temas that name no kind of act at all.
CATCH_ALL_TEMAS = frozenset({
    "VARIOS", "RESUMEN", "FUNCIONARIOS", "MODIFICACION DE RESOLUCION", "DEJAR SIN EFECTO",
    "CORRECCION ERROR FORMAL POR DELEGACION", "",
})


def tema_label(departamento: str | None, tema: str | None) -> str:
    """Label implied by the source's own departamento / tema, 'otros' when it implies none."""
    d, t = norm(departamento), norm(tema)
    return DEPTO_TEMA_MAP.get((d, t)) or TEMA_MAP.get(t, OTROS)


# --- C2. nearest labelled neighbours ---------------------------------------------------

K_NEIGHBOURS = 3
TAU = 0.05          # a neighbour 0.05 less similar than the nearest one votes with weight 1/e
MIN_SCORE = 0.67    # kNN alone names a label only with two thirds of the vote ...
MIN_SIM = 0.80      # ... and a nearest seed at least this similar


def knn_votes(
    vectors: np.ndarray, seed_vectors: np.ndarray, seed_labels: list[str],
    k: int = K_NEIGHBOURS, tau: float = TAU, exclude_self: bool = False,
) -> list[tuple[dict[str, float], float]]:
    """For each row of `vectors`: ({label: share of the vote}, cosine to the nearest seed).

    The k most similar seeds vote with weight exp((sim - sim_nearest) / tau), so a clearly
    nearest seed decides and near-ties are settled by the others. Labels are ordered by
    share, largest first. No seeds (or no rows) gives ({}, 0.0) per row.
    `exclude_self` skips a seed identical to the row (leave-one-out scoring).
    """
    vectors = np.asarray(vectors, dtype=np.float32)
    if vectors.ndim == 1:
        vectors = vectors.reshape(1, -1)
    if len(seed_labels) == 0 or len(vectors) == 0:
        return [({}, 0.0)] * len(vectors)
    sims = vectors @ np.asarray(seed_vectors, dtype=np.float32).T
    take = min(k + (1 if exclude_self else 0), sims.shape[1])
    out: list[tuple[dict[str, float], float]] = []
    for row in sims:
        order = [int(j) for j in np.argsort(-row)[:take]]
        if exclude_self:
            order = [j for j in order if row[j] < 0.99999][:k]
        if not order:
            out.append(({}, 0.0))
            continue
        top = float(row[order[0]])
        votes: dict[str, float] = defaultdict(float)
        for j in order:
            votes[seed_labels[j]] += float(np.exp((float(row[j]) - top) / tau))
        total = sum(votes.values())
        shares = {name: round(v / total, 4) for name, v in sorted(votes.items(), key=lambda kv: -kv[1])}
        out.append((shares, round(top, 4)))
    return out


def knn_predict(
    vectors: np.ndarray, seed_vectors: np.ndarray, seed_labels: list[str],
    k: int = K_NEIGHBOURS, tau: float = TAU, exclude_self: bool = False,
) -> list[tuple[str, float, float]]:
    """(label, share of the vote, cosine to the nearest seed) per row; 'otros' without seeds."""
    out = []
    for shares, top in knn_votes(vectors, seed_vectors, seed_labels, k, tau, exclude_self):
        if not shares:
            out.append((OTROS, 0.0, 0.0))
        else:
            label = next(iter(shares))
            out.append((label, shares[label], top))
    return out


# --- combined local label ----------------------------------------------------------------

# actos.tipo_acto (rule-based, `reso facts`) -> this label set, where the names differ.
ACTOS_MAP: dict[str, str] = {
    "contratacion": "designacion",
    "horas_extras": "retribucion", "compensacion": "retribucion", "extension_horaria": "retribucion",
    "renuncia_baja": "cese",
    "permiso_comercial": "permiso", "espacio_publico": "permiso", "permiso_transporte": "permiso",
    "urbanismo_otros": "permiso",      # mostly "inicio anticipado de obras"; also EIT and alineaciones
    "llamado_concurso": "concurso_llamado",
    "sumario": "disciplina",
    "prescripcion": "deuda_prescripcion",
    "nomenclatura": "territorio", "expropiacion": "territorio",
    "personal_otros": OTROS, "datos_personales": OTROS,
}


def rules_label(tipo_acto: str | None) -> str:
    """Map a rule-based tipo_acto to the label set ('otros' when it has no counterpart)."""
    if not tipo_acto:
        return OTROS
    mapped = ACTOS_MAP.get(tipo_acto, tipo_acto)
    return mapped if mapped in LABELS else OTROS


def combine(
    rules: str | None, tema: str, shares: dict[str, float], top: float,
) -> tuple[str, str, float]:
    """One label from the three local signals: (label, method, score).

    Rules first, then the source's tema, then the neighbours. The neighbours never overrule
    the other two (measured: when they disagree with the rules they are right 11% of the
    time); they confirm. method:
      'rules+knn' / 'tema+knn'  the neighbours' top label is the same  -> high confidence
      'rules' / 'tema'          the neighbours say something else      -> worth a review
      'knn'                     only the neighbours name a label, with a clear vote
      'none'                    nobody names a label -> 'otros'
    score is the neighbours' share of the vote for the chosen label (0 when they give none).
    """
    knn_label = next(iter(shares), OTROS)
    if rules and rules != OTROS:
        base, source = rules, "rules"
    elif tema != OTROS:
        base, source = tema, "tema"
    else:
        if knn_label != OTROS and shares[knn_label] >= MIN_SCORE and top >= MIN_SIM:
            return knn_label, "knn", shares[knn_label]
        return OTROS, "none", 0.0
    if knn_label == base:
        return base, source + "+knn", shares[base]
    return base, source, shares.get(base, 0.0)


CONFIRMED_METHODS = ("gold", "rules+knn", "tema+knn")


def centroid_predict(
    vectors: np.ndarray, seed_vectors: np.ndarray, seed_labels: list[str],
) -> list[tuple[str, float]]:
    """Nearest label centroid (mean of that label's seeds, renormalized)."""
    names = sorted(set(seed_labels))
    seed_vectors = np.asarray(seed_vectors, dtype=np.float32)
    cents = []
    for name in names:
        mean = seed_vectors[[i for i, lab in enumerate(seed_labels) if lab == name]].mean(axis=0)
        cents.append(mean / (np.linalg.norm(mean) or 1.0))
    sims = np.asarray(vectors, dtype=np.float32) @ np.stack(cents).T
    best = sims.argmax(axis=1)
    return [(names[j], round(float(sims[i, j]), 4)) for i, j in enumerate(best)]


# --- C3. zero-shot ---------------------------------------------------------------------

def zero_shot_texts() -> tuple[list[str], list[str]]:
    """(labels, texts to embed). 'otros' has no description worth embedding."""
    names = [name for name in LABELS if name != OTROS]
    return names, [LABELS[name].lower() for name in names]
