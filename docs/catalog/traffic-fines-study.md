# Study: traffic fines and vehicle plates in IMM resolutions

Question from the owner: can we "parse the tickets to drivers issued by the Intendencia and
assemble the plates"?

## Verification scope

- Date of the study: 2026-12-31.
- Local DB at that time: 1,041 resolutions, all dated December 2026 (2026-12-01 to 2026-12-30).
  It holds **no** traffic-fine resolution (no `/1500` or `/4700` number, no `MULTAS CGM` tema) and only 17 `matricula` entities.
- Everything below marked [SITE] comes from the IMM site itself: the full-text search (results
  capped at 2,000 and ranked by relevance), two daily listings (2026-08-06 and 2026-12-09) and
  three documents read in full (714/26/1500, 712/26/1500, 190/26/4700).
- [UNVERIFIED] marks general knowledge that was not checked.

## Verdict

**Feasible, and richer than expected.** The Intendencia does publish traffic fines with plates
as resolutions: not one resolution per ticket, but bulk resolutions that each carry a table
("planilla") of hundreds to thousands of fines, one row per fine, with plate, article, offence
and amount in UR. A rule-based extractor can turn them into a clean table. What the resolutions
do **not** give is the date, time and place of each offence, nor the driver.

## What carries plates, by kind of act

| Kind of act | Departamento / tema / number | What it really is | Plates per resolution | Evidence |
|---|---|---|---|---|
| Bulk traffic fines | MOVILIDAD / `MULTAS CGM`, numbers `/1500` | Fines above the Division's limit (delegation up to UR 55): no licence, speed at double the limit or more, no plate, exclusion zone | 525 rows, 324 distinct plates in 714/26/1500 | [SITE] |
| Bulk traffic fines | DIVISIÓN TRANSITO / `MULTAS CGM`, numbers `/4700` | Everyday camera and inspector fines (delegation up to UR 10, UR 12 for speeding): speeding, red light, parking | about 2,027 rows, 1,834 distinct plates in 190/26/4700 | [SITE] |
| Bulk patente fines | MOVILIDAD / `MULTAS PATENTES`, `/1500` | "Circular con deuda de patente": fine of 25% of the annual patente (SUCIVE) | 1,218 rows in 712/26/1500 | [SITE] |
| Individual fine corrections | `/1500`, `/4700` | "Dejar sin efecto la multa aplicada al vehículo matrícula ... y aplicar a [person, C.I.]": the fine is moved to whoever owned or drove the car; also unlicensed passenger transport (35 UR) | 1 | [SITE] 18/24/1500, 231/23/4700, 157/21/4700 |
| Prescription of fines | `/1500` | "Declarar la prescripción de las multas ... al titular de los vehículos matrícula ..." (Ley 19.824 art. 33) | 1 to about 20 | [SITE] 193/26/1500, 242/22/1500 |
| Appeals | ASESORÍA JURÍDICA / RECURSOS | Appeal against a fine or a licence suspension | 1 | [DB] 5079/26, 4777/26 |
| Taxi permits | MOVILIDAD / PERMISOS DE TAXI, `/1500`, promulgaciones | Transfer, revocation or continuity of a permit identified by an `STX` plate | 1 | [DB] 5039/26, 5156/26; [SITE] 402 hits for transfers |
| Patente exemptions | RECURSOS FINANCIEROS / EXONERACIONES, promulgaciones | Exemption from patente de rodados for a vehicle of an institution | 1 or a list | [DB] 5045/26; [SITE] 1874/26, 2648/25 |
| Contractor vehicles | DESARROLLO AMBIENTAL / MULTAS and others | A truck plate mentioned in a contract penalty | 1 | [DB] 5097/26 |
| Auctions of abandoned vehicles | "REMATE - ... subasta de restos de vehículos abandonados (Ley 18.791)" | About 3 to 5 a year; the list of vehicles is "en obrados", not in the text | 0 | [SITE] 4497/26 |
| Drunk-driving complaints | ASESORIA JURIDICA / DENUNCIA PENAL, `/5400` | "denuncia ante el Juzgado de Faltas ... espirometría positiva del Sr. ...": a person, usually no plate in the summary | 0 or 1 | [DB] 255/26/5400; [SITE] about 1,580 such acts match "licencia de conducir" |

## Anatomy of a bulk fine resolution [SITE]

- **Summary:** `Aplicar a los propietarios de los vehículos cuya matrícula se detalla en la siguiente planilla, las multas impuestas en base a las infracciones constatadas. ResolucionInterna_3663D_20260804234951259.txt.`
  The trailing file name is a batch id with a timestamp.
- **Body:** VISTO citing Decreto N.º 19.023 (1978), Decreto N.º 24.785, Resolución N.º 2287/13 and
  Decreto N.º 36.946; RESULTANDO: infractions "constatadas por los equipos de fiscalización del
  Centro de Gestión de Movilidad habiendo analizado las imágenes correspondientes, y/o por
  Inspectores de Tránsito", vista given, no valid descargos; CONSIDERANDO: LATU certification of
  the equipment, the delegation (Resolución N.º 2860/25 for Movilidad up to UR 55; Resoluciones
  644/25/1500 and 680/25/1500 for the Division), Arts. D.710 and D.723 of Volumen V "Tránsito y
  Transporte", Decreto N.º 21.626.
- **Table**, two layouts seen:
  - `/1500`: header `Matrícula Artículo UR Descargos`, rows like
    `6. AAH 1635-ART. 3.1.1: No poseer licencia de conducir o tenerla suspendida-15- No`
  - `/4700`: header `Matrícula Artículo UR`, rows like
    `4 . AAA 8011 ART. 15.4: No respetar señales luminosas 6`
  - `MULTAS PATENTES`: `1. SAA1606-Art 7007: CIRCULAR CON DEUDA DE PATENTE-.- No` (no UR: the fine is 25% of the patente).
- **Closing:** "Notifíquese personalmente a los infractores"; signed by the Director General of
  Movilidad or the Director of the División Tránsito.

Offences seen in the three samples: speeding in four bands (`ART. 13.3.A` up to 20 km/h over,
`13.3.B` 21 to 30, `13.3.C` 31 to double minus one, `13.3.D` double or more), red light
(`15.4`), prohibited or regulated parking (`18.9.1`), unpaid parking fee, no or suspended licence
(`3.1.1`), licence out of category or expired, not showing documents (`4.1.1`, `4.1.2`), not
obeying inspectors (`4.3.2`), no helmet (`21.3.1`), wrong way (`12.6`), missing or damaged plate
(`10.13.1`, `10.13.2`), sidewalk use (`2.2`), no mirrors, pedestrian priority (`15.9.1`),
abandoned vehicle (`1/116`), exclusion zone A and B (`2/1`, UR 20), debt of patente (`7007`).
UR values seen: 0.59, 1, 1.48, 2, 3, 4, 5, 6, 8, 12, 15, 20.

## Volume (rough)

- One day, 2026-08-06, lists 11 `/4700` and 4 `/1500` resolutions out of 25 in total [SITE].
- Numbering reached 190/26/4700 and 714/26/1500 by 2026-08-06, and 861/26/1500 by late
  September 2026; 1,326 Movilidad resolutions in 2024 (1326/24/1500) [SITE]. Not all of those are
  fine lists.
- The phrase "cuya matrícula se detalla" matches 2,000 or more resolutions since 2017 (capped);
  the capped split shows at least 130 to 190 a year in 2022 to 2026 and more in 2019 and 2020 [SITE].
- With 500 to 2,000 rows each, the order of magnitude is **hundreds of thousands of fine rows per
  year**. This is an estimate from three documents; measure it once the crawl has a full month
  that contains them.
- Whether these lists hold **every** fine the IMM issues is [UNVERIFIED]. The RESULTANDO says
  vista was given and descargos were rejected or absent, which suggests they are the fines that
  became firm after notice; fines paid voluntarily before that stage may never appear.
- Publication timing: as of 2026-12-31 the site's listings for December 2026 contain no `/1500`,
  `/4700` or `/4000` resolution (checked on 2026-12-09: the crawl matches the site, 43 of 43).
  Either those offices publish with a delay or issued none; [UNVERIFIED] which. The "keep the last
  7 days fresh" loop will miss late-published items unless it re-walks older days.

## What a structured extractor can reliably pull

Per resolution: `numero`, `fecha`, issuing office (suffix), `tema`, batch id from the summary
(`ResolucionInterna_<id>_<timestamp>.txt`), delegation cited, signer.

Per row (regex over the body between the table header and `2.- Notifíquese`):

| Field | Notes |
|---|---|
| `linea` | Row number; use it to check completeness (max index vs rows parsed: 2,002 of 2,027 with a first-draft regex on 190/26/4700, 521 of 525 on 714/26/1500, 1,218 of 1,218 on 712/26/1500) |
| `matricula_raw`, `matricula` | Normalise: uppercase, remove spaces. Shapes seen: `AAA9999` (most), `AAA999` (motorcycles and older), `A999999`, Mercosur/Argentine `AA999AA`, `AAA9A99` (Brazil), a few malformed. Keep the raw form |
| `articulo` | e.g. `13.3.A`, `18.9.1`, `7007`, `1/116` |
| `descripcion` | Offence text; map to a small controlled list (speeding band, red light, parking, licence, documents, helmet, plate, exclusion zone, patente debt, other) |
| `ur` | Decimal comma (`0,59`); empty for patente fines |
| `descargos` | `No` / `Sí` where the column exists |

Things the extractor must handle:

1. **Mixed encoding inside one page**: some rows arrive as UTF-8 bytes inside an ISO-8859-1 page
   (`mÃ¡ximas`, `seÃ±ales`). Repair per row (`row.encode('latin-1').decode('utf-8')` when it succeeds).
2. Typing noise: `Iugar` with a capital I for `lugar`, lowercase plates, plates with and without
   a space, row numbers with a space before the dot.
3. The same plate repeated in one list (several offences) and across lists.
4. These documents are large (75 to 160 KB of HTML). They should **not** go through the generic
   entity extractor (thousands of `matricula` entities per document would swamp the entity index)
   nor be embedded row by row. Recommended: a dedicated table, e.g.
   `multas_transito(resolucion_id, linea, matricula, matricula_raw, articulo, descripcion, categoria, ur, descargos)`,
   an index on `matricula`, and embedding only the header part of the body.

What cannot be extracted because it is not there: date, time and place of the offence, the
camera or inspector, the driver or owner (name, C.I.), the vehicle make, whether the fine was
paid. The amount in pesos needs the UR value of the period.

## What questions this enables

- "How many speeding fines at double the limit or more were made firm in 2025?" (exact, from the table)
- "Which offences bring the most UR?" (exact)
- "How many fines to foreign plates?" (by plate shape, approximate)
- "Does plate X appear, in which resolutions and for what?" (exact lookup; see privacy)
- "How many vehicles were fined for circulating with unpaid patente each month?" (exact)
- Not answerable: "where are the cameras that fine the most", "fines per neighbourhood",
  "who was driving".

## Privacy

A plate is not a name, but it identifies a vehicle and through it a person. The lists are public
acts, yet the individual corrections put name, C.I. and plate in the same summary. Recommended
rule for the chatbot: aggregates freely; a single-plate lookup answers with the resolutions and
offences found for that plate; never join a plate to a person's name or C.I., and never list
plates or C.I. numbers in bulk. Whether to offer plate lookup at all is a product decision for
the owner.

## What the IMM publishes elsewhere (leads, all [UNVERIFIED])

- **SUCIVE** (sucive.gub.uy): the official per-vehicle query of patente debt and fines, by plate
  plus padrón or other vehicle data. It is the authoritative place for "does my car have fines",
  including payment status, which resolutions do not show. Not open data and not bulk.
- **IMM "consulta de multas de tránsito"** on montevideo.gub.uy: a per-plate query for drivers. [UNVERIFIED]
- **Open data catalogue** (catalogodatos.gub.uy, and the IMM's own open-data pages): the IMM
  publishes traffic datasets such as vehicle counts and speeds from the Centro de Gestión de
  Movilidad sensors; whether an itemised or aggregated traffic-fines dataset exists there was not
  checked. Worth one search before building anything large: an official CSV with date and place
  would beat anything extractable from resolutions.
- **Access to information**: the DB itself shows citizens asking the IMM for data through Ley
  18.381 (98 such resolutions in December 2026); a request for fines by camera and month is a
  realistic way to get the dimensions the resolutions lack.

## Follow-up on the loaded data (2026-12-31, issue #33)

Measured on a snapshot with April to December 2026 (9,701 resolutions parsed, 11,229 listed).

- **Volume**: 197 lists, 310,324 fine rows, all lists complete (`multas-v2`). 124 are `MULTAS CGM`
  (111 from the División Tránsito, 13 from Movilidad) and 73 `MULTAS PATENTES`. Update 2027-01-01: of
  1,020 lists (back to November 2023), `multas-v2` left 15 incomplete. In 11 the published page lost
  characters and two rows came out as one; `multas-v3` splits the 2 where the second plate survived.
  The other 4 had `SIN MATRICULA` rows, a space inside the article, repeated plate digits and a row number
  cut short, all read now. 9 lists stay incomplete by one row each.
- **Recognition**: a list is recognised by its table header (`Matrícula Artículo ...`). On every
  fetched resolution this agrees one to one with the index metadata (tema `MULTAS CGM` /
  `MULTAS PATENTES`, summary "cuya matrícula se detalla"): 197 and 197. No other resolution has a
  table of that kind; the other plate-dense acts are prescriptions, taxi-permit fines, vehicle
  destruction lots and patente exemptions.
- **November and December 2026**: the daily indexes of both months (walked on 2026-12-31) list no
  fine list, and no resolution at all numbered `/1500` (Movilidad) or `/4700` (División Tránsito):
  both series stop on 2026-10-09 (861/26/1500, 217/26/4700), while they produced 26 to 151 and 7
  to 40 resolutions a month before. So the lists are not being missed by the parser: they are not
  in the listings. Whether the offices issued none or publish late cannot be told from the data;
  the whole series stopping, permits included, points to late publication [INFERRED].
- **Approval dates**: lists are approved in batches on few days (1 to 4 dates a month). 22 lists
  were listed but not yet fetched in that snapshot (10 of 2026-04-21, 12 of 2026-08-26).
- **"Repaired" rows** (119,754): rows whose accented letters came as UTF-8 bytes inside the
  Latin-1 page. Only eight byte pairs are involved (á, ñ, í, ó, é, Ó, Ñ, ú). It is the normal
  state of the CGM lists, not damage. An independent byte-level re-read of all rows from the raw
  HTML gave the same plate, article, text and amount.
- **Source defects** (5 rows, flagged `dudosa`): a row number without its dot (2), a missing row
  number (1), the UR glued to the text (1), the UR not printed (1).
- **Two kinds of fine**: `MULTAS PATENTES` rows (Art 7007, 117,251 rows, 38%) are fines too, but
  under the SUCIVE tax rules (25% of the annual patente, no UR printed), not the traffic
  ordinance. `multas_transito.regimen` is `sucive_patente` for them and `transito` for the rest.
  The tema is not a safe proxy: one `MULTAS PATENTES` resolution carries 107 ordinary fines.
- **Categories**: `otros` holds 31 rows (driving-school, passengers, taxi-meter and similar rare
  articles). When a description is damaged the article decides the category.

## Recommended next steps

1. Let the crawl reach a month that contains `MULTAS CGM` rows (September 2026 or earlier) and
   confirm departamento and tema names as stored (`DIVISIÓN TRANSITO`, `MOVILIDAD`).
2. Build the row extractor with the completeness check (`max(linea)` equals rows parsed) and the
   per-row encoding repair; unit-test it on anonymised fixtures (replace plates with fake ones).
3. Exclude these documents from generic entity extraction and from row-level embedding.
4. Decide the plate-lookup policy before exposing it in the bot.
5. Check the open-data lead once.
