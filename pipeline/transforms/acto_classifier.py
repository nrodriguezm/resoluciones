"""Rule-based classification of what a resolution does (extractor 'facts-v11').

Input: numero, tema, resumen, texto, expediente. Output: one `Acto` (and an `Urbanismo` for the
building-parameter cases). No model, no database: regex over the official one-line summary first
(it starts with the kind of act), the tema only as a fallback, and the body for what the summary
does not carry: heights, the amount and beneficiary in numeral 1 of the RESUELVE, the resolution a
promulgation comes from, and the matter of a decree stage whose summary only says "se promulga el
Decreto N" or "anuencia para ..." (the VISTO and the operative part are read then, never the
RESULTANDO, where the offices' reports discuss what is NOT being authorised).

Vocabulary and traps come from docs/catalog/catalog.md. Two rules matter most for counting:
negative outcomes are tested before positive ones ('NO SE HACE LUGAR' contains 'SE HACE LUGAR'),
and `caso_clave` is the expediente, which a proyecto de decreto and its promulgation share, so one
real-world case can be counted once.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from pipeline.transforms import entity_extractor as ee
from pipeline.transforms.entity_extractor import (
    norm_expediente, norm_monto, norm_padron, norm_resolucion, norm_text,
)

EXTRACTOR = "facts-v11"

TIPOS_ACTO = (
    "multas_transito_lote", "multa", "clausura", "acceso_informacion", "datos_personales", "recurso",
    "reiteracion_gasto", "pago", "adjudicacion", "convenio", "exoneracion", "prescripcion",
    "excepcion_urbanistica", "viabilidad_uso", "urbanismo_otros", "expropiacion", "nomenclatura",
    "permiso_transporte", "permiso_comercial", "espacio_publico", "declaracion_interes",
    "designacion", "asignacion_tareas", "contratacion", "compensacion", "horas_extras",
    "extension_horaria", "licencia", "traslado", "renuncia_baja", "personal_otros", "sumario",
    "accion_judicial", "llamado_concurso", "reglamentacion", "proyecto_decreto", "promulgacion",
    "otros",
)
ETAPAS = ("proyecto_decreto", "promulgacion", "directa", "delegada")
RESULTADOS = (
    "no_hace_lugar", "no_accede", "deniega", "parcial", "hace_lugar", "accede", "revoca",
    "deja_sin_efecto", "prorroga", "modifica", "sanciona", "autoriza", "remite_junta", "otros",
)
# What the act does with the right it is about (a permit, an award, an exemption), for the kinds of act that grant one. None for
# the others. 'reemplaza': annuls or amends an earlier act and grants in the same one. 'solicita': only asks the Junta.
EFECTOS = ("otorga", "reemplaza", "deja_sin_efecto", "modifica", "prorroga", "no_otorga", "solicita")
_CON_EFECTO = {"permiso_transporte", "permiso_comercial", "espacio_publico", "viabilidad_uso", "adjudicacion", "pago", "convenio",
               "exoneracion", "excepcion_urbanistica", "urbanismo_otros", "declaracion_interes"}
_EFECTO_POR_RESULTADO = {
    "autoriza": "otorga", "accede": "otorga", "hace_lugar": "otorga", "parcial": "otorga", "deja_sin_efecto": "deja_sin_efecto",
    "revoca": "deja_sin_efecto", "modifica": "modifica", "prorroga": "prorroga", "deniega": "no_otorga", "no_accede": "no_otorga",
    "no_hace_lugar": "no_otorga", "remite_junta": "solicita",
}

# Offices that issue delegated resolutions (last block of the numero). Names as listed by the source.
ORGANOS = {
    "INTENDENTE": "Intendente de Montevideo",
    "1000": "Secretaría General",
    "1200": "Prosecretaría General",
    "1500": "Movilidad (Dirección General)",
    "2000": "Recursos Financieros",
    "2500": "Desarrollo Económico",
    "4000": "Desarrollo Urbano",
    "4700": "División Tránsito",
    "5000": "Gestión Humana y Recursos Materiales",
    "5100": "Administración de Personal",
    "5110": "Administración de Recursos Humanos",
    "5400": "Asesoría Jurídica",
    "5500": "Desarrollo Social",
    "6000": "Planificación",
    "6300": "Desarrollo Ambiental",
    "8000": "Cultura",
}


@dataclass
class Urbanismo:
    tipo_modificacion: str = "otros"
    altura_reglamentaria_m: float | None = None
    altura_propuesta_m: float | None = None
    niveles: int | None = None
    supera_altura: bool = False
    padrones: str | None = None
    precio_compensatorio: float | None = None
    exoneracion_pct: float | None = None
    a_pagar_pct: float | None = None
    a_pagar_ui: float | None = None
    precio_compensatorio_2: float | None = None     # the second appraisal (retorno de valorización) and its percentage
    a_pagar_pct_2: float | None = None
    notes: str | None = None
    regimen_altura: str | None = None     # 'apartamiento' | 'decreto_37912', only when supera_altura
    cooperativa: str | None = None        # the housing cooperative the case is for, as the act names it


@dataclass
class Expropiacion:
    tramite: str = "otros"              # TRAMITES_EXPROPIACION
    padrones: str | None = None         # ',' joined, without dots
    destino: str | None = None


@dataclass
class Acto:
    organo_emisor: str
    tipo_acto: str
    subtipo: str | None
    etapa: str
    resultado: str
    decreto_numero: str | None = None
    resolucion_origen: str | None = None
    monto: float | None = None
    moneda: str | None = None
    beneficiario_nombre: str | None = None
    beneficiario_key: tuple[str, str] | None = None     # (entity tipo, valor_norm), resolved to an id by the job
    beneficiario_rut: str | None = None
    licitacion: str | None = None
    n_personas: int | None = None
    caso_clave: str = ""
    confianza: str = "baja"
    reglas: list[str] = field(default_factory=list)
    urbanismo: Urbanismo | None = None
    expropiacion: Expropiacion | None = None
    accion: str | None = None           # what is done to the closure / the transport permit (ACCIONES)
    motivo: str | None = None           # why: closure reason, fine motive, grounds of an observed expense (joined)
    motivos: list[str] = field(default_factory=list)    # reiteracion_gasto: one code per ground (MOTIVOS_GASTO)
    n_multas: int | None = None         # multa: how many fines it applies or asks the Junta for, `monto` is their sum; None = none, or not stated
    efecto: str | None = None           # EFECTOS
    conjunta: bool | None = None          # reiteration: one expense of several companies
    reparto: list[tuple[str, str, float, str]] = field(default_factory=list)   # award to several suppliers: (number, text before it, amount, currency)
    reaplica: bool | None = None        # multa: it annuls or amends a fine and applies one in the same act
    tema_pedido: str | None = None      # acceso_informacion: what is asked for (TEMAS_PEDIDO), by keywords
    decreto_discrepancia: str | None = None     # promulgacion: the numbers that its parts give, when they are not the same


# --------------------------------------------------------------------------- helpers

def organo_emisor(numero: str | None) -> str:
    parts = re.sub(r"\s", "", numero or "").split("/")
    return parts[2] if len(parts) == 3 and parts[2].isdigit() else "INTENDENTE"


_LABEL_RE = re.compile(r"^(?P<label>[A-Z][A-Z /]{1,44}?)\s*[-:.;]+\s*(?=\S)")
# 'TRASLADO/ ASIGNACION DE FUNCIONES/ EXTENSION HORARIA - SE ...': several labels joined with '/'.
_LABEL_COMPOUND_RE = re.compile(
    r"^(?P<label>[A-Z][A-Z ]{2,30}?(?:\s*/\s*[A-Z][A-Z ]{2,30}?){1,3})\s*[-:.;]+\s*(?=\S)"
)
_NUM = r"(?:N(?:RO|UM|\.?[°ºO])?S?\.?\s*)?"
_RES_CITE_RE = re.compile(
    r"\bRES(?:OLUCION(?:ES)?|\.)\s*" + _NUM + r"(?P<n>\d{1,5}/\d{2,4}(?:/\d{3,4})?)(?![/\d])"
)
_DECRETO_RE = re.compile(r"\bDECRETO\s*" + _NUM + r"(?P<n>\d{2}\.?\d{3})(?!\d)")
_ORIGEN_PROMULGACION_RE = re.compile(
    r"(?i)conformidad\s+con\s+la\s+Resoluci[oó]n\s*(?:N\S{0,3}\s*)?(?P<n>\d{1,5}/\d{2,4}(?:/\d{3,4})?)"
)
_MODIFY_START_RE = re.compile(
    r"^(?:\(?I\)\s*)?(?:SE )?(?:MODIFICA|AMPLIA|DEJA|RECTIFICA|REVOCA)(?:R|N)?\b"
)
_LABEL_NOT_START_RE = re.compile(r"(?:SE|NO|AL?|DE|EL|LA|LOS|LAS|POR|QUE|CON)\b")
_LABEL_NOT_END_RE = re.compile(r"\b(?:SR|SRA|DR|DRA|ART|AV|NO|RES|ING|ARQ)$")


def split_label(summary: str) -> tuple[str, str]:
    """('EXONERACION', 'SE DECLARA ...') for 'EXONERACION: SE DECLARA ...'; label '' when there is none."""
    m = _LABEL_RE.match(summary) or _LABEL_COMPOUND_RE.match(summary)
    if not m:
        return "", summary
    label = m.group("label").strip()
    if _LABEL_NOT_START_RE.match(label) or _LABEL_NOT_END_RE.search(label):
        return "", summary
    return label, summary[m.end():]


_DISPOSITIVO_END_RE = re.compile(
    r"(?:^|[\s.\-])(?:2\s*[º°o]?\s*\.\s*-|2\s*[º°o]\s*[.)]|ART[IÍ]CULO\s+2\s*[º°o]?\b)"
)


def dispositivo(texto: str | None) -> str:
    """Numeral 1 of the RESUELVE part: where the body states the act, its amount and its beneficiary."""
    text = texto or ""
    at = text.rfind("RESUELVE")
    if at == -1:
        return ""
    part = text[at + 8: at + 8 + 4000]
    end = _DISPOSITIVO_END_RE.search(part)
    return part[: end.start()] if end else part[:1500]


_OPERATIVA_END_RE = re.compile(r"(?i)\bcomun[ií]quese\b|\bpase\s+(?:a|al|por)\b")
_VISTO_END_RE = re.compile(r"\b(?:RESULTANDO|CONSIDERANDO|RESUELVE)\b")


def operativa(texto: str | None) -> str:
    """The whole operative part: every numeral of the RESUELVE up to the closing 'Comuníquese'."""
    text = texto or ""
    at = text.rfind("RESUELVE")
    if at == -1:
        return ""
    part = text[at + 8: at + 8 + 12000]
    end = _OPERATIVA_END_RE.search(part)
    return part[: end.start()] if end else part


def visto(texto: str | None) -> str:
    """The VISTO paragraph: the document's own statement of the matter, before any report."""
    text = (texto or "")[:6000]
    end = _VISTO_END_RE.search(text)
    return text[: end.start()] if end else text[:1500]


# --------------------------------------------------------------------------- stage

_PROMULGA_RE = re.compile(
    r"\bSE PROMULGAN?\b|^PROMULGA\b|\bPROMU?GLA\b|\bPROMULGAR (?:EL|LOS) DECRETO|FICTAMENTE PROMULGAD|^PROMULGACION\b"
)
_PROYECTO_RE = re.compile(
    r"PROYECTO DE DECRETO|\bANUENCIA\b.{0,40}\bJUNTA\b|\bSOLICIT\w+ ANUENCIA|REMIT\w+ A (?:CONSIDERACION DE )?LA JUNTA"
    r"|\bSOLICITA\w* A LA JUNTA\b.{0,40}\bANUENCIA\b"
)
# The same two requests as the RESUELVE orders them, in any numeral ('1º.- Dejar sin efecto la Resolución X. 2º.- Remitir a
# consideración de la Junta Departamental de Montevideo el siguiente: PROYECTO DE DECRETO'). Many summaries state only the
# matter ('se aplica una multa de ...'). Infinitive only: 'por la cual se remitió / se solicitó' quotes another act.
_PROYECTO_OPERATIVA_RE = re.compile(
    r"\b(?:REMITIR|ELEVAR) (?:NUEVAMENTE )?(?:A (?:LA )?CONSIDERACION DE |A )?LA JUNTA DEPARTAMENTAL\b.{0,60}?\bPROYECTO DE DECRETO\b"
    r"|\bSOLICITAR A LA JUNTA DEPARTAMENTAL (?:DE MONTEVIDEO )?,? ?(?:LA |SU )?(?:CORRESPONDIENTE )?ANUENCIA\b"
)


def _etapa(summary: str, tema: str, organo: str, operativa_norm: str = "") -> str:
    if not _MODIFY_START_RE.match(split_label(summary)[1]) or summary.startswith("PROMULGACION"):
        if _PROMULGA_RE.search(summary):
            return "promulgacion"
        if _PROYECTO_RE.search(summary) or summary.startswith("PROYECTO"):
            return "proyecto_decreto"
        if tema.startswith("PROMULGACION"):
            return "promulgacion"
        if tema.startswith("PROYECTOS DE DECRETO") or tema == "PROYECTO DE DECRETO":
            return "proyecto_decreto"
    if organo == "INTENDENTE":
        for m in _PROYECTO_OPERATIVA_RE.finditer(operativa_norm):
            # 'por la cual se dispuso remitir a la Junta ...' quotes what another act ordered
            if not re.search(r"\bPOR (?:LA|EL) (?:CUAL|QUE) [^;]*$", operativa_norm[max(0, m.start() - 90):m.start()]):
                return "proyecto_decreto"
    return "delegada" if organo != "INTENDENTE" else "directa"


# --------------------------------------------------------------------------- tipo_acto

# (name, tipo, subtipo, regex over the label that opens the summary)
_LABEL_RULES = [(n, t, s, re.compile(p)) for n, t, s, p in [
    ("COMPENSACION", "compensacion", None, r"^COMPENSACION"),
    ("TAREAS", "asignacion_tareas", None, r"^ASIGNACION(?:ES)?\b|^TAREAS Y RESP"),
    ("CONTRATACION", "contratacion", None, r"^CONTRATACION(?:ES)?$"),
    ("PASANTIA", "contratacion", "pasantia", r"^PASANTIAS?$"),
    ("VOLUNTARIADO", "contratacion", "voluntariado", r"^VOLUNTARIADO"),
    ("PRESUPUESTACION", "contratacion", "presupuestacion", r"^PRESUPUESTACION"),
    ("DESIGNACION", "designacion", None, r"^DESIGNACION(?:ES)?\b"),
    ("MISION", "designacion", "mision_servicio", r"^MISION(?:ES)? DE SERVICIO"),
    ("COMISION", "designacion", "comision", r"^(?:INTEGRACION DE )?COMISION|^GRUPO DE TRABAJO"),
    ("EXTENSION HORARIA", "extension_horaria", None, r"^EXTENSION(?:ES)? HORARIAS?$"),
    ("HORAS EXTRAS", "horas_extras", None, r"^HORAS EXTRAS"),
    ("LICENCIA", "licencia", None, r"^LICENCIAS?\b"),
    ("TRASLADO", "traslado", None, r"^TRASLADOS?\b|^CONFIRMACION DE TRASLADO"),
    ("PASE EN COMISION", "traslado", "pase_comision", r"^PASES? EN COMISION"),
    ("SUMARIO", "sumario", None, r"^SUMARIOS?$|^SANCION(?:ES)?$|^PROCEDIMIENTO DISCIPLINARIO"),
    ("CONVENIO", "convenio", None, r"^CONVENIOS?$|^CONTRATOS?$|^COMODATO|^MUTUO DISENSO|^DONACION"),
    ("EXONERACION", "exoneracion", None, r"^EXONERACION(?:ES)?$"),
    ("ADJUDICACION", "adjudicacion", None, r"^ADJUDICACION(?:ES)?$|^COMPRAS?$"),
    ("AMPLIACION", "adjudicacion", "ampliacion", r"^AMPI?L?IACION(?:ES)?$"),
    ("MULTA", "multa", None, r"^MULTAS?$"),
    ("RECURSO", "recurso", None, r"^RECURSOS?$|^REURSOS?$|^PETICION(?: ADMINISTRATIVA)?$"),
    ("REITERACION", "reiteracion_gasto", None, r"^RE?I?TERA(?:CION|R)"),
    ("PAGO", "pago", None, r"^PAGOS?\b|^AUTORIZACION (?:DE|SE) (?:PAGO|GASTO)|^CONVALIDACION$|^TRANSFERENCIA|^DEVOLUCION"),
    ("AYUDA ECONOMICA", "pago", "ayuda_economica", r"^AYUDA ECONOMICA"),
    ("VIABILIDAD", "viabilidad_uso", None, r"^VIABILIDAD(?:ES)? DE USOS?"),
    ("IMPLANTACION", "excepcion_urbanistica", "implantacion", r"^IMPLANTACION"),
    ("INTERES", "declaracion_interes", None, r"^INTERES$|^DECLARACION DE INTERES"),
    ("PRESCRIPCION", "prescripcion", None, r"^PRESCRIPCION"),
    ("OBRAS", "urbanismo_otros", "obras", r"^OBRAS?$|^IAO$|^DEMOLICION|^SERVIDUMBRE|^ESTUDIO DE IMPACTO"),
    ("LLAMADO", "llamado_concurso", None, r"^LLAMADOS?$|^BASES$|^LISTAS? DE PRELACION|^TRIBUNAL(?:ES)? DE CONCURSO"),
    ("REGLAMENTACION", "reglamentacion", None, r"^REGLAMENT|^TARIFAS?$|^NORMATIVA$|^PROTOCOLOS?$"),
    ("REVOCACION STX", "permiso_transporte", "taxi", r"\bSTX\b|\bSRE\b|^PERMISOS? DE (?:TAXI|REMIS)"),
]]

# (name, tipo, subtipo, regex over the whole normalized summary). First match wins.
_SUMMARY_RULES = [(n, t, s, re.compile(p)) for n, t, s, p in [
    ("planilla", "multas_transito_lote", None, r"CUYA MATRICULA SE DETALLA|MATRICULAS? SE DETALLAN? EN LA SIGUIENTE PLANILLA"),
    ("datos personales", "datos_personales", None, r"(?:SUPRIMIR|DISOCIAR) (?:LOS DATOS|LA RESOLUCION|EL NOMBRE)|DATOS PERSONALES CONTENIDOS"),
    # the request itself, not the office ('Unidad de Acceso a la Información') or a protocol about requests
    ("acceso informacion", "acceso_informacion", None,
     r"(?:ACCESO A+ LA |SOLICITUD DE )INFORMACION (?:PUBLICA )?TRAMITADA|SOLICITUD(?:ES)? DE ACCESO A+ LA INFORMACION"
     r"|\bSE DECLARA RESERVADA LA INFORMACION"),
    ("recurso", "recurso", None,
     r"\bRECURSOS? (?:DE (?:REPOSICION|APELACION|REVOCACION|ANULACION)|JERARQUICOS?|INTERPUESTOS?|PRESENTADOS?|ADMINISTRATIVOS?)"
     r"|\bPETICION(?:ES)? ADMINISTRATIVAS?|\bPETICION (?:DEDUCIDA|PROMOVIDA|FORMULADA|PRESENTADA)|EFECTO SUSPENSIVO DEL RECURSO"),
    ("reitera gasto", "reiteracion_gasto", None, r"\bREITERA\w* (?:LA TOTALIDAD DEL |EL |LOS |UN |LA TOTALIDAD DE LOS )?(?:GASTO|PAGO)"),
    ("denuncia", "accion_judicial", None, r"\bDENUNCIA (?:PENAL|ANTE)|ESPIROMETRIA|ORDEN DE ALLANAMIENTO|ACCIONES? JUDICIAL"),
    ("disciplina", "sumario", None,
     r"\bSUMARIO|INVESTIGACION ADMINISTRATIVA|\bSE SANCIONA A|SUSPENSION,? SIN GOCE|UNIDAD DE INSTRUCCION ESPECIALIZADA|\bDESTITU"
     r"|PROCEDIMIENTO DISCIPLINARIO"),
    # not 'la clausura de las actuaciones', the end of a disciplinary file
    ("clausura", "clausura", None, r"\bSE CLAUSURA\b|\bCLAUSURAR\b|\bDISPONER? LA CLAUSURA (?:PREVENTIVA|DEFINITIVA|DEL? (?:LA )?(?:ESTABLECIMIENTO|LOCAL|COMERCIO))"
     r"|LEVANTA\w* (?:\w+MENTE,? )?(?:DE )?(?:LA )?CLAUSURA"),
    ("multa", "multa", None, r"\b(?:APLICA\w*|IMPONE\w*) (?:UNA? |LAS? )?MULTAS?\b|\bAPLICACION DE UNA MULTA\b|\bMULTAS? DE (?:UR\b|U\.R|\d|\$)"),
    ("viabilidad", "viabilidad_uso", None, r"VIABILIDAD(?:ES)? DE USOS?"),
    ("urbanistica", "excepcion_urbanistica", None,
     r"PUNTO DE VISTA URBAN|MODIFICACION (?:CUALIFICADA|SIMPLE) DEL PLAN|APARTAMIENTOS? NORMATIVOS?"
     r"|ALTURA (?:MAXIMA )?REGLAMENTARIA|MAYOR APROVECHAMIENTO|PRECIO COMPENS\w+"
     # 'Gerencia de Permisos de Implantación y Construcción' is an office, 'permisos de implantación' a procedure
     r"|(?<!PERMISOS DE )(?<!PERMISO DE )\bIMPLANTA(?:CION|R)\b"
     r"|CARACTER DE TOLERANCIA|COMO TOLERANCIA|\bRETIROS? (?:FRONTAL|LATERAL|POSTERIOR)|FACTOR DE OCUPACION"
     r"|\bFOS\b|\bFIS\b|FACTOR DE IMPERMEABILIZACION|EXCEPCION(?:ES)? A LA NORMATIVA|\bGALIBO|SOBRE (?:LA )?ALTURA MAXIMA"),
    ("expropiacion", "expropiacion", None, r"\bEXPROPIA"),
    # naming of streets and public spaces; 'la nueva nomenclatura del puesto' is a job title
    ("nomenclatura", "nomenclatura", None,
     # not a stall 'con el nombre de fantasía' nor the name of an event
     r"DESIGNA\w* CON (?:EL NOMBRE|LOS NOMBRES)|\bNOMENCLATURA (?:URBANA|DE (?:LAS? )?(?:CALLES?|VIAS?|ESPACIOS?))"
     r"|COMISION (?:ESPECIAL )?DE NOMENCLATURA|^(?!.*\bLLAMADAS\b.*\bCON EL NOMBRE).*\bCON EL NOMBRE DE\b(?! FANTASIA)"),
    ("taxi", "permiso_transporte", "taxi",
     r"PERMISO\w* (?:DE |PARA )?(?:LA PRESTACION|TAXI|REMIS)|\bSTX\b|\bSRE \d{3,4}\b"),
    ("exoneracion", "exoneracion", None, r"\bEXONERA(?!\w* DE RESPONSABILIDAD)"),
    ("prescripcion", "prescripcion", None, r"\bPRESCRIPCION"),
    ("adjudicacion", "adjudicacion", None,
     r"\bSE ADJUDICA\b|^ADJUDICAR (?!VIVIENDA)|\bAMPLIA\w* EN UN [\d,. ]+%|\bAUTORIZAR LA COMPRA\b|\bPEDIDO SAP\b"
     r"|SIN EFECTO (?:EL LLAMADO A )?LA LICITACION"),
    ("interes", "declaracion_interes", None, r"DECLARA\w* DE INTERES|\bDE INTERES DE ESTA INTENDENCIA|BIEN DE INTERES"),
    ("compensacion", "compensacion", None,
     r"\bCOMPENSACION(?:ES)? (?:ESPECIAL|ADICIONAL|MENSUAL|POR)|QUEBRANTO DE CAJA|DIFERENCIA DE ATRIL"),
    ("traslado funcionario", "traslado", None, r"^SE TRASLADA\b.{0,60}\bFUNCIONARI"),
    ("horas extras", "horas_extras", None, r"\bHORAS? (?:DOBLES )?EXTRAS?"),
    ("extension horaria", "extension_horaria", None, r"\bEXTENSION (?:HORARIA|A \d|DE \d)|REGIMEN DE EXTENSION"),
    ("tareas", "asignacion_tareas", None, r"TAREAS Y RESPONSABILIDADES|ASIGNACION(?:ES)? DE (?:TAREAS|FUNCIONES)"),
    ("licencia", "licencia", None, r"\bLICENCIAS? (?!DE CONDUCIR)"),
    ("pasantia", "contratacion", "pasantia", r"\bPASANTIAS?\b"),
    ("contratacion", "contratacion", None,
     r"\bSE CONTRATAR? A\b|\bCONTRATACION DE (?:LA|EL|LOS|LAS) (?:FUNCIONARI|CIUDADAN)|VOLUNTARIADO SOCIAL|\bSE PRESUPUESTA\b"),
    ("encargatura", "designacion", "interinato",
     r"ENCARGATURA|\bSE ENCARGA\b|SUBROGANTE|INTERINAMENTE|\bINTERINATO|\bA CARGO INTERINAMENTE"),
    ("comision", "designacion", "comision", r"GRUPO DE TRABAJO|INTEGRA\w* (?:DE )?LA COMISION|EQUIPO DE SEGUIMIENTO"),
    ("designacion", "designacion", None, r"\bSE DESIGNAN?\b|\bDESIGNAR\b|MISION DE SERVICIO"),
    ("traslado", "traslado", None, r"\bTRASLAD\w+ (?:DEL?|A|AL) (?:LA |LOS |LAS )?(?:FUNCIONARI|SR)|PASES? EN COMISION|\bSE TRASLADA\b"),
    ("renuncia", "renuncia_baja", None, r"\bRENUNCIA|\bDA DE BAJA POR|\bCESE\b"),
    ("regimen laboral", "personal_otros", None, r"TAREAS ALIVIADAS|LIMITACION DE TAREAS|DESCANSOS? COMPENSATORIOS?|\bSEXTO DIA\b|ACUMULACION DE (?:TAREAS|CARGOS|SUELDOS)"),
    ("convenio", "convenio", None,
     r"\bCONVENIO|\bCONTRATO DE (?:COMODATO|DONACION|CONCESION|ARRENDAMIENTO|CESION)|DONACION MODAL|\bCOMODATO"
     r"|CONCESION DE USO|\bCESION(?:ES)? DE CREDITOS?\b|MUTUO DISENSO|ACUERDO DE COOPERACION|ACEPTA\w* LA DONACION"),
    ("pago", "pago", None,
     r"\bPAGOS?\b|\bTRANSFERENCIAS?\b|APOYO ECONOMICO|PARTIDAS? ESPECIAL|AYUDA ECONOMI|\bDEVOLUCION\b"
     r"|(?:AUTORIZA\w*|CONVALIDA\w*) EL GASTO|\bVIATICO|\bSUBSIDIO|CREDITO PRESUPUESTAL"),
    ("permiso comercial", "permiso_comercial", None,
     r"PERMISOS? (?:PERSONAL )?(?:DE )?(?:HABILITACION|EXPLOTACION|COMERCIALIZACION)|\bPUESTOS? DE VENTA|\bFERIAS?\b"
     r"|ESCAPARATE|\bQUIOSCO|VENTA CALLEJERA|\bPERMISARI"),
    ("espacio publico", "espacio_publico", None, r"USO DE(?:L| LOS)? ESPACIOS? PUBLICOS?|OCUPACION DEL ESPACIO PUBLICO"),
    ("llamado", "llamado_concurso", None,
     r"\bLLAMADO\b|BASES QUE REGIRAN|LISTAS? DE PRELACION|FALLO DEL (?:JURADO|EQUIPO)|\bGANADORES\b"
     # the carnival's 'Concurso Oficial de Agrupaciones' dates the permits for its stages: no call for anything
     r"|\bCONCURSO\b(?! OFICIAL\b)"),
    ("reglamento", "reglamentacion", None, r"\bREGLAMENT|\bTARIFAS\b"),
    ("obras", "urbanismo_otros", None,
     r"INICIO ANTICIPADO DE (?:LAS )?OBRAS|ESTUDIO DE IMPACTO TERRITORIAL|\bDEMOLICION|\bALINEACION|\bSERVIDUMBRE"
     r"|\bDESAFECTA|FRACCIONAMIENTO|PERMISO DE CONSTRUCCION"),
]]

# Fallback when the summary only says "Se modifica la Resolución Nº ...": the tema names the matter.
_TEMA_RULES = [(t, s, re.compile(p)) for t, s, p in [
    ("multas_transito_lote", None, r"^MULTAS (?:CGM|PATENTES)"),
    ("acceso_informacion", None, r"^ACCESO A LA INFORMACION"),
    ("multa", None, r"^MULTAS?$"),
    ("clausura", None, r"^CLAUSURAS?$"),
    ("recurso", None, r"^RECURSOS?$|^RECURSO DE "),
    ("reiteracion_gasto", None, r"^REITERACI"),
    ("exoneracion", None, r"^EXONERACI"),
    ("adjudicacion", None, r"^ADJUDICA(?:CI|R$)|^AMPLIACIONES$"),
    ("pago", "ayuda_economica", r"^AYUDA E"),
    ("pago", "viatico", r"^VIATICOS?$"),
    ("pago", None, r"\bPAGOS?\b|^PARTIDAS ESPECIALES|^APOYO ECONOMICO"),
    ("convenio", None, r"^CONVENIO|^CONTRATOS DE COMODATO|^CESION(?:ES)? DE CREDITOS?|^DONACION"),
    ("viabilidad_uso", None, r"^VIABILIDAD"),
    ("sumario", None, r"^SUMARIOS?$|^INVESTIGACIONES ADMINISTRATIVAS|^SANCIONES"),
    ("accion_judicial", None, r"^DENUNCIA PENAL|^ORDEN DE ALLANAMIENTO"),
    ("contratacion", None, r"^CONTRATACIONES$|^PRESUPUESTACIONES$"),
    ("contratacion", "pasantia", r"^PASANTIAS$"),
    ("designacion", None, r"^DESIGNACIONES$|^ENCARGATURA|^INTERINATO|^COMISIONES/GRUPOS|^GRUPO DE TRABAJO"),
    ("asignacion_tareas", None, r"^ASIGNACION DE TAREAS"),
    ("compensacion", None, r"^COMPENSACIONES"),
    ("horas_extras", None, r"^HORAS EXTRAS"),
    ("extension_horaria", None, r"^EXTENSIONES HORARIAS"),
    ("licencia", None, r"^LICENCIA"),
    ("traslado", None, r"^TRASLADOS$"),
    ("traslado", "pase_comision", r"^PASES EN COMISION"),
    ("renuncia_baja", None, r"^RENUNCIA|^BAJAS$"),
    ("personal_otros", None, r"^TAREAS ALIVIADAS|^DESCANSOS COMPENSATORIOS"),
    ("permiso_transporte", "taxi", r"^PERMISOS DE TAXI"),
    ("permiso_comercial", None, r"^FERIAS$|^PERMISOS (?:ESCAPARATES|QUIOSCOS)|^VENTA CALLEJERA|^JUEGOS PARQUES"),
    ("espacio_publico", None, r"^ESPACIO PUBLICO"),
    ("declaracion_interes", None, r"^DECLARAR DE INTERES"),
    ("llamado_concurso", None, r"^LLAMADOS$|^APROBAR BASES|^HOMOLOGAR|^TRIBUNALES DE CONCURSOS"),
    ("reglamentacion", None, r"^REGLAMENTOS?$"),
    ("urbanismo_otros", None, r"^ALINEACIONES$"),
]]

_SUBTIPO_RULES = {
    # efecto_suspensivo: the stay an appeal against a tender carries is lifted (TOCAF); nothing is decided on it
    "recurso": [("efecto_suspensivo", r"EFECTO SUSPENSIVO"),
                ("reposicion", r"RECURSOS? (?:INTERPUESTOS? )?DE REPOSICION"),
                ("apelacion", r"RECURSOS? (?:INTERPUESTOS? )?DE APELACION"),
                ("peticion", r"\bPETICION"), ("revocacion", r"RECURSOS? (?:INTERPUESTOS? )?DE REVOCACION"),
                ("jerarquico", r"RECURSOS? JERARQUICOS?"), ("anulacion", r"RECURSOS? DE ANULACION")],
    # Taxes and tasas first; then the charges that are prices, not tributes (see EXONERACION_NO_TRIBUTARIA).
    "exoneracion": [("precio_compensatorio", r"PRECIO COMPENSATORIO"),
                    ("contribucion_inmobiliaria", r"CONTRIBUCION INMOBILIARIA"),
                    ("patente", r"PATENTE"), ("espectaculos_publicos", r"ESPECTACULOS PUBLICOS"),
                    ("impuesto_baldios", r"IMPUESTO A LOS BALDIOS|EDIFICACION INAPROPIADA"),
                    ("multa", r"\bMULTA"),
                    ("uso_sala", r"USO DE (?:LA |LAS |EL |LOS )?(?:SALAS?|SALON|TEATRO|VELODROMO|ANFITEATRO)\b|ARRENDAMIENTO"),
                    ("documentos_vehiculares", r"IDENTIFICACION VEHICULAR|PLACAS"),
                    ("tasas", r"\bTASAS?\b|TARIFA|SANEAMIENTO"),
                    ("canon", r"\bCANON\b"),
                    ("servicios", r"\bCOSTOS? (?:EQUIVALENTE|CORRESPONDIENTE|DEL? )[^.]{0,60}\bSERVICIO|SERVICIO DE (?:LOS )?INSPECTORES")],
    "adjudicacion": [("ampliacion", r"\bAMPLIA\w* EN UN|^AMPI?L?IACION"),
                     ("compra_directa", r"COMPRA DIRECTA|ART\. ?33"), ("licitacion_abreviada", r"LICITACION ABREVIADA"),
                     ("licitacion_publica", r"LICITACION PUBLICA"), ("pedido_sap", r"PEDIDO SAP"),
                     ("convenio_marco", r"CONVENIO MARCO|TIENDA VIRTUAL")],
    "excepcion_urbanistica": [("modificacion_cualificada", r"MODIFICACION CUALIFICADA"),
                              ("modificacion_simple", r"MODIFICACION SIMPLE"),
                              ("tolerancia", r"TOLERANCIA|PRECARIO Y REVOCABLE"),
                              ("implantacion", r"\bIMPLANTA")],
    "multa": [("ruidos_molestos", r"RUIDOS? MOLESTOS?"), ("residuos", r"RESIDUOS"),
              ("espectaculos_publicos", r"ESPECTACULOS PUBLICOS|\bEVENTO"),
              ("falta_permiso", r"FALTA DE (?:PERMISO|HABILITACION)|SIN (?:PERMISO|HABILITACION)|NO CONTAR CON"),
              ("obras_via_publica", r"VIA PUBLICA|REMOCION|BARRERA|PASAJE PEATONAL"),
              ("contrato", r"PLIEGO|LICITACION|CONTRAT"), ("publicidad", r"PUBLICI|CARTEL"),
              ("inspeccion_anual", r"INSPECCION (?:ANUAL|OBLIGATORIA|20\d\d)")],     # transport permits (taxi, remise ...)
    "clausura": [("preventiva", r"PREVENTIVA"), ("definitiva", r"DEFINITIVA")],
    # the kind of vehicle of the permit; 'taxi' stays the default of the rules that name no other
    "permiso_transporte": [("remise", r"\bREMIS|\bSRE\b"), ("taxi", r"TAXI|\bSTX\b"),
                           ("escolar", r"TRANSPORTE ESCOLAR|\bSES \d"), ("ambulancia", r"AMBULANCIA|\bSAM \d")],
    "convenio": [("cesion_creditos", r"\bCESION(?:ES)? DE CREDITOS?\b"), ("comodato", r"COMODATO"),
                 ("donacion", r"DONACION"), ("concesion_uso", r"CONCESION DE USO"),
                 ("arrendamiento", r"ARRENDAMIENTO"), ("mutuo_disenso", r"MUTUO DISENSO"),
                 ("patrocinio", r"PATROCINIO"), ("convenio", r"CONVENIO|ACUERDO")],
    "pago": [("ayuda_economica", r"AYUDA ECONOMI"), ("viatico", r"VIATICO"), ("transferencia", r"TRANSFERENCIA"),
             ("subsidio", r"SUBSIDIO"), ("apoyo_economico", r"APOYO ECONOMICO"), ("partida_especial", r"PARTIDAS? ESPECIAL"),
             ("devolucion", r"DEVOLUCION"), ("convalidacion", r"CONVALIDA")],
    "contratacion": [("pasantia", r"PASANT"), ("voluntariado", r"VOLUNTARIADO"), ("presupuestacion", r"PRESUPUEST"),
                     ("concurso", r"CONCURSO"), ("prorroga", r"PRORROGA")],
    "designacion": [("mision_servicio", r"MISION DE SERVICIO"), ("interinato", r"INTERIN|SUBROGANTE|ENCARGA"),
                    ("comision", r"GRUPO DE TRABAJO|COMISION|JURADO|TRIBUNAL|EQUIPO"), ("concurso", r"CONCURSO")],
    "licencia": [("anual_reglamentaria", r"ANUAL REGLAMENTARIA|LICENCIA REGLAMENTARIA"), ("medica", r"MEDICA"),
                 ("adelantada", r"ADELANT"), ("extraordinaria", r"EXTRAORDINARIA"), ("sin_goce", r"SIN GOCE")],
    "sumario": [("investigacion", r"INVESTIGACION ADMINISTRATIVA"), ("sancion", r"SE SANCIONA|SANCION"),
                ("sumario", r"SUMARIO")],
    "accion_judicial": [("denuncia_espirometria", r"ESPIROMETRIA"), ("denuncia_penal", r"DENUNCIA PENAL"),
                        ("allanamiento", r"ALLANAMIENTO")],
    "traslado": [("pase_comision", r"PASES? EN COMISION")],
    "renuncia_baja": [("jubilatoria", r"JUBILATORIA"), ("baja", r"\bBAJA\b"), ("tacita", r"TACITA"), ("particular", r"PARTICULAR")],
    "permiso_comercial": [("feria", r"\bFERIA"), ("escaparate", r"ESCAPARATE"), ("quiosco", r"QUIOSCO"),
                          ("venta_callejera", r"VENTA CALLEJERA")],
    "multas_transito_lote": [("patente", r"PATENTE"), ("cgm", r".")],
    "horas_extras": [("excepcion_tope", r"EXCEPTUA"), ("autorizacion", r"AUTORIZA")],
    "urbanismo_otros": [("inicio_anticipado_obras", r"INICIO ANTICIPADO"), ("impacto_territorial", r"IMPACTO TERRITORIAL"),
                        ("alineaciones", r"ALINEACION"), ("demolicion", r"DEMOLICION"), ("servidumbre", r"SERVIDUMBRE"),
                        ("desafectacion", r"DESAFECTA")],
}
_SUBTIPO_RULES = {t: [(s, re.compile(p)) for s, p in rules] for t, rules in _SUBTIPO_RULES.items()}
# Exemptions from charges that are not tributes: prices for a room, a document, a concession fee, a
# service, the building-rights price, a fine. v_exoneraciones leaves them to v_exoneraciones_no_tributarias.
EXONERACION_NO_TRIBUTARIA = ("uso_sala", "documentos_vehiculares", "canon", "servicios", "precio_compensatorio", "multa")
# What v_recursos does not count as an appeal: petitions (v_peticiones) and the lifting of a stay.
RECURSO_NO_ES_RECURSO = ("peticion", "efecto_suspensivo")

# A decree stage whose summary does not name the matter ('se promulga el Decreto N', 'anuencia para la
# construcción de ...'): the VISTO and the operative part say whether it is a building-parameter case.
_URBANISTICA_CUERPO_RE = re.compile(
    r"MODIFICACION (?:CUALIFICADA|SIMPLE) DEL PLAN|APARTAMIENTOS? NORMATIVOS?"
    r"|(?:EXCEDE\w*|SUPERA\w*) (?:LA |EL )?(?:ALTURA|FOS|FIS)\b|SOBRE (?:LA )?ALTURA MAXIMA"
)       # not 'precio compensatorio' / 'mayor aprovechamiento' alone: general norms and plan instruments set them too


def _tipo(summary: str, label: str, tema: str, has_table: bool) -> tuple[str, str | None, str, str]:
    """-> (tipo_acto, subtipo, rule tag, source: 'label' | 'resumen' | 'tema' | '')."""
    if has_table or _SUMMARY_RULES[0][3].search(summary):
        return "multas_transito_lote", None, "tipo:planilla", "resumen"
    if label:
        for name, tipo, subtipo, pattern in _LABEL_RULES:
            if pattern.search(label):
                return tipo, subtipo, f"tipo:label:{name}", "label"
    for name, tipo, subtipo, pattern in _SUMMARY_RULES:
        if pattern.search(summary):
            return tipo, subtipo, f"tipo:resumen:{name}", "resumen"
    for tipo, subtipo, pattern in _TEMA_RULES:
        if pattern.search(tema):
            return tipo, subtipo, f"tipo:tema:{tema[:30]}", "tema"
    return "otros", None, "tipo:ninguna", ""


def _subtipo(tipo: str, summary: str, tema: str, default: str | None) -> str | None:
    for subtipo, pattern in _SUBTIPO_RULES.get(tipo, ()):
        if pattern.search(summary) or (tipo == "multas_transito_lote" and pattern.search(tema)):
            return subtipo
    if tipo == "permiso_transporte":        # 'Modificar la Resolución ...' filed under PERMISO REMISE
        for subtipo, pattern in _SUBTIPO_RULES[tipo]:
            if pattern.search(tema):
                return subtipo
    return default


# --------------------------------------------------------------------------- resultado

# Negative forms first: their spans mask the positive forms they contain.
_NEGATIVE = [(n, re.compile(p)) for n, p in [
    ("no_hace_lugar", r"\bNO (?:SE )?HAC\w+ LUGAR|\bNO HA LUGAR|\bSE DESESTIMAN?\b|\bDESESTIMAR\b|\bSE RECHAZAN?\b|\bRECHAZAR\b"
     r"|\bNO SE HACE AL? RECURSO"),
    ("no_accede", r"\bNO (?:SE )?ACCEDE\w*|^NO ACCESO A\b|\bSE DECLARA RESERVADA LA INFORMACION|\bDECLARAR RESERVADA LA INFORMACION"),
    ("deniega", r"\bNO (?:SE )?AUTORIZA(?!D[OA]S?\b)\w*|\bSE DENIEGAN?\b|\bDENEGAR\b|\bNO (?:SE )?APRUEBA\w*|\bNO (?:SE )?CONCEDE\w*|\bNO (?:SE )?OTORGA(?!D[OA]S?\b)\w*"),
]]
_SPECIFIC = [(n, re.compile(p)) for n, p in [
    ("parcial", r"\b(?:SE )?HACE\w* LUGAR,? PARCIALMENTE|\b(?:SE )?ACCEDE\w* PARCIALMENTE|\bPARCIALMENTE (?:A|AL) (?:LA |EL |LO )?(?:SOLICITUD|RECURSO|PETICION|PETICIONADO)"),
    ("hace_lugar", r"\b(?:SE )?HACE\w* LUGAR\b|\bHACER LUGAR\b"),
    ("accede", r"\bSE ACCEDE\b|\bACCEDER A\b"),
    ("revoca", r"\bSE REVOCAN?\b|\bREVOCAR\b|^REVOCACION\b"),
    ("deja_sin_efecto", r"\b(?:SE )?LEVANTA\w* (?:\w+MENTE,? )?(?:POR [^;.]{3,40}, )?(?:DE )?(?:LA )?CLAUSURA|\bDEJAN? SIN EFECTO|\bDEJAR SIN EFECTO|\bDEJANDO SIN EFECTO|\bDECLARA\w* (?:LA )?CADUC|\bCADUCAR\b"
     r"|\bDAR DE BAJA\b[^.]{0,60}\bPERMISO"),
    ("prorroga", r"\bPR?ORROGA(?:R|N|NDO)?\b"),
    ("modifica",
     r"\bSE MODIFICAN?\b|\bMODIFICAR\b|\b(?:SE )?AMPLIAN? (?:LA|EL|LOS|LAS) (?:RESOLUCION|NUMERAL|SUMARIO)|\bAMPLIAR (?:LA|EL) (?:RESOLUCION|NUMERAL)"
     r"|\bSE RECTIFICA|\bRECTIFICAR\b|\bMODIFICACION (?:PARCIAL |TEMPORAL )?(?:\([^)]*\) )?(?:DE LA|DEL) (?:RESOLUCION|CONVENIO|CONTRATO|CONTRATACION)"),
    ("sanciona", r"\bSE SANCIONA\b|\bSANCIONAR\b|\b(?:APLICA\w*|IMPONE\w*) (?:UNA? |LAS? )?MULTAS?\b|\bSE CLAUSURA\b|\bCLAUSURAR\b"
                 r"|\bDISPONER? LA CLAUSURA (?:PREVENTIVA|DEFINITIVA|DEL? (?:LA )?(?:ESTABLECIMIENTO|LOCAL|COMERCIO))"
                 r"|\bCONVALIDA\w* (?:LA |LAS )?CLAUSURAS?\b"),
]]
_POSITIVE_RE = re.compile(
    r"\bAUTORIZ|\bAPRUEB|\bAPROBAR\b|\bDESIGNA|\bCONTRATA|\bADJUDICA|\bCONCEDE|\bASIGNA|\bEXONERA|\bDECLARA|\bCONVALID"
    r"|\bACEPTA|\bOTORGA|\bREITERA|\bTRASLADA|\bAMPLIA|\bPROMULGA|\bPROMU?GLA|\bREINCORPORA|\bMANTIENE|\bINCLUYE|\bEXCEPTUA"
    r"|\bENCARGA|\bENCOMIEND|\bENCOMENDAR|\bHOMOLOGA|\bCREA\b|\bDISPONE|\bDISPONER|\bCONFIRMA|\bESTABLECE|\bPRESUPUESTA"
    r"|\bREGULARIZA|\bCONSIGNA|\bIMPONE|\bINTEGRA|\bCOMETE\b|\bDA DE BAJA|\bDAR DE BAJA|\bHACE CONSTAR|\bSUSCRIB|\bDESAFECTA"
    r"|\bADMITE|\bSE LEVANTA\b(?! (?:\w+MENTE,? )?(?:LA )?CLAUSURA)|\bFACULTA|\bINCORPORA|\bRECONOCE|\bSE FIJA\b|\bEXCLUYE|\bSUSPENDER\b|\bTRASLADAR|\bUNIFICA|\bREMIT|\bDEDUCIR|\bPONER DE MANIFIESTO|\bAJUSTA|\bLEVANTAMIENTO"
)
_FOLLOW_NEW_ACT_RE = re.compile(
    r"\bY (?:SE )?(?P<verb>APRUEBAN?|APROBAR|AUTORIZAN?|AUTORIZAR|CONTRATAN?|DESIGNAN?|ADJUDICAN?|MODIFICAN?|MODIFICAR)\b"
)

# '... y se otorga la transferencia', ', autorizar a favor de': a new grant after the annulment or the amendment
_OTORGA_DE_NUEVO_RE = re.compile(r"(?:\bY|[,;.]) (?:SE )?(?:AUTORIZA|ADJUDICA|OTORGA|CONCEDE|TRANSFIERE|TRANSFERI|AUTORICE)(?:N|R)?\b")


_QUOTED_ACT_RE = re.compile(r"\b(?:POR|MEDIANTE) (?:LA|EL|LAS|LOS) (?:CUAL|CUALES|QUE)\b")
_RECURSO_OUTCOMES = {"no_hace_lugar", "no_accede", "parcial", "hace_lugar"}
# 'Se notifica al/la interesado/a el informe que consta en la actuación Nº 2': until late 2025 the summary of an access
# request says no more, and the outcome, when it is stated at all, is in the body. First match wins. A notified report
# that the text does not describe stays 'otros': it may hold the information or the reason to refuse it.
_ACCESO_CUERPO = [(name, where, re.compile(p)) for name, where, p in [
    ("no_accede", "operativa", r"\bNO ACCEDER\b"),
    ("parcial", "operativa", r"\bACCEDER PARCIALMENTE\b|\bACCEDER A\b[^;]{0,160}\b(?:CON|A) EXCEPCION DE\b"
                             r"|\bACCEDER A\b.*\bDECLARAR RESERVAD"),
    ("accede", "operativa", r"\bACCEDER A\b|\bAMPLIAR LA SOLICITUD DE ACCESO\b"),
    ("no_accede", "operativa", r"\bDECLARAR RESERVAD[OA]S?\b|\bNO CUENTA CON LA INFORMACION\b|\bSE AMPARA EN (?:EL|LOS) ART"),
    ("no_accede", "texto", r"(?<!\bNO ES )(?<!\bNO CONTIENE INFORMACION )(?<!\bNO CONTIENE DATOS )\bDE CARACTER CONFIDENCIAL\b"
                          r"|(?<!\bNO SON )\bCONSIDERAD[OA]S CONFIDENCIALES\b"),
]]
_FORMALIZA_RE = re.compile(r"(?<!\bNO )(?<!\bNO SE )\bFORMALIZA\w* (?:LA )?TRANSFERENCIA")
_ACCESO_SALVO_RE = re.compile(r"\b(?:CON|A) EXCEPCION DE\b|\bSE DECLARA RESERVADA\b|\bSALVO\b")
_AMPLIA_ACCESO_RE = re.compile(r"^(?:SE )?AMPLIAR?\b.{0,20}\bSOLICITUD DE ACCESO")


# A fine whose summary puts something between the verb and the fine ('Aplicar al permiso ..., una multa de 35 UR'), counts
# them ('Aplicar tres multas') or has a typing slip ('Se aplica unta multa', 'SE PLICA'): the operative part says what it does.
# 'Delegar en los Directores ... la facultad de aplicar multas de hasta 10 U.R.': nobody is fined.
_DELEGA_MULTAS_RE = re.compile(r"^(?:[^:]{0,60}: ?)?(?:SE )?DELEGA\w*\b.{0,400}?\bFACULTAD\w* DE (?:APLICAR|IMPONER) MULTAS\b")
# 'Dejar sin efecto la multa aplicada al vehículo X ... y aplicarla al Sr. Y', '... y se aplica una multa de UR 20 a Z'.
_REAPLICA_RE = re.compile(r"\bY (?:SE (?:LES? )?)?APLICA(?:R|RLAS?|RLES?|N)?\b"
                          r"(?! (?:UNA? |EL |LA |LO |LAS |LOS )?(?:APERCIB|OBSERVA|DESCUENT|DISPUEST|DECRETO|NORMA|SANCION))")
# 'Se aplican nueve multas de UR 50', '2 (dos) multas de UR 50 cada una', 'dos multas de UR 75 y UR 75'.
_NUMEROS = {n: i for i, n in enumerate("DOS TRES CUATRO CINCO SEIS SIETE OCHO NUEVE DIEZ ONCE DOCE".split(), start=2)}
_VARIAS_MULTAS_RE = re.compile(
    rf"\bAPLICA\w* (?:DE )?(?P<n>\d{{1,2}}|{'|'.join(_NUMEROS)})(?: \(\w+\))? MULTAS DE (?:UR|U\.R\.?) ?(?P<ur>\d+(?:,\d+)?)\b"
    r"(?P<otra>(?: \([^)]*\))?(?:, Y|,| Y)(?: (?:DE|OTRA))* (?:UR|U\.R\.?) ?(?P<ur2>\d+(?:,\d+)?))?(?P<total>(?: \([^)]*\))?,? EN TOTAL\b)?")
_MULTAS_SIN_NUMERO_RE = re.compile(r"\b(?:APLICA\w*|IMPONE\w*)\b[^.;]{0,60}?\bMULTAS\b")


def _varias_multas(summary: str) -> tuple[int, float] | None:
    """(how many, total in UR) when the summary applies several fines of one amount; else None."""
    m = _VARIAS_MULTAS_RE.search(summary)
    if m is None:
        return None
    n = int(m.group("n")) if m.group("n").isdigit() else _NUMEROS[m.group("n")]
    if n < 2 or m.group("total") or (m.group("otra") and (n != 2 or m.group("ur2") != m.group("ur"))):
        return None
    return n, round(n * float(m.group("ur").replace(",", ".")), 2)


_MULTA_CUERPO = [(name, re.compile(p)) for name, p in [
    ("deja_sin_efecto", r"\bDEJAR SIN EFECTO\b"),
    ("modifica", r"\b(?:INCORPORAR|MODIFICAR|AMPLIAR|RECTIFICAR)\b[^;]{0,40}\bRESOLUCION"),
    ("sanciona", r"\b(?:APLICA\w*|IMPONE\w*)\b[^;]{0,400}?\bMULTAS?\b"),
]]


def _resultado_multa(resultado: str, rule: str, texto: str) -> tuple[str, str]:
    """The outcome of a fine, read in the operative part when the summary does not settle it. The first numeral rules."""
    cuerpo = norm_text(operativa(texto))
    hits = [(m.start(), name) for name, pattern in _MULTA_CUERPO if (m := pattern.search(cuerpo))]
    if resultado not in ("autoriza", "otros") or not hits:
        return resultado, rule
    name = min(hits)[1]
    return name, f"res:cuerpo:{name}"


def _resultado_acceso(resultado: str, tag: str, body: str, texto: str) -> tuple[str, str]:
    """The outcome of an access request, read in the body when the summary only notifies a report."""
    if resultado == "accede" and _ACCESO_SALVO_RE.search(body):
        return "parcial", "res:accede_con_excepcion"
    if resultado != "otros":
        return resultado, tag
    parts = {"operativa": norm_text(operativa(texto)), "texto": norm_text(texto)}
    for name, where, pattern in _ACCESO_CUERPO:
        if pattern.search(parts[where]):
            if name == "accede" and "SE AMPARA EN" in body + parts["operativa"]:       # handed over, except what Art. 9 reserves
                name = "parcial"
            return name, f"res:{name}:{where}"
    return resultado, tag


def _resultado(body: str, tipo: str, etapa: str) -> tuple[str, str]:
    """`body` is the normalized summary without its label. -> (resultado, rule tag)."""
    if etapa == "proyecto_decreto":
        return "remite_junta", "res:proyecto"
    masked: list[tuple[int, int]] = []
    hits: list[tuple[int, int, str]] = []          # (start, priority, name)
    for priority, (name, pattern) in enumerate(_NEGATIVE):
        for m in pattern.finditer(body):
            hits.append((m.start(), priority, name))
            masked.append((m.start(), m.end()))
    for priority, (name, pattern) in enumerate(_SPECIFIC, start=len(_NEGATIVE)):
        for m in pattern.finditer(body):
            if not any(m.start() < e and s < m.end() for s, e in masked):
                hits.append((m.start(), priority, name))
    if tipo == "reiteracion_gasto":     # the summary quotes what the reiterated resolution did
        hits = [h for h in hits if h[0] < 25]
    if tipo == "recurso":
        # 'Se deja sin efecto la Resolución X y se desestima el recurso': the decision on the appeal is the
        # outcome, wherever it stands. What follows 'por la cual' quotes the appealed act and does not count.
        quoted = _QUOTED_ACT_RE.search(body)
        limit = quoted.start() if quoted else len(body)
        own = [h for h in hits if h[2] in _RECURSO_OUTCOMES and h[0] < limit]
        if own:
            hits = own
    if tipo == "acceso_informacion" and not hits and _AMPLIA_ACCESO_RE.search(body):
        return "accede", "res:acceso_ampliado"      # more information is handed over on the same request
    if hits:
        start, _, name = min(hits)
        if name == "deja_sin_efecto":
            follow = _FOLLOW_NEW_ACT_RE.search(body, start)
            if follow:
                new = "modifica" if follow.group("verb").startswith("MODIFIC") else "autoriza"
                return new, f"res:deja_sin_efecto+{new}"
        return name, f"res:{name}"
    if _POSITIVE_RE.search(body):
        return "autoriza", "res:autoriza"
    return "otros", "res:ninguna"


# --------------------------------------------------------------------------- amounts, parties

_TOTAL_CUE_RE = re.compile(r"(?i)(?:monto|suma|importe|precio)\s+total|por\s+un\s+total")
_TOPE_RE = re.compile(r"(?i)\btope\s+(?:m[aá]ximo\s+)?(?:anual\s+)?de\s*$")
_NOT_BENEFICIARY = {
    "JUNTA DEPARTAMENTAL DE MONTEVIDEO", "TRIBUNAL DE CUENTAS", "TCR", "INTENDENCIA DE MONTEVIDEO",
    "TRIBUNAL DE LO CONTENCIOSO ADMINISTRATIVO", "PODER EJECUTIVO", "PODER JUDICIAL",
}
_ORG_FIRST = {"adjudicacion", "pago", "reiteracion_gasto", "multa", "convenio", "exoneracion", "clausura",
              "excepcion_urbanistica", "viabilidad_uso", "espacio_publico", "permiso_comercial"}
# The wording that names the party of each type (entity_extractor.PARTY_CUES), best first.
_CUES_BY_TIPO = {
    "recurso": ("recurso",),
    "exoneracion": ("exonera", "organiza", "favor"),
    "espacio_publico": ("uso", "organiza"),
    "convenio": ("razon_social", "convenio", "convenio_antes", "suscribir", "donacion", "favor"),
    "multa": ("razon_social", "multa", "responsable", "comillas"),
    "clausura": ("razon_social", "responsable", "comillas", "local"),
    "pago": ("favor", "comillas"),
    "otros": ("convenio", "convenio_antes"),
    "reiteracion_gasto": ("favor", "adjudica"),
    "adjudicacion": ("adjudica", "favor"),
}
_STUDENT_RE = re.compile(r"(?i)(?:al?|a[ ]+las?|a[ ]+los)[ ]+estudiantes?[ ]+de\b")
_CUE_REACH = 60             # the name starts within this many characters of the cue (articles, titles, kind of firm)
# Named for what they do in the act (tax registry, accounting system), not as its party.
_NOT_PARTY_MENTIONED = {"DGI", "SAP"}
# Its building hosts events: in these types, and when only the body names it, it is the venue.
_VENUES = {"LATU"}
_VENUE_TIPOS = {"declaracion_interes", "exoneracion", "urbanismo_otros", "espacio_publico"}
_MONTO_TIPOS = {"pago", "adjudicacion", "reiteracion_gasto", "multa", "compensacion", "exoneracion", "convenio"}
_STAFF_TIPOS = {"designacion", "asignacion_tareas", "contratacion", "compensacion", "horas_extras",
                "extension_horaria", "licencia", "traslado", "renuncia_baja", "personal_otros"}
_MANY_RE = re.compile(
    r"\bY OTR[OA]S?(?:/AS|/OS)?\b|\bVARI[OA]S(?:/AS|/OS)? (?:FUNCIONARI|CIUDADAN)|\bA LOS SIGUIENTES\b|\bLOS/LAS SIGUIENTES\b"
)
_PEDIDO_SAP_RE = re.compile(r"(?i)pedido\s+SAP\s*(?:N\S{0,3}\s*)?([A-Z]?\d{6,12})")


def _montos(text: str) -> list[tuple[int, str, float]]:
    """(position, currency, amount) for every amount in `text`, in order."""
    out = []
    for m in ee.monto_matches(text):
        value = norm_monto(m.group("cur"), m.group("num"))
        if value and not value.endswith(" 0.00"):
            cur, _, num = value.partition(" ")
            out.append((m.start(), cur, float(num)))
    return sorted(out)


def _principal_monto(text: str, tipo: str) -> tuple[float, str] | None:
    # 'con el tope de UI 30.000 anuales' is the cap of an exemption, not what it is worth
    found = [f for f in _montos(text) if tipo != "exoneracion" or not _TOPE_RE.search(text[max(0, f[0] - 40):f[0]])]
    if tipo == "multa":
        found = [f for f in found if f[1] == "UR"]
    if not found:
        return None
    cue = _TOTAL_CUE_RE.search(text)
    if cue:
        after = [f for f in found if f[0] >= cue.start()]
        if after:
            return after[0][2], after[0][1]
    return found[0][2], found[0][1]


# The suppliers of an award, by the number printed next to each one: 'X SA, RUT: 219999900013, por la suma de $ 1.000'.
_ID_ADJUDICATARIO_RE = re.compile(
    r"(?i)\b(?:R\.?U\.?T\b\.?|(?:proveedor|acreedor)(?:a|es)?\b)(?:[^\w$]|[º°ª]|(?:n(?:[uú]mero|ro|o)?|de|con|el|sap|rut)(?![a-záéíóúñ])){0,10}(\d{9,12})(?!\d)")
_BPS = "2130541600"          # payroll contributions of the supplier, paid in the same act: not another award


def reparto(text: str) -> list[tuple[str, str, float, str]]:
    """(number, text before it, amount, currency) of each supplier when an award names several with an amount for each one.

    The amount is the first one after the supplier, or the one right before it ('$ X a la empresa Y, proveedor Nº ...'). When an
    earlier amount is the total, they must add up to it. Empty when they do not, or when any supplier has no amount."""
    ids = [m for m in _ID_ADJUDICATARIO_RE.finditer(text) if not m.group(1).startswith(_BPS)]
    if len({m.group(1)[:10] for m in ids}) < 2 or len({m.group(1)[:10] for m in ids}) != len(ids):
        return []
    montos = _montos(text)
    previous = [0, *(m.end() for m in ids)]
    following = [*(m.start() for m in ids[1:]), len(text)]
    after = [next((f for f in montos if m.end() <= f[0] < end), None) for m, end in zip(ids, following)]
    before = [next((f for f in reversed(montos) if start <= f[0] < m.start()), None) for m, start in zip(ids, previous)]
    stated = [f[2] for f in montos if f[0] < ids[0].start()]
    for found, totals, alone in ((after, stated, True), (before, stated[:-1], None in after)):
        if None in found or len({f[1] for f in found}) != 1:
            continue
        total = sum(f[2] for f in found)
        if any(abs(total - value) < 1 for value in totals) or (alone and not totals and "CONSORCIO" not in text.upper()):
            return [(m.group(1), text[max(start, m.start() - 160):m.start()], f[2], f[1]) for m, start, f in zip(ids, previous, found)]
    return []


# A row of the detail table of a reiteration: 'NOMBRE | $ 1.000,oo | 163478 | 2199999900', in any order of the columns.
_FILA_NUMERO_RE = re.compile(r"(?<!\d)(21\d{8}(?:\d{2})?)(?!\d)")
_CONTRATAR_EMPRESAS_RE = re.compile(r"CONTRATACION DE (?:EMPRESAS|FIRMAS)\b")
_SUMAS_RE = re.compile(r"(?i)\blas?\s+sumas\b")
_VARIAS_EMPRESAS_RE = re.compile(r"\bEMPRESAS\b|\bFIRMAS\b|\bFACULTADES\b")


def _reparto_tabla(text: str) -> list[tuple[str, str, float, str]]:
    """reparto() of a detail table with one row per supplier. Rows of one supplier are added. Empty when a row does not read."""
    partes: dict[str, list] = {}
    for line in text.splitlines():
        cells = [cell.strip() for cell in line.split("|")]
        numero = next((m for m in map(_FILA_NUMERO_RE.fullmatch, cells) if m), None) if len(cells) > 2 else None
        if numero is None:
            continue
        montos = _montos(line)
        if len(montos) != 1 or not re.search(r"[A-Za-z]{2}", cells[0]):
            return []
        previo = partes.setdefault(numero.group(1)[:10], [numero.group(1), cells[0], 0.0, montos[0][1]])
        if previo[3] != montos[0][1]:
            return []
        previo[2] = round(previo[2] + montos[0][2], 2)
    return [tuple(parte) for parte in partes.values()] if len(partes) > 1 else []


def _reparto_gasto(numeral1: str, texto: str, monto: float | None) -> list[tuple[str, str, float, str]]:
    """reparto() of a reiteration. Its RESUELVE part often gives only the total of a joint award: then the parts are those
    of the RESULTANDO, when they add up to that total."""
    partes = reparto(numeral1) or _reparto_tabla(numeral1)
    if partes or monto is None:
        return partes
    found = _RESULTANDO_RE.search(texto)
    partes = reparto(found.group("part")) if found else []
    return partes if abs(sum(parte[2] for parte in partes) - monto) < 1 else []


def _parties(text: str, tipo: str, confirmar: str | None = None, subtipo: str | None = None):
    """-> (chosen mention or None, rut, number of people named) from one piece of text.

    `confirmar`: `text` is the summary and this is the body, where the names of the summary are confirmed."""
    if confirmar is None:
        mentions = ee.extract_entities(text, firmante="-")
    else:
        mentions = ee.extract_entities("", resumen=text, firmante="-", confirmar=confirmar)
    people = [m for m in mentions if m.tipo == "persona" and m.rol != "firmante"]
    orgs = [m for m in mentions if m.tipo == "organizacion" and m.valor_norm not in _NOT_BENEFICIARY]
    rut = next((m.valor_norm for m in mentions if m.tipo == "rut" and m.rol != "propio"), None)
    if confirmar is not None and tipo in _CUES_BY_TIPO:
        cues = ee.party_cues(text)
        named = [m for m in mentions if m.tipo in ("persona", "organizacion") and m.inicio >= 0
                 and m.valor_norm not in _NOT_BENEFICIARY - {"PODER JUDICIAL"}]
        for cue in ("cesion",) if subtipo == "cesion_creditos" else _CUES_BY_TIPO[tipo]:
            for name, at in cues:
                near = [m for m in named if name == cue and at <= m.inicio <= at + _CUE_REACH]
                if near and _STUDENT_RE.match(text, at):        # 'al estudiante de la Escuela X, Sr. Y': the person
                    near = [m for m in named if m.tipo == "persona" and m.inicio >= at] or near
                if near:
                    return min(near, key=lambda m: m.inicio), rut, len(people)
    venue = confirmar is None or tipo in _VENUE_TIPOS
    orgs = [m for m in orgs if m.valor_norm not in _NOT_PARTY_MENTIONED and not (venue and m.valor_norm in _VENUES)]
    if tipo in _ORG_FIRST:
        ordered = orgs + people
    elif tipo in _STAFF_TIPOS or tipo == "sumario":
        ordered = people
    else:
        ordered = [m for m in mentions if m in people or m in orgs]
    return (ordered[0] if ordered else None), rut, len(people)


# Who asked, in the VISTO of a prescription: 'VISTO: la gestión del Sr. X por la que solicita ...', 'las actuaciones
# promovidas por ...'. The summary only has the plate or the account.
_PETICION_RE = re.compile(
    r"(?i)\bVISTO\b\W{0,3}(?:(?:la|las|el|los)\s+)?(?:presentes?\s+)?"
    r"(?:gesti[oó]n(?:es)?|solicitud(?:es)?|actuaciones|petici[oó]n(?:es)?|nota|(?=sra?\.))"
    r"(?:\s+de\s+prescripci[oó]n\s+de\s+(?:las?\s+)?multas?)?"
    r"(?:\s+(?:realizad|presentad|promovid|formulad|iniciad|efectuad)[oa]s?)?\s*(?:por\s+|de(?=l?\s)\s*|(?=sra?\.))"
    r"(?P<quien>(?!\s*(?:la\s+|las\s+)?(?:prescrip|deuda|adeudo|multa)).{4,260}?)(?=;|\bpor\s+(?:el|la|los|las)\s+(?:que|cual)|\bpor\s+concepto"
    r"|,?\s+(?:relacionad|referid|en\s+relaci|respecto|solicitand|mediante|tendient)|$)"
)
# 'el Dr. X en representación de la empresa Y', 'X, apoderado de Y': the party is Y. An heir asks in their own name:
# 'X, en su calidad de heredera de Z' is X.
_REPRESENTA_RE = re.compile(
    r"(?i)(?:\brepresentaci[oó]n(?:\s+legal)?|\b(?:apoderad|mandatari)[oa]s?|\ben\s+nombre|\bpor\s+(?:cuenta|poder|orden)"
    r"|\brepresentantes?(?:\s+legal(?:es)?)?"
    r"|\b(?:calidad|car[aá]cter)\s+de\s+(?:presidente|secretari[oa]|director|administrador|soci[oa]|gestor)a?)\s*\bde(?=l?\s)l?\s*|\brepresentando\s+al?\s+")


def _peticionario(texto: str):
    """-> the mention of the person or organization that asked, or None. Never the representative of somebody who
    could not be read: that act stays without a party."""
    m = _PETICION_RE.search(re.sub(r"\s+", " ", visto(texto)))
    if not m:
        return None
    quien = m.group("quien")
    representa = list(_REPRESENTA_RE.finditer(quien))
    if representa:
        quien = quien[representa[-1].end():]
    # A court or a public bank that asks is the party, unlike in the other kinds of act, where they are only mentioned.
    mentions = [x for x in ee.extract_entities(quien, firmante="-") if x.tipo in ("persona", "organizacion")
                and x.rol != "funcionario" and x.valor_norm not in _NOT_PARTY_MENTIONED | _NOT_BENEFICIARY - {"PODER JUDICIAL"}]
    flat = norm_text(quien)
    return min(mentions, key=lambda x: flat.find(x.valor_norm.split()[0]) % (len(flat) + 1), default=None)


def _ur_distintas(text: str) -> set[float]:
    return {value for _, currency, value in _montos(text) if currency == "UR"}


def _same_name(a: str, b: str) -> bool:
    """The same party written twice: most words of the shorter form are in the longer one."""
    small = {"DE", "DEL", "EL", "LA", "LOS", "LAS", "Y"}
    short, long_ = sorted((set(a.split()) - small, set(b.split()) - small), key=len)
    return bool(short) and len(short & long_) * 3 >= len(short) * 2


def _licitacion(text: str) -> str | None:
    m = ee._LICIT_RE.search(text)
    if m:
        code = re.sub(r"\s", "", m.group("code"))
        if code[0].isalpha():
            return code
        kind = norm_text(m.group("kind"))
        label = "LP" if "PUBLICA" in kind else "LA" if "ABREVIADA" in kind else "CP" if "CONCURSO" in kind else "CD"
        return f"{label} {code}"
    m = _PEDIDO_SAP_RE.search(text)
    return m.group(1) if m else None


# --------------------------------------------------------------------------- urbanism

_M = r"(?P<m>\d{1,3}(?:[.,]\d{1,2})?)\s*(?:m\b|mts?\b|metros)(?!\s*(?:cuadrados|2\b|²))"
_ALT_KIND = r"(?:reglamentaria|vigente|admisible|admitida|permitida|normativa|de\s+(?:la\s+)?zona)"
_ALT_REG_RES = [re.compile(p, re.I) for p in [
    # 'la altura máxima vigente es 16,5 metros', 'altura normativa vigente es de 16.50 metros',
    # 'la altura máxima para el padrón es de 16.50 metros', 'superar la altura normativa de 9 metros'
    r"altura\s+(?:m[aá]xima\s+)?" + _ALT_KIND + r"(?:\s+" + _ALT_KIND + r")?"
    r"(?:\s+(?:para|de|en)\s+(?:la\s+zona|el\s+padr[oó]n|el\s+predio))?\s*(?:es\s+)?(?:de\s+)?" + _M,
    r"altura\s+m[aá]xima\s+para\s+(?:la\s+zona|el\s+padr[oó]n|el\s+predio)\s+es\s+de\s+" + _M,
    r"altura\s+m[aá]xima\s+(?:es\s+)?de\s+" + _M + r"\s+(?:reglamentari|vigente)",
    r"(?:los\s+)?" + _M + r"\s+reglamentarios",
    r"altura\s+m[aá]xima\s+es\s+(?:de\s+)?" + _M,                                       # 'la altura máxima es 13,5 metros'
    r"superando\s+los\s+" + _M + r"\s+que\s+permite\s+la\s+norma",
    # 'la superación de la altura máxima de 27 metros'
    r"(?:super\w+|exced\w+)\s+(?:de\s+)?la\s+altura\s+m[aá]xima\s+de\s+" + _M,
]]
_ALCANZA = r"(?:alcanz(?:ando|ar|an|a)|llegando\s+a|llegar\s+a)"
_ALT_PROP_RES = [re.compile(p, re.I) for p in [
    # 'alcanzando los 30 metros', 'hasta alcanzar los 27,85 metros', 'alcanzando la cota 12,10 metros'
    # 'alcanzando el nivel altimétrico de +38,16 metros', 'hasta alcanzar un total de 31 metros', 'una máxima de 42,70 metros',
    # 'alcanzando una altura sobre la última losa de +48,50 metros'
    _ALCANZA + r"\s+(?:(?:los|las|la\s+(?:cota|altura\s+de)|(?:el\s+|al\s+)?nivel(?:\s+altim[eé]trico)?(?:\s+de)?|un\s+total\s+de"
    r"|una\s+m[aá]xima\s+de|una\s+altura(?:\s+total|\s+m[aá]xima|\s+sobre\s+la\s+[uú]ltima\s+losa)?\s+de)\s+)?(?:\+\s*)?" + _M,
    r"altura\s+(?:propuesta|proyectada|total|resultante)\s+(?:es\s+|ser[aá]\s+)?de\s+(?:\+\s*)?" + _M,
    r"altura\s+(?:total\s+|m[aá]xima\s+)?de\s+\+\s*" + _M,          # '+ 47,70 m': a level above grade
    # 'torres de alturas entre +43,40 y +82,60 (cara superior de losa ...)': no unit, the '+' marks a level
    r"alturas?\s+entre\s+\+\s*\d{1,3}(?:[.,]\d{1,2})?\s+y\s+\+\s*(?P<m>\d{1,3}(?:[.,]\d{1,2})?)(?!\d)",
]]
# 'exceder en 3,10 metros la altura reglamentaria': the excess, from which the limit follows
_ALT_EXCESO_RE = re.compile(
    r"(?i)(?:exced\w+|super\w+)\s+en\s+" + _M + r"\s+(?:de\s+)?la\s+altura"
    # 'exceder la altura reglamentaria en 6,71 metros, alcanzando los 15,71 metros'
    r"|(?:exced\w+|super\w+)\s+la\s+altura\s+(?:reglamentaria|vigente)\s+en\s+\+?" + _M.replace("<m>", "<m2>")
)
# 'superación de la altura reglamentaria 3,50 mts. equivalente a un nivel': the figure is the excess, not the limit
_ES_EXCESO_RE = re.compile(r"\.{0,2},?\s+equivalentes?\s+a\s+un\b", re.I)
# A figure that follows one of these in the same clause measures something else, not the height.
_NOT_HEIGHT_RE = re.compile(r"(?i)profundidad|\bretiros?\b|voladizo|saliente|distancia|\bancho\b|superficie")
_CLAUSE_BREAK_RE = re.compile(r";|\s[a-z]\d?\)\s|\n|,\s+mientras\s+que\b")
# A few centimetres over the limit that the rules themselves allow (Art. D.223.159): not a height case.
_VARIACION_MINIMA_RE = re.compile(r"(?i)variaci[oó]n(?:es)?\s+m[ií]nimas?|D\.?\s?223\.159")
_VARIACION_MINIMA_M = 1.2
_ALTURA_OBJ = (r"(?:(?:en\s+[\d.,]+\s+(?:m|metros)\s+)?(?:de\s+)?(?:(?:la|el|dicha|los|las)\s+)?)"
               r"(?:par[aá]metros?\s+de\s+)?(?:l[ií]mite\s+de\s+)?alturas?\b")
_SUPERA_RE = re.compile(
    r"(?i)(?<!sin\s)(?<!no\s)(?<!no\sse\s)\b(?:exced\w+|super\w+|sobrepas\w+)\s+" + _ALTURA_OBJ
    + r"|\bexceso\s+de\s+altura\b|\baumento\s+de\s+altura\b|\baltura\s+excepcional\b|\bmayor(?:es)?\s+alturas?\b"
    r"|\bsobre\s+(?:la\s+)?altura\s+m[aá]xima\b|\bpor\s+encima\s+de\s+la\s+altura\b"
    # building above the envelope: 'sobre el nivel de gálibo', 'agregar un nivel ... por sobre el nivel ... del acordamiento en altura'
    r"|\bsobre\s+(?:el\s+)?nivel\s+de\s+g[aá]libo\b"
    r"|\b(?:agregar|incorporar|adicionar)\s+(?:un|dos|tres|\d)\s+nivel(?:es)?\b[^.;]{0,160}?\bpor\s+sobre\b[^.;]{0,80}?\baltura\b"
)
# Decreto 37.912 ('Alturas en Avenidas'): buildings above the zone's height in the promotion areas, by
# paying for the extra building rights. No departure from the rules is declared, so the text has no
# 'apartamiento' wording; the height above the zone's limit is still what the act authorises.
_D37912_RE = re.compile(r"(?i)decreto\s*(?:N\S{0,3}\s*)?37\.?912\b")
_D37912_ALTURA_RE = re.compile(
    r"(?i)mayor\s+aprovechamiento|superaci[oó]n\s+de\s+(?:las?\s+)?alturas?|altura\s+excepcional|alturas\s+en\s+avenidas"
)
_NIVELES_RE = re.compile(r"(?i)(?:alcanzando|altura)[^.;]{0,90}?\b(?:y|con)\s+(?:\w+\s+)?(?P<n>\d{1,2})\s+niveles")
# 'U.I. 2:873.200' or, in a few acts, '2.873.200 UI'. Read it with _ui().
_UI_MILES = r"\d{1,3}(?:[.:]\d{3})+(?:,\d{1,2})?"
_UI_NUM = rf"(?:U\.?\s?I\.?\s*(?P<n>{_UI_MILES}|\d+(?:,\d{{1,2}})?)|(?<![\d.:])(?P<n2>{_UI_MILES})\s*U\.?\s?I\b)"
_UI_RE = re.compile(
    rf"(?i)(?:mayor\s+aprovechamiento|precio\s+compensatorio|tasaci[oó]n|monto)[^.;]{{0,160}}?{_UI_NUM}")
_EXON_PCT_RE = re.compile(r"(?i)exoner\w+\s+(?:el\s+)?(?:pago\s+del\s+)?(?P<n>\d{1,3})\s*%")
_SIN_PRECIO_RE = re.compile(r"(?i)sin\s+pago\s+del\s+precio\s+compensatorio|exonerad[oa]\s+del\s+precio\s+compensatorio")
# Until 2025 no act gives the percentage: 'le alcanza lo establecido en el Art. D.223.40.7 ..., por lo que no le
# corresponde el pago del precio compensatorio', 'le corresponde la exoneración del pago de precio compensatorio'. Read
# only in the summary and the operative part: in the VISTO the exemption is what somebody asked for. 'Sin pago de precio
# compensatorio' and 'no corresponde el pago' without the article of the exemptions are not here: they are also said
# where no price was due because nothing extra is built.
_EXON_TOTAL_RE = re.compile(
    r"(?i)D\.?\s?223\.40\.7\b[^;\n]{0,140}?\bno\s+(?:le\s+)?corresponde\s+el\s+pago\s+del?\s+precio\s+compensatorio"
    r"|(?<!no )(?<!no le )\b(?:corresponde|con|otorg\w+|conced\w+|aprob\w+|autoriz\w+)\s+la\s+exoneraci[oó]n\s+(?:total\s+)?del\s+(?:pago\s+del?\s+)?precio\s+compensatorio"
    r"|(?<!solicitud de )(?<!solicita )(?<!no )\bexon[eé]r(?:ar|ase|a)\s+(?:totalmente\s+)?(?:d?el\s+)?(?:pago\s+)?del?\s+precio\s+compensatorio"
)
# 'otorgar una reducción del precio compensatorio del 50%', in the operative part: a partial exemption in other words.
_REDUCCION_RE = re.compile(r"(?i)reducci[oó]n\s+del\s+precio\s+compensatorio\s+del\s+(?P<n>\d{1,3})\s*%")
# The price fixed is an appraisal: 'U.I. 95.062.515 ..., debiendo los solicitantes realizar el pago correspondiente del 10% de
# la suma indicada, equivalente a U.I. 9.506.251,5'. An act can order two, mayor aprovechamiento and retorno de valorización.
_A_PAGAR_RE = re.compile(
    r"(?i)\bpago\s+(?:correspondiente\s+)?(?:del|al|de)\s+(?P<pct>\d{1,3}(?:,\d+)?)\s*%[^;%]{0,60}?\bsuma\s+indicada"
    rf"(?:,?\s*equivalente\s+a\s+{_UI_NUM})?")
_TASACION_RE = re.compile(rf"(?i)\bretorno\s+de\s+valorizaci[oó]n(?:es)?\s+por\s+(?:la\s+suma\s+de\s+)?{_UI_NUM}")
_A_PAGAR_TODO_RE = re.compile(rf"(?i)\brealizar\s+el\s+pago\s+de\s+{_UI_NUM}[^;]{{0,160}}?precio\s+compensatorio")
_EMPADRONADO_RE = re.compile(r"(?i)empadronado\s+(?:con\s+el\s+)?N\S{0,3}\s*(\d{1,3}(?:\.\d{3})+|\d{3,7})")
# 'los predios empadronados con los Nos. 17.644, 17.645 y 425.507'
_EMPADRONADOS_RE = re.compile(
    r"(?i:\bempadronad[oa]s\s+(?:con\s+(?:el|los)\s+)?(?:N[^\s\d]{0,4}|n[uú]meros?))\s*"
    rf"(?P<list>{ee._PADRON_ONE}(?:(?:\s*\([^()]{{0,80}}\))?\s*(?:,|(?i:y|e|al)\b)\s*{ee._PADRON_ONE})*)")
_NOTE_CUES = [(name, re.compile(p)) for name, p in [
    ("estacionamiento", r"(?i)d[eé]ficit[^.;]{0,40}estacionamiento|sitios\s+de\s+estacionamiento"),
    ("retiro", r"(?i)\bretiros?\s+(?:frontal|lateral|posterior)"),
    ("FOS", r"\bFOS\b|(?i:factor\s+de\s+ocupaci[oó]n)"),
    ("FIS", r"\bFIS\b|(?i:factor\s+de\s+impermeabilizaci[oó]n)"),
    ("acordamiento", r"(?i)acordamiento"), ("galibo", r"(?i)g[aá]libo"),
    ("mayor_aprovechamiento", r"(?i)mayor\s+aprovechamiento"),
    ("tolerancia", r"(?i)car[aá]cter\s+de\s+tolerancia|como\s+tolerancia"),
    ("precario_revocable", r"(?i)precario\s+y\s+revocable"),
    ("regimen_especifico", r"(?i)r[eé]gimen\s+espec[ií]fico"),
    ("decreto_37912", _D37912_RE.pattern),
]]


def _metres(patterns, text: str) -> list[float]:
    out = []
    for pattern in patterns:
        for m in pattern.finditer(text):
            value = float((m.group("m") or m.group("m2")).replace(",", "."))
            if not 2 <= value <= 400:
                continue
            if pattern in _ALT_REG_RES and (_ES_EXCESO_RE.match(text, m.end())
                                            or "basamento" in text[max(0, m.start() - 60):m.end() + 20].lower()):
                continue
            before = text[max(0, m.start() - 90):m.start()]
            breaks = list(_CLAUSE_BREAK_RE.finditer(before))
            if _NOT_HEIGHT_RE.search(before[breaks[-1].end():] if breaks else before):
                continue
            out.append(value)
    return out


def _limite_del_tramo(text: str, propuesta: float) -> float | None:
    """The height limit stated in the same clause as the proposed height: 'superar en 2,30 metros la altura
    reglamentaria en el bloque al frente, alcanzando +18,80 metros' -> 16.5. None when the clauses do not agree."""
    found: set[float] = set()
    for clause in _CLAUSE_BREAK_RE.split(text):
        if propuesta not in _metres(_ALT_PROP_RES, clause):
            continue
        limites, excesos = set(_metres(_ALT_REG_RES, clause)), set(_metres([_ALT_EXCESO_RE], clause))
        if len(limites) == 1:
            found |= limites
        elif not limites and len(excesos) == 1 and propuesta > min(excesos):
            found.add(round(propuesta - excesos.pop(), 2))
    return found.pop() if len(found) == 1 else None


def _padrones(text: str) -> list[str]:
    """The parcels named in running text, in order and without repeats."""
    found: list[str] = []
    for m in ee._PADRON_RE.finditer(text):
        items = re.findall(ee._PADRON_ONE, m.group("list"))
        found += items if m.group("plural") else items[:1]
    found += [m.group(1) for m in _EMPADRONADO_RE.finditer(text)]
    for m in _EMPADRONADOS_RE.finditer(text):
        # '423.133 (antes Nos. 68.441 y 68.442), 170.688': the former numbers are not listed
        found += re.findall(ee._PADRON_ONE, re.sub(r"\([^()]*\)", "", m.group("list")))
    return list(dict.fromkeys(value for value in map(norm_padron, found) if value))


def _ui(match: re.Match | None) -> float | None:
    """The amount in UI of a match of _UI_NUM."""
    number = match and (match.group("n") or match.group("n2"))
    value = norm_monto("UI", number) if number else None
    return float(value.split()[1]) if value else None


def _a_pagar(texto: str, precio: float | None) -> tuple[float | None, float | None, float | None]:
    """(percentage, amount in UI, percentage of the second concept) that the act orders to pay, before any reduction.
    The first percentage is the one of the price in precio_compensatorio; the amount adds both concepts."""
    pagos = list(_A_PAGAR_RE.finditer(texto))
    if not pagos:
        return None, _ui(_A_PAGAR_TODO_RE.search(texto)), None
    pct, *otros = [float(m.group("pct").replace(",", ".")) for m in pagos]
    montos = [_ui(m) for m in pagos]
    if len(pagos) == 1 and montos[0] is None and precio is not None:
        montos = [round(precio * pct / 100, 2)]
    return pct, None if None in montos else round(sum(montos), 2), otros[0] if otros else None


# 'la Cooperativa de Vivienda "Ejemplo 2018"', 'la cooperativa Ejemplo está integrada por ...': the name is the capitalized words
# after it, in the body (the summary is all in capitals).
_COOPERATIVA_RE = re.compile(
    r"(?<!/)\b(?i:cooperativa)(?:\s+(?i:de\s+viviendas?))?\s+(?P<name>[\"“”«]\s*[^\"“”«»\n]{3,50}[\"“”»]"
    r"|[A-ZÁÉÍÓÚÑ][\w.]*(?:\s+(?:(?:de|del|la|las|los|y)\s+)?(?:[A-ZÁÉÍÓÚÑ][\w.]*|(?:19|20)\d\d\b)){0,5})")


def _cooperativa(texto: str) -> str | None:
    """Name of the cooperative that builds: the one the VISTO or the operative part names, else the only one the body names
    and names twice (a neighbour is mentioned once)."""
    def nombres(text):
        found = (re.sub(r"\s+", " ", m.group("name")).strip(' .,"“”«»') for m in _COOPERATIVA_RE.finditer(text))
        return [n for n in found if norm_text(n) not in ("DE VIVIENDA", "DE VIVIENDAS") and not n.isupper()]
    propios, todos = nombres(f"{visto(texto)}\n{operativa(texto)}"), nombres(texto)
    if not propios and (len({norm_text(n) for n in todos}) != 1 or len(todos) < 2):
        return None
    name = max(propios or todos, key=len)
    return f"Cooperativa de Vivienda {name}"


def _urbanismo(resumen: str, texto: str, subtipo: str | None) -> Urbanismo:
    both = f"{resumen}\n{texto}"
    # What the act itself states: summary, VISTO and the operative part. The RESULTANDO is left out of
    # the yes/no questions because the reports in it also describe what complies ('sin superar ...').
    foco = f"{resumen}\n{visto(texto)}\n{operativa(texto)}"
    u = Urbanismo(tipo_modificacion=subtipo or "otros", cooperativa=_cooperativa(texto))
    if u.tipo_modificacion in ("otros", "implantacion"):      # the body may name the channel the summary omits
        body_norm = norm_text(operativa(texto))
        for name, pattern in _SUBTIPO_RULES["excepcion_urbanistica"][:2]:
            if pattern.search(body_norm):
                u.tipo_modificacion = name
                break
    reg = _metres(_ALT_REG_RES, both)
    prop = _metres(_ALT_PROP_RES, both)
    # Several different limits (one per street, or the one of a basement): the one the operative part states, and
    # null when it does not settle it. A guess here would be read as the excess over the limit.
    propio = set(_metres(_ALT_REG_RES, f"{resumen}\n{operativa(texto)}")) or set(reg)
    u.altura_reglamentaria_m = propio.pop() if len(propio) == 1 else None
    prop_acto = _metres(_ALT_PROP_RES, f"{resumen}\n{operativa(texto)}")
    u.altura_propuesta_m = max(prop, default=None)
    if prop and prop_acto and max(prop) - max(prop_acto) < 0.5:      # the same building measured to another point (parapet, slab)
        u.altura_propuesta_m = max(prop_acto)
    if u.altura_reglamentaria_m is None and u.altura_propuesta_m is not None:
        u.altura_reglamentaria_m = (_limite_del_tramo(f"{resumen}\n{operativa(texto)}", u.altura_propuesta_m)
                                    or _limite_del_tramo(both, u.altura_propuesta_m))
    exceso = _metres([_ALT_EXCESO_RE], both)      # a measured excess is a statement of fact wherever it stands
    sobre = (u.altura_propuesta_m or 0) - (u.altura_reglamentaria_m or u.altura_propuesta_m or 0)
    if _SUPERA_RE.search(foco) or exceso or sobre > _VARIACION_MINIMA_M or (
        sobre > 0 and not _VARIACION_MINIMA_RE.search(both)
    ):
        u.supera_altura, u.regimen_altura = True, "apartamiento"
    if _D37912_RE.search(both) and (_D37912_ALTURA_RE.search(both) or u.supera_altura):
        u.supera_altura, u.regimen_altura = True, "decreto_37912"
    niveles = [int(m.group("n")) for m in _NIVELES_RE.finditer(both)]
    u.niveles = max(niveles) if niveles else None
    padrones = _padrones(resumen) or _padrones(texto)
    u.padrones = ",".join(padrones[:12]) or None
    u.precio_compensatorio = _ui(_UI_RE.search(both))
    pct = _EXON_PCT_RE.search(both)
    if pct and "compensatorio" in both.lower():
        u.exoneracion_pct = float(pct.group("n"))
    elif _SIN_PRECIO_RE.search(both) or (
        # What the act grants, in words. Where it also fixes a price, the exemption was of a part that it does not state.
        u.precio_compensatorio is None and _EXON_TOTAL_RE.search(f"{resumen}\n{operativa(texto)}")
    ):
        u.exoneracion_pct = 100.0
    elif reduccion := _REDUCCION_RE.search(f"{resumen}\n{operativa(texto)}"):
        u.exoneracion_pct = float(reduccion.group("n"))
    retorno = _ui(_TASACION_RE.search(operativa(texto)))
    if u.precio_compensatorio is None:
        u.precio_compensatorio = retorno
    elif retorno != u.precio_compensatorio:
        u.precio_compensatorio_2 = retorno
    u.a_pagar_pct, u.a_pagar_ui, u.a_pagar_pct_2 = _a_pagar(operativa(texto), u.precio_compensatorio)
    u.notes = ", ".join(name for name, pattern in _NOTE_CUES if pattern.search(both)) or None
    return u


# --------------------------------------------------------------------------- expropriations

TRAMITES_EXPROPIACION = ("designacion", "modificacion", "indemnizacion", "desafectacion", "otros")
# A column of a table: 'Carpeta Catastral | Nº de Padrón | Área a expropiar'. A cell may have a unit ('94358/002').
_CELDA_PADRON_RE = re.compile(r"(?<![\d/.,])(\d{1,3}(?:\.\d{3})+|\d{1,7})(?:/\d{1,4})?(?![\d.,/])")
_FIN_TABLA_RE = re.compile(r"(?i)^\s*(?:art[ií]culo\b|\d{1,2}\s*[.º°o-])")
_DESTINO_MAS = r"\s*(?:renovaci|rehabilitaci|densificaci)"      # 'renovación, rehabilitación y densificación urbana'
_DESTINO_RE = re.compile(
    r"(?i)\bcon\s+destino\s+(?:al?\s+)?(?:(?:la|el|los|las)\s+)?(?P<d>[^;:\n|]{3,140}?)\s*(?=(?<!\bDr)(?<!\bAv)\.|[;:\n|]|$"
    rf"|,(?!{_DESTINO_MAS})"
    r"|\b(?:ubicad[oa]s?|en\s+el\s+marco|con\s+un\s+[aá]rea|con\s+frente|seg[uú]n|cuya|carpeta|el\s+padr[oó]n|los\s+padrones"
    r"|al\s+padr[oó]n|la\s+fracci[oó]n|el\s+bien)\b)")
_OBRAS_RE = re.compile(r"(?i)\bafectad[oa]s?\s+(?:parcialmente\s+|totalmente\s+)?por\s+(?:las?\s+)?obras?\b(?P<d>[^.;:\n|]{3,600})")
_COMILLAS_RE = re.compile(r"[“\"]([^“”\"]{3,160})[”\"]")


def _padrones_tabla(text: str) -> list[str]:
    """The parcels listed in the 'Padrón' column of the tables of the operative part."""
    found: list[str] = []
    columna = None
    for line in text.split("\n"):
        cells = line.split("|")
        if len(cells) > 1:
            header = next((i for i, cell in enumerate(cells) if re.search(r"(?i)\bpadr[oó]n", cell)), None)
            if header is not None:
                columna = header
            elif columna is not None and columna < len(cells):
                found += _CELDA_PADRON_RE.findall(cells[columna])
        elif _FIN_TABLA_RE.match(line):
            columna = None
    return [value for value in map(norm_padron, found) if value]


def _destino(text: str) -> str | None:
    m = _DESTINO_RE.search(text)
    if m:
        value = m.group("d")
    else:
        m = _OBRAS_RE.search(text)
        if not m:
            return None
        nombres = _COMILLAS_RE.findall(m.group("d"))
        value = "obras: " + "; ".join(dict.fromkeys(nombres)) if nombres else "obras" + m.group("d").split(",")[0]
    value = re.sub(r"\s+", " ", value).strip(" -")
    if value.isupper() or re.match(r"(?i)cartera|renovaci|rehabilitaci", value):      # one spelling, to group by
        value = value.lower()
    return value or None


def _expropiacion(resumen: str, summary: str, texto: str, etapa: str) -> Expropiacion:
    """`summary` is the normalized `resumen`."""
    parte, resumen = (re.sub(r"(?i)\b(padr[oó]n)\s+matriz\b(?=\s+N)", r"\1", part) for part in (operativa(texto), resumen))
    e = Expropiacion()
    if etapa in ("proyecto_decreto", "promulgacion"):
        # 'se designa para expropiar' and the forms the texts have: 'SE DESIGNAN', 'designa ara', 'para ser expropiado'
        e.tramite = "designacion" if re.search(r"\bDESIGN\w*|\bANUENCIA\b|\bPARA EXPROPIA", summary) else "modificacion"
        padrones = _padrones(parte) + _padrones_tabla(parte) or _padrones(resumen)
    else:
        if re.search(r"\bDESAFECTA|SIN EFECTO.{0,120}\bDESIGNACION PARA EXPROPIAR", summary):
            e.tramite = "desafectacion"
        elif re.search(r"\bINDEMNIZACION\b(?! ALGUNA)|\bTASACION", summary):
            e.tramite = "indemnizacion"
        elif re.search(r"^(?:SE )?MODIFICA", summary):
            e.tramite = "modificacion"
        padrones = _padrones(resumen) or _padrones(parte) + _padrones_tabla(parte)
    e.padrones = ",".join(dict.fromkeys(padrones)) or None
    e.destino = _destino(parte) or _destino(resumen)
    return e


# --------------------------------------------------------------------------- action and motive

# accion, by tipo_acto. First match wins; 'otros' when none does.
ACCIONES = {
    "clausura": ("clausura", "levantamiento", "modificacion", "prorroga", "otros"),
    "permiso_transporte": ("transferencia", "formalizacion", "continuidad", "vigencia", "revocacion", "sancion",
                           "vehiculo", "subsidio", "modificacion", "otros"),
}
_ACCION_RULES = {
    "clausura": [
        # 'se levanta provisoriamente ...': the verb at the start is enough, the act is already a closure matter
        ("levantamiento", r"LEVANTA\w* (?:\w+MENTE,? )?(?:DE )?(?:LA )?CLAUSURA|SIN EFECTO (?:LA )?CLAUSURA"
                          r"|^(?:SE )?LEVANTA(?:R|N)?\b"),
        ("modificacion", r"^(?:SE )?(?:MODIFICA|RECTIFICA|AMPLIA)(?:R|N)?\b"),
        ("prorroga", r"\bPR?ORROGA"),
        # 'convalidar la clausura dispuesta por el Servicio ...': the act that makes an inspector's closure firm
        ("clausura", r"\bSE CLAUSURAN?\b|\bCLAUSURAR\b|\bDISPONER? LA CLAUSURA (?:PREVENTIVA|DEFINITIVA|DEL? (?:LA )?(?:ESTABLECIMIENTO|LOCAL|COMERCIO))|\bCONVALIDA\w* (?:LA |LAS )?CLAUSURAS?\b"),
    ],
    "permiso_transporte": [
        # a correction of an earlier resolution is not a new transfer or revocation
        ("modificacion", r"^(?:SE )?(?:MODIFICA|RECTIFICA|AMPLIA)(?:R|N)?\b"),
        ("sancion", r"\bSANCION(?!AD[OA] EL)|\bMULTA|\bSUSPEN(?:DE|SION)"),
        ("revocacion", r"\bREVOCA|\bCADUC|\bDAR DE BAJA\b[^.]{0,60}\bPERMISO"),
        ("formalizacion", r"\bFORMALIZA\w* (?:LA )?TRANSFERENCIA"),
        ("transferencia", r"\bTRANSFERENCIA|\bTRANSFERIR\b|\bSE TRANSFIERE"),
        ("continuidad", r"\bCONTINUIDAD\b"),          # the heirs or co-holders keep the permit
        ("vigencia", r"\bVIGENCIA DEL PERMISO|\bMANT\w+ (?:LA )?VIGENCIA"),
        ("subsidio", r"\bSUBSIDIO|\bEL PAGO DE\b"),
        ("vehiculo", r"SUSTITUCION DEL? VEHICULO|\bDESAFECTA|DEPOSITO DE (?:LAS? )?(?:MATRICULAS?|CHAPAS?)|\bAFECTAR\b"),
    ],
}
_ACCION_RULES = {t: [(a, re.compile(p)) for a, p in rules] for t, rules in _ACCION_RULES.items()}


def _accion(tipo: str, body: str) -> str | None:
    """`body` is the normalized summary without its label. None for the kinds of act that have no action."""
    rules = _ACCION_RULES.get(tipo)
    if rules is None:
        return None
    for accion, pattern in rules:
        if pattern.search(body):
            return accion
    return "otros"


# Why an establishment is closed. Read in the summary and the RESULTANDO (the reports that ask for the closure).
# Order matters: the specific habilitation or risk first, the generic 'no habilitation' last.
MOTIVOS_CLAUSURA = ("habilitacion_alimentaria", "espectaculos_publicos", "ruidos_molestos", "seguridad",
                    "uso_no_autorizado", "falta_habilitacion", "otros")
_MOTIVO_CLAUSURA_RULES = [(m, re.compile(p)) for m, p in [
    ("habilitacion_alimentaria", r"\bRUNAEV\b|REGULACION ALIMENTARIA|BROMATOLOG|REGISTRO UNICO NACIONAL DE ALIMENTOS"),
    ("espectaculos_publicos", r"ESPECTACULOS? PUBLICOS?"),
    ("ruidos_molestos", r"RUIDOS? MOLESTOS?|\bACUSTIC|\bSONOR"),
    ("seguridad", r"\bRIESGO|\bPELIGRO|\bINCENDIO|\bMAL ESTADO\b|\bRUINOS|\bDERRUMBE|GAS LICUADO"),
    ("uso_no_autorizado", r"VIABILIDAD DE USO|USO DEL SUELO|NORMATIVA DE CARGAS|USO NO (?:AUTORIZADO|ADMITIDO)"
                          r"|USO PREFERENTE|INCOMPATIBILIDAD DE LA ACTIVIDAD"),
    ("falta_habilitacion", r"\bHABILITACI|DOCUMENTACION (?:HABILITANTE|REQUERIDA)|\bSIN (?:LOS? )?PERMISOS?\b|CLANDESTIN"),
]]
_RESULTANDO_RE = re.compile(r"\bRESULTANDO\b(?P<part>.*?)(?:\bCONSIDERANDO\b|\bRESUELVE\b|$)", re.S)


def _motivo_clausura(summary: str, texto: str) -> str:
    """The reason the summary states; only when it states none, the one of the RESULTANDO, whose reports describe other
    defects too ('por falta de documentación habilitante' over a report that mentions noise is a missing permit)."""
    found = _RESULTANDO_RE.search(texto[:9000])
    cuerpo = norm_text(found.group("part") if found else "")
    resumen = _motivo_en(summary)
    if resumen is None:
        return _motivo_en(cuerpo) or "otros"
    return resumen


def _motivo_en(text: str) -> str | None:
    return next((motivo for motivo, pattern in _MOTIVO_CLAUSURA_RULES if pattern.search(text)), None)


# Legal ground of an observed expense: the article(s) the Tribunal de Cuentas' delegate cites when observing.
# Art. 211 B of the Constitution and Art. 114 TOCAF, cited to reiterate, are the mechanism and never a ground:
# 211 counts only where the observation itself invokes it ('principio de ejecución').
MOTIVOS_GASTO = ("tocaf_33", "tocaf_13", "tocaf_15", "tocaf_otro", "constitucion_86", "constitucion_211_ejecucion",
                 "digesto_d30", "observacion_previa", "no_indicado")
# 'observó el gasto', 'dispuso observar', 'es observable', 'gasto observado por' (with the typos the texts have:
# 'obervó'), and 'por contravenir lo dispuesto en ...' wherever it stands
_OBSERVA_RE = re.compile(r"(?i)\bobs?erv(?:[oó]|a|an|ar|aron|able|ad[oa]s?|aci[oó]n|aciones)\b|\bcontraven\w+")
_INFRINGE_RE = re.compile(r"(?i)contraven|principio\s+de\s+ejecuci[oó]n|\bapart(?:ado|[aá]ndose)|\bincumpl")
# 'gasto observado de acuerdo a lo previsto en el artículo 211 ...': the reiteration clause, not the ground
_MECANISMO_RE = re.compile(
    r"(?i)^\w+,?\s+(?:de\s+conformidad|de\s+acuerdo|al\s+amparo|conforme|seg[uú]n|en\s+virtud\s+de\s+lo\s+(?:previsto|dispuesto))"
)
_MOTIVO_END_RE = re.compile(r"(?i);|\bCONSIDERANDO\b|\bRESUELVE\b|\breiter|\bal\s+amparo\s+de\b")
_ART_N = r"(?:D\.\s?)?\d{1,3}(?![\d.:,]\d)"
_ART_RE = re.compile(
    r"(?i)\bart(?:[ií]culos?|s?\b\.?)\s*(?:N\S{0,3}\s*)?(?P<list>" + _ART_N + r"(?:\s?[º°])?(?:\s*\([^)]{0,40}\))?"
    r"(?:\s*(?:,|y|e)\s+(?:(?:el|los)\s+)?(?:art\S*\s*)?(?:N\S{0,3}\s*)?" + _ART_N + r"(?:\s?[º°])?(?:\s*\([^)]{0,40}\))?)*)"
)
# The delegate's own annotation of the ground, wherever it stands: 'por el artículo 33 del TOCAF (Procedimiento)',
# 'por el Art. 13 (Ejercicio) del TOCAF', '... 86 de la Constitución (Gasto no previsto en el presupuesto)'. The gloss
# is what tells it from article 33 cited as the basis of a purchase ('al amparo del artículo 33, literal D'), so it
# must follow the article or the name of the norm at once.
_MOTIVO_GLOSA_RE = re.compile(
    r"(?i)\bpor\s+(?:el\s+|los\s+)?art(?:[ií]culos?|s?\b\.?)\s*(?:N\S{0,3}\s*)?\d{1,3}(?:\s?[º°])?\s*"
    r"(?:(?:del\s+TOCAF|del\s+Texto\s+Ordenado[^;()]{0,70}|de\s+la\s+Constituci[oó]n(?:\s+de\s+la\s+Rep[uú]blica)?)\s*)?"
    r"\(\s*(?:(?:procedimiento|ejercicio|disponibilidad|d[eé]ficit|imputaci[oó]n|principio\s+de\s+ejecuci[oó]n)\s*\)"
    r"|gasto\s+no\s+previsto\b[^)]{0,40}\))"
)
_OBS_PREVIA_RE = re.compile(
    r"(?i)\bya\s+observad[oa]|\bobservad[oa]\s+(?:oportunamente|anteriormente|previamente)"
    r"|deriva\s+de\s+un\s+(?:contrato|procedimiento|gasto)[^;]{0,80}?\bobservad"
)


def motivos_gasto(texto: str | None) -> list[str]:
    """The grounds the text gives for the observation, as codes of MOTIVOS_GASTO (['no_indicado'] when none)."""
    text = (texto or "").replace("\u00a0", " ")
    found: list[str] = []

    def add(code: str) -> None:
        if code not in found:
            found.append(code)

    starts = sorted([(m.start(), m.end(), False) for m in _OBSERVA_RE.finditer(text)]
                    + [(m.start(), m.end(), True) for m in _MOTIVO_GLOSA_RE.finditer(text)])
    for start, stop, glosa in starts:
        clause = text[start: start + 700]
        if not glosa and _MECANISMO_RE.match(clause):
            continue
        end = _MOTIVO_END_RE.search(clause, stop - start)
        clause = clause[: end.start()] if end else clause
        infringe = _INFRINGE_RE.search(clause)
        if _OBS_PREVIA_RE.search(clause):
            add("observacion_previa")
        for art in _ART_RE.finditer(clause):
            for raw in re.findall(_ART_N, art.group("list")):
                number = re.sub(r"\s", "", raw).upper()
                if number == "211" and infringe:        # the observation itself invokes it
                    add("constitucion_211_ejecucion")
                if number in ("211", "114"):
                    continue
                if number.startswith("D."):
                    if number == "D.30":        # Digesto, Vol. III: hiring outside the staff rules
                        add("digesto_d30")
                elif number == "86":
                    add("constitucion_86")
                elif number in ("33", "13", "15"):
                    add(f"tocaf_{number}")
                else:
                    add("tocaf_otro")
    order = {code: i for i, code in enumerate(MOTIVOS_GASTO)}
    return sorted(found, key=order.__getitem__) or ["no_indicado"]


# --------------------------------------------------------------------------- public API

# What an access-to-information request is about, by the words of the request (the first RESULTANDO: the summary has only the
# file number). Keywords, not a reading: the subject named first wins; spending only when no other subject is named.
_TEMAS_PEDIDO = [(name, re.compile(pattern)) for name, pattern in [
    ("transito_y_transporte", r"\b(?:MULTAS?|INFRACCION\w*|TRANSITO|TRANSPORTE|OMNIBUS|BUS(?:ES)?|TAXI\w*|TAXIMETRO\w*|REMISES?|STM|CICLOVIAS?|BICISENDAS?|"
                              r"SEMAFORO\w*|RADAR\w*|ESTACIONAMIENTO\w*|VEHICUL\w*|MATRICULAS?|CONDUCIR|PASAJEROS|CAMION\w*|SINIESTRO\w*|MOVILIDAD|PARADAS?|VIAL(?:ES|IDAD)?|PEATONAL\w*|VELOCIDAD|CONDUCTOR\w*)\b"),
    ("personal_y_cargos", r"\b(?:FUNCIONARI[OA]S?|CARGOS?|CONCURSOS?|SUELDOS?|SALARI\w+|REMUNERACION\w*|TELETRABAJO|JUBILA\w+|SUMARIOS?|ESCALAFON|PASANT\w+|"
                          r"PASES? EN COMISION|BECARI\w+|HORAS EXTRAS?|VACANTES?|LLAMADOS?|CARRERA|RECURSOS HUMANOS)\b"),
    ("construccion_y_predios", r"\b(?:PADRON(?:ES)?|INMUEBLES?|CONSTRUCCION(?:ES)?|PLANOS?|EDIFICI\w+|EDIFICACION\w*|OBRAS?|FINCAS?|VIVIENDAS?|PREDIOS?|TERRENOS?|"
                               r"PROPIEDAD HORIZONTAL|FRACCIONAMIENTO\w*|ASENTAMIENTO\w*|PAVIMENT\w+|VEREDAS?|CONTRALOR DE LA EDIFICACION|ALTURAS?)\b"),
    ("locales_y_actividades", r"\b(?:HABILITACION(?:ES)?|LOCAL(?:ES)?|ESTABLECIMIENTOS?|COMERCI\w+|RUIDOS?|CLAUSURA\w*|FERIAS?|FERIANTES?|BROMATOLOG\w+|ALIMENT\w+|"
                              r"RESTAURANT\w*|BOLICHES?|PUBLICIDAD|PUBLICITARI\w+|VENTA AMBULANTE)\b"),
    ("ambiente_y_limpieza", r"\b(?:RESIDUOS?|LIMPIEZA|BASURA|CONTENEDOR\w*|ARBOL\w*|PODA|SANEAMIENTO|COLECTOR\w*|CONTAMINA\w+|AMBIENTAL\w*|PLAYAS?|ARROYOS?|AGUAS?|EMISION\w*|RECICLA\w+|ANIMALES|FUMIGA\w+|TILOS?)\b"),
    ("cultura_espacios_y_eventos", r"\b(?:EVENTOS?|CULTURA\w*|TEATROS?|MUSEOS?|CARNAVAL|ESPECTACUL\w+|SHOWS?|PARQUES?|PLAZAS?|ALUMBRADO|LUMINARIAS?|CAMARAS?|DEPORT\w+|ESTADIOS?|VELODROMO|CASINOS?|HOTEL|TURIS\w+|CEMENTERIOS?|NECROPOLIS)\b"),
    ("tributos_y_deudas", r"\b(?:CONTRIBUCION INMOBILIARIA|PATENTES?|TRIBUT\w+|DEUDAS?|ADEUDOS?|TASAS?|EXONERA\w+|IMPUESTOS?)\b"),
    ("social_y_salud", r"\b(?:POLICLINICAS?|SALUD|VIOLENCIA|GENERO|DISCAPACIDAD|SITUACION DE CALLE|VULNERABILIDAD|INFANCIA\w*|JUVENTUD\w*|PROGRAMA ABC|PLAN ABC|BECAS?)\b"),
]]
_TEMA_GASTO_RE = re.compile(r"\b(?:LICITACION\w*|LICITATORI\w+|CONTRAT\w+|GASTOS?|GASTO|COSTOS?|PRESUPUEST\w+|PROVEEDOR\w*|MONTOS?|PAGOS?|COMPRAS?|ADJUDICA\w+|INGRESOS|RECAUDA\w+|CONVENIOS?|FIDEICOMISOS?|INVERSION\w*)\b")
_TEMA_DOCUMENTO_RE = re.compile(r"\b(?:EXPEDIENTES?|RESOLUCION(?:ES)?|ACTUACIONES)\b")
TEMAS_PEDIDO = (*(name for name, _ in _TEMAS_PEDIDO), "compras_y_presupuesto", "un_expediente_o_resolucion", "otros")
_PEDIDO_RE = re.compile(r"\bRESULTANDO\b(.*?)(?=\s2\W{0,3}[O0]?\W{0,3}\)|\bCONSIDERANDO\b|\bRESUELVE\b|$)", re.S)
# The office that keeps the file or answers, and who is asked: not what is asked for.
_PEDIDO_OFICINA_RE = re.compile(r"\b(?:DIVISION|DEPARTAMENTO|DIRECCION|JUNTA|SECRETARIA|PROSECRETARIA)\b"
                                r"(?: (?!(?:SOBRE|RESPECTO|ACERCA|POR|PARA|EN|QUE|CON|SI|SE|REFERENT\w*|REFERID\w+|RELACIONAD\w+|RELATIV\w+|VINCULAD\w+)\b)[A-Z]+){1,5}")


def tema_pedido(texto: str | None) -> str | None:
    """The class of what an access-to-information request asks for. None when the text has no request."""
    found = _PEDIDO_RE.search(norm_text(texto or ""))
    if found is None:
        return None
    pedido = _PEDIDO_OFICINA_RE.sub(" ", found.group(1))
    hits = [(m.start(), name) for name, pattern in _TEMAS_PEDIDO if (m := pattern.search(pedido))]
    if hits:
        return min(hits)[1]
    if _TEMA_GASTO_RE.search(pedido):
        return "compras_y_presupuesto"
    return "un_expediente_o_resolucion" if _TEMA_DOCUMENTO_RE.search(pedido) else "otros"


def decreto_promulgado(summary: str, texto: str) -> tuple[str | None, str | None]:
    """(number, disagreement) of the decree that an act promulgates. The summary, the VISTO ('el Decreto N.º ... sancionado por la
    Junta') and the RESUELVE each print it, and one of them can have a slip. The summary stands when the RESUELVE repeats it; if not,
    the VISTO rules: in the ten acts found (of 1,382) it was the right one every time, the RESUELVE in six, the summary in three
    (the other number was of another decree). An act can promulgate two decrees: the summary only has to name one of them."""
    def numeros(text: str) -> list[str]:
        return [m.group("n").replace(".", "") for m in _DECRETO_RE.finditer(text)]

    def first(text: str) -> str | None:
        return next(iter(numeros(text)), None)

    dispone = numeros(norm_text(operativa(texto)))
    partes = {"resumen": first(summary), "visto": first(norm_text(visto(texto))), "resuelve": dispone[0] if dispone else None}
    resumen, del_visto, resuelve = partes.values()
    if not dispone or resumen is None or resumen in dispone:
        return resumen or first(norm_text(texto[:1500])), None
    return del_visto or resuelve, "; ".join(f"{parte} {numero}" for parte, numero in partes.items() if numero)


def caso_clave(expediente: str | None, decreto: str | None, numero: str | None) -> str:
    """Key shared by every resolution of one real-world case.

    The expediente comes first because a proyecto de decreto and its promulgation carry the same
    one (the proyecto has no decree number yet); then the decree number; then the resolution itself.
    """
    exp = norm_expediente(expediente)
    if exp:
        return f"EXP:{exp}"
    if decreto:
        return f"DEC:{decreto}"
    return f"RES:{norm_resolucion(numero) or (numero or '').strip() or '?'}"


def classify(*, numero: str | None, resumen: str | None, texto: str | None, tema: str | None = None,
             expediente: str | None = None, has_fines_table: bool = False) -> Acto:
    resumen = (resumen or "").replace("\u00a0", " ")
    texto = (texto or "").replace("\u00a0", " ")
    summary = norm_text(resumen)
    tema_n = norm_text(tema or "")
    label, body = split_label(summary)
    organo = organo_emisor(numero)
    reglas: list[str] = []

    etapa = _etapa(summary, tema_n, organo, "" if has_fines_table else norm_text(operativa(texto)))
    tipo, subtipo, rule, source = _tipo(summary, label, tema_n, has_fines_table)
    if tipo == "multa" and _DELEGA_MULTAS_RE.search(summary):
        tipo, subtipo, rule, source = "otros", None, "tipo:delega_multas", ""
    if tipo == "otros" and etapa in ("proyecto_decreto", "promulgacion"):
        tipo, rule, source = etapa, f"tipo:etapa:{etapa}", "resumen"
    if (tipo in ("proyecto_decreto", "promulgacion") or (tipo == "urbanismo_otros" and etapa in ("proyecto_decreto", "promulgacion"))) \
            and _URBANISTICA_CUERPO_RE.search(norm_text(f"{visto(texto)}\n{operativa(texto)}")):
        tipo, subtipo, rule, source = "excepcion_urbanistica", None, "tipo:cuerpo:urbanistica", "cuerpo"
    reglas.append(rule)
    if tipo == "multas_transito_lote":
        etapa = "delegada" if organo != "INTENDENTE" else "directa"
    subtipo = _subtipo(tipo, summary, tema_n, subtipo)

    if tipo == "multas_transito_lote":
        resultado, rule = "sanciona", "res:planilla"
    else:
        resultado, rule = _resultado(body, tipo, etapa)
        if resultado == "otros" and label:
            resultado, rule = _resultado(summary, tipo, etapa)
        if resultado == "otros" and _FORMALIZA_RE.search(body):
            resultado, rule = "autoriza", "res:formaliza"
        if tipo == "acceso_informacion":
            resultado, rule = _resultado_acceso(resultado, rule, body, texto)
        if tipo == "multa" and etapa != "proyecto_decreto":
            resultado, rule = _resultado_multa(resultado, rule, texto)
    reglas.append(rule)

    acto = Acto(organo_emisor=organo, tipo_acto=tipo, subtipo=subtipo, etapa=etapa, resultado=resultado)
    if tipo in _CON_EFECTO:
        acto.efecto = _EFECTO_POR_RESULTADO.get(resultado)
        if rule.startswith("res:deja_sin_efecto+autoriza") or resultado in ("deja_sin_efecto", "modifica") and _OTORGA_DE_NUEVO_RE.search(body):
            acto.efecto = "reemplaza"
    if tipo == "acceso_informacion":
        acto.tema_pedido = tema_pedido(texto)
    acto.accion = _accion(tipo, body)
    if acto.accion == "otros" and label:    # 'CLAUSURAR EL LOCAL SITO EN BVAR. ...': the verb went into a false label
        acto.accion = _accion(tipo, summary)
    if tipo == "clausura":
        if acto.accion == "clausura":       # a lifting or an amendment takes the reason of its closure (facts.link)
            acto.motivo = _motivo_clausura(summary, texto)
    elif tipo == "multa":
        acto.motivo = subtipo
    elif tipo == "reiteracion_gasto":
        acto.motivos = motivos_gasto(texto)
        acto.motivo = ",".join(acto.motivos)

    if etapa == "promulgacion":
        acto.decreto_numero, acto.decreto_discrepancia = decreto_promulgado(summary, texto)
        if acto.decreto_discrepancia:
            reglas.append("decreto:difiere")
        origin = _ORIGEN_PROMULGACION_RE.search(texto) or _ORIGEN_PROMULGACION_RE.search(resumen)
        if origin:
            acto.resolucion_origen = norm_resolucion(origin.group("n"))
            reglas.append("origen:promulgacion")
    own = norm_resolucion(numero)
    if acto.resolucion_origen is None and (
        resultado in ("modifica", "deja_sin_efecto", "revoca", "prorroga")
        or tipo in ("reiteracion_gasto", "recurso") or "deja_sin_efecto" in rule
        or acto.accion in ("levantamiento", "modificacion", "prorroga")
        # a project that annuls or amends an earlier one ('se deja sin efecto la Resolución X y se remite ...')
        or (etapa == "proyecto_decreto" and _MODIFY_START_RE.match(body))
    ):
        for m in _RES_CITE_RE.finditer(summary):
            cited = norm_resolucion(m.group("n"))
            if cited and cited != own:
                acto.resolucion_origen = cited
                reglas.append("origen:resumen")
                break

    monto_en_conflicto = False
    numeral1 = dispositivo(texto) if tipo != "multas_transito_lote" else ""
    if tipo in _MONTO_TIPOS:
        found = _principal_monto(resumen, tipo)
        tag = "monto:resumen"
        if found is None and numeral1:
            found, tag = _principal_monto(numeral1, tipo), "monto:dispositivo"
        if found and tipo == "multa" and tag == "monto:resumen" and resultado != "deja_sin_efecto":
            # the summary and the RESUELVE part state one different amount each: the operative text is what was fined
            del_acto = _ur_distintas(numeral1)
            if len(del_acto) == 1 and len(_ur_distintas(resumen)) == 1 and del_acto != {found[0]}:
                found, tag, monto_en_conflicto = (del_acto.pop(), "UR"), "monto:dispositivo_difiere_del_resumen", True
        if found and tipo == "multa" and resultado in ("sanciona", "remite_junta") and not monto_en_conflicto:
            varias = _varias_multas(summary)
            if varias:
                acto.n_multas, found, tag = varias[0], (varias[1], "UR"), f"{tag};monto:varias"
        if found:
            acto.monto, acto.moneda = found
            reglas.append(tag)
    if tipo in ("adjudicacion", "reiteracion_gasto"):
        acto.reparto = reparto(numeral1) if tipo == "adjudicacion" else _reparto_gasto(numeral1, texto, acto.monto)
        if acto.reparto:                    # the amount of the act is that of all its suppliers, not of the first one
            total, moneda = round(sum(parte[2] for parte in acto.reparto), 2), acto.reparto[0][3]
            if acto.monto is None or acto.moneda == moneda and (acto.monto < total or acto.monto in {parte[2] for parte in acto.reparto}):
                if acto.monto != total:
                    reglas.append("monto:suma_de_adjudicatarios")
                acto.monto, acto.moneda = total, moneda
    if tipo == "reiteracion_gasto" and not acto.reparto and (sumas := _SUMAS_RE.search(resumen)):
        varias = [f for f in _montos(resumen) if f[0] >= sumas.start()]         # 'las sumas de $ A y $ B a favor de ...'
        if len(varias) > 1 and len({f[1] for f in varias}) == 1 and (acto.monto, acto.moneda) == (varias[0][2], varias[0][1]):
            acto.monto = round(sum(f[2] for f in varias), 2)
            reglas.append("monto:varias_sumas")
    if tipo == "reiteracion_gasto":         # one expense of several companies, with or without the amount of each
        acto.conjunta = len(acto.reparto) > 1 or bool(_VARIAS_EMPRESAS_RE.search(summary)) and not _CONTRATAR_EMPRESAS_RE.search(summary)
    if tipo == "multa":
        if acto.n_multas is None and resultado in ("sanciona", "remite_junta") and not _MULTAS_SIN_NUMERO_RE.search(summary):
            acto.n_multas = 1
        acto.reaplica = resultado in ("deja_sin_efecto", "modifica") and bool(_REAPLICA_RE.search(summary))
    if tipo in ("adjudicacion", "multa", "reiteracion_gasto", "pago", "recurso"):
        acto.licitacion = _licitacion(resumen) or (_licitacion(numeral1) if tipo == "adjudicacion" else None)

    if tipo not in ("multas_transito_lote", "acceso_informacion", "datos_personales", "reglamentacion"):
        chosen, rut, n_people = _parties(resumen, tipo, texto, subtipo)
        tag = "parte:resumen"
        if chosen is None and numeral1 and tipo in _ORG_FIRST | {"reiteracion_gasto"}:
            chosen, rut2, _ = _parties(numeral1, tipo)
            rut, tag = rut or rut2, "parte:dispositivo"
        elif chosen is not None and rut is None and numeral1 and tipo in _ORG_FIRST:
            again, rut2, _ = _parties(numeral1, tipo)       # the RUT is usually only in the RESUELVE part
            if again is None or _same_name(again.valor_norm, chosen.valor_norm):
                rut = rut2
        if tipo == "prescripcion":
            pide = _peticionario(texto)
            if pide is not None:
                if chosen is None or not _same_name(pide.valor_norm, chosen.valor_norm):
                    rut = None
                chosen, tag = pide, "parte:visto"
        if chosen is not None:
            acto.beneficiario_nombre = chosen.nombre
            acto.beneficiario_key = (chosen.tipo, chosen.valor_norm)
            reglas.append(tag)
        if rut and (chosen is None or chosen.tipo == "organizacion" or tipo in _ORG_FIRST):
            acto.beneficiario_rut = rut
        if tipo in _STAFF_TIPOS or tipo == "sumario":
            if _MANY_RE.search(summary):
                reglas.append("personas:varias")
            elif n_people:
                acto.n_personas = n_people

    if tipo == "excepcion_urbanistica":
        acto.urbanismo = _urbanismo(resumen, texto, subtipo)
        if subtipo is None and acto.urbanismo.tipo_modificacion != "otros":
            acto.subtipo = acto.urbanismo.tipo_modificacion

    if tipo == "expropiacion":
        acto.expropiacion = _expropiacion(resumen, summary, texto, etapa)

    acto.caso_clave = caso_clave(expediente, acto.decreto_numero, numero)
    if tipo == "otros":
        acto.confianza = "baja"
    elif source in ("tema", "cuerpo") or resultado == "otros" or monto_en_conflicto:
        acto.confianza = "media"
    else:
        acto.confianza = "alta"
    acto.reglas = reglas
    return acto
