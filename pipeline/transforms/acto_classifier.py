"""Rule-based classification of what a resolution does (extractor 'facts-v1').

Input: numero, tema, resumen, texto, expediente. Output: one `Acto` (and an `Urbanismo` for the
building-parameter cases). No model, no database: regex over the official one-line summary first
(it starts with the kind of act), the tema only as a fallback, and the body for the few fields the
summary does not carry (heights, the amount and beneficiary in numeral 1 of the RESUELVE, the
resolution a promulgation comes from).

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

EXTRACTOR = "facts-v1"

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
    notes: str | None = None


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


# --------------------------------------------------------------------------- helpers

def organo_emisor(numero: str | None) -> str:
    parts = re.sub(r"\s", "", numero or "").split("/")
    return parts[2] if len(parts) == 3 and parts[2].isdigit() else "INTENDENTE"


_LABEL_RE = re.compile(r"^(?P<label>[A-Z][A-Z /]{1,44}?)\s*[-:.;]+\s*(?=\S)")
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
    m = _LABEL_RE.match(summary)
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


# --------------------------------------------------------------------------- stage

_PROMULGA_RE = re.compile(
    r"\bSE PROMULGA\b|\bPROMU?GLA\b|\bPROMULGAR (?:EL|LOS) DECRETO|FICTAMENTE PROMULGAD|^PROMULGACION\b"
)
_PROYECTO_RE = re.compile(
    r"PROYECTO DE DECRETO|\bANUENCIA\b.{0,40}\bJUNTA\b|\bSOLICIT\w+ ANUENCIA|REMIT\w+ A (?:CONSIDERACION DE )?LA JUNTA"
)


def _etapa(summary: str, tema: str, organo: str) -> str:
    if not _MODIFY_START_RE.match(split_label(summary)[1]) or summary.startswith("PROMULGACION"):
        if _PROMULGA_RE.search(summary):
            return "promulgacion"
        if _PROYECTO_RE.search(summary) or summary.startswith("PROYECTO"):
            return "proyecto_decreto"
        if tema.startswith("PROMULGACION"):
            return "promulgacion"
        if tema.startswith("PROYECTOS DE DECRETO") or tema == "PROYECTO DE DECRETO":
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
    ("REGLAMENTACION", "reglamentacion", None, r"^REGLAMENT|^TARIFAS?$"),
    ("REVOCACION STX", "permiso_transporte", "taxi", r"\bSTX\b|^PERMISOS? DE TAXI"),
]]

# (name, tipo, subtipo, regex over the whole normalized summary). First match wins.
_SUMMARY_RULES = [(n, t, s, re.compile(p)) for n, t, s, p in [
    ("planilla", "multas_transito_lote", None, r"CUYA MATRICULA SE DETALLA|MATRICULAS? SE DETALLAN? EN LA SIGUIENTE PLANILLA"),
    ("datos personales", "datos_personales", None, r"(?:SUPRIMIR|DISOCIAR) (?:LOS DATOS|LA RESOLUCION|EL NOMBRE)|DATOS PERSONALES CONTENIDOS"),
    ("acceso informacion", "acceso_informacion", None, r"ACCESO A LA INFORMACION"),
    ("recurso", "recurso", None,
     r"\bRECURSOS? (?:DE (?:REPOSICION|APELACION|REVOCACION|ANULACION)|JERARQUICOS?|INTERPUESTOS?|PRESENTADOS?|ADMINISTRATIVOS?)"
     r"|\bPETICION(?:ES)? ADMINISTRATIVAS?|\bPETICION (?:DEDUCIDA|PROMOVIDA|FORMULADA|PRESENTADA)|EFECTO SUSPENSIVO DEL RECURSO"),
    ("reitera gasto", "reiteracion_gasto", None, r"\bREITERA\w* (?:LA TOTALIDAD DEL |EL |LOS |UN |LA TOTALIDAD DE LOS )?(?:GASTO|PAGO)"),
    ("denuncia", "accion_judicial", None, r"\bDENUNCIA (?:PENAL|ANTE)|ESPIROMETRIA|ORDEN DE ALLANAMIENTO|ACCIONES? JUDICIAL"),
    ("disciplina", "sumario", None,
     r"\bSUMARIO|INVESTIGACION ADMINISTRATIVA|\bSE SANCIONA A|SUSPENSION,? SIN GOCE|UNIDAD DE INSTRUCCION ESPECIALIZADA|\bDESTITU"),
    ("clausura", "clausura", None, r"\bSE CLAUSURA\b|\bCLAUSURAR\b|LEVANTA\w* (?:DE )?(?:LA )?CLAUSURA"),
    ("multa", "multa", None, r"\b(?:APLICA\w*|IMPONE\w*) (?:UNA? |LAS? )?MULTAS?\b|\bMULTAS? DE (?:UR\b|U\.R|\d|\$)"),
    ("viabilidad", "viabilidad_uso", None, r"VIABILIDAD(?:ES)? DE USOS?"),
    ("urbanistica", "excepcion_urbanistica", None,
     r"PUNTO DE VISTA URBAN|MODIFICACION (?:CUALIFICADA|SIMPLE) DEL PLAN|APARTAMIENTOS? NORMATIVOS?"
     r"|ALTURA (?:MAXIMA )?REGLAMENTARIA|MAYOR APROVECHAMIENTO|PRECIO COMPENSATORIO|\bIMPLANTA(?:CION|R)\b"
     r"|CARACTER DE TOLERANCIA|COMO TOLERANCIA|\bRETIROS? (?:FRONTAL|LATERAL|POSTERIOR)|FACTOR DE OCUPACION"
     r"|\bFOS\b|EXCEPCION(?:ES)? A LA NORMATIVA|\bGALIBO"),
    ("expropiacion", "expropiacion", None, r"\bEXPROPIA"),
    ("nomenclatura", "nomenclatura", None, r"DESIGNA\w* CON EL NOMBRE|\bNOMENCLATURA|\bCON EL NOMBRE DE\b"),
    ("taxi", "permiso_transporte", "taxi", r"PERMISO\w* (?:DE |PARA )?(?:LA PRESTACION|TAXI)|\bSTX\b"),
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
     r"|CONCESION DE USO|CESION DE CREDITOS|MUTUO DISENSO|ACUERDO DE COOPERACION|ACEPTA\w* LA DONACION"),
    ("pago", "pago", None,
     r"\bPAGOS?\b|\bTRANSFERENCIAS?\b|APOYO ECONOMICO|PARTIDAS? ESPECIAL|AYUDA ECONOMI|\bDEVOLUCION\b"
     r"|(?:AUTORIZA\w*|CONVALIDA\w*) EL GASTO|\bVIATICO|\bSUBSIDIO|CREDITO PRESUPUESTAL"),
    ("permiso comercial", "permiso_comercial", None,
     r"PERMISOS? (?:PERSONAL )?(?:DE )?(?:HABILITACION|EXPLOTACION|COMERCIALIZACION)|\bPUESTOS? DE VENTA|\bFERIAS?\b"
     r"|ESCAPARATE|\bQUIOSCO|VENTA CALLEJERA|\bPERMISARI"),
    ("espacio publico", "espacio_publico", None, r"USO DE(?:L| LOS)? ESPACIOS? PUBLICOS?|OCUPACION DEL ESPACIO PUBLICO"),
    ("llamado", "llamado_concurso", None,
     r"\bLLAMADO\b|BASES QUE REGIRAN|LISTAS? DE PRELACION|FALLO DEL (?:JURADO|EQUIPO)|\bGANADORES\b|\bCONCURSO\b"),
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
    ("adjudicacion", None, r"^ADJUDICACI|^AMPLIACIONES$"),
    ("pago", "ayuda_economica", r"^AYUDA E"),
    ("pago", "viatico", r"^VIATICOS?$"),
    ("pago", None, r"\bPAGOS?\b|^PARTIDAS ESPECIALES|^APOYO ECONOMICO"),
    ("convenio", None, r"^CONVENIO|^CONTRATOS DE COMODATO|^CESION DE CREDITOS|^DONACION"),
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
    "recurso": [("reposicion", r"RECURSOS? DE REPOSICION"), ("apelacion", r"RECURSOS? DE APELACION"),
                ("peticion", r"\bPETICION"), ("revocacion", r"RECURSOS? DE REVOCACION")],
    "exoneracion": [("precio_compensatorio", r"PRECIO COMPENSATORIO"),
                    ("contribucion_inmobiliaria", r"CONTRIBUCION INMOBILIARIA"),
                    ("patente", r"PATENTE"), ("espectaculos_publicos", r"ESPECTACULOS PUBLICOS"),
                    ("multa", r"\bMULTA"), ("uso_sala", r"USO DE (?:LA|LAS) SALAS?|ARRENDAMIENTO"),
                    ("tasas", r"\bTASAS?\b|TARIFA|SANEAMIENTO"), ("documentos_vehiculares", r"IDENTIFICACION VEHICULAR|PLACAS")],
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
              ("contrato", r"PLIEGO|LICITACION|CONTRAT"), ("publicidad", r"PUBLICI|CARTEL")],
    "clausura": [("preventiva", r"PREVENTIVA"), ("definitiva", r"DEFINITIVA")],
    "convenio": [("cesion_creditos", r"CESION DE CREDITOS"), ("comodato", r"COMODATO"),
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
    return default


# --------------------------------------------------------------------------- resultado

# Negative forms first: their spans mask the positive forms they contain.
_NEGATIVE = [(n, re.compile(p)) for n, p in [
    ("no_hace_lugar", r"\bNO (?:SE )?HACE\w* LUGAR|\bNO HA LUGAR|\bSE DESESTIMAN?\b|\bDESESTIMAR\b|\bSE RECHAZAN?\b|\bRECHAZAR\b"),
    ("no_accede", r"\bNO (?:SE )?ACCEDE\w*"),
    ("deniega", r"\bNO (?:SE )?AUTORIZA\w*|\bSE DENIEGAN?\b|\bDENEGAR\b|\bNO (?:SE )?APRUEBA\w*|\bNO (?:SE )?CONCEDE\w*|\bNO (?:SE )?OTORGA\w*"),
]]
_SPECIFIC = [(n, re.compile(p)) for n, p in [
    ("parcial", r"\b(?:SE )?HACE\w* LUGAR,? PARCIALMENTE|\b(?:SE )?ACCEDE\w* PARCIALMENTE|\bPARCIALMENTE (?:A|AL) (?:LA |EL |LO )?(?:SOLICITUD|RECURSO|PETICION|PETICIONADO)"),
    ("hace_lugar", r"\b(?:SE )?HACE\w* LUGAR\b|\bHACER LUGAR\b"),
    ("accede", r"\bSE ACCEDE\b|\bACCEDER A\b"),
    ("revoca", r"\bSE REVOCAN?\b|\bREVOCAR\b|^REVOCACION\b"),
    ("deja_sin_efecto", r"\bDEJAN? SIN EFECTO|\bDEJAR SIN EFECTO|\bDEJANDO SIN EFECTO|\bDECLARA\w* (?:LA )?CADUC|\bCADUCAR\b"
     r"|\bDAR DE BAJA\b[^.]{0,60}\bPERMISO"),
    ("prorroga", r"\bPR?ORROGA(?:R|N|NDO)?\b"),
    ("modifica",
     r"\bSE MODIFICAN?\b|\bMODIFICAR\b|\b(?:SE )?AMPLIAN? (?:LA|EL|LOS|LAS) (?:RESOLUCION|NUMERAL|SUMARIO)|\bAMPLIAR (?:LA|EL) (?:RESOLUCION|NUMERAL)"
     r"|\bSE RECTIFICA|\bRECTIFICAR\b|\bMODIFICACION (?:PARCIAL |TEMPORAL )?(?:\([^)]*\) )?(?:DE LA|DEL) (?:RESOLUCION|CONVENIO|CONTRATO|CONTRATACION)"),
    ("sanciona", r"\bSE SANCIONA\b|\bSANCIONAR\b|\b(?:APLICA\w*|IMPONE\w*) (?:UNA? |LAS? )?MULTAS?\b|\bSE CLAUSURA\b|\bCLAUSURAR\b"),
]]
_POSITIVE_RE = re.compile(
    r"\bAUTORIZ|\bAPRUEB|\bAPROBAR\b|\bDESIGNA|\bCONTRATA|\bADJUDICA|\bCONCEDE|\bASIGNA|\bEXONERA|\bDECLARA|\bCONVALID"
    r"|\bACEPTA|\bOTORGA|\bREITERA|\bTRASLADA|\bAMPLIA|\bPROMULGA|\bPROMU?GLA|\bREINCORPORA|\bMANTIENE|\bINCLUYE|\bEXCEPTUA"
    r"|\bENCARGA|\bENCOMIEND|\bENCOMENDAR|\bHOMOLOGA|\bCREA\b|\bDISPONE|\bDISPONER|\bCONFIRMA|\bESTABLECE|\bPRESUPUESTA"
    r"|\bREGULARIZA|\bCONSIGNA|\bIMPONE|\bINTEGRA|\bCOMETE\b|\bDA DE BAJA|\bDAR DE BAJA|\bHACE CONSTAR|\bSUSCRIB|\bDESAFECTA"
    r"|\bADMITE|\bFACULTA|\bINCORPORA|\bRECONOCE|\bSE FIJA\b|\bEXCLUYE|\bSUSPENDER\b|\bTRASLADAR|\bUNIFICA|\bREMIT|\bDEDUCIR|\bPONER DE MANIFIESTO|\bAJUSTA|\bLEVANTAMIENTO"
)
_FOLLOW_NEW_ACT_RE = re.compile(
    r"\bY (?:SE )?(?P<verb>APRUEBAN?|APROBAR|AUTORIZAN?|AUTORIZAR|CONTRATAN?|DESIGNAN?|ADJUDICAN?|MODIFICAN?|MODIFICAR)\b"
)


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
_NOT_BENEFICIARY = {
    "JUNTA DEPARTAMENTAL DE MONTEVIDEO", "TRIBUNAL DE CUENTAS", "TCR", "INTENDENCIA DE MONTEVIDEO",
    "TRIBUNAL DE LO CONTENCIOSO ADMINISTRATIVO", "PODER EJECUTIVO", "PODER JUDICIAL",
}
_ORG_FIRST = {"adjudicacion", "pago", "reiteracion_gasto", "multa", "convenio", "exoneracion", "clausura",
              "excepcion_urbanistica", "viabilidad_uso", "espacio_publico", "permiso_comercial"}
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
    for pattern in ee._MONTO_RES:
        for m in pattern.finditer(text):
            value = norm_monto(m.group("cur"), m.group("num"))
            if value and not value.endswith(" 0.00"):
                cur, _, num = value.partition(" ")
                out.append((m.start(), cur, float(num)))
    return sorted(out)


def _principal_monto(text: str, tipo: str) -> tuple[float, str] | None:
    found = _montos(text)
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


def _parties(text: str, tipo: str):
    """-> (chosen mention or None, rut, number of people named) from one piece of text."""
    mentions = ee.extract_entities(text, firmante="-")
    people = [m for m in mentions if m.tipo == "persona" and m.rol != "firmante"]
    orgs = [m for m in mentions if m.tipo == "organizacion" and m.valor_norm not in _NOT_BENEFICIARY]
    rut = next((m.valor_norm for m in mentions if m.tipo == "rut" and m.rol != "propio"), None)
    if tipo in _ORG_FIRST:
        ordered = orgs + people
    elif tipo in _STAFF_TIPOS or tipo == "sumario":
        ordered = people
    else:
        ordered = [m for m in mentions if m in people or m in orgs]
    return (ordered[0] if ordered else None), rut, len(people)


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

_M = r"(?P<m>\d{1,3}(?:[.,]\d{1,2})?)\s*(?:m\b|mts?\b|metros)"
_ALT_REG_RES = [re.compile(p, re.I) for p in [
    r"altura\s+(?:m[aá]xima\s+)?(?:reglamentaria|vigente|admisible|permitida)(?:\s+(?:para|de|en)\s+la\s+zona)?\s*(?:es\s+)?de\s+" + _M,
    r"altura\s+m[aá]xima\s+(?:es\s+)?de\s+" + _M + r"\s+(?:reglamentari|vigente)",
    r"(?:los\s+)?" + _M + r"\s+reglamentarios",
]]
_ALT_PROP_RES = [re.compile(p, re.I) for p in [
    r"alcanzando\s+(?:(?:los|las|una\s+altura(?:\s+total|\s+m[aá]xima)?\s+de)\s+)?(?:\+\s*)?" + _M,
    r"altura\s+(?:propuesta|proyectada|total|resultante)\s+(?:es\s+|ser[aá]\s+)?de\s+(?:\+\s*)?" + _M,
    r"altura\s+m[aá]xima\s+de\s+\+\s*" + _M,
]]
_SUPERA_RE = re.compile(
    r"(?i)(?<!sin\s)(?<!no\s)\b(?:exced\w+|super\w+)\s+(?:(?:en\s+[\d.,]+\s+(?:m|metros)\s+)?(?:de\s+)?(?:la|el|dicha|los)\s+)?"
    r"(?:par[aá]metros?\s+de\s+)?(?:l[ií]mite\s+de\s+)?altura\b"
    r"|\baltura\s+excepcional\b|\bmayor\s+altura\b|\bsobre\s+la\s+altura\s+m[aá]xima\b|\bpor\s+encima\s+de\s+la\s+altura\b"
)
_NIVELES_RE = re.compile(r"(?i)(?:alcanzando|altura)[^.;]{0,90}?\b(?:y|con)\s+(?:\w+\s+)?(?P<n>\d{1,2})\s+niveles")
_UI_RE = re.compile(
    r"(?i)(?:mayor\s+aprovechamiento|precio\s+compensatorio|tasaci[oó]n|monto)[^.;]{0,160}?"
    r"U\.?\s?I\.?\s*(?P<n>\d{1,3}(?:[.:]\d{3})+(?:,\d{1,2})?|\d+(?:,\d{1,2})?)"
)
_EXON_PCT_RE = re.compile(r"(?i)exoner\w+\s+(?:el\s+)?(?:pago\s+del\s+)?(?P<n>\d{1,3})\s*%")
_SIN_PRECIO_RE = re.compile(r"(?i)sin\s+pago\s+del\s+precio\s+compensatorio|exonerad[oa]\s+del\s+precio\s+compensatorio")
_EMPADRONADO_RE = re.compile(r"(?i)empadronado\s+(?:con\s+el\s+)?N\S{0,3}\s*(\d{1,3}(?:\.\d{3})+|\d{3,7})")
_NOTE_CUES = [(name, re.compile(p)) for name, p in [
    ("estacionamiento", r"(?i)d[eé]ficit[^.;]{0,40}estacionamiento|sitios\s+de\s+estacionamiento"),
    ("retiro", r"(?i)\bretiros?\s+(?:frontal|lateral|posterior)"),
    ("FOS", r"\bFOS\b|(?i:factor\s+de\s+ocupaci[oó]n)"),
    ("acordamiento", r"(?i)acordamiento"), ("galibo", r"(?i)g[aá]libo"),
    ("mayor_aprovechamiento", r"(?i)mayor\s+aprovechamiento"),
    ("tolerancia", r"(?i)car[aá]cter\s+de\s+tolerancia|como\s+tolerancia"),
    ("precario_revocable", r"(?i)precario\s+y\s+revocable"),
]]


def _metres(patterns, text: str) -> list[float]:
    out = []
    for pattern in patterns:
        for m in pattern.finditer(text):
            value = float(m.group("m").replace(",", "."))
            if 2 <= value <= 400:
                out.append(value)
    return out


def _urbanismo(resumen: str, texto: str, subtipo: str | None) -> Urbanismo:
    both = f"{resumen}\n{texto}"
    u = Urbanismo(tipo_modificacion=subtipo or "otros")
    if u.tipo_modificacion in ("otros", "implantacion"):      # the body may name the channel the summary omits
        body_norm = norm_text(dispositivo(texto))
        for name, pattern in _SUBTIPO_RULES["excepcion_urbanistica"][:2]:
            if pattern.search(body_norm):
                u.tipo_modificacion = name
                break
    reg = _metres(_ALT_REG_RES, both)
    prop = _metres(_ALT_PROP_RES, both)
    u.altura_reglamentaria_m = min(reg) if reg else None
    u.altura_propuesta_m = max(prop) if prop else None
    u.supera_altura = bool(_SUPERA_RE.search(both)) or bool(
        u.altura_reglamentaria_m and u.altura_propuesta_m and u.altura_propuesta_m > u.altura_reglamentaria_m
    )
    niveles = [int(m.group("n")) for m in _NIVELES_RE.finditer(both)]
    u.niveles = max(niveles) if niveles else None
    padrones: list[str] = []
    for source in (resumen, texto):
        for m in ee._PADRON_RE.finditer(source):
            items = re.findall(ee._PADRON_ONE, m.group("list"))
            for item in items if m.group("plural") else items[:1]:
                value = norm_padron(item)
                if value and value not in padrones:
                    padrones.append(value)
        for m in _EMPADRONADO_RE.finditer(source):
            value = norm_padron(m.group(1))
            if value and value not in padrones:
                padrones.append(value)
        if padrones:
            break
    u.padrones = ",".join(padrones[:12]) or None
    ui = _UI_RE.search(both)
    if ui:
        value = norm_monto("UI", ui.group("n"))
        u.precio_compensatorio = float(value.split()[1]) if value else None
    pct = _EXON_PCT_RE.search(both)
    if pct and "compensatorio" in both.lower():
        u.exoneracion_pct = float(pct.group("n"))
    elif _SIN_PRECIO_RE.search(both):
        u.exoneracion_pct = 100.0
    u.notes = ", ".join(name for name, pattern in _NOTE_CUES if pattern.search(both)) or None
    return u


# --------------------------------------------------------------------------- public API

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

    etapa = _etapa(summary, tema_n, organo)
    tipo, subtipo, rule, source = _tipo(summary, label, tema_n, has_fines_table)
    if tipo == "otros" and etapa in ("proyecto_decreto", "promulgacion"):
        tipo, rule, source = etapa, f"tipo:etapa:{etapa}", "resumen"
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
    reglas.append(rule)

    acto = Acto(organo_emisor=organo, tipo_acto=tipo, subtipo=subtipo, etapa=etapa, resultado=resultado)

    if etapa == "promulgacion":
        m = _DECRETO_RE.search(summary) or _DECRETO_RE.search(norm_text(texto[:1500]))
        if m:
            acto.decreto_numero = m.group("n").replace(".", "")
        origin = _ORIGEN_PROMULGACION_RE.search(texto) or _ORIGEN_PROMULGACION_RE.search(resumen)
        if origin:
            acto.resolucion_origen = norm_resolucion(origin.group("n"))
            reglas.append("origen:promulgacion")
    own = norm_resolucion(numero)
    if acto.resolucion_origen is None and (
        resultado in ("modifica", "deja_sin_efecto", "revoca", "prorroga")
        or tipo in ("reiteracion_gasto", "recurso") or "deja_sin_efecto" in rule
    ):
        for m in _RES_CITE_RE.finditer(summary):
            cited = norm_resolucion(m.group("n"))
            if cited and cited != own:
                acto.resolucion_origen = cited
                reglas.append("origen:resumen")
                break

    numeral1 = dispositivo(texto) if tipo != "multas_transito_lote" else ""
    if tipo in _MONTO_TIPOS:
        found = _principal_monto(resumen, tipo)
        tag = "monto:resumen"
        if found is None and numeral1:
            found, tag = _principal_monto(numeral1, tipo), "monto:dispositivo"
        if found:
            acto.monto, acto.moneda = found
            reglas.append(tag)
    if tipo in ("adjudicacion", "multa", "reiteracion_gasto", "pago", "recurso"):
        acto.licitacion = _licitacion(resumen) or (_licitacion(numeral1) if tipo == "adjudicacion" else None)

    if tipo not in ("multas_transito_lote", "acceso_informacion", "datos_personales", "reglamentacion"):
        chosen, rut, n_people = _parties(resumen, tipo)
        tag = "parte:resumen"
        if chosen is None and numeral1 and tipo in _ORG_FIRST | {"reiteracion_gasto"}:
            chosen, rut2, _ = _parties(numeral1, tipo)
            rut, tag = rut or rut2, "parte:dispositivo"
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

    acto.caso_clave = caso_clave(expediente, acto.decreto_numero, numero)
    if tipo == "otros":
        acto.confianza = "baja"
    elif source == "tema" or resultado == "otros":
        acto.confianza = "media"
    else:
        acto.confianza = "alta"
    acto.reglas = reglas
    return acto
