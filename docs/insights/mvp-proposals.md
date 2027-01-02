# MVP proposals, ranked by value over effort

> **Snapshot of 2026-12-31**, written with 1,264 resolutions loaded, kept as the record of that analysis. Several gaps
> described here are fixed since then (the backfill that reported empty months, kinds of act, the plate parser, amounts
> and roles) and the figures are not current: query the database, and see `docs/querying.md` and issue #37 for the state.

Based on `findings.md` (December 2026, 2026-12-01 to 2026-12-30, 1,041 resolutions, complete; plus
the November index and the single day 2026-08-06). Finding numbers in brackets refer to that file.
`docs/catalog/use-cases.md` already lists twelve use cases; this file ranks what to build first, given
what the data actually supports today.

One condition applies to all of them: **history**. Every product below is a one-month demo until the
backfill works (see `data-gaps.md`, gap 1). Products 1, 2 and 3 are still useful with a rolling window
of a few months; products 5, 6 and 7 are not.

| # | Product | Value | Effort | Works with 1 to 3 months? |
|---|---|---|---|---|
| 1 | Observed-spending monitor | High | Low | Yes |
| 2 | Weekly digest and alerts | High | Low | Yes |
| 3 | Awards and commitments table | High | Medium | Yes, as a list; not for concentration |
| 4 | Urban exceptions register | High | Medium | No (about 3 acts a month) |
| 5 | Fines to organisations ranking | Medium | Low | Partly |
| 6 | Parcel and neighbourhood page | Medium | High | No |
| 7 | Published-versus-issued transparency indicator | Medium | Low | Yes |
| 8 | Traffic fines by plate | Medium | Medium | No (batch days must be found first) |

---

## 1. Observed-spending monitor ("gastos observados y reiterados")

- **Who:** journalists, ediles of the Junta Departamental, the Tribunal de Cuentas watchers, suppliers.
- **The question it answers better than the IMM site:** "Which expenses did the Tribunal de Cuentas
  object to this month, on what ground, in favour of whom, for how much, and which ones repeat every
  month?" The site lists 81 separate acts under three differently spelled topics [3].
- **Already in the repo:** topic filter, full text, `Art. N TOCAF` norm entities, RUT and amount
  entities, the citation edge to the original resolution (45 of 81 pairs resolve in December) [5],
  `related_resolutions`.
- **Missing:** a per-reiteration record: ground (the classification SQL of finding 3 is the rule),
  stated cause ("licitación vencida", "factura fuera de fecha", "exclusividad no acreditada"), payee,
  amount (first amount of the RESUELVE section, plus the invoice table when there is one), original
  resolution. A grouping key for recurring series (same RUT + same unit + same cause).
- **First slice in a day:** a `reso facts`-style table `reiteraciones(numero, fecha, departamento,
  motivo, causa, beneficiario, rut, monto, original)` filled by rules, a CLI report
  `reso observed --month 2026-12` that prints the table of finding 3 and the grouped series of
  finding 4, and one chatbot instruction to use it.
- **Main risk:** reading "observed" as "illegal". The reiteration is a lawful mechanism (Constitution
  art. 211 B) and 10 of 81 are late invoices [6]. Wording and a visible "cause" column matter. Some
  payees are sole-proprietor firms named after a person: show the RUT and trade name policy decided
  once (see gap 9).

## 2. Weekly digest and alerts

- **Who:** anyone who follows one thing: a company watching a tender, a neighbourhood group watching
  a padrón, a union watching a unit, a reporter watching a topic.
- **Question:** "Tell me when RUT X, tender P160528, padrón N, expediente E or topic T appears",
  which the site cannot do at all (no subscriptions, no entity search).
- **Already in the repo:** daily index with topic and summary (enough for topic alerts the same day,
  without bodies), entity index with exact keys, the Telegram chatbot work in `docs/chatbot.md`.
- **Missing:** a subscriptions table (key type, key value, chat id), a job that runs after each crawl
  and diffs new resolution ids against subscriptions, a Monday digest (86% of the Intendente's
  resolutions are dated Monday [1]) with the week's counts by topic and the top acts by amount.
- **First slice in a day:** a `reso digest --week 2026-12-21` command that prints, from SQL only:
  counts by topic against the previous four weeks, awards, reiterations, urban acts, fines to
  organisations; and `reso watch add rut 214368590014` stored in a small table with a `reso watch run`
  that prints matches since the last run. Telegram delivery is a second day.
- **Main risk:** false silence. An alert product that misses things is worse than none, and today the
  crawl can report a month as empty without error (gap 1). Alerts on names (not keys) will miss
  aliases (gap 5); restrict the first version to RUT, tender, expediente, padrón and topic.

## 3. Awards and commitments table

- **Who:** suppliers and their competitors, procurement reporters, civil-society budget monitors.
- **Question:** "Who was awarded what this month, by which procedure (public tender, direct purchase
  by exception, extension), for how much?" The site gives the acts one by one; the national
  procurement portal has the tenders but not the IMM's own act, its Tribunal de Cuentas status or the
  later extension.
- **Already in the repo:** topics ADJUDICACIONES and AMPLIACIONES (17 acts in December [7]), tender
  entities (`licitacion`), RUT and company entities with 98% recall for names with a legal suffix
  (gap 5), amount entities with correct values [9].
- **Missing:** the act type (award, extension with its percentage, direct purchase with the art. 33
  literal, payment, transfer to a trust, agreement) and the role of each amount (total, instalment,
  estimate). Without the act type the table mixes UYU 2,088 million of 2027 transport subsidies with
  procurement [8]; without amount roles the largest figure is wrong in at least 2 of 17 awards [7].
- **First slice in a day:** rules over the summary only (it states awardee, procedure, tender number
  and total in 14 of 17 cases) into `adjudicaciones(numero, fecha, procedimiento, licitacion,
  adjudicatario, rut, moneda, monto, plazo, ad_referendum)`, with the 17 December rows as a
  hand-checked gold file for tests.
- **Main risk:** double counting across the chain award, extension, payment, reiteration [10], and
  joint awards where the summary gives one total for two firms (5073/26).

## 4. Urban exceptions register

- **Who:** neighbours, architects and developers, urban reporters, ediles. This is the owner's
  original question ("how many towers above the limit").
- **Question:** "Which buildings were allowed to exceed height or other parameters, where, as what
  kind of plan modification, what was the gain valued at, and what was charged or waived?"
- **Already in the repo:** catalog entries 1 to 3 with the wording, exact keyword counts, padrón and
  UI amount entities; the summary of these acts gives padrón, street, CCZ and Municipio [11].
- **Missing:** a record per act: padrón, address, CCZ, Municipio, parameter exceeded (height, FOS,
  parking, setbacks), modification type (simple, cualificada), valuation in UI, compensatory price,
  exemption, stage (project sent to the Junta, decree promulgated, direct authorisation) and the link
  between project and decree (18 to 19 days apart in December [11]). And years of history: about 3
  to 9 relevant acts a month.
- **First slice in a day:** extract the record above from the December acts (9 mention "mayor
  aprovechamiento"), publish them as a table with the valuation column, and link each project to its
  decree by padrón.
- **Main risk:** volume and coverage: the product has no answer to "the past few years" until the
  backfill reaches them, and the site's own full-text search (cited as [SITE] in the catalog) stays the
  only source for the long series.

## 5. Fines to organisations ranking

- **Who:** sports and nightlife reporters, the federations and venues themselves, neighbours.
- **Question:** "Which organisations and venues are fined most, for what, and at which reincidence
  step?"
- **Already in the repo:** topic MULTAS (74 in December), UR amounts, RUT entities, the venue name in
  a fixed phrase ("establecimiento denominado ...") [13].
- **Missing:** offence (article and the label in parentheses), venue, event date, reincidence step,
  and a flag "payer is an organisation" (has a RUT) versus an individual.
- **First slice in a day:** rules for the stadium and venue fines (23 of 74 in December) into a table
  and a ranking by organisation and venue.
- **Main risk:** privacy on the other two thirds: fines to individuals carry the person's name in the
  official summary, and one individual is fined three times in the month [12]. Publish organisations
  by name and individuals only as counts.

## 6. Parcel and neighbourhood page ("qué pasa en este padrón / en mi barrio")

- **Who:** residents, neighbourhood councils, buyers and estate agents.
- **Question:** "Everything the Intendencia resolved about this parcel, this street or this
  Municipio."
- **Already in the repo:** padrón entities (95 in December, recall high when a number is present),
  `entity_resolutions`.
- **Missing:** almost everything spatial. Only 14 of 74 padrón resolutions state CCZ or Municipio,
  only 3 padrones recur in a month, addresses are free text in 180 resolutions [12]. Needs (a) a join
  from padrón number to the IMM parcel layer for coordinates, CCZ, Municipio and barrio (external
  data, not yet in the repo and not verified here), (b) an address extractor and geocoder for acts
  without a padrón (closures, venue fines, public-space permits), (c) a filter for vehicle "padrones".
- **First slice in a day:** load a padrón to Municipio/CCZ lookup, add the two columns to the padrón
  entity, and answer "resolutions by Municipio" for the 62 December resolutions that have a padrón.
- **Main risk:** effort and sparsity: high cost before the first useful page, and individual owners
  appear by name next to their parcel (fines, exemptions).

## 7. Published-versus-issued indicator

- **Who:** transparency organisations, the access-to-information unit, journalists.
- **Question:** "What share of each department's numbered resolutions is actually published?"
- **Already in the repo:** everything needed: the number encodes series and sequence [18].
- **Missing:** a check of the missing numbers against the site (search by number) to separate "not
  published" from "published under another date", and the same count for more months.
- **First slice in a day:** `reso gaps --month 2026-12` printing the table of finding 18, plus a
  fetch-by-number probe for 20 missing numbers.
- **Main risk:** a wrong accusation. Gaps may be legitimate (tax secrecy for individual taxpayers in
  the Recursos Financieros series, annulled numbers). Present it as a question to the IMM first; it
  is also the best internal completeness test for the crawler.

## 8. Traffic fines by plate

- **Who:** drivers, fleet owners, reporters (rankings by offence, month, type).
- **Question:** "Is this plate in a published fine resolution, for which offence and value?"
- **Already in the repo:** 11,313 plate mentions from 15 bulk resolutions of 2026-08-06; rows have a
  regular shape (sequence, plate, article and description, value) [19].
- **Missing:** the days on which these batches are published (none in November or December), a plate
  pattern that accepts all formats (about half the rows are missed today), a row-level table
  (plate, article, description, value, resolution) instead of entity mentions, and geolocation, which
  the rows do not contain (no street in the sampled rows).
- **First slice in a day:** a row parser for the 15 resolutions of 2026-08-06 with a row-count test
  against the numbered sequence in each text, and rankings by article.
- **Main risk:** personal data at scale (a plate identifies a vehicle owner) and the expectation of
  completeness: a plate that is "not found" must never be reported as "no fines".

---

## Not proposed as products now

- **Entity network ("who works with whom"):** one month gives templates and aliases, not relations
  [17]. Revisit after alias merging and a year of data.
- **Staff movements by person:** 46% of resolutions carry an identity-card number [2]. Only the
  aggregate version (counts by unit, act type and month) is defensible in a public product.
- **Citation graph explorer:** 87% of cited resolutions are outside the corpus and the hubs are
  delegation acts [16]. The valuable part (modify, reiterate, extend, revoke) is already inside
  products 1 and 3.
- **Appeals scoreboard and access-to-information digest:** both are one-rule extractions [14][15] and
  fit better as sections of the weekly digest (product 2) than as stand-alone products.
