# Question catalog: how the IMM words things, and how to query them

Catalog of 28 question types a citizen or journalist asks about resolutions of the Intendencia
de Montevideo (IMM), with the vocabulary the IMM really uses, where the acts sit
(departamento / tema), a query recipe for the chatbot tools, known traps and a verified example.

## Verification scope (read this first)

| Source | What it covered when this was written (2026-12-31) |
|---|---|
| Local DB, `raw_documents` (index rows: numero, departamento, tema, resumen) | 1,041 rows, `fecha_aprobacion` 2026-12-01 to 2026-12-30 |
| Local raw HTML bodies read directly | about 580 of those 1,041 |
| Local DB, `resoluciones` (parsed, FTS, entities) | 166 rows while most checks ran; 1,041 rows (2026-12-01 to 2026-12-30) by the end, when the SQL recipes of entries 1, 22 and 24 were re-run |
| IMM site full-text search ("Buscar por texto") | 34 requests in total (searches, 3 documents, 2 daily listings); index reaches back to 1999 |

Labels used below:

- **[DB]** verified in the local data (December 2026 only).
- **[SITE]** verified with the IMM site's own full-text search. Counts per year come from the
  resolution number (`NNNN/YY` or `NN/YY/DDDD`), so they are counts of resolutions numbered in
  that year. The search matches the whole body, not only the summary, ranks by relevance and
  **caps results at 2,000**: a total of exactly 2,000 means "2,000 or more" and its per-year
  split is not reliable.
- **[UNVERIFIED]** general knowledge of Uruguayan municipal law or of the IMM, not checked in data.

All recipes must be re-run against the DB at answer time: the crawl is still walking back to 2022,
so today's DB counts are for December 2026 only. The site counts are the only multi-year numbers here.

**Update, 2026-12-31 (facts tier).** The database now has 2,088 resolutions (November and
December 2026 plus 2026-08-06, the day with the traffic-fine lists) and a structured facts tier
(`actos`, `acto_urbanismo`, `multas_transito` and the `v_*` views, see
[`bot-instructions.md`](bot-instructions.md), the facts tier). Where an entry has a line "Recipe (facts
tier, ...)", that is the authoritative recipe and the older text recipe is the cross-check. The
same recipes are machine-readable in [`cases.json`](cases.json) and are replayed by `reso eval`
(`docs/alerts.md`): `reso eval --recipes-only` checks that each still runs and still returns
evidence. Numbers marked [DB] in those lines were read on 2026-12-31 and will grow.

## Things that hold for every entry

1. **Two kinds of resolution** [DB][SITE]. Numbers like `4873/26` are resolutions of the Intendente
   (signed by Intendente + Secretaria General). Numbers like `1794/26/1000` are resolutions issued
   by a director "en ejercicio de facultades delegadas"; the last block is the issuing office:

   | Suffix | Office (as listed) | Seen |
   |---|---|---|
   | /1000 | Secretaría General | [DB] |
   | /1200 | Prosecretaría General | [DB] |
   | /1500 | Movilidad (Dirección General) | [SITE] |
   | /2000 | Recursos Financieros | [DB] |
   | /2500 | Desarrollo Económico | [DB] |
   | /4000 | Desarrollo Urbano | [SITE] |
   | /4700 | División Tránsito | [SITE] |
   | /5000 | Gestión Humana y Recursos Materiales | [DB] |
   | /5100 | Administración de Personal | [DB] |
   | /5110 | Administración de Recursos Humanos (Servicio de Administración de Gestión Humana) | [DB] |
   | /5400 | Asesoría Jurídica | [DB] |
   | /5500 | Desarrollo Social | [DB] |
   | /6000 | Planificación | [DB] |
   | /6300 | Desarrollo Ambiental | [DB] |
   | /8000 | Cultura | [DB] |

   Other suffixes exist (e.g. /0114 Municipio CH, /5220, /7834 are cited inside December texts) but
   resolutions of Municipios and of some services are **not** in this source [DB: cited only].
   SQL to split: `case when numero like '%/%/%' then substr(numero, length(numero)-3) else 'INTENDENTE' end`.

2. **`departamento` and `tema` are typed by hand** [DB]. The same departamento appears with and
   without accents (`PLANIFICACION` / `PLANIFICACIÓN`), and the same subject sits under several tema
   spellings (`REITERACION DE GASTO`, `REITERACION DE GASTOS`, `REITERACIONES PAGO/GASTOS`). Some
   rows are filed under an unrelated tema (an interim designation under `ACCIONES JUDICIALES`, a
   building-height authorization under `PLANIFICACION / VARIOS`). Group and filter on the canonical columns `departamento_norm` /
   `tema_norm` (the three spellings above are one `tema_norm = 'REITERACION DE GASTO'`), use
   `reso_norm(...)` for other text, and prefer `actos.tipo_acto` or the wording of `resumen` over
   `tema` when counting. Tema is a hint, never the definition.

3. **The summary starts with the kind of act** [DB]. Intendente resolutions usually open with a
   label: `PROMULGACIÓN -`, `PROYECTO DE DECRETO.`, `ADJUDICACIÓN:`, `AMPLIACIÓN:`, `EXONERACIÓN:`,
   `RECURSO -`, `VIABILIDAD DE USO.`, `CONVENIO.`, `REITERACIÓN DE GASTO -`, `CONTRATACIONES -`,
   `IMPLANTACIÓN.`, `OBRAS.`, `MULTA:`, `PRESCRIPCIÓN:`. Delegated ones open with the verb:
   `Se aplica una multa de UR 20 a ...`, `Se accede a la solicitud ...`, `Se reitera el gasto ...`.

4. **Many decisions take two or three resolutions** [DB][SITE]. Anything that needs the Junta
   Departamental appears first as "remitir a consideración de la Junta Departamental un proyecto de
   decreto" and months later as "se promulga el Decreto N.º X y se autoriza / exonera / designa ...".
   Counting both doubles the number of cases. Later "modificar / ampliar / dejar sin efecto la
   Resolución Nº ..." acts add more rows for the same case.

5. **Counting rule.** An exact number comes only from `sql_query` or `count_resoluciones`
   (keyword mode). Semantic search always returns something: on the December data unrelated
   results score about 0.50 to 0.59 and true matches 0.70 or more [DB, 4 probes]; treat semantic
   counts as estimates and say so.

6. **Tool names** used in recipes: `describe_schema`, `list_topics`, `count_resoluciones`,
   `search_resoluciones`, `sql_query`, `get_resolucion`, `find_entities`, `entity_resolutions`,
   `related_entities`, `related_resolutions`. FTS5 ignores case and accents; use `*` for prefixes.
   The facts tier is reached with `sql_query`: tables `actos`, `acto_urbanismo`, `multas_transito`
   and views `v_actos`, `v_casos`, `v_decretos`, `v_excepciones_urbanisticas`, `v_excepciones_altura`, `v_expropiaciones`,
   `v_exoneraciones`, `v_adjudicaciones`, `v_recursos`, `v_multas`, `v_acceso_informacion`,
   `v_multas_por_matricula`, `v_multas_ranking_anual`, `v_multas_ranking_mensual`,
   `v_multas_totales`, `v_multas_por_tipo`, `v_multas_top_matriculas`. `caso_clave` counts a case
   once across its request and its promulgation.

---

## A. Building and land use

### 1. Height exceptions ("torres más altas de lo permitido")

- **Pregunta:** ¿Cuántas excepciones de altura se aprobaron en los últimos años para construir edificios más altos de lo permitido?
  (How many exemptions were granted for buildings exceeding the height limit?)
- **IMM vocabulary** [SITE][DB]: the IMM does not say "excepción de altura" and rarely says "torre"
  in a summary (11 documents since 1999 contain both "torre" and "altura reglamentaria"; bodies do
  say "dos torres que superan dicha altura", 4873/26). The real terms:
  - `exceder la altura reglamentaria` / `superar la altura reglamentaria` / `superación de la altura reglamentaria` / `exceder la altura máxima reglamentaria`
  - `apartamientos normativos` (the generic term since 2016; many summaries say only "los apartamientos normativos que se indican", and the height is in the body)
  - `modificación cualificada del Plan de Ordenamiento Territorial` and `modificación simple del Plan de Ordenamiento Territorial`
  - `mayor aprovechamiento`, `precio compensatorio`, `retorno de valorización`
  - `gálibo`, `nivel de gálibo`, `niveles adicionales`, `coronamiento`, `basamento`, `altura total de NN metros`
  - norms: Art. D.223.8 literal B, D.223.40 and following, Volumen IV del Digesto; R.69 Volumen II (vista); Comisión Permanente del Plan Montevideo.
- **Who decides** [SITE][DB]: both, depending on the size of the departure.
  1. *Modificación cualificada* (the tall cases): Intendente resolution `REMITIR A CONSIDERACIÓN DE LA JUNTA DEPARTAMENTAL UN PROYECTO DE DECRETO SOLICITANDO ANUENCIA PARA AUTORIZAR ... COMO MODIFICACIÓN CUALIFICADA ... EXCEDER LA ALTURA REGLAMENTARIA` (departamento PLANIFICACIÓN, tema PROYECTOS DE DECRETO), then the Junta's decree, then a second Intendente resolution `PROMULGACIÓN - SE PROMULGA EL DECRETO N.º X Y SE AUTORIZA ...` (SECRETARIA GENERAL / PROMULGACIONES DE DECRETO).
  2. *Modificación simple*: the Intendente authorizes directly, `AUTORIZAR DESDE EL PUNTO DE VISTA URBANÍSTICO (or URBANO PATRIMONIAL) COMO MODIFICACIÓN SIMPLE ...` (seen under PLANIFICACION / VARIOS).
  3. *Tolerancias* and minor departures: Intendente or delegated resolutions (/4000 Desarrollo Urbano, /6000 Planificación), "con carácter de tolerancia", "precario y revocable".
  4. *Programa Montevideo Más Cerca* (Decreto N.º 37.912): `IMPLANTACIÓN. SE AUTORIZA LA SOLICITUD DE IMPLANTACIÓN ... CON UNA ALTURA MÁXIMA DE + 47,70 M`, directly by the Intendente under DESARROLLO URBANO / AUTORIZACIONES, with the body speaking of "altura excepcional" (4913/26).
- **Evidence counts** [SITE], resolutions numbered 2022 to 2026 whose body contains "altura reglamentaria", "exceder/superar la altura", "mayor altura" or "altura máxima", classified by the opening of the summary:

  | Stage | 2022 | 2023 | 2024 | 2025 | 2026 | Total |
  |---|---|---|---|---|---|---|
  | Proyecto de decreto sent to the Junta | 15 | 16 | 13 | 15 | 6 | 65 |
  | Promulgación of the Junta's decree | 14 | 14 | 10 | 9 | 6 | 53 |
  | Direct authorization by the Intendente | 3 | 3 | 4 | 4 | 5 | 19 |
  | Direct authorization, delegated (/4000, /6000) | 1 | 1 | 0 | 1 | 1 | 4 |
  | Tolerancia / precario y revocable | 5 | 1 | 1 | 2 | 0 | 9 |

  These are upper bounds: a body can mention the height limit without exceeding it. Counting only
  summaries that explicitly say the height is exceeded gives 16 proyectos, 12 promulgaciones,
  4 direct authorizations and 1 tolerancia for 2022 to 2026, a lower bound because since about 2023
  many summaries hide the detail behind "los apartamientos normativos que se indican".
  Whole-archive totals by phrase: "apartamiento(s) normativo(s)" 625 (first seen 2013, 74 to 98 a
  year in 2024 to 2026), "modificación cualificada" 972, "mayor aprovechamiento" 1,137, "altura
  reglamentaria" 414, "modificación simple" 192, "D.223.8" 463 (34 to 57 a year in 2022 to 2026).
- **Recipe (facts tier, authoritative since 2026-12-31):** `select anio, etapa_alcanzada, resultado, tipo_modificacion, altura_reglamentaria_m, altura_propuesta_m, numero_proyecto, numero_promulgacion, numero_directa from v_excepciones_altura`: one row per case, request and promulgation already paired by expediente. In force = `etapa_alcanzada in ('promulgacion','directa','delegada') and resultado = 'autoriza'`; `proyecto_decreto` = still at the Junta. The text recipe below is now the cross-check. [DB 2026-04-06 to 2026-12-30, facts-v2: 19 cases; 16 in force (10 `regimen_altura = 'apartamiento'`, 6 `'decreto_37912'`), 2 pending at the Junta (1895/26, 4873/26), 1 extension of an earlier exception (`resultado = 'prorroga'`).] `regimen_altura` separates exceptions to the rules from buildings under Decreto 37.912 (Alturas en Avenidas, e.g. 4428/26), which are above the zone's height without a declared departure. Known miss: a height only discussed in the reports of an impact study (2165/26); the text recipe finds it, so run both.
- **Recipe.** Authoritative for counting: `sql_query` over FTS plus the stage, then read a sample.
  ```sql
  select substr(r.fecha,1,4) anio,
         case when reso_norm(r.resumen) like '%PROMULG%' then 'promulgacion'
              when reso_norm(r.resumen) like '%JUNTA DEPARTAMENTAL%' or reso_norm(r.resumen) like '%PROYECTO DE DECRETO%' then 'proyecto_decreto'
              when reso_norm(r.resumen) like '%TOLERANCIA%' or reso_norm(r.resumen) like '%PRECARIO%' then 'tolerancia'
              else 'directa' end etapa,
         count(*) n
  from resoluciones_fts f join resoluciones r on r.id = f.rowid
  where resoluciones_fts match ?
  group by 1, 2 order by 1, 2
  ```
  with the MATCH parameter
  `"altura reglamentaria" OR "altura maxima reglamentaria" OR NEAR(exceder altura, 5) OR NEAR(superar altura, 5) OR NEAR(superacion altura, 5) OR "altura excepcional"`.
  Report "cases" as the number of **promulgaciones plus direct authorizations** (decisions that took
  effect); report proyectos de decreto separately as requests still pending or already counted.
  Narrow to tall buildings by reading the metres in the text (`alcanzando una altura total de 34,50 metros`).
  Semantic helper: `search_resoluciones("edificio que supera la altura reglamentaria como modificación cualificada")`.
- **Traps.** (a) Proyecto + promulgación = one case, two rows. (b) "altura máxima" also appears in
  normal permits and in an access-to-information resolution (1373/26/1000). (c) "apartamientos
  normativos" covers parking deficits, FOS, retiros, patios: not all are height. (d) Regularizations
  of small rooftop rooms count as height departures (0552/25: 5.2 m2 of rooftop rooms). (e) A denied
  request is rare in this source (2 hits ever for "no hacer lugar" with "apartamientos normativos");
  rejected projects usually never reach a resolution [UNVERIFIED why]. (f) The Junta's own decree
  and vote are not in this corpus, only the promulgation. (g) The building permit (permiso de
  construcción) itself is not a resolution.
- **Recipe check** [DB, December 2026, 1,041 parsed rows]: the SQL above returns 2 direct authorizations (4913/26, 5166/26) and 2 proyectos de decreto (4873/26 and 4877/26; the second is the implantation of a football stadium, a true height departure but not a tower, which shows why a sample must be read). The promulgación 5161/26 is not returned: its text speaks only of "apartamientos normativos".
- **Verified examples.** [DB] 4873/26 (2026-12-08, proyecto de decreto: two towers reaching 30 m where 9 m is the limit, precio compensatorio UI 94,426,308); 5166/26 (modificación simple, "superación de la altura reglamentaria"); 4913/26 (Montevideo Más Cerca, +47.70 m); 5161/26 (promulgación, Decreto 39.575, "apartamientos normativos que se indican"). [SITE] 1856/23 (13.5 m limit, 34.26 m reached, 6 extra levels); 2586/22 (34.50 m); 0547/24 (modificación simple, silos of 31.55 m where 9 m applies); 4248/22; 2194/24; 3521/24.

### 2. Other building-parameter departures (retiros, FOS, estacionamientos, tolerancias)

- **Pregunta:** ¿Qué apartamientos de la normativa de edificación se autorizaron (retiros, ocupación del suelo, estacionamientos)? (Other zoning departures.)
- **Vocabulary** [SITE]: `apartamientos normativos`; `ocupación de retiro frontal` / `retiro lateral` / `retiro posterior`; `factor de ocupación del suelo (FOS)`, `FOS verde`, `factor de ocupación total (FOT)`; `déficit de sitios de estacionamiento`; `con carácter de tolerancia`, `se admite como tolerancia`, `con carácter precario y revocable`; `regularización de obras`; `excepciones a la normativa` (older, e.g. 36/22/6000). Year counts [SITE]: "retiro frontal" 11 to 26 a year in 2022 to 2026 (2,000+ overall, capped); "factor de ocupación" 2 to 12 a year; "carácter de tolerancia / como tolerancia" 3 to 14 a year (it was 50 to 90 a year around 2000 to 2010).
- **Where:** PLANIFICACIÓN (PROYECTOS DE DECRETO, VARIOS), DESARROLLO URBANO (AUTORIZACIONES), delegated /4000 and /6000.
- **Recipe (facts tier, authoritative since 2026-12-31):** `select etapa_alcanzada, tipo_modificacion, supera_altura, padrones, numero_proyecto, numero_promulgacion, numero_directa from v_excepciones_urbanisticas` (one row per case; `actos.tipo_acto = 'excepcion_urbanistica'`). The rules do not yet split retiros / FOS / parking: read the cases or use the text recipe for one parameter. [DB: 12 cases.]
- **Recipe:** `count_resoluciones(query='"apartamiento* normativo*" OR tolerancia OR "retiro frontal" OR "factor de ocupacion" OR FOS', match='raw')`, then split by stage as in entry 1. For one parameter use only its phrase.
- **Traps:** "tolerancia" is also used for advertising signs (893/22/2000) and for staff matters; "retiro" also means retirement and withdrawal; "régimen específico" is **not** an individual waiver: in 2022 to 2026 it only appears in decrees that extend plan-level regimes (4380/26, 4572/26; 0 to 4 a year).
- **Verified example:** [SITE] 4245/23 (FOS verde deficit of 45% plus 1.80 m over the 9 m height); 54/25/4000 (FOS excess of 19.85%, precario y revocable); 0120/24 (tolerancia, occupation of front setback). [DB] 4873/26 also carries a 12% parking deficit.

### 3. Mayor aprovechamiento and precio compensatorio (what developers pay, and who is let off)

- **Pregunta:** ¿Cuánto pagan los desarrolladores por construir más de lo permitido, y a quién se exonera de ese pago? (Compensation price for extra buildable area and its exemptions.)
- **Vocabulary** [DB][SITE]: `precio compensatorio por mayor aprovechamiento`, `retorno de valorización`, `tasación del mayor aprovechamiento asciende a U.I. ...`, `exonerar el 100% (or 50 %) del pago del precio compensatorio`, `implantación urbana de la cooperativa de vivienda`.
- **Where:** PLANIFICACIÓN / PROYECTOS DE DECRETO; SECRETARIA GENERAL / PROMULGACIONES DE DECRETO; DESARROLLO URBANO / AUTORIZACIONES.
- **Recipe (facts tier, authoritative since 2026-12-31):** `select precio_compensatorio_ui, a_pagar_pct, a_pagar_ui, exoneracion_pct, etapa_alcanzada, numero_proyecto, numero_promulgacion, numero_directa from v_excepciones_urbanisticas where precio_compensatorio_ui is not null or exoneracion_pct is not null`. [DB: 7 cases; largest UI 94,426,308 (4873/26); 5 with a 100% exemption, all cooperatives or Montevideo Más Cerca.]
- **Recipe:** `count_resoluciones(query='"precio compensatorio" OR "mayor aprovechamiento"', match='raw')`; amounts need the body (`get_resolucion`), look for `U.I.`. Exemptions: add `AND exonera*`.
- **Traps:** `precio_compensatorio_ui` is the appraisal: the act orders to pay 10 or 15 % of it (`a_pagar_pct`; `a_pagar_ui` is net of `exoneracion_pct` and adds a second concept when there is one, whose own appraisal and percentage are `precio_compensatorio_2_ui` and `a_pagar_pct_2`); never give the appraisal as what is paid; the amount is in Unidades Indexadas and often paid in instalments; exemptions for housing cooperatives are frequent and are not "favours to developers"; proyecto + promulgación double count.
- **Verified example:** [DB] 4873/26 (UI 94,426,308, 10% up front and four half-yearly instalments); 4884/26 and 5154/26 and 4961/26 (100% exemption, cooperatives). [SITE] 0952/26, 1974/26, 2143/26 (50% exemption, Montevideo Más Cerca); 4358/22 (payment deferred).

### 4. Viabilidad de uso (may this business operate here?)

- **Pregunta:** ¿Qué comercios o depósitos obtuvieron viabilidad de uso en una zona, y cuáles fueron revocadas? (Land-use viability for establishments.)
- **Vocabulary** [DB]: `VIABILIDAD DE USO. SE AUTORIZA EN CARÁCTER TEMPORAL, PRECARIO Y REVOCABLE LA VIABILIDAD DE USO DEL ESTABLECIMIENTO CON DESTINO ...`; `SE REVOCAN LAS VIABILIDADES DE USO`; `SE DEJA SIN EFECTO`; related: `ESTUDIO DE IMPACTO TERRITORIAL. SE APRUEBA CON CARÁCTER TEMPORAL` (52 to 99 a year [SITE]), `IMPLANTACIÓN`.
- **Where:** DESARROLLO URBANO / VIABILIDAD DE USO (8 in December 2026); one under SECRETARIA GENERAL / VIABILIDAD DE USO (4859/26).
- **Recipe (facts tier, authoritative since 2026-12-31):** `select efecto, count(*) from v_actos where tipo_acto = 'viabilidad_uso' group by 1`: `otorga` and `reemplaza` grant one, `deja_sin_efecto` annuls or revokes one.
- **Recipe:** `count_resoluciones(tema='VIABILIDAD DE USO')` for an exact count; outcome from the summary: `reso_norm(resumen) like '%SE AUTORIZA%'` vs `'%REVOCA%'` / `'%DEJA SIN EFECTO%'`. By activity: FTS `resumen:("viabilidad de uso" AND deposito)`. By place: `find_entities(tipo='padron')` or the street name in FTS.
- **Traps:** older ones are delegated (`521/07/4000` is cited in 5106/26); the commercial habilitación itself is a different procedure and not a resolution [UNVERIFIED].
- **Verified example:** [DB] 5001/26 (salón de fiestas, 150 people), 5103/26 (truck depot), 5106/26 (two viabilities revoked), 4859/26 (left without effect).

### 5. Expropriations

- **Pregunta:** ¿Qué padrones se designaron para expropiar y para qué? (Parcels designated for expropriation.)
- **Vocabulary** [SITE]: `designar para expropiar totalmente (or parcialmente) con toma urgente de posesión`, `con destino a cartera de tierras / apertura de calle / renovación urbana`, `desafectar`. 1,481 hits since 1999; 48, 74, 55, 23, 12 in 2022 to 2026.
- **Where:** proyecto de decreto, then promulgación (two rows per case); later "aprobar la indemnización" acts [UNVERIFIED wording].
- **Recipe (which parcels and what for):** `select puesto, destino, n_padrones, padrones, n_casos, cita from v_expropiaciones_destinos`.
- **Recipe (facts tier, authoritative since 2026-12-31):** one row per case in `v_expropiaciones`: `select padrones, destino, etapa_alcanzada, numero_proyecto, numero_promulgacion, numero_ultimo from v_expropiaciones where tramite = 'designacion'`. Still at the Junta: `etapa_alcanzada = 'proyecto_decreto'`. `tramite` also separates the compensations (`indemnizacion`) and the releases (`desafectacion`), which have their own expediente. Counting requests by `etapa` in `v_actos` reports promulgated parcels as pending.
- **Recipe:** `count_resoluciones(query='"designar para expropiar" OR "designa para expropiar" OR expropia*', match='raw')`; list padrones through the `padron` entities of each hit.
- **Traps:** proyecto + promulgación; the price paid is in later resolutions or in court files, not here.
- **Verified example:** [SITE] 3031/22, 1828/22 (proyectos), 2573/26, 1888/26, 2290/25 (promulgaciones). [DB, November 2026] 4653/26 (proyecto de decreto), 4336/26 (desafectación), 4751/26 (incorporated without compensation), 4753/26 (indemnización approved). None in December 2026.

### 6. Naming of streets and public spaces

- **Pregunta:** ¿Qué calles, plazas o espacios recibieron nombre, y en homenaje a quién? (Street and space naming.)
- **Vocabulary** [DB][SITE]: `designar con el nombre (de) ... el espacio público / el tramo de la calle / la plazoleta`, `nomenclatura`. 492 hits since 1999; 18, 53, 26, 61, 21 in 2022 to 2026.
- **Where:** SECRETARIA GENERAL / PROYECTOS DE DECRETO, then SECRETARIA GENERAL / PROMULGACIONES DE DECRETO.
- **Recipe (facts tier, authoritative since 2026-12-31):** `select etapa_alcanzada, numero_proyecto, numero_promulgacion, resumen from v_decretos where tipo_acto = 'nomenclatura'`, one row per case, and always the split between named and still pending at the Junta; names in force have `etapa_alcanzada = 'promulgacion'`. Never count the pending ones by `etapa` in `v_actos`: a promulgated name still has its request there. Check the summary: one interim-designation row is misfiled here (4364/26).
- **Recipe:** `count_resoluciones(query='"con el nombre"', match='raw', tema='PROMULGACIONES DE DECRETO')` for names that took effect.
- **Traps:** proyecto + promulgación; plaques and monuments use other wording (`colocar una placa`, `instalación de la obra escultórica`: 5152/26, 4956/26).
- **Verified example:** [DB] 5159/26 (proyecto, a plaza), 5162/26 (promulgación, Decreto 39.548, a children's corner in a plaza).

### 7. Everything about one padrón (parcel)

- **Pregunta:** ¿Qué resolvió la Intendencia sobre el padrón N? (All acts on a parcel.)
- **Vocabulary** [DB]: `padrón Nº 118170`, `predio empadronado con el N.º 432.345`, `padrones Nos. 17.644, 17.645 y 425.507`, `padrón Nº 87.653/101` (unit after the slash). Dots are optional.
- **Recipe:** `find_entities(text='118170', tipo='padron')` then `entity_resolutions`. Back it with FTS on both spellings, because entity rules are high precision and incomplete: `count_resoluciones(query='118170 OR "118.170"', match='raw')`.
- **Traps:** vehicles also have a "padrón" (`vehículo empadronado con el Nº 902836466`, 9 digits) [DB 5039/26]; fused parcels change number ("fusión de los padrones Nos. ..."); cemetery plots and accounts are other number spaces.
- **Verified example:** [DB] padrón 118170 in 4873/26; padrón 432.345 (fusion of three) in 4913/26.

## B. Money: taxes, purchases, payments

### 8. Tax and fee exemptions (exoneraciones)

- **Pregunta:** ¿A quién se exoneró de contribución inmobiliaria, patente u otros tributos? (Who got tax exemptions?)
- **Vocabulary** [DB]: `EXONERACIÓN: SE DECLARA EXONERADO/A A ... DEL PAGO DEL 100% DEL IMPUESTO DE CONTRIBUCIÓN INMOBILIARIA Y ADICIONALES RESPECTO DEL INMUEBLE PADRÓN Nº ...`; `SE REMITE A LA JUNTA DEPARTAMENTAL ... PROYECTO DE DECRETO PARA EXONERAR ... DEL PAGO DEL TRIBUTO DE PATENTE DE RODADOS RESPECTO AL VEHÍCULO ... MATRÍCULA ...`; `IMPUESTO A LOS ESPECTÁCULOS PÚBLICOS`; `SE EXONERA EL 100% DEL COSTO CORRESPONDIENTE AL USO DE LA SALA ...`; `SE DEJA SIN EFECTO ... LA EXONERACIÓN`. Norms seen: Decreto 38.918, Decreto 39.317, Ley 16.226.
- **Where:** RECURSOS FINANCIEROS / EXONERACIONES (9 in December 2026), SECRETARIA GENERAL / PROMULGACIONES DE DECRETO (4), SECRETARIA GENERAL / EXONERACIONES (room hire).
- **Who decides** [DB]: exemptions the law already grants are declared by the Intendente ("se declara exonerado"); discretionary ones go to the Junta (proyecto, then promulgación).
- **Recipe (facts tier, authoritative since 2026-12-31):** `select tributo, etapa_alcanzada, resultado, count(*) from v_exoneraciones group by 1, 2, 3` (one row per case; `numeros` lists its resolutions, `beneficiario` who). Since facts-v2 the view has only tributes (taxes and tasas; revoked ones stay with `resultado = 'deja_sin_efecto'`); room hire, vehicle documents, concession fees and service costs are in `v_exoneraciones_no_tributarias` (`concepto`). [DB 2026-04-06 to 2026-12-30: 122 tribute cases, 32 non-tribute cases.]
- **Recipe:** `count_resoluciones(query='exonera*', match='raw')` and split by tax with a second term (`"contribucion inmobiliaria"`, `"patente de rodados"`, `"espectaculos publicos"`, `"precio compensatorio"`). Beneficiaries: `organizacion` entities of the hits.
- **Traps:** `exonera de responsabilidad` in disciplinary files (4926/26) is not a tax matter; proyecto + promulgación; amounts are usually absent (the benefit is a percentage and a period).
- **Verified example:** [DB] 4869/26 (company, contribución inmobiliaria under Decreto 38.918), 4864/26 (proyecto, 100% contribución), 5151/26 (promulgación, Decreto 39.574), 5158/26 (Ministerio del Interior, vehicle documents), 5044/26 (room hire).

### 9. Debt forgiveness, prescription and payment facilities

- **Pregunta:** ¿A quién se le perdonaron o declararon prescriptas deudas? (Debt remission / prescription.)
- **Vocabulary** [DB][SITE]: the working term is **prescripción**, not "remisión": `PRESCRIPCIÓN: SE DECLARA LA PRESCRIPCIÓN DE LOS ADEUDOS POR CONCEPTO DE TARIFA DE SANEAMIENTO, DE LA CUENTA CORRIENTE Nº ...`; `prescripción de los adeudos por concepto del tributo de patente de rodados` (2596/22); `declarar la prescripción de las multas de tránsito con antigüedad mayor a 5 años` (Ley 19.824 art. 33). The site search returns no document for "remisión de adeudos" [SITE]. In the December texts "remisión" only means "sending the file on" [DB: 19 bodies].
- **Where:** DESARROLLO AMBIENTAL / VARIOS (saneamiento, 6 in December 2026); Recursos Financieros; Movilidad delegated (/1500) for traffic fines.
- **Recipe (facts tier, authoritative since 2026-12-31):** `select puesto, deuda, n_actos, n_declaradas, n_rechazadas, actos_en_total, cita from v_prescripciones_deuda` gives the acts by kind of debt (they overlap); who asked: `select parte, n_efectivos, n_partes_efectivas from v_partes_por_tipo where tipo_acto = 'prescripcion'` (`sin_parte` = nobody linked, a line of its own); the acts one by one: `select numero, fecha, resultado, resumen from v_actos where tipo_acto = 'prescripcion'`. [DB: 7, one of them a refusal (2562/26/2000).]
- **Recipe:** `count_resoluciones(query='prescripcion AND adeudos', match='raw')`; for forgiveness proper try `condona* OR quita OR "remision de"` and read the hits before counting.
- **Traps:** "remisión" false positives are massive; payment plans (convenios de pago) are mostly handled outside resolutions [UNVERIFIED].
- **Verified example:** [DB] 5096/26, 4790/26, 4791/26 (saneamiento). [SITE] 2596/22, 84/26/1500. Remisión/condonación proper: **no evidence in data yet**.

### 10. Tenders and direct purchases, by company

- **Pregunta:** ¿Qué licitaciones y compras directas se adjudicaron a la empresa X, y por cuánto? (Awards by supplier.)
- **Vocabulary** [DB]: `ADJUDICACIÓN: SE ADJUDICA "AD REFERÉNDUM" DEL TRIBUNAL DE CUENTAS DE LA REPÚBLICA (TCR) LA LICITACIÓN PÚBLICA Nº P189782 ... A LA EMPRESA ..., RUT ..., POR UN MONTO TOTAL DE $ ...`; `LA COMPRA DIRECTA POR EXCEPCIÓN E199989 ... DE CONFORMIDAD CON ... ART. 33, LITERAL D, NUMERAL 10 DEL TOCAF`; `AMPLIACIÓN: SE AMPLIA EN UN 100%, AL AMPARO DEL ART. 74 DEL TOCAF`; `Se adjudica el pedido SAP No. ...` (small, delegated); `Licitación Abreviada A183834`. Tender ids: `P` + digits (pública), `A` (abreviada), `E` (compra directa por excepción).
- **Where:** RECURSOS FINANCIEROS / ADJUDICACIONES (11), RECURSOS FINANCIEROS / AMPLIACIONES (5), /2000 and /6300 delegated.
- **Recipe (facts tier, authoritative since 2026-12-31):** `select numero, fecha, procedimiento, empresa, actor_rut, licitacion, monto, moneda from v_adjudicaciones` (filter by `actor_rut`, `licitacion` or `empresa`: five of six awards do not print the RUT, and `actor_rut` has it from the company; `procedimiento` = licitacion_publica | compra_directa | ampliacion | pedido_sap | convenio_marco). To count or add, `modifica_a is null`: an act that corrects an award states its money again. One company: `select numero, fecha, monto, moneda from v_actor_actos where actor_rut = '...' and grupo = 'compras' and modifica_a is null`, which has its part of an award to several. [DB: 38 rows; P189782 is 5060/26, $ 19,423,006.29.]
- **Recipe:** by company: `find_entities(text='nombre', tipo='organizacion')` or by RUT (`tipo='rut'`), then `entity_resolutions` and keep `rol='proveedor'`. Count of awards: `count_resoluciones(tema='ADJUDICACIONES')` plus FTS `resumen:(adjudica*)`. By procedure: FTS `"compra directa por excepcion"` vs `"licitacion publica"` vs `"licitacion abreviada"`. Amounts: `monto` entities or the body.
- **Traps:** most licitaciones abreviadas are awarded by Municipios or services whose resolutions are not here (one is only visible through an appeal, 5081/26); an award "ad referéndum" is not final until the Tribunal de Cuentas intervenes; ampliaciones and reiteraciones repeat the same contract; names vary (`S.A.`, `SA`, trade names), so match on RUT when possible.
- **Verified example:** [DB] 5060/26 (six backhoes, licitación pública P189782), 5073/26, 5168/26, 5169/26 (licitaciones públicas), 4865/26 and 5170/26 (compra directa por excepción), 5167/26 (ampliación 99.01%).

### 11. Spending observed by the Tribunal de Cuentas and reiterated

- **Pregunta:** ¿Cuántos gastos observados por el Tribunal de Cuentas reiteró la Intendencia, por qué motivo y a favor de quién? (Reiterated observed spending.)
- **Vocabulary** [DB]: `Se reitera el gasto de la suma de $ ... a favor de la empresa ...`; `REITERACIÓN DE GASTO - SE REITERA EL GASTO DISPUESTO POR RESOLUCIÓN Nº ...`; body: `el Contador Delegado del Tribunal de Cuentas de la República observó el gasto por contravenir lo establecido en el artículo 33º del TOCAF` (procedure), `artículo 13º del TOCAF` (ejercicio), `inciso B del artículo 211 (Principio de Ejecución) de la Constitución`; closing formula `artículo 211 literal B) de la Constitución ... y artículo 114 del TOCAF`.
- **Where:** tema `REITERACION DE GASTO` (34), `REITERACION DE GASTOS` (28), `REITERACIONES PAGO/GASTOS` (19), across SECRETARIA GENERAL, GESTION HUMANA, DESARROLLO SOCIAL, MOVILIDAD, CULTURA, RECURSOS FINANCIEROS: 76 summaries with "reitera(r) el gasto" in December 2026 alone.
- **Recipe (facts tier, authoritative since 2026-12-31):** `select substr(fecha,1,7) mes, organo_nombre, count(*) from v_actos where tipo_acto = 'reiteracion_gasto' group by 1, 2`; beneficiary and amount in `beneficiario_nombre`, `beneficiario_rut`, `monto`. [DB: 149 by `tipo_acto`, 149 by `tema_norm = 'REITERACION DE GASTO'`, 150 in their union: each misses one row the other has (4728/26 is classified as a compensation, 210/26/5500 is filed under REITERAR GASTO).]
- **Recipe (authoritative):**
  ```sql
  select substr(fecha,1,7) mes, count(*) n from resoluciones
  where tema_norm like 'REITERACI%' or reso_norm(resumen) like '%REITERA%GASTO%' or reso_norm(resumen) like '%REITERA%PAGO%'
  group by 1 order by 1
  ```
  Beneficiary: entities with `rol='proveedor'`.
- **Recipe (why it was observed, preferred since facts-v3):** `select motivo, count(*) as n from v_gasto_observado_motivos group by 1 order by n desc`. One row per reiteration and legal ground stated in the observation clause of the text (`acto_motivos`, filled by `reso facts`): `tocaf_33` (procedimiento), `tocaf_13` (ejercicio), `tocaf_15` (disponibilidad), `tocaf_otro`, `constitucion_86`, `constitucion_211_ejecucion` (principio de ejecución), `digesto_d30`, `observacion_previa`, `no_indicado`. The counts overlap (an act can state several grounds); `count(distinct resolucion_id)` is the number of acts. Art. 211 B and Art. 114 TOCAF cited to reiterate are the mechanism, never a motivo. [DB, April to December 2026, 785 reiterations: 463 / 167 / 15 / 15 / 158 / 29 / 7 / 17 / 7.]
- **Recipe (text cross-check of the same):** one FTS subquery per article over `v_actos where tipo_acto = 'reiteracion_gasto'`: `sum(resolucion_id in (select rowid from resoluciones_fts where resoluciones_fts match 'NEAR(art* 33, 3) OR NEAR(art* 33º, 3)'))`, the same for 13, 15 and 86. [DB: 471 / 166 / 15 / 158 against 463 / 167 / 15 / 158 by column. The text count of Art. 33 is higher because it also matches resolutions that cite Art. 33 as the basis of the purchase, not as the ground of the observation; it misses the spelling "artículo 13o.".]
- **Recipe (ranking of suppliers, by amount or by number):** `select puesto_proveedor, fila, actor_clase, actor_nombre, actor_sigla, n_proveedores_en_fila, n_actos, n_conjuntas, total, cita, n_proveedores from v_ranking_gasto_observado where criterio = 'monto' and moneda = 'UYU' and coalesce(puesto_proveedor, 0) <= 15 order by orden`; by number of acts `criterio = 'actos'`. Only the rows with `puesto_proveedor` are numbered; `(sin identificar)` is no supplier. The only source of this ranking. Joint expenses are split by company; public bodies have a place only in their own class; individuals and sole proprietors (a person's name with a RUT, written "la empresa X") are one counted line each, never named.
- **Traps:** many delegated summaries carry no amount or beneficiary ("Se reitera el gasto dispuesto por Resolución Nº 1732/26/5000 ..., cód. 663"): follow the cited resolution with `related_resolutions`. Staff payments (compensations, contracts) are reiterated too, so "a favor de" is not always a company. A reiteration is lawful insistence, not proof of wrongdoing.
- **Verified example:** [DB] 5098/26 (art. 211 B and art. 33), 5101/26 (art. 13, $ 3,882,105.99, outdoor advertising firm), 1780/26/1000 (art. 33), 5038/26 (towing cooperative, $ 7,139,174 plus IVA).

### 12. Payments, validations ("convalidar") and transfers

- **Pregunta:** ¿Qué pagos se autorizaron o convalidaron a favor de X? (Authorized and validated payments.)
- **Vocabulary** [DB]: `Se convalida el pago de la suma de $ ... IVA incluido, convalidación Nº ...`; `Convalidar lo actuado y autorizar el pago de $ ... a favor de ..., RUT ...`; `SE AUTORIZA LA TRANSFERENCIA AL FIDEICOMISO ...`; `AUTORIZAR EL MONTO ESTIMADO DE PAGO ... SUBSIDIO`; `apoyo económico`; `partida especial ... sujeta a rendición de cuentas`.
- **Where:** tema `PAGOS` (42), `PAGO` (13), `AUTORIZACION DE PAGO` (8), `AUTORIZACIONES PAGO/GASTOS` (13), `AUTORIZACIONES DE PAGOS` (3), `AUTORIZACIONES` under RECURSOS FINANCIEROS.
- **Recipe (facts tier, authoritative since 2026-12-31):** `select subtipo, count(*), sum(monto) from v_actos where tipo_acto = 'pago' group by 1` (`subtipo` = convalidacion | transferencia | viatico | ayuda_economica | partida_especial | subsidio | ...). [DB: 161, of which 61 convalidaciones.]
- **Recipe:** `sql_query` on `tema_norm like '%PAGO%'` for counts; totals need the `monto` entities (valor_norm like `UYU 236024.09`, `USD 13863.64`) and are approximate: say so.
- **Traps:** "convalidar" means the spending happened before it was authorized, worth flagging but frequent; one resolution can hold several amounts (instalments, IVA); delegated /5000 payment summaries name no beneficiary.
- **Verified example:** [DB] 5065/26 (public transport subsidy, $ 2,088,294,077), 5063/26, 5173/26 (fideicomiso transfer), 1745/26/5000 (convalidación), 594/26/8000.

### 13. Fines to companies and individuals (not traffic)

- **Pregunta:** ¿Qué multas se aplicaron a la empresa X, o por ruidos molestos, o por falta de habilitación? (Administrative fines.)
- **Vocabulary** [DB]: `Se aplica una multa de UR 20 a la empresa ..., responsable del establecimiento denominado ..., por ruidos molestos / por falta de permiso / por no contar con la Declaración Jurada de Generación de Residuos Sólidos no Domiciliarios`; `1º reincidencia`, `tercera o más reincidencia`; larger ones need the Junta: `SE REMITE ... PROYECTO DE DECRETO PARA AUTORIZAR A ESTA INTENDENCIA A APLICAR UNA MULTA DE 140 U.R.` and `SE PROMULGA EL DECRETO ... Y SE APLICA UNA MULTA DE UR 125 A ...`. Norms: Decreto N.º 21.626 (régimen punitivo), Decreto N.º 34.134 (amounts in UR), Art. D.2889 (espectáculos públicos), R.69 Vol. II (vista), Servicio de Convivencia Departamental.
- **Where:** SECRETARIA GENERAL / MULTAS (55), PROSECRETARIA GENERAL / MULTAS (17), DESARROLLO AMBIENTAL / MULTAS, RECURSOS FINANCIEROS / MULTAS, promulgaciones. 79 summaries with "multa de UR" in December 2026.
- **Recipe (facts tier, authoritative since 2026-12-31):** `select motivo, count(*), sum(monto_ur) from v_multas group by 1` (`motivo` = ruidos_molestos | residuos | falta_permiso | espectaculos_publicos | obras_via_publica | ...; `infractor`, `rut`, `etapa`). [DB: 147 fines, 5 for ruidos molestos.]
- **Recipe:** count: `count_resoluciones(query='resumen:(multa)', match='raw')` or tema MULTAS; by infractor: `find_entities` + `entity_resolutions`; by reason: FTS phrase (`"ruidos molestos"`, `"falta de permiso"`, `"declaracion jurada"`); amount: `monto` entities with `UR`.
- **Traps:** fines above a threshold go through the Junta as proyecto de decreto and promulgación, two rows per fine [DB: 4871/26 for 140 U.R., 4855/26 for UR 125; the exact threshold is UNVERIFIED]; fines by Municipios are not here; a fine can later be reduced or annulled by a `RECURSO` resolution (4780/26); individuals are named: answer about a named private person only with what the specific resolution says.
- **Verified example:** [DB] 1794/26/1000 and 1800/26/1000 (football association, UR 25, third or later recurrence, Art. D.2889), 707/26/1200 (hotel, ruidos molestos), 4855/26 (promulgación, UR 125 to a construction company), 5097/26 (UR 150, waste-collection contractor).

### 14. Closures of establishments (clausuras)

- **Pregunta:** ¿Qué locales fueron clausurados y por qué? (Closures.)
- **Vocabulary** [DB]: `Se clausura en forma preventiva / definitiva el establecimiento ... por falta de documentación habilitante`; `levantamiento de clausura` [SITE wording].
- **Where:** SECRETARIA GENERAL / CLAUSURAS (6 in December 2026), /1000.
- **Recipe (facts tier, authoritative since 2026-12-31):** `select numero, fecha, subtipo, resumen from v_actos where tipo_acto = 'clausura'` (`subtipo` = preventiva | definitiva). [DB: 6.]
- **Recipe (what was done and why, preferred since facts-v3):** `select accion, motivo, count(*) from v_actos where tipo_acto = 'clausura' group by 1, 2`. `accion` = clausura | levantamiento | modificacion | prorroga | otros; `motivo` (from the summary and the RESULTANDO) = falta_habilitacion | habilitacion_alimentaria (RUNAEV, Regulación Alimentaria) | ruidos_molestos | espectaculos_publicos | seguridad | uso_no_autorizado | otros. A lifting or amendment takes the motivo of the closure it names; null when that closure is not loaded. [DB, April to December 2026: 36 acts, 27 closures, 7 liftings, 2 amendments.]
- **Recipe:** `count_resoluciones(tema='CLAUSURAS')`; split with `reso_norm(resumen) like '%PREVENTIVA%'` / `'%DEFINITIVA%'`.
- **Traps:** closures mentioned inside fine resolutions (4 in December) are threats, not closures.
- **Verified example:** [DB] 1890/26/1000 (preventive), 1920/26/1000 (definitive, a pensión), 1791/26/1000.

## C. Staff

### 15. Appointments and contracts (designaciones, contrataciones)

- **Pregunta:** ¿A quién contrató o designó la Intendencia, en qué cargo y por qué mecanismo? (Hires and appointments.)
- **Vocabulary** [DB]: `CONTRATACIONES - SE CONTRATA AL CIUDADANO/A ... COMO RESULTADO DEL CONCURSO ABIERTO DE OPOSICIÓN Y MÉRITOS Nº ...`; `SE PRORROGA LA CONTRATACIÓN`; `DESIGNACIÓN INTERINA EN EL PUESTO ... GRADO SIR 10`; `SE DESIGNA ... EN MISIÓN DE SERVICIO`; `VOLUNTARIADO SOCIAL`; `PASANTÍA`; `SE PRESUPUESTA A ...`; `pase en comisión`; directors: `se designa su subrogante`, `Encargado/a subrogante`. Norms: Art. D.30, D.33, D.83.3.1, R.160.1.3 Volumen III del Digesto.
- **Where:** GESTIÓN HUMANA Y RECURSOS MATERIALES / CONTRATACIONES (48), DESIGNACIONES (13), PRESUPUESTACIONES, PASES EN COMISION, LLAMADOS; PLANIFICACION / ENCARGATURA; SECRETARIA GENERAL / LICENCIA-INTERINATO.
- **Recipe (facts tier, authoritative since 2026-12-31):** `select tipo_acto, subtipo, count(*) from v_actos where tipo_acto in ('contratacion','designacion') group by 1, 2` (`n_personas` when the act lists several people). [DB: 125 contrataciones (57 pasantías, 32 by competition, 19 prórrogas), 76 designaciones.]
- **Recipe:** counts by tema with `reso_norm`; direct appointments of trust positions: FTS `"cargo de particular confianza" OR "D.30"` [phrase UNVERIFIED in data, norm D.30 seen 5 times]; by person: `find_entities(tipo='persona')` with roles `funcionario`, `ciudadano`, `pasante`.
- **Traps:** "y otros/as" hides a list in the body (rol `nomina`); "designación" also covers juries, commissions and street names; a prórroga is not a new hire; tema is often wrong for staff rows.
- **Verified example:** [DB] 4823/26 (contract after open competition 1413), 5025/26 (prórroga), 5070/26 (interim designation), 4775/26 (presupuestación of a group), 5112/26 (pase en comisión from ANP).

### 16. Assignment of tasks and interim posts (asignación de tareas, interinatos)

- **Pregunta:** ¿A quién se le asignaron tareas de mayor responsabilidad o un interinato, y con qué diferencia de sueldo? (Higher-duty assignments.)
- **Vocabulary** [DB]: `ASIGNACIÓN DE TAREAS - SE ASIGNAN ... LAS TAREAS Y RESPONSABILIDADES DEL PUESTO ...`; `ASIGNACIÓN DE TAREAS/INTERINATOS - SE PRORROGAN ... LAS ASIGNACIONES DE TAREAS Y RESPONSABILIDADES Y LOS INTERINATOS DE VARIOS/AS FUNCIONARIOS/AS DEL DEPARTAMENTO DE ...`; `SE CONVALIDA LA DESIGNACIÓN INTERINA EN EL PUESTO J6335-0`; norm Art. D.131.1 Vol. III.
- **Where:** GESTIÓN HUMANA Y RECURSOS MATERIALES / ASIGNACION DE TAREAS (34 in December 2026, with a year-end wave of blanket extensions).
- **Recipe (facts tier, authoritative since 2026-12-31):** `select count(*), sum(n_personas) from v_actos where tipo_acto = 'asignacion_tareas'`. [DB: 50.]
- **Recipe:** `count_resoluciones(tema='ASIGNACION DE TAREAS')`; people through entities with rol `funcionario` / `nomina`; the pay step is in the body (`Grado SIR`).
- **Traps:** year-end extensions list dozens of people in one resolution, so resolutions are not persons; December is not a typical month.
- **Verified example:** [DB] 4934/26, 5140/26, 5121/26, 5028/26.

### 17. Extra pay: compensations, overtime, extended hours, per diems

- **Pregunta:** ¿Quién cobra compensaciones especiales u horas extras por encima del tope? (Special compensations and overtime.)
- **Vocabulary** [DB]: `SE AUTORIZA EL PAGO DE UNA COMPENSACIÓN ESPECIAL MENSUAL ... EQUIVALENTE A LA DIFERENCIA ENTRE EL GRADO SIR 4 ... Y EL GRADO SIR 11`; `COMPENSACIÓN ESPECIAL POR ÚNICA VEZ`; `Se autoriza a ... a realizar horas extras al amparo del Art. R.175.6 del Vol. III`; `Se exceptúa horas extras a ...` (exception to the cap, R.175.3 / R.175.5); `EXTENSIÓN HORARIA - SE REINCORPORA AL RÉGIMEN DE EXTENSIÓN HORARIA A 8 HORAS`; `Se asigna viático con rendición`; `ayuda económica`.
- **Where:** tema COMPENSACIONES ADICIONALES (28), HORAS EXTRAS (10, /5100), HORAS EXTRAS (175.6) (18, /5110), EXTENSIONES HORARIAS (13), VIATICOS (7), AYUDA ECONOMICA (8+), DESCANSOS COMPENSATORIOS (6).
- **Recipe (facts tier, authoritative since 2026-12-31):** `select tipo_acto, subtipo, count(*) from v_actos where tipo_acto in ('compensacion','horas_extras','extension_horaria') group by 1, 2` (`horas_extras.subtipo = 'excepcion_tope'` is the exception to the cap). [DB: 34 / 70 (20 exceptions) / 34.]
- **Recipe:** counts by `tema_norm`; amounts only where the body states them (`monto` entities); per person via `find_entities`.
- **Traps:** "compensación" is also `precio compensatorio` (urbanism) and `descanso compensatorio`; delegated summaries name the person but not the amount; this is the category where the privacy rule matters most: aggregate freely, do not build a per-person pay profile.
- **Verified example:** [DB] 4838/26 (monthly special compensation, SIR 4 to SIR 11), 5116/26 (one-off), 935/26/5110 (R.175.6), 752/26/5100 (exception), 4937/26 (extensión horaria).

### 18. Leave and stand-ins of officials (licencias, interinatos)

- **Pregunta:** ¿Quién quedó a cargo de tal dirección mientras su titular estaba de licencia? ¿Cuántos días de licencia tomó el director X? (Leave of officials: "vacaciones" in everyday words.)
- **Vocabulary** [DB]: `Se concede licencia anual reglamentaria en el período ... al director general del Departamento de ... y se designa su subrogante`; `licencia extraordinaria`; `licencia adelantada`; `se consigna que el cargo de Alcalde del Municipio E será ejercido interinamente por ...`; `encargatura`.
- **Where:** SECRETARIA GENERAL / LICENCIA-INTERINATO (14) and LICENCIAS INTERINATOS (3); ADMINISTRACION DE RECURSOS HUMANOS / LICENCIAS (60, rank-and-file, `/5110`); PLANIFICACION / ENCARGATURA; DESARROLLO AMBIENTAL / LICENCIA ANUAL REGLAMENTARIA.
- **Recipe (facts tier, authoritative since 2026-12-31):** `select subtipo, count(*) from v_actos where tipo_acto = 'licencia' group by 1` for volumes; the officials' leave with a stand-in still needs the text recipe. [DB: 160 licencias; 20 resolutions with "licencia anual reglamentaria" AND subrogante.]
- **Recipe:** directors: `select count(*) from resoluciones_fts where resoluciones_fts match 'resumen:("licencia anual reglamentaria" AND subrogante* AND director*)'` (without `director*` it also counts other officials); a given official: `find_entities(tipo='persona')`.
- **Traps:** the word "vacaciones" does not appear; `licencia` also means driving licence and software licence; rank-and-file leave (/5110) concerns private employees' personal matters: do not profile.
- **Verified example:** [DB] 4875/26 (Secretaria General), 1934/26/1000 (director of Saneamiento), 5043/26 (interim alcalde), 108/26/6000 (encargatura).

### 19. Discipline: sumarios, sanctions, criminal complaints

- **Pregunta:** ¿Cuántos sumarios y sanciones a funcionarios hubo, y por qué causas? (Disciplinary proceedings.)
- **Vocabulary** [DB]: `Se encomienda a la Unidad Sumarios la realización de una investigación administrativa`; `SUMARIOS - SE DA POR CONCLUIDO EL SUMARIO ADMINISTRATIVO ... Y SE EXONERA DE RESPONSABILIDAD`; `SANCIÓN - SE SANCIONA ... CON 35 DÍAS DE SUSPENSIÓN SIN GOCE DE SUELDO POR ... ACOSO LABORAL`; `radicar una denuncia penal ante Fiscalía General de la Nación`; `denuncia ante el Juzgado de Faltas ... espirometría positiva`; `destitución` [SITE wording, none in December]; `renuncia tácita`.
- **Where:** GESTIÓN HUMANA / SUMARIOS, INVESTIGACIONES ADMINISTRATIVAS; ASESORÍA JURÍDICA / DENUNCIA PENAL (8), SANCIONES/SUSPENSIONES.
- **Recipe (facts tier, authoritative since 2026-12-31):** `select subtipo, resultado, count(*) from v_actos where tipo_acto = 'sumario' group by 1, 2` (`subtipo` = sumario | sancion | investigacion); criminal complaints are `tipo_acto = 'accion_judicial'`. [DB: 31 and 20.]
- **Recipe:** `count_resoluciones(query='sumario* OR "investigacion administrativa" OR sancion*', match='raw')`; causes by phrase (`"acoso laboral"`, `"violencia laboral"`, `espirometria`).
- **Traps:** the denuncia penal resolutions for positive breath tests concern **drivers stopped in traffic controls, mostly not employees** [SITE: about 1,580 such /5400 acts in a "licencia de conducir" search]; many summaries deliberately omit the name ("a un funcionario que se desempeña en ..."): keep it that way.
- **Verified example:** [DB] 4779/26 (35 days' suspension), 4926/26 (sumario closed, no responsibility), 1692/26/5000 (investigation ordered), 264/26/5400 (criminal complaint).

## D. Movilidad

### 20. Taxi and passenger-transport permits

- **Pregunta:** ¿Qué permisos de taxi se transfirieron o revocaron? ¿Qué se resolvió sobre aplicaciones de transporte? (Taxi permits; ride-hailing.)
- **Vocabulary** [DB][SITE]: `permiso para la prestación de servicios de automóviles con taxímetro identificado con la matrícula STX 1336, al que está afectado el vehículo empadronado con el Nº ...`; `Formalizar la transferencia del permiso` / `de la cuota parte del permiso`; `REVOCACIÓN STX. REVOCAR EL PERMISO DE TAXIMETRO`; `se mantiene la vigencia del permiso`; `taxis accesibles`; `plataformas electrónicas` (Art. D.860.15 Vol. V); `transporte no autorizado de pasajeros` (35 UR fines); remises and school transport [UNVERIFIED wording].
- **Where:** MOVILIDAD / PERMISOS DE TAXI; delegated /1500 for transfers; promulgaciones for exceptions. [SITE] "permiso de taxi" with "transferencia": 402 hits; 16, 26, 26, 34, 9 in 2022 to 2026.
- **Recipe (facts tier, authoritative since 2026-12-31):** `select numero, fecha, etapa, resultado, resumen from v_actos where tipo_acto = 'permiso_transporte'`. [DB: 11.]
- **Recipe (by action, preferred since facts-v3):** `select subtipo, accion, count(*) from v_actos where tipo_acto = 'permiso_transporte' group by 1, 2`; transfers: `accion in ('transferencia', 'formalizacion')`, the two reported apart (`transferencia` = a transfer authorised; `formalizacion` = a transfer formalised, which is a different permit from the authorised ones in the loaded data, so a question about permits transferred needs both), with `efecto in ('otorga', 'reemplaza')`: the same `accion` also has annulments (`deja_sin_efecto`) and requests to the Junta (`solicita`); revocations: `accion = 'revocacion'`. `subtipo` is the kind of vehicle (taxi | remise; it was 'taxi' for every row before facts-v3). Other values of `accion`: continuidad, vigencia (kept in force through the Junta), sancion, vehiculo, subsidio, modificacion, otros. The text pattern (`reso_norm(resumen) like '%TRANSFERENCIA%'`) keeps working as a cross-check. Fines to permit holders are administrative fines: `v_multas where motivo = 'inspeccion_anual'`. [DB, April to December 2026: 150 acts; taxi 95 transfers, 10 formalisations, 1 revocation; remise 12, 1, 1.]
- **Recipe:** `count_resoluciones(query='taximetro OR taxi* OR STX', match='raw')`; a permit: `find_entities(text='STX 6189', tipo='matricula')`; action from the summary verb (transfer / revoke / keep).
- **Traps:** holders are private individuals with C.I. in the summary: report the permit and the act, not a list of people and IDs; a plate here identifies the **permit**, not a fined car. The public copy has no plates outside the fine lists: there a permit is found by its resolution.
- **Verified example:** [DB] 5039/26 (revocation, STX 6189), 5156/26 (promulgación keeping a permit in force), 4776/26 (proyecto on accessible taxis), 5186/26 (platforms). [SITE] 972/25/1500, 599/22/1500.

### 21. Traffic fines and plates

- **Pregunta:** ¿Qué multas de tránsito tiene la matrícula X? ¿Cuántas multas por exceso de velocidad se aplicaron este año? (Traffic fines by plate and by offence.)
- See [`traffic-fines-study.md`](traffic-fines-study.md). Short version: **yes**, bulk fine lists with plates are published as delegated resolutions (MOVILIDAD and DIVISIÓN TRANSITO, temas `MULTAS CGM` and `MULTAS PATENTES`), one row per fine: plate, article, offence, UR. [SITE]
- **Recipe (facts tier, authoritative since 2026-12-31):** one row per fine in `multas_transito`. A plate: `select numero, fecha_resolucion, articulo, descripcion, categoria, monto_ur, source_url from v_multas_por_matricula where matricula = 'SBC1234'` (uppercase, no spaces). By offence and year: `select * from v_multas_ranking_anual` (also `v_multas_ranking_mensual`, `v_multas_totales`, `v_multas_por_tipo`, `v_multas_top_matriculas`). [DB: 22,077 fines of 18,625 plates in the 15 lists approved on 2026-08-06; 8,366 for speeding.]
- **Text recipe (cross-check):** `count_resoluciones(tema='MULTAS CGM')` counts resolutions, not fines. A plate in the text: FTS `"SBC 1234" OR SBC1234` (both spellings occur).
- **Trap:** every date is the date of the resolution, not of the offence; the source has no place, time or driver, and `monto_ur` is empty for unpaid-patente rows. Lists appear late and in batches: none dated November or December 2026 were listed by the site as of 2026-12-31 (the newest seen was September 2026), so "fines this year" today means the lists of one day. Never join a plate to a person.
- **Verified example:** [SITE] 714/26/1500 (2026-08-06, 525 rows), 190/26/4700 (about 2,027 rows), 712/26/1500 (1,218 rows, circulating with unpaid patente).

## E. Legal and institutional

### 22. Appeals and their outcome (recursos)

- **Pregunta:** ¿Cuántos recursos se presentaron contra decisiones de la Intendencia y cuántos prosperaron? (Appeals and outcomes.)
- **Vocabulary** [DB]: `RECURSO - NO SE HACE LUGAR AL RECURSO DE REPOSICIÓN (or DE APELACIÓN INTERPUESTO EN SUBSIDIO) INTERPUESTO POR ... CONTRA LA RESOLUCIÓN N.º ...`; `SE HACE LUGAR PARCIALMENTE`; `SE HACE LUGAR AL RECURSO ... Y SE DEJA SIN EFECTO LA RESOLUCIÓN`; `petición administrativa`; `denegatoria ficta`.
- **Where:** ASESORÍA JURÍDICA / RECURSOS (31), ASESORÍA JURÍDICA / VARIOS (peticiones), RECURSOS FINANCIEROS / RECURSO DE REPOSICION, PLANIFICACION / NO HACER LUGAR.
- **Evidence** [DB, December 2026]: the recipe below returns 29 rejected, 3 partly upheld, 6 upheld, 7 other (a regex over all index summaries, including petitions filed under other temas, gave 30 / 3 / about 5).
- **Recipe (facts tier, authoritative since 2026-12-31):** `select tipo_recurso, decision, count(*) from v_recursos group by 1, 2` (`resolucion_impugnada`, `organo_impugnado`, `recurrente`). Since facts-v2 the view has appeals proper only; administrative petitions are in `v_peticiones` (same columns) and the lifting of a stay (`actos.subtipo = 'efecto_suspensivo'`) is in neither. [DB 2026-04-06 to 2026-12-30: 274 appeals: rejected 236, upheld 28, partly 3, other 7; 68 petitions: rejected 57, upheld 7, partly 3, other 1.]
- **Recipe (authoritative):**
  ```sql
  select case when reso_norm(resumen) like '%NO SE HACE LUGAR%' or reso_norm(resumen) like '%NO HACER LUGAR%' then 'rechazado'
              when reso_norm(resumen) like '%LUGAR PARCIALMENTE%' then 'parcial'
              when reso_norm(resumen) like '%SE HACE LUGAR%' or reso_norm(resumen) like '%HACER LUGAR%' then 'acogido'
              else 'otro' end resultado, count(*) n
  from resoluciones
  where reso_norm(resumen) like '%RECURSO%' or reso_norm(resumen) like '%PETICION%' or tema_norm like '%RECURSO%'
  group by 1
  ```
- **Traps:** test "no se hace lugar" **before** "se hace lugar" (substring); `RECURSOS` is also a word in department names (RECURSOS FINANCIEROS, RECURSOS HUMANOS), so never match the department; "no se accede" also appears for access-to-information; court cases (TCA) are outside the corpus.
- **Verified example:** [DB] 4893/26 (rejected, company), 4780/26 (partly upheld against a /1200 fine), 138/26/6300 (upheld, earlier resolution annulled), 0862/26 [SITE] (car-rental firms on the traffic-fine procedure).

### 23. Agreements and contracts (convenios)

- **Pregunta:** ¿Qué convenios firmó la Intendencia con la organización X, y por cuánto? (Agreements.)
- **Vocabulary** [DB]: `CONVENIO. SE APRUEBA UN TEXTO DE CONVENIO PARTICULAR A SUSCRIBIRSE CON INACOOP POR LAS TAREAS DE ...`; `contrato de donación modal`; `contrato de comodato`; `contrato de concesión de uso`; `cesión de créditos`; `convenio marco`; signature "mecanismo previsto en el Art. 280 de la Constitución". Norms: TOCAF art. 33 literal D numeral 1; Ley 18.407 (cooperatives).
- **Where:** DESARROLLO URBANO / CONVENIOS/CONTRATOS (30 in December, mostly INACOOP cooperatives for urban maintenance), SECRETARIA GENERAL / CONVENIOS/CONTRATOS (10), CULTURA, MOVILIDAD, DESARROLLO SOCIAL; ASESORIA JURIDICA / CESION DE CREDITOS (6).
- **Recipe (facts tier, authoritative since 2026-12-31):** `select subtipo, count(*) from v_actos where tipo_acto = 'convenio' group by 1` (`subtipo` = convenio | donacion | comodato | cesion_creditos | concesion_uso | ...). [DB: 125; 39 with INACOOP in the summary.]
- **Recipe:** `count_resoluciones(tema='CONVENIOS/CONTRATOS')`; counterpart: `find_entities(tipo='organizacion')` + `entity_resolutions`; amount: body (`solicitud de pedido N.º ... por la suma de $ ...`).
- **Traps:** the resolution approves a **text to be signed**, not the signed agreement; "convenio" also means payment plans and collective labour agreements; the full agreement text is embedded and dominates the embedding chunks.
- **Verified example:** [DB] 4810/26 (INACOOP, $ 4,110,798), 4854/26 (Centro Ceibal), 4988/26 (donación modal, presupuesto participativo), 5165/26 (concesión de uso, proyecto de decreto), 253/26/5400 (cesión de créditos).

### 24. Access-to-information requests

- **Pregunta:** ¿Cuántos pedidos de acceso a la información pública se respondieron, cuántos se negaron y sobre qué temas? (FOI requests.)
- **Vocabulary** [DB]: `Se accede a la solicitud de acceso a la información pública tramitada por expediente Nº 2026-1090-98-...`; `Se accede parcialmente`; `No se accede ... y se notifica al/la interesado/a el informe`; `Se prorroga por 20 días hábiles ... el plazo para contestar`; Ley N.º 18.381; Ley 18.331 (personal data) in denials; the body's RESULTANDO states what was asked ("el/la peticionante solicita información respecto a ...").
- **Where:** SECRETARIA GENERAL / ACCESO A LA INFORMACION, all `/1000`: 98 in December 2026 (the largest single tema).
- **Evidence** [DB, December 2026]: the recipe below returns 78 granted, 2 partly, 8 denied, 8 deadline extensions, 2 other.
- **Recipe (facts tier, authoritative since 2026-12-31):** `select resultado, tuvo_prorroga, count(*) from v_acceso_informacion group by 1, 2` (one row per request; `v_actos where tipo_acto = 'acceso_informacion'` counts resolutions). [DB: 165 requests: 138 granted, 9 denied, 3 partly, 13 with only a deadline extension so far.]
- **Recipe (topics):** `select puesto, tema_pedido, n_pedidos, n_negados, pedidos_en_total from v_acceso_informacion_temas order by puesto`. Classes by keywords of the request (the first RESULTANDO; the summary has only the file number): say so.
- **Recipe (authoritative):**
  ```sql
  select case when reso_norm(resumen) like 'NO SE ACCEDE%' then 'denegado'
              when reso_norm(resumen) like '%ACCEDE PARCIALMENTE%' then 'parcial'
              when reso_norm(resumen) like 'SE ACCEDE%' then 'concedido'
              when reso_norm(resumen) like '%PRORROGA%' then 'prorroga'
              else 'otro' end resultado, count(*) n
  from resoluciones where tema_norm = 'ACCESO A LA INFORMACION' group by 1
  ```
  Topic of the requests: `search_resoluciones(query='...', tema='ACCESO A LA INFORMACION')` (semantic works well here because the body paraphrases the request).
- **Traps:** the requester is anonymous by design; a prórroga and the later answer are two rows for one request (same expediente: use the `expediente` entity to pair them); the answer itself is not in the resolution.
- **Verified example:** [DB] 1949/26/1000 (granted), 1896/26/1000 (partly), 1922/26/1000 (denied), 1788/26/1000 (extension; request about the vehicle fleet).

### 25. Decrees: what was sent to the Junta and what was promulgated

- **Pregunta:** ¿Qué proyectos de decreto envió el Intendente a la Junta Departamental y qué decretos promulgó? (Bills and promulgations.)
- **Vocabulary** [DB]: `PROYECTO DE DECRETO. SE SOLICITA ANUENCIA A LA JUNTA DEPARTAMENTAL DE MONTEVIDEO PARA ...`; `REMITIR A CONSIDERACIÓN DE LA JUNTA DEPARTAMENTAL`; `PROMULGACIÓN - SE PROMULGA EL DECRETO N.º 39.546 Y SE ...`; `quedó fictamente promulgado`.
- **Where:** tema PROYECTOS DE DECRETO (10 across five departamentos) and SECRETARIA GENERAL / PROMULGACIONES DE DECRETO (20) in December 2026.
- **Recipe (facts tier, authoritative since 2026-12-31):** `select tipo_acto, count(numero_proyecto) as pedidos_todos, sum(etapa_alcanzada = 'proyecto_decreto') as pedidos_pendientes, count(numero_promulgacion) as promulgados from v_decretos group by 1` (say whether a figure is of all the requests or of the pending ones) and `select caso_clave, numero_proyecto, fecha_proyecto, numero_promulgacion, fecha_promulgacion, dias_en_junta from v_decretos` (request and promulgation paired by `caso_clave`). [DB: 53 requests and 78 promulgations as resolutions.]
- **Recipe:** counts by tema; to pair a project with its decree, the promulgation's body cites the originating resolution ("de conformidad con la Resolución Nº 2513/23"): use `related_resolutions` or the `resolucion` entities with rol `cita`.
- **Traps:** the decree number (5 digits, `39.546`) is not a resolution number; a decree can be promulgated by silence ("fictamente").
- **Verified example:** [DB] 4874/26, 4958/26 (proyectos), 4955/26, 5163/26, 5186/26 (promulgaciones).

### 26. Declarations of interest, sponsorships, use of public space

- **Pregunta:** ¿Qué eventos fueron declarados de interés o autorizados a usar espacios públicos? (Declarations of interest; filming and events.)
- **Vocabulary** [DB]: `INTERÉS - SE DECLARA DE INTERÉS DE ESTA INTENDENCIA ...`; `Convalidar lo actuado autorizando a la productora ..., el uso de los espacios públicos ... con motivo de filmar escenas para ...`; `apoyo económico`; `auspicio` [UNVERIFIED wording].
- **Where:** SECRETARIA GENERAL / DECLARAR DE INTERES (7); CULTURA / ESPACIO PUBLICO (22, all /8000, almost all film shoots).
- **Recipe (facts tier, authoritative since 2026-12-31):** `select numero, fecha, resumen from v_actos where tipo_acto in ('declaracion_interes','espacio_publico')`. [DB: 23 and 35.]
- **Recipe:** counts by tema; production companies via `organizacion` entities.
- **Trap:** `ESPACIO PUBLICO` under CULTURA is filming, not plazas; naming of spaces is entry 6.
- **Verified example:** [DB] 4967/26, 4762/26 (interest), 586/26/8000, 575/26/8000 (filming).

## F. Cross-cutting lookups

### 27. Who signed what

- **Pregunta:** ¿Qué resoluciones firmó el director X? ¿Quién firma las multas? (Signatories.)
- **Vocabulary** [DB]: Intendente resolutions end `NOMBRE, INTENDENTE DE MONTEVIDEO.- NOMBRE, SECRETARIA GENERAL.-` (or `SECRETARIO GENERAL (I)` when interim); delegated ones end with one director, e.g. `Director General del Departamento de ...`, `Director (I)`. `(I)` means interim.
- **Recipe (authoritative):** `select firmante, count(*) from resoluciones group by 1 order by 2 desc`; one person: `reso_norm(firmante) like '%APELLIDO%'`, or entities with `rol='firmante'`.
- **Traps:** the same person is written in several ways (full names in capitals on Intendente resolutions, short form on delegated ones); 9 distinct `firmante` strings for 166 parsed rows already; the interim Secretary signs during leave (pair with entry 18).
- **Verified example:** [DB] 44 rows signed by Intendente + Secretaria General; 59 by the Secretaria General alone (delegated /1000).

### 28. Everything about entity X or expediente E

- **Pregunta:** Mostrame todo lo que hay sobre la empresa X / el expediente 2026-1090-98-003591 / la resolución 4521/26. (Entity and case-file dossier.)
- **Vocabulary** [DB]: expedientes `AAAA-NNNN-98-NNNNNN`; companies with `RUT 21XXXXXXXXXX` (12 digits) or `proveedor N.º`; cited acts `Resolución Nº 4521/26 de fecha ...`.
- **Recipe (facts tier, authoritative since 2026-12-31):** a case across time: `select numero, fecha, tipo_acto, etapa, resultado from v_actos where expediente = ?` or `caso_clave = 'EXP:<expediente>'`; `v_casos.numeros` lists the resolutions of a case.
- **Recipe:** `find_entities(text=...)` (optionally `tipo='organizacion' | 'rut' | 'expediente' | 'resolucion' | 'persona'`), then `entity_resolutions` (exact total, roles, context) and `related_entities`. A case across time: `related_resolutions(numero)`. Always back with FTS (`"razon social"` in quotes, or the RUT digits), because entities have incomplete recall. Chain of an act: search the number as a cited `resolucion` entity excluding `rol='propio'`.
- **Traps:** homonyms among people; one company under several spellings and under a trade name; an expediente can produce several resolutions (extension, answer, appeal) and one resolution can settle several expedientes; for private individuals follow the privacy rule in `bot-instructions.md`.
- **Verified example:** [DB] the football association appears in 14 resolutions (fines); Tribunal de Cuentas in 12; licitación P160528 in 10; 5098/26 cites 4521/26.

---

## Entries still unverified in the local DB (no rows yet, or December only)

| Entry | Status |
|---|---|
| 1, 2, 3 height and parameters | Vocabulary and multi-year counts verified on the site; local DB has only 4 December 2026 cases, 2 of them parsed bodies read from raw HTML |
| 5 expropriations | 4 local rows (November 2026); multi-year counts from the site only |
| 9 remisión / condonación proper | No evidence anywhere; prescripción verified |
| 20 taxi transfers (/1500) | Site only; local has 1 revocation and 2 decrees |
| 21 traffic fines | 15 lists of 2026-08-06 parsed (22,077 fines); every other date still missing locally |
| 15 "cargo de particular confianza" phrase, 26 "auspicio", 14 "levantamiento de clausura" | Wording not seen in December data |
| All per-year counts | Site search only; must be recomputed from the DB once the crawl reaches 2022 |
