# Data gaps and extraction problems

> **Snapshot of 2026-12-31**, written with 1,264 resolutions loaded, kept as the record of that analysis. Several gaps
> described here are fixed since then (the backfill that reported empty months, kinds of act, the plate parser, amounts
> and roles) and the figures are not current: query the database, and see `docs/querying.md` and issue #37 for the state.

Ordered by how much each one limits the products in `mvp-proposals.md`. Evidence was gathered on
2026-12-31 with the corpus at 1,264 resolutions (2026-08-06 to 2026-12-30; December 2026 complete with
1,041). Queries run with `uv run reso sql "..."`. Finding numbers refer to `findings.md`.

## 1. The backfill reports whole months as empty, with status "ok"

- **Evidence.** Between 03:32 and 03:40 on 2026-12-31 the crawl ran over every month from 2026-10
  back to 2025-07, about 30 seconds per month, and each run recorded `empty_dates` equal to the number
  of days, `listed: 0`, `failed_dates: []`, status `ok`. The run for 2026-08 says 31 empty dates out
  of 31 while the database holds 25 resolutions dated 2026-08-06 (the same run shows `skipped: 25`).
  November is listed (1,022 rows) but only 198 bodies are parsed.

  ```sql
  select id, started_at, finished_at, status, substr(metrics, 1, 220) from pipeline_runs
  where job_name = 'crawl' order by id desc limit 30;
  select substr(fecha_aprobacion,1,7) m, count(*) listados, sum(fetched_at is not null) bajados
  from raw_documents group by 1;
  ```

- **Limits.** Everything: all eight products need history, and the alert product needs to trust
  "nothing new". Not diagnosed here (crawler code is out of scope for this analysis): it may be a
  listing request that returns an empty or blocked page, or probe runs that should not be logged as
  crawls.
- **Suggested fix.** Treat "a working day with zero listed resolutions" as a failure unless the page
  was positively recognised as an empty listing; assert that a month has at least some hundreds of
  rows; record the HTTP status and body size per date; re-run 2026-08 as the regression case (it must
  list 25 on 2026-08-06).

## 2. No act type and no relation between acts

- **Evidence.** The source's topic is the only classification and it is inconsistent: 89 distinct
  topics in December for 1,041 resolutions, with the same act under several spellings (REITERACION DE
  GASTO 34, REITERACION DE GASTOS 28, REITERACIONES PAGO/GASTOS 19; PAGOS 42, PAGO 13, AUTORIZACION DE
  PAGO 8, AUTORIZACIONES DE PAGO 2, AUTORIZACIONES DE PAGOS 3; four spellings of licence-with-interim).
  Citations have a single role, `cita`, so "reiterates 1681/26/5000" and "under the powers delegated
  by 0308/26" look the same; 0308/26 alone is cited by 524 of 1,041 [16].

  ```sql
  select tema_norm t, count(*) n from resoluciones
  where fecha between '2026-12-01' and '2026-12-31' group by 1 order by 1;
  ```

- **Limits.** Products 1 and 3 (double counting [10]), the digest, the citation graph.
- **Suggested fix.** A rule-based `tipo_acto` from the first verb of the RESUELVE section and the
  summary (adjudicar, ampliar, convalidar y pagar, reiterar, transferir, aprobar convenio, aplicar
  multa, no hacer lugar, promulgar, remitir proyecto...), a normalised topic, and a citation role
  (`reitera`, `modifica`, `deja_sin_efecto`, `amplia`, `promulga`, `delegacion`) taken from the verb
  that governs the cited number.

## 3. Amounts have a value but no role, and numbers in tables become amounts

- **Evidence.** Sample of 20 amount mentions: 20 of 20 values correct, 9 of 20 not the headline
  amount (instalments, single invoices, per-person figures, estimates) [9]. The largest December
  "amount", UYU 3,077,540,600 in 4983/26, is a bank account number in a table cell; another account
  number in the same table became UYU 110,656,371. In awards the largest amount in the text is not the
  award in 4973/26 and 4867/26 [7]. "más IVA" and "IVA incluido" are not captured. Amounts written
  with a colon as millions separator ("$ 4:530.723,76") are parsed correctly.

  ```sql
  select e.valor_norm, substr(re.contexto, 1, 120) from resolucion_entities re
  join entities e on e.id = re.entity_id join resoluciones r on r.id = re.resolucion_id
  where r.numero = '4983/26' and e.tipo = 'monto';
  ```

- **Limits.** Any sum: products 1, 3, 4 and the digest's "top acts by amount".
- **Suggested fix.** Add to each amount mention: section (VISTO, RESULTANDO, RESUELVE), whether it is
  inside a table row, a role guessed from the preceding words ("suma total", "monto total", "cuotas
  de", "cada una", "estimado", "hasta"), and the tax note. Reject as amounts the numbers that follow
  "C.A", "cuenta", "caja de ahorro" or that have no thousands separator and 9 or more digits. Define
  `monto_principal` per resolution as the first amount of the RESUELVE section, falling back to the
  summary.

## 4. Plate extraction misses about half of the rows in bulk traffic-fine resolutions

- **Evidence.** 15 bulk resolutions of 2026-08-06 have about 22,300 text lines and 11,313 plate
  mentions. Per resolution the yield goes from 1,480 plates in 2,039 lines (185/26/4700) to 54 plates
  in 2,034 lines (189/26/4700) and 95 in 2,044 (190/26/4700); the missed rows carry plates such as
  "AAA5655", "AAB 1411", "AAB3122" [19]. No bulk resolution exists in the November or December index,
  so the publication days are unknown.

  ```sql
  select r.numero, count(*) placas,
         (length(r.texto) - length(replace(r.texto, char(10), ''))) + 1 lineas
  from resolucion_entities re join entities e on e.id = re.entity_id and e.tipo = 'matricula'
  join resoluciones r on r.id = re.resolucion_id where r.fecha = '2026-08-06' group by r.id;
  ```

- **Limits.** Product 8 entirely.
- **Suggested fix.** Parse rows, not plates: each row is "sequence . PLATE ART. n: description value".
  Accept any 3 letters plus 3 or 4 digits with an optional space, validate by the row shape instead of
  by a plate prefix list, and test row count against the last sequence number in each text. Store rows
  in their own table (plate, article, description, value). Locate the batch days from the index by
  topic ("MULTAS CGM", "MULTAS PATENTES") once gap 1 is fixed.

## 5. Organisation entities: good recall, fragmented identity, some false entities

- **Evidence.** Recall is high for names with a legal suffix: of 119 (resolution, company) pairs found
  by a pattern for "... S.A. / SRL / SAS / Ltda / Sociedad Anónima" in December texts, 117 have a
  matching organisation entity. But identity is fragmented: of about 130 company-like entity rows,
  roughly 14 are duplicates or junk: spelling variants kept as different entities (AGROVIAL REPUESTOS
  SRL and AGROVIAL RESPUESTOS SRL; POSSAMAI CONSTRUCCIONES LTDA and POSSAMAI CONSTRUCIONES LTDA; R Y K
  INGENIEROS SRL and RYK INGENIEROS SRL; BANCO BTG PACTUAL URUGUAY SA and BANCO BTG URUGUAY SA),
  leading words swallowed into the name (PROPIEDAD DE ALIAN SA, ESTA INTENDENCIA Y MONARCA FILMS SRL,
  E201094001 POLTICOR SA, CIEMSA Y NIMATUS SA), and one false company: "Revisión Limitada" (from
  "Informe de Revisión Limitada", an audit report) is the seventh most frequent organisation with 27
  resolutions, plus "Informe de Revisión Limitada" with 3. Public bodies exist under acronym and full
  name as separate entities (MEF 4 and Ministerio de Economía y Finanzas 7; MEC and Ministerio de
  Educación y Cultura; MSP and Ministerio de Salud Pública; "Corporación Nacional" 7 as a fragment).
  Unit names are truncated or merged ("División Espacios Públicos de la Ide", "Departamento de
  Desarrollo Movilidad", "Secretaría General y Recursos Financieros"). The `proveedor` role is set on
  73 organisations; awardees named only in a summary list are missed.

  ```sql
  select e.valor_norm, count(distinct r.id) n, max(re.rol) rol from resolucion_entities re
  join entities e on e.id = re.entity_id join resoluciones r on r.id = re.resolucion_id
  where r.fecha between '2026-12-01' and '2026-12-31' and e.tipo = 'organizacion'
    and (e.valor_norm like '% SA' or e.valor_norm like '% SRL' or e.valor_norm like '% SAS'
         or e.valor_norm like '% LTDA%' or e.valor_norm like '%COOPERATIVA%')
  group by e.id order by e.valor_norm;
  ```

- **Limits.** Name-based alerts (product 2), supplier rankings (product 3), networks [17].
- **Suggested fix.** Use the RUT as the identity when one is within the same sentence and attach names
  to it (141 RUTs in December); an alias table for public bodies; strip leading "propiedad de", "esta
  Intendencia y", purchase codes; stop-list "Revisión Limitada"; merge names at edit distance 1 or 2
  when they share a RUT or a resolution chain.

## 6. No structured location

- **Evidence.** 74 December resolutions mention a padrón, 14 of them state CCZ or Municipio, 9
  mention a barrio; 180 have a free-text address phrase. There are no entities for address, CCZ,
  Municipio or barrio; "Municipio F" and "Centro Comunal Zonal Nº 9" exist only as `unidad` (the
  office, not the place). Vehicle registration numbers are also called "padrón" (4863/26, 5039/26,
  5045/26) and one surname is "Padrón" (703/26/1200) [12].
- **Limits.** Products 4 and 6, and any map.
- **Suggested fix.** Extract `ubicacion` (street and number or corner), CCZ and Municipio from the
  phrase "ubicado dentro de los límites del Servicio Centro Comunal Zonal Nº N, Municipio X"; join
  padrón numbers to the IMM parcel layer (external, to be loaded); exclude padrones of 9 digits
  starting with 90 that sit next to "matrícula" or "vehículo".

## 7. The published series is incomplete by design or by omission, and the corpus cannot tell which

- **Evidence.** Finding 18: the Recursos Financieros delegated series shows 26 of 255 numbers over
  November and December; Secretaría General misses 18 of 231 in December, Prosecretaría 12 of 29. The
  Intendente's series has no gap.
- **Limits.** Any claim of the form "all resolutions about X"; product 7 is this gap turned into a
  product.
- **Suggested fix.** Probe missing numbers through the site's search by number; record the result
  (not found, found under another date) in a `numeros_faltantes` table; report coverage per series in
  `reso stats`.

## 8. Cited resolutions rarely resolve to a row

- **Evidence.** 64 of 475 resolutions cited from December exist in the corpus (13%) [16]; 45 of 81
  reiterations find their original [5]. The join is on `resoluciones.numero = entities.valor_norm`,
  and `valor_norm` drops leading zeros ("308/26" for "0308/26"): all numbers in the corpus today have
  no leading zero, so it works, but January to March numbers ("0142/26") must be checked when the
  crawl reaches them.
- **Limits.** Chains in products 1, 3 and 4.
- **Suggested fix.** Mostly gap 1. Add a test for the zero-padded join key, and store the cited date
  that the text gives next to the number ("de fecha 2 de diciembre de 2026") so a chain shows the date
  even when the original is not in the corpus.

## 9. Personal data inside texts and summaries

- **Evidence.** 476 of 1,041 December resolutions carry an identity-card number (1,002 distinct);
  31 are staff tables with 458 people; official summaries of fines and traffic-related acts name
  private individuals; 3 resolutions contain bank account numbers of named people or organisations
  (pattern check; 4983/26 lists accounts of grant winners next to identity numbers). Sole-proprietor
  firms are legally named after a person (17 vehicle-hire suppliers in finding 4, one awardee in
  finding 7).

  ```sql
  select re.rol, count(distinct re.resolucion_id) resoluciones, count(distinct e.id) cedulas
  from resolucion_entities re join entities e on e.id = re.entity_id and e.tipo = 'ci'
  join resoluciones r on r.id = re.resolucion_id
  where r.fecha between '2026-12-01' and '2026-12-31' group by 1;
  ```

- **Limits.** What the chatbot and any public page may show: products 2, 5, 6 and 8 most.
- **Suggested fix.** A redaction layer applied at output time (tools and chatbot), not at storage:
  mask identity and bank account numbers always; show person names only with role `firmante` or an
  official post; decide one rule for sole-proprietor firms (suggested: show the RUT and the name only
  in procurement acts, never in fines). Add tests with synthetic fixtures. Keep `data/` out of the
  repository as it is today.

## 10. Semantic counts undercount narrow legal topics

- **Evidence.** "Excepción para construir un edificio más alto que lo permitido" at similarity 0.6
  finds 2 December resolutions; the exact wording finds 3, and 9 mention "mayor aprovechamiento" [11].
- **Limits.** Chatbot answers to "how many" questions.
- **Suggested fix.** Keep the catalog's rule (semantic to find the wording, keyword to count) and add
  the facts tables of gaps 2 to 4 so that the frequent counting questions do not go through
  embeddings at all.

## 11. One month, and a year-end month

- **Evidence.** December concentrates 2027 commitments (UYU 2,088 million of transport subsidies, 28
  cooperative agreements, summer staff contracts) [8]. November's index already differs: 68
  reiterations against 81, 52 fines against 74, 7 awards against 12, 18 staff contracts against 49.

  ```sql
  select substr(fecha_aprobacion,1,7) m, count(*) n, sum(tema like 'REITERACI%') reiter,
         sum(tema = 'MULTAS') multas, sum(tema = 'ADJUDICACIONES') adj, sum(tema = 'CONTRATACIONES') contr
  from raw_documents where fecha_aprobacion between '2026-11-01' and '2026-12-31' group by 1;
  ```

- **Limits.** Every ratio in `findings.md` (shares, rejection rates, concentration).
- **Suggested fix.** Re-run the queries of `findings.md` per month once November bodies are parsed;
  they are all date-filtered and can be parameterised.
