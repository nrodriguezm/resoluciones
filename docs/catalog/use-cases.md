# Further use cases worth building on this corpus

Twelve use cases beyond plain question answering, each with the evidence that it is feasible and
the structured extraction it needs.

## Verification scope

- Written 2026-12-31. "December 2026" figures are from the local DB index (`raw_documents`,
  1,041 rows, 2026-12-01 to 2026-12-30) and from raw HTML bodies read directly (about 580 at the
  time; all 1,041 were parsed by the end). One month, and a year-end month, so volumes are indicative only.
- "[SITE]" figures are from the IMM site's full-text search (whole archive since 1999, results
  capped at 2,000, year taken from the resolution number).
- "[UNVERIFIED]" marks assumptions not checked in data.
- A full year is roughly 12,000 to 15,000 resolutions at the December rate [extrapolation from one month].

## Summary

| # | Use case | Evidence (documents) | Extraction difficulty |
|---|---|---|---|
| 1 | Urban exceptions tracker (height, FOS, retiros) by parcel | 65 proyectos + 53 promulgaciones + 23 direct, 2022 to 2026 [SITE] | Medium |
| 2 | Traffic fines table by plate and offence | 130+ bulk resolutions a year, 500 to 2,000 rows each [SITE] | Low (regular rows) |
| 3 | Procurement monitor: awards, direct purchases, extensions | 16 a month | Medium |
| 4 | Observed-spending monitor (Tribunal de Cuentas) | 76 a month | Low to medium |
| 5 | Fines and closures of businesses | 79 fines + 6 closures a month | Low |
| 6 | Access-to-information observatory | 98 a month | Low |
| 7 | Appeals scoreboard | about 38 a month | Low |
| 8 | Tax-exemption register | 18 a month | Medium |
| 9 | Decree pipeline: Intendente to Junta and back | 10 proyectos + 20 promulgaciones a month | Low to medium |
| 10 | Agreements with cooperatives and civil society | 48 a month | Medium |
| 11 | Public-employment movements (aggregate) | 350+ a month | Medium, privacy-sensitive |
| 12 | Who-signs-what and delegation map | every document | Low |

---

## 1. Urban exceptions tracker

**What:** a table and map of every authorized departure from the building rules: parcel,
address, zone, what was exceeded (height, FOS, setbacks, parking), by how much, through which
channel (modificación simple, cualificada via the Junta, tolerancia, Montevideo Más Cerca), what
compensation price was set and whether it was waived.

**Evidence:** [SITE] 2022 to 2026: 65 proyectos de decreto and 53 promulgaciones whose body
mentions exceeding the height limit, 23 direct authorizations, 9 tolerancias; "apartamientos
normativos" 74 to 98 resolutions a year; "mayor aprovechamiento" 30 to 51 a year. [DB] bodies
state the numbers in prose: 4873/26 ("altura reglamentaria de 9 metros", "alcanzando los 30
metros", "261 unidades", "déficit de 16 sitios", "U.I. 94.426.308"), 4913/26 ("+ 47,70 m", "155
unidades de vivienda").

**Extraction:** `tipo_modificacion` (simple / cualificada / tolerancia / implantación programa),
`etapa` (proyecto / promulgación / directa), `decreto_numero`, padrones, address, CCZ and
Municipio, `altura_reglamentaria_m`, `altura_propuesta_m`, niveles, FOS, retiros, parking
deficit, destino (vivienda colectiva, oficinas, comercial), unidades, `precio_compensatorio_ui`,
`exoneracion_pct`, applicant (company or cooperative). Rules cover stage, padrón, CCZ and the UI
amount; the metres need pattern families or an LLM pass over about 150 documents a year, which is
small. Link proyecto and promulgación through the cited resolution number.

**Value:** answers the owner's first question exactly, and supports "which developers", "which
neighbourhoods", "how much compensation was waived".

## 2. Traffic fines table

**What:** one row per fine applied by resolution: plate, article, offence, UR, office, date of
the resolution. See [`traffic-fines-study.md`](traffic-fines-study.md).

**Evidence:** [SITE] temas `MULTAS CGM` and `MULTAS PATENTES` under MOVILIDAD (/1500) and
DIVISIÓN TRANSITO (/4700); three documents read with 525, 1,218 and about 2,027 rows; 15 such
resolutions on a single day (2026-08-06). None in the local DB yet.

**Extraction:** row regex with completeness check and per-row encoding repair; offence
categories; plate normalisation and shape (foreign plates). Separate table, excluded from
generic entities and from row-level embeddings.

**Value:** offence mix over time, speeding bands, exclusion-zone enforcement, patente-debt
enforcement, repeat plates. Limits: no place, no time, no payment status.

## 3. Procurement monitor

**What:** who gets awarded what, through which procedure, for how much; extensions and direct
purchases by exception; supplier profiles.

**Evidence:** [DB] December 2026: 11 `ADJUDICACIONES` + 5 `AMPLIACIONES` under RECURSOS
FINANCIEROS; 12 summaries with "licitación pública", 8 with "compra directa por excepción", 8
"ad referéndum" of the Tribunal de Cuentas. Summaries carry supplier, RUT, tender id and often
the amount: "SE ADJUDICA ... LA LICITACIÓN PÚBLICA Nº P188427 A LA EMPRESA ..., PROVEEDOR Nº ...".

**Extraction:** `procedimiento` (licitación pública / abreviada / compra directa por excepción /
pedido SAP / convenio marco), `licitacion_id` (P, A, E + digits; already an entity tipo), TOCAF
article (33 D 10, 74), supplier name + RUT + proveedor number, amount + currency + IVA flag,
object, `ad_referendum` flag, `ampliacion_pct`, link to the original award.

**Value:** top suppliers, share of direct purchases, contracts extended up to 100%, cross-check
with entry 4 (awards later observed). Limit: smaller tenders awarded by Municipios and services
are outside the source.

## 4. Observed-spending monitor

**What:** every expense observed by the Tribunal de Cuentas delegate and reiterated: reason,
beneficiary, amount, office.

**Evidence:** [DB] 76 summaries with "reitera(r) el gasto" in December 2026 across three tema
spellings; 40 bodies with "Tribunal de Cuentas ... observó"; reasons are formulaic: art. 33 TOCAF
(procedure), art. 13 TOCAF (fiscal year), art. 211 literal B of the Constitution (execution
before intervention). Norm entities already capture `TOCAF ART 33` (12), `CONSTITUCION ART 211`
(12), `TOCAF ART 114` (10) in the 166 parsed rows.

**Extraction:** `motivo_observacion` (article set), beneficiary + RUT, amount, service period,
the resolution being reiterated (cited number; needed because many delegated summaries carry
neither amount nor beneficiary), recurring-contract flag ("se viene prorrogando ... hasta que
quede efectiva la licitación").

**Value:** monthly series, which services live on observed monthly extensions, which suppliers.
Framing matters: reiteration is lawful insistence.

## 5. Fines and closures of businesses

**What:** a register of fines and closures: establishment, operator, address, infraction,
amount in UR, recurrence level.

**Evidence:** [DB] December 2026: 55 `SECRETARIA GENERAL / MULTAS` + 17 `PROSECRETARIA GENERAL /
MULTAS` + others, 79 summaries with "multa de UR"; 6 `CLAUSURAS`. Summaries follow one template:
"Se aplica una multa de UR 20 a la empresa X, responsable del establecimiento denominado Y, por Z".
Norms: Decreto 21.626 (36 of 48 bodies), Decreto 34.134 (44 of 48), Art. D.2889.

**Extraction:** amount UR, `reincidencia` (1ª, 2ª, 3ª o más), infractor name + type (company /
institution / individual) + RUT, establishment name, address, infraction category (ruidos
molestos, falta de permiso or habilitación, residuos declaration, obra sin barrera or pasaje
peatonal, espectáculos públicos, alimentos), acta number and date, closure type (preventiva /
definitiva).

**Value:** repeat offenders, noise complaints by area, enforcement campaigns (the December wave
on waste declarations). Individuals appear by name: publish aggregates and companies, keep
individuals out of rankings.

## 6. Access-to-information observatory

**What:** what citizens ask the IMM, how often it grants, denies or delays, and on what grounds.

**Evidence:** [DB] 98 resolutions in December 2026, the largest tema; outcomes readable from the
first words (78 granted, 2 partial, 8 denied, 8 extensions); 63 of 64 bodies read cite Ley
18.381; the RESULTANDO paraphrases the request ("solicita información en relación a la
composición y antigüedad de la flota de vehículos").

**Extraction:** `resultado`, expediente (already an entity), request topic (short LLM summary or
embedding cluster of the RESULTANDO), office that answered, denial ground (reserved,
confidential, personal data under Ley 18.331, non-existent), days between request and answer
(the expediente number carries the year; dates in the body where stated).

**Value:** transparency metrics, a searchable list of "what has already been asked", topics
that are systematically denied. Also a practical lead generator for the owner's own requests.

## 7. Appeals scoreboard

**What:** appeals and petitions by type, appellant kind, contested act, and outcome.

**Evidence:** [DB] 31 `ASESORÍA JURÍDICA / RECURSOS` plus peticiones under VARIOS; outcomes in
the summary (29 rejected, 3 partial, 6 upheld in December 2026). The contested resolution
is cited with its office suffix, which reveals where disputes arise (fines /1200, staff /5000,
tenders /2000, Municipios).

**Extraction:** `tipo_recurso` (reposición / apelación en subsidio / petición / revocación de
oficio), `resultado`, appellant type (employee / company / individual), contested resolution
number and office, subject category.

**Value:** success rate by office and subject; which fines get overturned.

## 8. Tax-exemption register

**What:** who is exempt from which municipal tax, for which property or vehicle and period.

**Evidence:** [DB] 18 summaries with "exoner" in December 2026 (9 under RECURSOS FINANCIEROS /
EXONERACIONES, 4 promulgaciones). [SITE] patente exemptions by decree were 60 to 170 a year
until 2019 and are now rare (a handful a year), which itself is a finding to confirm.

**Extraction:** beneficiary + type (state body, religious, educational, sports, cooperative,
company), tax (contribución inmobiliaria, patente, espectáculos, precio compensatorio, tasas,
room hire), percentage, period, padrón or plate, legal basis (decree or law), channel
(declared by the Intendente / via the Junta), revocations.

**Value:** the fiscal cost cannot be computed (amounts are absent), but the register of
beneficiaries and its trend can.

## 9. Decree pipeline

**What:** pair each "proyecto de decreto" sent to the Junta with its promulgation; measure how
long the Junta takes and what never comes back.

**Evidence:** [DB] 10 proyectos and 20 promulgaciones in December 2026; promulgation bodies cite
the originating resolution ("de conformidad con la Resolución Nº 2513/23") and the decree number
and sanction date.

**Extraction:** `decreto_numero`, `fecha_sancion`, originating resolution, subject category
(urbanism, exemption, naming, expropriation, fine, norm change, contract), "fictamente
promulgado" flag.

**Value:** it is also the deduplication key that every counting question in the catalog needs.

## 10. Agreements with cooperatives and civil society

**What:** the web of convenios, donaciones modales, comodatos and concesiones de uso: with
whom, for what, for how much.

**Evidence:** [DB] 48 summaries with "convenio" in December 2026; 30 under DESARROLLO URBANO /
CONVENIOS/CONTRATOS, mostly maintenance work contracted through INACOOP with social cooperatives
(28 of 39 bodies cite Ley 18.407; 34 use the Art. 280 signature mechanism); 5 donaciones
modales (participatory budget, housing programme); cesiones de crédito under ASESORÍA JURÍDICA.

**Extraction:** counterpart + RUT, instrument type, object, amount, term, programme (presupuesto
participativo, a named programme), framework agreement cited, the cooperative behind INACOOP
where named.

**Value:** spending through non-tender channels by organisation and programme.

## 11. Public-employment movements (aggregate)

**What:** monthly flows: hires by competition, contract extensions, resignations and
retirements, interim posts, special compensations, overtime exceptions, by department.

**Evidence:** [DB] December 2026: CONTRATACIONES 49, ASIGNACION DE TAREAS 34, COMPENSACIONES
ADICIONALES 28, RENUNCIAS 17, TRASLADOS 14, DESIGNACIONES 13, EXTENSIONES HORARIAS 13, HORAS
EXTRAS 28, LICENCIAS 77, PASANTIAS 25, and more; over a third of all resolutions.

**Extraction:** movement type, department or unit, career code and SIR grade, competition
number, period, count of people covered (many resolutions say "y otros/as" with a list in the
body; the extractor already has a `nomina` role).

**Value:** staffing trends, reliance on interim assignments and special compensations. Privacy:
build this as aggregates by unit and type; do not expose per-person histories.

## 12. Who-signs-what and delegation map

**What:** which authority issues which kinds of act, when interim signers act, and which
delegation resolution empowers them.

**Evidence:** [DB] every document ends with the signer; delegated ones say "en ejercicio de
facultades delegadas" and cite the delegating resolution and its limit (e.g. "Resolución Nº
2860/25 ... multas de hasta U.R. 55" [SITE]); the office suffix of the number is a reliable key
(15 suffixes seen).

**Extraction:** `organo_emisor` from the suffix, signer name normalised (variants of the same
person), `interino` flag "(I)", delegating resolution and its ceiling.

**Value:** a legend the chatbot needs anyway, plus answers to "who decides fines up to what
amount".

---

## Shared extraction layer (what a rule-based "kind of act" classifier should produce)

These fields recur in almost every use case and would make the catalog's counting questions exact:

| Field | Source | Notes |
|---|---|---|
| `organo_emisor` | numero suffix | INTENDENTE or office code |
| `tipo_acto` | label at the start of `resumen` + first verb | controlled list: promulgacion, proyecto_decreto, adjudicacion, ampliacion, exoneracion, multa, clausura, recurso, acceso_informacion, viabilidad_uso, implantacion, modificacion_plan, convenio, reiteracion_gasto, pago, contratacion, designacion, asignacion_tareas, compensacion, licencia, sumario, prescripcion, permiso_transporte, multas_transito, otro |
| `etapa` | resumen | proyecto / promulgacion / directa / delegada |
| `resultado` | first words of resumen | autoriza, deniega, hace_lugar, no_hace_lugar, parcial, deja_sin_efecto, modifica, prorroga, revoca, accede, no_accede |
| `resolucion_origen` / `resoluciones_afectadas` | cited numbers with verbs modificar, dejar sin efecto, ampliar, reiterar, promulgar | case linking and deduplication |
| `decreto_numero`, `fecha_sancion` | promulgaciones | pairs with proyecto |
| `monto`, `moneda` | resumen then body | $, U$S, UR, UI; main amount vs instalments |
| `beneficiario` / `infractor` / `proveedor` + `rut` + tipo de persona | resumen | company, institution, state body, individual |
| `procedimiento_compra`, `licitacion_id`, `tocaf_articulo` | resumen | P / A / E ids |
| `motivo_observacion` | body | TOCAF 13, 33; Constitución 211 B |
| `padrones`, `direccion`, `ccz`, `municipio` | resumen and body | geography without geocoding |
| `tributo`, `porcentaje`, `periodo` | exoneraciones | |
| `multa_ur`, `reincidencia`, `infraccion_categoria`, `norma` | multas | |
| `tipo_modificacion`, `altura_reglamentaria_m`, `altura_propuesta_m`, `fos`, `retiro`, `deficit_estacionamiento`, `precio_compensatorio_ui`, `exoneracion_pct` | urbanism | the height question |
| `tipo_recurso`, `resolucion_impugnada` | recursos | |
| `personas_afectadas_n` | staff acts with lists | resolutions are not people |

Data-quality notes found while researching, relevant to any extractor:

1. `departamento` exists with and without accents and `tema` has spelling variants and misfiled
   rows; normalise before grouping.
2. Some bodies arrive with letters split by spaces ("Direcci ó n", "espirometr í a", seen in
   4777/26), which breaks keyword search for those words; a repair step before FTS would help.
3. Bulk fine lists mix UTF-8 and ISO-8859-1 inside one page.
4. Long embedded texts (full convenio texts, fine tables) dominate chunks; embed the VISTO /
   RESULTANDO / RESUELVE head separately from annex-like content.
5. Delegated summaries often omit the amount and the beneficiary; the cited original resolution
   has them.
