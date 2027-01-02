# Findings: what the corpus says (December 2026)

> **Snapshot of 2026-12-31**, written with 1,264 resolutions loaded, kept as the record of that analysis. Several gaps
> described here are fixed since then (the backfill that reported empty months, kinds of act, the plate parser, amounts
> and roles) and the figures are not current: query the database, and see `docs/querying.md` and issue #37 for the state.

## Coverage (read this first)

- Checked with `uv run reso stats` at the start and at the end of the analysis (2026-12-31): both times
  1,264 resolutions, dates 2026-08-06 to 2026-12-30. The corpus did not grow while this was written.
- What that range really contains:
  - **December 2026 (2026-12-01 to 2026-12-30): 1,041 resolutions, complete** (1,041 listed in the
    daily index, 1,041 fetched and parsed).
  - November 2026: the index (`raw_documents`: numero, departamento, tema, resumen) has 1,022 rows for
    2026-11-03 to 2026-11-30, but only 198 bodies (2026-11-03 to 2026-11-09) are parsed.
  - 2026-08-06: 25 resolutions (a single day, kept because it holds the bulk traffic-fine tables).
- **Every number below is for December 2026 only (2026-12-01 to 2026-12-30, n = 1,041) unless the
  finding says otherwise.** All queries carry the date filter, so they return the same result after
  the crawl extends the corpus.
- December is a year-end month (budget closing, 2027 commitments, summer contracts). Nothing here is
  extrapolated to a year. Where a November figure is given it comes from the index only.
- "Exact" = SQL count over structured columns or FTS wording. "Text-derived" = a pattern over the
  body (the SQL is given; it counts wording, not meaning). "Entity-derived" = depends on the
  rule-based entity extractor, whose errors are quantified in `data-gaps.md`.
- Privacy: private individuals are referred to by resolution number only. Sole-proprietor firms
  (empresas unipersonales, whose legal name is a person's name) are also referred to by resolution
  number.

Run any block with `uv run reso sql "<statement>"`.

---

## 1. Six in ten resolutions are not signed by the Intendente, and the Intendente signs on Mondays

615 of 1,041 (59%) are delegated resolutions (number format `NNNN/26/UNIT`, signed by a department
director); 426 (41%) are the Intendente's (`NNNN/26`). 368 of the Intendente's 426 (86%) are dated on
one of the four Mondays (7, 14, 21, 28 December); 537 of all 1,041 (52%) fall on those four days.

```sql
select case strftime('%w', fecha) when '1' then '1 lun' when '2' then '2 mar' when '3' then '3 mie'
            when '4' then '4 jue' else '5 vie' end dia,
       count(*) n, sum(numero not like '%/%/%') intendente, sum(numero like '%/%/%') delegadas,
       count(distinct fecha) dias
from resoluciones where fecha between '2026-12-01' and '2026-12-31' group by 1;
```

Caveat: exact. One month; the Monday pattern should be re-checked on November once parsed.
**So what:** an alert or digest product has a natural weekly cadence (Monday evening), and "who signed"
is recoverable from the number alone, without parsing the signature.

## 2. Staff administration is 43% of the volume

445 of 1,041 resolutions come from the three staff departments (Gestión Humana y Recursos Materiales
314, Administración de Recursos Humanos 104, Administración de Personal 27). Largest topics: licences
77, contracts 48, task assignments 34, additional compensations 28, overtime 28 (18 + 10), internships
25, resignations 17. Disciplinary matters are rare: 4 sumarios, 4 administrative investigations.

```sql
select departamento_norm d, tema_norm t, count(*) n from resoluciones
where fecha between '2026-12-01' and '2026-12-31'
  and departamento_norm in ('GESTION HUMANA Y RECURSOS MATERIALES',
      'ADMINISTRACION DE RECURSOS HUMANOS','ADMINISTRACION DE PERSONAL')
group by 1, 2 order by 1, 3 desc;
```

Caveat: exact for the source's own categories; note that Gestión Humana also issues 42 PAGOS and 45
reiterations that are purchases, not staff acts (finding 4). 476 of the 1,041 resolutions (46%) carry
at least one identity-card number (1,002 distinct numbers), and 31 resolutions are staff tables
(`rol = 'nomina'`, 458 people).
**So what:** any public product must decide what to do with almost half the corpus; aggregate counts by
unit and act type are safe, a person-searchable index is not (see `mvp-proposals.md`, privacy notes).

## 3. 81 observed expenses were reiterated in one month, 69% of them for bypassing a procurement procedure

81 resolutions (7.8% of the month) reiterate an expense observed by the Tribunal de Cuentas. Cited
ground, read from the sentence that follows "observó":

| Ground | n | Departments |
|---|---|---|
| TOCAF art. 33 (procurement procedure) | 56 | Gestión Humana 34, Secretaría General 15, Desarrollo Social 4, Movilidad 2, Recursos Financieros 1 |
| TOCAF art. 13 (expense charged to the wrong fiscal year) | 10 | Secretaría General 8, Desarrollo Urbano 1, Cultura 1 |
| Constitution art. 86 | 9 | Gestión Humana 9 (staff contracts and posts) |
| TOCAF art. 15 (no budget availability) | 4 | Secretaría General 3, Cultura 1 |
| Ley 20.451 art. 4 (4% cap on posts) | 1 | Gestión Humana |
| Ground not stated in the text | 1 | Gestión Humana |

All 81 cite Constitution art. 211 lit. B as the basis for reiterating.

```sql
select motivo, count(*) n, group_concat(distinct d) departamentos from (
  select departamento_norm d,
    case when seg like '%20.451%' then 'Ley 20.451 art. 4'
         when seg like '%86 de la Constituci%' then 'Constitucion art. 86'
         when seg like '%33%TOCAF%' or seg like '%33%Texto Ordenado%' or seg like '%artículo 33%' then 'TOCAF art. 33'
         when seg like '%13º%' or seg like '%Art. 13%' or seg like '%artículo 13%' then 'TOCAF art. 13'
         when seg like '%15º%' or seg like '%Art. 15%' or seg like '%artículo 15%' then 'TOCAF art. 15'
         else 'sin motivo en el texto' end motivo
  from (select departamento,
               substr(texto, case when instr(texto,'observ') > 0 then instr(texto,'observ')
                                  else instr(texto,'oberv') end, 330) seg
        from resoluciones
        where fecha between '2026-12-01' and '2026-12-31' and tema_norm like '%REITERACION%'))
group by 1 order by n desc;
```

Caveat: text-derived (330 characters after the first "observ"; one resolution misspells it "obervó").
All 81 were read by pattern and the 20 non-obvious ones by eye; the table matches. The entity index
alone gives a wrong picture: `Art. 33 TOCAF` appears in 73 December resolutions because awards also
cite it. The source uses three spellings of the topic (REITERACION DE GASTO 34, REITERACION DE GASTOS
28, REITERACIONES PAGO/GASTOS 19).
**So what:** the observed-spending monitor is the cheapest high-interest product: the ground, the
payee and the amount sit in fixed positions of a short text.

## 4. One structural case explains 42% of the reiterations: vehicle hire under tenders that ended in 2024

34 of the 81 reiterations (all in Gestión Humana y Recursos Materiales) say the same thing: the
Servicio de Locomoción keeps paying hired vehicles to "las empresas adjudicatarias de las
licitaciones que finalizaron su vínculo el 31 de diciembre de 2024", because the new tender is
delayed. Each month every payment is first validated ("convalidar lo actuado", 34 PAGOS resolutions
in December), then observed under art. 33, then reiterated. December holds two full cycles (October
and November services): 17 distinct suppliers (by RUT), UYU 5,514,262.91 reiterated in total,
UYU 99,843 to 275,193 per payment.

```sql
select count(*) n, sum(mx) total, min(mx), max(mx) from (
  select r.id, (select max(cast(substr(e.valor_norm,5) as real)) from resolucion_entities re
                join entities e on e.id = re.entity_id
                where re.resolucion_id = r.id and e.tipo = 'monto' and e.valor_norm like 'UYU %') mx
  from resoluciones r
  where r.fecha between '2026-12-01' and '2026-12-31' and r.tema_norm like '%REITERACION%'
    and r.texto like '%finalizaron su vínculo%');

select count(distinct e.id) ruts from resolucion_entities re join entities e on e.id = re.entity_id
join resoluciones r on r.id = re.resolucion_id
where r.fecha between '2026-12-01' and '2026-12-31' and r.tema_norm like '%REITERACION%'
  and r.texto like '%finalizaron su vínculo%' and e.tipo = 'rut' and re.rol <> 'propio';

select tema_norm t, count(*) n, sum(texto like '%Servicio de Locomoci%') locomocion,
       sum(texto like '%onvalid%') convalida
from resoluciones where fecha between '2026-12-01' and '2026-12-31'
  and departamento_norm = 'GESTION HUMANA Y RECURSOS MATERIALES'
  and tema_norm in ('PAGOS','REITERACION DE GASTO') group by 1;
```

Caveat: exact wording match; amounts are entity-derived (one amount per text here, so max = the
amount). The same 17 suppliers also appear in a second, separate monthly series in Secretaría General
(Licitación Pública P160528, cited by 14 December resolutions). Whether this has lasted the full two
years since December 2024 cannot be said from one month: it needs the backfill.
**So what:** a monitor that groups reiterations by stated cause turns 34 routine-looking acts into one
story ("24 months of payments outside a contract"), and the next crawl months will confirm or refute it.

## 5. The observation-to-reiteration loop closes in about 12 days; UYU 53.7 million was reiterated

For 45 December reiterations the original resolution is also in the corpus. The gap between the two
dates is 5 to 41 days, mean 11.9, with two modes at 8 and 12 days. Summing the largest peso amount of
each reiteration gives UYU 53,654,433 over the 69 reiterations that carry a peso amount (12 have none:
mostly staff contracts). Largest: a UYU 12,000,000 modal donation to Asociación Civil Cireneos
(4880/26), two monthly payments of UYU 7,139,174 plus VAT to Cooperativa 31 de Enero for towing and
fine-collection services (4952/26, 5038/26; the Tribunal found the exclusivity exception not
justified), UYU 5,500,000 to FUNDAPPAS (4984/26), UYU 4,530,723.76 to Management Fiduciario y
Profesional SA (5049/26), UYU 3,882,105.99 to JCDecaux Ooh Uruguay SA (5101/26, a 2025 invoice).

```sql
select dias, count(*) n from (
  select r.id, min(julianday(r.fecha) - julianday(x.fecha)) dias
  from resoluciones r
  join resolucion_entities re on re.resolucion_id = r.id and re.rol = 'cita'
  join entities e on e.id = re.entity_id and e.tipo = 'resolucion'
  join resoluciones x on x.numero = e.valor_norm and x.id <> r.id
  where r.fecha between '2026-12-01' and '2026-12-31' and r.tema_norm like '%REITERACION%'
    and reso_norm(x.tema) not like '%REITERACION%' group by r.id) group by 1;

select count(*) n, sum(mx) total, sum(mx is not null) con_monto from (
  select r.id, (select max(cast(substr(e.valor_norm,5) as real)) from resolucion_entities re
                join entities e on e.id = re.entity_id
                where re.resolucion_id = r.id and e.tipo = 'monto' and e.valor_norm like 'UYU %') mx
  from resoluciones r
  where r.fecha between '2026-12-01' and '2026-12-31' and r.tema_norm like '%REITERACION%');
```

Caveat: entity-derived. "Largest amount per resolution" understates multi-invoice reiterations (a
separate pass that adds every amount in the RESUELVE section gives UYU 53.96 million) and ignores
"más IVA". The 36 reiterations without a pair cite originals from before 2026-11-03.
**So what:** an alert "your original resolution was observed and reiterated" is feasible with a
two-week window, and the reiterated total per month is a headline number nobody publishes.

## 6. Ten reiterations are simply late invoices from 2025, eight of them bus tickets for neighbourhood councillors

10 reiterations cite TOCAF art. 13. In 9 the text says the invoice was "entregada fuera de fecha" or
belongs to a 2025 service: bus passes for concejales vecinales billed by CUTCSA, COETC, UCOT and
COMESA (1935, 1936, 1937, 1938, 1946, 1948, 1959 /26/1000), a June 2025 service of the Jefatura de
Policía de Montevideo (1921/26/1000) and the JCDecaux invoice above.

```sql
select r.numero, r.fecha, substr(r.resumen, 1, 160) from resoluciones_fts f
join resoluciones r on r.id = f.rowid
where resoluciones_fts match '"fuera de fecha"' and r.fecha between '2026-12-01' and '2026-12-31'
  and r.tema_norm like '%REITERACION%';
```

Caveat: exact wording (9 rows); the tenth art. 13 case words it differently.
**So what:** "cause" matters more than "article": a product should separate bookkeeping lag from
contracting without a procedure, or it will overstate irregularity.

## 7. Awards: 17 acts, UYU 406 million, three tenders are 70% of it; five direct purchases "by exception"

12 ADJUDICACIONES and 5 AMPLIACIONES, 16 of them from Recursos Financieros. Twelve state a peso
amount in the summary, total UYU 406,099,500. The six public tenders awarded "ad referéndum" of the
Tribunal de Cuentas add up to UYU 358,856,338:

| Resolution | Awardee | Object | UYU |
|---|---|---|---|
| 5073/26 | Polticor SA and a sole-proprietor firm | waste collection support, Zona Limpia, up to 12 months | 119,988,582 |
| 5169/26 | Nimatus SA | sewer rehabilitation (liner), 11 CCZ | 96,790,485 |
| 4971/26 | Acción Promocional 18 de Julio | cleaning of watercourses, 2 years | 66,570,240 |
| 5168/26 | Idalar SA | infrastructure, barrio Vista Linda | 37,286,233 |
| 5060/26 | Tornometal SA | six backhoes | 19,423,006 |
| 2812/26/2000 | Lejacir SA | infrastructure, padrón 88.791 | 18,797,792 |

The top three are 69.8% of the UYU 406 million and the top five 84.4%. Five awards are direct
purchases by exception under TOCAF art. 33 lit. D num. 10 (4865, 4868, 4872, 5048, 5170 /26), three
of them for the "Plan Fiestas" clean-up. One sole-proprietor firm is an awardee in three of the 17
acts (4868/26, 4872/26, 5073/26), twice together with Polticor SA. Extensions under art. 74 reach
100% (4970/26, 5172/26) and 99.01% (5167/26, 8,000 waste containers from Atma SA, USD 244,000).

```sql
select numero, tema, departamento_norm d, resumen from resoluciones
where fecha between '2026-12-01' and '2026-12-31'
  and tema_norm in ('ADJUDICACIONES','AMPLIACIONES') order by numero;
```

Caveat: amounts were read from the 17 summaries by hand (three summaries give no amount: 4868, 5048,
5172; two are in USD: 140/26/6300 and 5167/26). A "share of the top 10" is meaningless with 12
amounts in one month, so top 3 and top 5 are given instead. The `monto` entity cannot replace the
manual reading: the largest amount in the text is not the award in 4973/26 (44,118,518 in the text
against an extension of 22,059,259) nor in 4867/26 (24,304,572 against 6,888,906).
**So what:** a procurement table of about 15 to 20 rows a month is small enough to extract with
summary-level rules and to verify by eye; concentration needs a year of data to mean anything.

## 8. The big money is not procurement: 2027 transport subsidies, trust transfers and cooperative agreements

- Movilidad authorised UYU 2,088,294,077 for 2027 subsidised public-transport trips (5065/26), plus
  estimated UYU 139,314,016 (boleto ABC, 5063/26) and UYU 88,299,050 (frequent-user benefit, 5062/26)
  to República Negocios Fiduciarios.
- 11 resolutions move money to or through trusts (fideicomisos), the largest UYU 250,000,000 to the
  Fideicomiso de Administración Ambiental de Limpieza y Recolección (5177/26).
- 28 agreements with INACOOP (Instituto Nacional del Cooperativismo), 27 of them for the División
  Espacios Públicos (maintenance of public spaces by social cooperatives): UYU 245,313,444 summing the
  largest amount of each (UYU 3,978,635 to 13,362,330 each).

```sql
select count(*) n, sum(mx) total, min(mx), max(mx) from (
  select r.id, max(cast(substr(e.valor_norm,5) as real)) mx from resoluciones r
  join resolucion_entities re on re.resolucion_id = r.id
  join entities e on e.id = re.entity_id and e.tipo = 'monto' and e.valor_norm like 'UYU %'
  where r.fecha between '2026-12-01' and '2026-12-31' and r.resumen like '%INACOOP%'
    and r.tema_norm = 'CONVENIOS/CONTRATOS' group by r.id);

select numero, departamento_norm d, tema, substr(resumen, 1, 200) from resoluciones
where fecha between '2026-12-01' and '2026-12-31' and reso_norm(resumen) like '%FIDEICOMISO%';
```

Caveat: for the INACOOP agreements the largest amount was checked on two texts (4796/26, 4805/26) and
is the total of the purchase request; not checked on the other 26. These are commitments for 2027,
typical of December; they are not December spending.
**So what:** "who receives money" has four different meanings here (award, payment, transfer to a
trust, agreement with a non-profit). A money product must classify the act before it adds anything.

## 9. Amount entities: the figure is right, its meaning is not, and one "amount" is a bank account

Sample of 20 amount mentions (deterministic pseudo-random order): 20 of 20 values agree with the text
next to them; only 11 of 20 are the headline amount of the act. The other 9 are an instalment (3), one
invoice among several (2), a per-person or component figure (2), an annual estimate (1) and a cost
ceiling (1). Recall is good: every December resolution with a "$ " sign has at least one amount entity.
The largest "amount" in December, UYU 3,077,540,600 (4983/26), is a bank account number inside a table
of grant winners; a second account number in the same table became UYU 110,656,371.

```sql
select r.numero, e.valor_norm, substr(re.contexto, 1, 150) c from resolucion_entities re
join entities e on e.id = re.entity_id join resoluciones r on r.id = re.resolucion_id
where e.tipo = 'monto' and r.fecha between '2026-12-01' and '2026-12-31'
order by (r.id * 7919 + e.id * 104729) % 1009 limit 20;

select r.numero, max(cast(substr(e.valor_norm,5) as real)) mx from resolucion_entities re
join entities e on e.id = re.entity_id join resoluciones r on r.id = re.resolucion_id
where e.tipo = 'monto' and e.valor_norm like 'UYU %' and r.fecha between '2026-12-01' and '2026-12-31'
group by r.id order by mx desc limit 5;
```

Caveat: the sample order depends on internal ids, so a full rebuild of the entity tables changes which
20 rows come out. Judging "headline or not" was done by reading the snippet.
**So what:** amounts are usable today for search ("resolutions above X") but not for sums; sums need a
role per amount (total, instalment, unit, estimate) and a filter for numbers inside table cells.

## 10. Naive totals double count: the same payment is resolved two or three times

45 December reiterations repeat the amount of an original resolution that is also in the corpus
(query in finding 5). Example chain: 1681/26/5000 (2 December, validate and pay) then 1713/26/5000
(9 December, reiterate the same UYU 133,909.78). The towing payments appear three times in December
(5037/26 authorisation, 4952/26 and 5038/26 reiterations of earlier months).

```sql
select r.numero reiteracion, r.fecha, x.numero original, x.fecha fecha_original, x.tema
from resoluciones r
join resolucion_entities re on re.resolucion_id = r.id and re.rol = 'cita'
join entities e on e.id = re.entity_id and e.tipo = 'resolucion'
join resoluciones x on x.numero = e.valor_norm and x.id <> r.id
where r.fecha between '2026-12-01' and '2026-12-31' and r.tema_norm like '%REITERACION%'
  and reso_norm(x.tema) not like '%REITERACION%' order by r.fecha limit 60;
```

Caveat: entity-derived; a few rows link to a cited resolution that is not the reiterated one.
**So what:** the citation edge "reiterates / modifies / extends / revokes" is the single most valuable
relation to extract; without it every spending figure is inflated.

## 11. Urban exceptions come with a price tag: UI 124 million of "mayor aprovechamiento" valued in one month

Three December acts allow building above the regulatory height (exact wording "altura reglamentaria"
or "mayor altura": 4873/26, 4877/26, 5166/26) and nine mention "mayor aprovechamiento". The texts
carry the valuation and the 10% figure:

| Resolution | What | Padrón, zone | Valuation (UI) | 10% (UI) |
|---|---|---|---|---|
| 4873/26 (project to the Junta) | collective housing above 9 m, 12% parking deficit | 118170, CCZ 16, Municipio C | 94,426,308 | 9,442,630.80 |
| 4877/26 then 5161/26 (Decreto 39.575) | Liverpool Fútbol Club stadium | 418344, CCZ 14, Municipio A | 27,473,836 | 2,747,383.60 |
| 4884/26 then 5154/26 (Decreto 39.576) | Cooperativa de vivienda Los Geranios, 100% exemption | 432246, CCZ 11, Municipio D | 2,247,954 | exempted |
| 5166/26 (Intendente, "modificación simple") | clinical laboratory, Bv. Artigas | 122211, CCZ 5, Municipio CH | 234,422 | 23,442.20 |

Two projects sent to the Junta Departamental on 9 and 10 December were promulgated as decrees on 28
December: 18 and 19 days.

```sql
select r.numero, r.fecha, r.tema, e.valor_norm, substr(re.contexto, 1, 110) c
from resolucion_entities re join entities e on e.id = re.entity_id
join resoluciones r on r.id = re.resolucion_id
where e.tipo = 'monto' and e.valor_norm like 'UI %'
  and r.numero in ('4873/26','4877/26','4884/26','5166/26','5154/26','5161/26');

select count(*) n, group_concat(r.numero) from resoluciones_fts f join resoluciones r on r.id = f.rowid
where resoluciones_fts match '"altura reglamentaria" OR "mayor altura"'
  and r.fecha between '2026-12-01' and '2026-12-31';
```

Caveat: keyword count exact (3); the semantic estimate for "excepción para construir un edificio más
alto que lo permitido" at similarity 0.6 is 2, so semantic search undercounts here. The 10% is the
figure the text states; whether it is the full compensatory price was not checked in the ordinance.
No expropriation was ordered in December (0 summaries with "expropia*"; 3 incidental mentions).
**So what:** the question the owner asked ("how many towers above the limit") has a natural second
column (what was valued and what was charged or waived), and the summary already gives padrón,
street, CCZ and Municipio for these acts.

## 12. Parcels: 95 padrones in 62 resolutions, only three recur, and location is rarely stated

95 distinct land padrones appear in 62 resolutions; 74 resolutions contain the word. Only 3 padrones
appear in more than one resolution: the two project-then-decree pairs above and one parcel fined
three times in the month at UR 54 each (1801, 1807, 1902 /26/1000, same owner). Only 14 of the 74
resolutions with "padrón" also name a Municipio or a CCZ; 180 resolutions contain an address phrase
("con frente a", "ubicado en", "sito en", "con domicilio en"); 9 mention a barrio.

```sql
select e.nombre, count(distinct r.id) n, group_concat(distinct r.numero) nums
from resoluciones r join resolucion_entities re on re.resolucion_id = r.id
join entities e on e.id = re.entity_id and e.tipo = 'padron'
where r.fecha between '2026-12-01' and '2026-12-31' group by e.id having n > 1;

select count(*) from resoluciones_fts f join resoluciones r on r.id = f.rowid
where resoluciones_fts match 'padron* AND ("centro comunal zonal" OR ccz)'
  and r.fecha between '2026-12-01' and '2026-12-31';
```

Caveat: 12 resolutions with the word have no padrón entity; reading the snippets, 1 is a real miss
(4766/26, "padrón número 92.926"), 7 are generic uses ("el padrón de obrados"), 3 are vehicle
"padrones" (a vehicle registration number: 4863/26, 5039/26, 5045/26) and 1 is a surname. So recall
is high when a number is present. Viabilidad de uso: 9 resolutions, only 3 with a padrón entity.
**So what:** "what is happening on this padrón" has too few repeat hits in a month to be a product by
itself; it becomes one with (a) years of history and (b) a join to the IMM parcel layer to get
Municipio, CCZ and barrio for every padrón, since the text gives them in under 20% of cases.

## 13. Fines: a third of the month's fines went to the football and basketball federations for crowd events

74 fines (Secretaría General 55, Prosecretaría 17). 17 are to the Asociación Uruguaya de Fútbol
(UR 425 in total, events at six stadiums) and 6 to the Federación Uruguaya de Basketball (UR 140):
23 of 74 (31%). 41 of the 74 texts mention "reincidencia". Sum of the largest UR figure per
resolution: UR 2,860.5.

```sql
select count(*) multas, sum(ur) suma_ur, sum(texto like '%reincidencia%') con_reincidencia,
       sum(texto like '%Asociación Uruguaya de Fútbol%') auf, sum(texto like '%Basketball%') fubb,
       sum(case when texto like '%Asociación Uruguaya de Fútbol%' then ur end) ur_auf,
       sum(case when texto like '%Basketball%' then ur end) ur_fubb
from (select r.texto, (select max(cast(substr(e.valor_norm,4) as real)) from resolucion_entities re
                       join entities e on e.id = re.entity_id
                       where re.resolucion_id = r.id and e.tipo = 'monto' and e.valor_norm like 'UR %') ur
      from resoluciones r
      where r.fecha between '2026-12-01' and '2026-12-31' and r.tema_norm = 'MULTAS');
```

Caveat: the UR total is an upper reading (largest UR per text; some texts quote an earlier fine).
Taking the first UR figure of the RESUELVE section gives UR 2,397.5 over 71 fines. The one AUF fine
read in full (1809/26/1000) is for "alteración de capacidad" under Volumen XIII of the Digesto, at
the "third or more reincidence" rate; the offence of the other 22 was not extracted.
**So what:** fines to organisations are nameable, recurrent and have a reincidence ladder: a clean
ranking product. Fines to individuals (most of the rest) name private people in the summary and
should only be published aggregated.

## 14. Appeals: 26 of 35 rejected

35 resolutions resolve an appeal or petition (31 from Asesoría Jurídica). Outcome from the summary:
26 rejected (74%), 3 upheld (one "for exclusively formal reasons"), 3 partially upheld, 3 other
(lifting a suspensive effect, modifying an earlier act, annulling for formal reasons).

```sql
select case when s like '%NO HACER LUGAR%' or s like '%NO SE HACE LUGAR%' or s like '%NO HA LUGAR%'
              or s like '%NO HACE LUGAR%' then 'rechazado'
            when s like '%PARCIAL%' then 'parcial'
            when s like '%HACER LUGAR%' or s like '%SE HACE LUGAR%' or s like '%HA LUGAR%' then 'aceptado'
            else 'otro' end resultado, count(*) n
from (select reso_norm(resumen) s from resoluciones
      where fecha between '2026-12-01' and '2026-12-31'
        and (tema_norm like '%RECURSO%' or tema_norm = 'NO HACER LUGAR'))
group by 1;
```

Caveat: text-derived from the summary; the 9 non-rejections were read. 35 cases is too few to break
down by subject or by department of origin.
**So what:** an appeals scoreboard is a one-rule extraction, but only becomes informative (which kinds
of act get overturned) with a year or more.

## 15. Access to information: 98 requests resolved, none refused in the summary

98 resolutions, all from Secretaría General, all citing Ley 18.381: 88 grant access, 2 grant it
partially, 8 extend the deadline, 0 refuse.

```sql
select case when s like '%PRORROG%' then 'prorroga del plazo' when s like '%PARCIAL%' then 'acceso parcial'
            when s like '%NO HACER LUGAR%' or s like '%NO SE HACE LUGAR%' or s like '%DENIEG%' then 'denegado'
            when s like '%HACER LUGAR%' or s like '%HACE LUGAR%' or s like '%ACCEDE%' then 'concedido'
            else 'otro' end resultado, count(*) n
from (select reso_norm(resumen) s from resoluciones
      where fecha between '2026-12-01' and '2026-12-31' and tema_norm = 'ACCESO A LA INFORMACION')
group by 1;
```

Caveat: text-derived from the summary. A grant in the summary can still withhold part of the
information in the body (not checked). November's index has 72 such resolutions.
**So what:** this is the largest single topic (9.4% of the month) and what people ask the IMM is
itself a signal: a "what is being asked" digest needs only the summary plus topic clustering. The
requesters are private individuals and must not be shown.

## 16. Citations: one delegation resolution is cited by half the corpus, and 87% of cited resolutions are outside it

1,371 citation links from December resolutions point to 475 distinct earlier resolutions; 403 of
those are cited once. Resolución 0308/26 (29 January 2026, delegation of powers) is cited by 524 of
1,041 (50.3%); next are 2287/13 (70, the fine schedule in UR), 4401/13 and 0648/23 (27 each, both
cited from CONVENIOS/CONTRATOS texts, apparently the agreement template; not read in full). Only 64 of the 475 cited resolutions (13%) exist in the corpus. Most
cited norms: Ley 18.381 (98), Constitution art. 211 (82), Digesto art. R.69 (75), Constitution
art. 280 (74), TOCAF art. 33 (73), Decreto 34.134 (70), TOCAF art. 114 (70), Decreto 21.626 (57).

```sql
select e.nombre, count(distinct r.id) n from resoluciones r
join resolucion_entities re on re.resolucion_id = r.id and re.rol = 'cita'
join entities e on e.id = re.entity_id and e.tipo = 'resolucion'
where r.fecha between '2026-12-01' and '2026-12-31' group by e.id order by n desc limit 15;

select count(distinct e.id) from resoluciones r
join resolucion_entities re on re.resolucion_id = r.id and re.rol = 'cita'
join entities e on e.id = re.entity_id and e.tipo = 'resolucion'
where r.fecha between '2026-12-01' and '2026-12-31'
  and exists (select 1 from resoluciones x where x.numero = e.valor_norm);
```

Caveat: entity-derived. The hubs are authority citations ("facultades delegadas por Resolución..."),
not case history.
**So what:** a citation graph is only interesting after removing the 10 or so enabling acts and after
the crawl reaches the cited years; the useful edges are the case edges of finding 10.

## 17. Co-occurrence by lift finds templates and aliases first, real relations second

Pairs (organisation with unit or organisation) with at least 3 shared resolutions, ranked by lift
(observed / expected under independence). The top of the list is dominated by (a) one agreement
template: INACOOP, División Espacios Públicos, BROU, Banco de Seguros del Estado and a false entity
"Revisión Limitada" co-occur in the same 26 to 27 texts (lift 22 to 39); (b) aliases of one body
counted as two (MEF and Ministerio de Economía y Finanzas, lift 149; "Corporación Nacional" and
CONAFIN AFISA). Pairs that reflect a real working relation: Sindicato de Vendedores de Diarios y
Revistas with Unidad Gestión Comercial (4 of 4, lift 61), Banco de Previsión Social with Unidad
Cuentas Personales (13, lift 43), Banco de Seguros del Estado with Unidad Control y Asesoramiento de
Seguros (10 of 10, lift 25), Giberol SA with Servicio de Compras (3 of 3, lift 47), Cooperativa
Cooparte with División Artes y Ciencias (3 of 3, lift 52).

```sql
with m as (
  select distinct re.resolucion_id rid, e.id eid, e.tipo, e.nombre
  from resolucion_entities re join entities e on e.id = re.entity_id
  join resoluciones r on r.id = re.resolucion_id
  where r.fecha between '2026-12-01' and '2026-12-31'
    and e.tipo in ('organizacion','unidad') and re.rol not in ('propio','firmante')),
f as (select eid, tipo, nombre, count(*) n from m group by eid),
p as (select a.eid a, b.eid b, count(*) nab from m a join m b on a.rid = b.rid and a.eid < b.eid
      where a.tipo = 'organizacion' or b.tipo = 'organizacion' group by 1, 2 having nab >= 3)
select fa.nombre ent_a, fb.nombre ent_b, fa.n na, fb.n nb, p.nab,
       round(p.nab * 1041.0 / (fa.n * fb.n), 1) lift
from p join f fa on fa.eid = p.a join f fb on fb.eid = p.b
order by lift desc, nab desc limit 45;
```

Caveat: entity-derived; with a 3-resolution floor and one month, lift is unstable (a 3-of-3 pair
gets a huge value). Company-with-company pairs do not reach the floor: of about 130 company-like
entities in December only about a dozen appear in two or more resolutions.
**So what:** a "who works with whom" network is not a one-month product. It needs alias merging, a
boilerplate filter (drop entities that only appear inside agreement templates) and at least a year.

## 18. The published series has holes: 90% of the Recursos Financieros delegated numbers are not in the index

The Intendente's December numbers run 4762 to 5187 with no gap (426 of 426). Delegated series do have
gaps: Secretaría General (`/1000`) 18 missing of 231, Prosecretaría (`/1200`) 12 of 29, Gestión
Humana (`/5000`) 6 of 140, Cultura (`/8000`) 1 of 50, and Recursos Financieros (`/2000`) 76 missing of
83. Over November and December together the `/2000` series spans 2558 to 2812 (255 numbers) and only
26 are listed.

```sql
select substr(numero, instr(numero,'/26/') + 4) unidad,
       min(cast(substr(numero,1,instr(numero,'/')-1) as int)) mn,
       max(cast(substr(numero,1,instr(numero,'/')-1) as int)) mx, count(*) n,
       max(cast(substr(numero,1,instr(numero,'/')-1) as int))
         - min(cast(substr(numero,1,instr(numero,'/')-1) as int)) + 1 - count(*) huecos
from resoluciones where fecha between '2026-12-01' and '2026-12-31' and numero like '%/26/%'
group by 1 order by n desc;

select numero, fecha_aprobacion, tema from raw_documents where numero like '%/26/2000' order by numero;
```

Caveat: exact for what the daily listing shows. A missing number may be unpublished on purpose (the
`/2000` acts that are listed are tax matters of individual taxpayers: remissions, prescriptions,
exemptions), annulled, or approved on a date outside the range. Not checked against the site's
search by number.
**So what:** "published versus issued" is measurable per department from the numbering alone; it is a
transparency indicator nobody computes, and it bounds what any product on this source can claim.

## 19. Traffic fines by plate exist only in batches, and half the rows are not extracted

The index for November and December (2,063 rows) has no bulk traffic-fine resolution. All plate data
in the corpus comes from one day, 2026-08-06: 15 bulk resolutions (11 "MULTAS CGM" of División
Tránsito plus 4 of Movilidad) with about 22,300 text lines and 11,313 extracted plate mentions.
Extraction is uneven: 1,480 plates from 2,039 lines in 185/26/4700 but 54 from 2,034 lines in
189/26/4700, whose rows start with plates like "AAA5655" and "AAB 1411".

```sql
select r.numero, r.tema, count(*) placas,
       (length(r.texto) - length(replace(r.texto, char(10), ''))) + 1 lineas
from resolucion_entities re join entities e on e.id = re.entity_id and e.tipo = 'matricula'
join resoluciones r on r.id = re.resolucion_id where r.fecha = '2026-08-06'
group by r.id order by r.numero;
```

Caveat: coverage here is the single day 2026-08-06, not December. Lines approximate rows (headers and
wrapped rows inflate the count), so "about half" is an estimate; the per-resolution contrast is exact.
**So what:** the plate-search product depends on finding which days carry these batches (they are not
daily) and on a plate pattern that accepts every format; today a search for a plate has roughly an
even chance of missing it.

## 20. What an alert would have fired on in December

Entities seen in two or more different weeks of December: 71 of 283 organisations, 28 of 141 RUTs,
54 of 1,074 expedientes, 3 of 95 padrones, 2 of 30 tenders. Concrete alerts that would have fired:
the Asociación Uruguaya de Fútbol (17 fines: 14 on 4 December, 3 on 9 December), Cooperativa 31 de Enero (3
resolutions, 2 of them reiterations), Licitación Pública P160528 (14 resolutions), padrón 15698
(fined on 4 December twice and again on 14 December, under three different expedientes, so only a
padrón alert links them), expediente 2026-4021-98-000047 (3 fines on 4 and 14 December), and both
decree promulgations
of finding 11 for anyone following padrones 418344 or 432246. At topic level, reiterations peak in
the first week of the month and in the last week of the year (index, weeks starting 3 November:
27, 8, 6, 7, 30, 26, 8, 11, 26), following the monthly payment cycle.

```sql
select tipo, count(*) entidades, sum(sem >= 2) en_2_o_mas_semanas, sum(n >= 3) en_3_o_mas_resoluciones
from (select e.tipo, e.id, count(distinct r.id) n, count(distinct strftime('%W', r.fecha)) sem
      from resolucion_entities re join entities e on e.id = re.entity_id
      join resoluciones r on r.id = re.resolucion_id
      where r.fecha between '2026-12-01' and '2026-12-31'
        and e.tipo in ('organizacion','rut','padron','expediente','licitacion')
        and re.rol not in ('firmante') group by e.id) group by 1;

select strftime('%W', fecha_aprobacion) sem, min(fecha_aprobacion) desde, count(*) n,
       sum(tema like 'REITERACI%') reiter, sum(tema = 'MULTAS') multas,
       sum(tema like 'ACCESO A LA INF%') aip, sum(tema = 'ADJUDICACIONES') adj
from raw_documents where fecha_aprobacion between '2026-11-01' and '2026-12-31' group by 1;
```

Caveat: entity-derived for the first query (organisation counts include public bodies that appear by
template, see finding 17); the weekly series is exact and uses the index (November bodies not parsed).
**So what:** alerts on a RUT, a tender number, an expediente or a padrón are precise and already
possible; alerts on a company name need alias merging first; topic alerts can run on the index alone,
the same day, without fetching bodies.
