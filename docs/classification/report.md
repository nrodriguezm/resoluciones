# Classifying resolutions by kind of act: what works

Evaluation of five ways to answer "what kind of act is this, and what is it about" on the local
corpus, and the design that came out of it. Written 2026-12-31.

- Corpus at evaluation time: 1,264 resolutions (1,041 from December 2026, 198 from November,
  25 from August), all with a chunk-0 embedding and a rule-based `actos` row.
- Label set: 29 labels plus `otros`, see [labels.md](labels.md).
- Gold: [gold.csv](gold.csv) (150 numeros, 151 rows because one numero is stored twice),
  stratified over departamento / tema; [gold_boost.csv](gold_boost.csv) (83 more, every
  resolution filed under the decree, exoneration, tender and urban-authorization temas) so the
  rare labels people count have enough support. "gold" below is the stratified set, "hand" is
  both (234 rows).
- Code: `pipeline/transforms/classifier_eval.py` (harness), `pipeline/transforms/knn_classifier.py`
  (labels, tema map, kNN, combination), `pipeline/jobs/classify.py` (`reso classify`).

## Short answer

1. Organize by the rule-based `tipo_acto` (plus `etapa` and `resultado` as separate columns),
   not by the source's tema and not by embedding clusters. Rules are the best local labeller:
   0.894 accuracy on gold, and 1.00 / 1.00 precision and recall on five of the seven labels
   people count.
2. Embeddings do not classify well here (kNN 0.795, zero-shot 0.609, clusters 0.63 at best),
   because the chunk-0 vector encodes the form of the document (a promulgación looks like a
   promulgación) more than its subject. But they are a good second opinion: where rules and
   neighbours agree (74% of gold) the label is right 99% of the time; where they disagree
   (21%) it is right 69% of the time.
3. An LLM pass is the most accurate (0.960) and cheap (about USD 0.26 and 7 minutes per 1,000
   resolutions with Haiku). Sending it only the rows the local signals do not confirm (25% of
   gold, 13% of the corpus) reaches 0.954.
4. Implemented: `reso classify`, which writes one label per resolution with a `method` that
   says which signals agreed, so counts can be restricted to confirmed rows and the rest can
   be queued for review.

## Score table

Accuracy and macro-F1 over the labels present in the set. Coverage is the share not labelled
`otros`. kNN and the combined designs are cross-fitted: a row is never scored with its own
label among the seeds (gold is scored with LLM-labelled seeds + boost, boost with LLM seeds +
gold).

| | approach | gold acc | gold macro-F1 | coverage | acc when labelled | hand acc | hand macro-F1 |
|---|---|---|---|---|---|---|---|
| A | source tema, normalized and mapped | 0.841 | 0.755 | 0.887 | 0.918 | 0.735 | 0.704 |
| B | rules (`actos.tipo_acto`, facts-v1) | 0.894 | 0.861 | 0.947 | 0.923 | 0.880 | 0.849 |
| C1 | k-means clusters, k=60, cluster named by its labelled members | 0.629 | 0.511 | | | | |
| C2 | kNN, k=3, distance-weighted, 249 to 317 seeds (LLM + hand) | 0.795 | 0.770 | 0.987 | 0.799 | 0.654 | 0.669 |
| C2 | kNN, LLM-labelled seeds only (166) | 0.742 | 0.658 | 0.980 | 0.750 | 0.521 | 0.553 |
| C2 | kNN, k=5, plain majority vote | 0.722 | 0.618 | 0.987 | 0.725 | 0.543 | 0.506 |
| C2 | nearest centroid, 3 seeds per label (mean of 5 draws) | 0.646 | 0.574 | 0.987 | | | |
| C2 | nearest centroid, 5 seeds per label (mean of 5 draws) | 0.686 | 0.582 | 0.947 | | | |
| C3 | zero-shot, label descriptions vs chunk-0 vector | 0.609 | 0.534 | 1.000 | 0.609 | 0.543 | 0.527 |
| C3 | zero-shot, label descriptions vs resumen-only vector | 0.570 | 0.505 | 1.000 | 0.570 | 0.543 | 0.512 |
| D | LLM (Haiku, resumen + 1,500 chars, 20 per call) | 0.960 | 0.959 | 0.987 | 0.960 | 0.927 | 0.904 |
| E | combined local: rules, then tema, then kNN (`reso classify`) | 0.914 | 0.905 | 0.967 | 0.925 | 0.889 | 0.854 |
| E' | the same without rules (tema, then kNN) | 0.861 | 0.808 | 0.921 | 0.906 | 0.748 | 0.744 |
| F | E, LLM for rows not confirmed by kNN (25% of gold) | 0.954 | 0.953 | 0.987 | 0.953 | 0.923 | 0.899 |
| F' | E, LLM only for no-rule rows and rule/tema conflicts (9% of gold) | 0.940 | 0.933 | 0.993 | 0.940 | 0.915 | 0.879 |

Precision / recall on the labels people count, on the hand set (support in brackets):

| approach | excepcion_urbanistica (13) | exoneracion (14) | adjudicacion (21) | reiteracion_gasto (11) | recurso (6) | designacion (7) | multa (13) |
|---|---|---|---|---|---|---|---|
| A tema | none / 0.00 | 1.00 / 0.86 | 0.91 / 0.95 | 1.00 / 1.00 | 1.00 / 0.67 | 0.70 / 1.00 | 1.00 / 0.46 |
| B rules | 1.00 / 1.00 | 1.00 / 1.00 | 0.91 / 1.00 | 1.00 / 1.00 | 1.00 / 1.00 | 0.54 / 1.00 | 1.00 / 1.00 |
| C2 kNN | 0.47 / 0.54 | 0.36 / 0.93 | 1.00 / 0.57 | 0.73 / 1.00 | 1.00 / 0.67 | 0.75 / 0.86 | 0.55 / 0.46 |
| C3 zero-shot | 0.60 / 0.23 | 0.92 / 0.86 | 1.00 / 0.14 | 0.55 / 1.00 | 0.60 / 0.50 | 0.60 / 0.43 | 1.00 / 0.46 |
| D LLM | 0.93 / 1.00 | 0.93 / 1.00 | 1.00 / 1.00 | 1.00 / 1.00 | 1.00 / 0.83 | 0.78 / 1.00 | 0.93 / 1.00 |
| E combined local | 1.00 / 1.00 | 1.00 / 1.00 | 0.91 / 1.00 | 1.00 / 1.00 | 1.00 / 1.00 | 0.54 / 1.00 | 1.00 / 1.00 |

Cost and speed, measured on this machine (CPU only):

| approach | per 1,000 resolutions | fully local | needs |
|---|---|---|---|
| A tema map | 0.004 s | yes | a hand-kept map of 86 tema spellings |
| B rules | about 2 s (`reso facts --rebuild`: 1,264 in 2 to 3 s) | yes | hand-written rules |
| C1 clustering | seconds (k-means over 1,264 vectors), scikit-learn | yes | someone to name the clusters |
| C2 kNN | 0.015 s once the vectors exist (`reso embed`) | yes | labelled seeds |
| C3 zero-shot | 0.003 s once the vectors exist | yes | label descriptions |
| D LLM (Haiku) | 433 s sequential, USD 0.26 at list price (1.13 M input, 88 k output tokens) | no | network, sends text to the API |
| E combined | under 1 s (1,264 rows in 0.4 s) | yes | B + seeds |

## A. The source's own taxonomy

| | |
|---|---|
| departamentos, as typed / after normalizing accents | 19 / 15 |
| temas, as typed / after normalizing | 100 / 98 |
| departamento + tema pairs after normalizing | 158 |
| temas with a single resolution / with fewer than 5 | 25 / 50 |
| rows under catch-all temas (VARIOS 61, CORRECCION ERROR FORMAL 7, MODIFICACION DE RESOLUCION 3, DEJAR SIN EFECTO 2, RESUMEN 1, FUNCIONARIOS 1) | 75 (5.9%) |
| rows under temas with no label equivalent (TAREAS ALIVIADAS, CESION DE CREDITOS, NECROPOLIS, ...) | 19 (1.5%) |
| labels the 98 temas collapse into | 28 |

- Normalizing accents merges only 2 temas. The real duplication is in wording: 10 different
  temas mean a leave (LICENCIAS, LICENCIA, LICENCIA ANUAL REGLAMENTARIA, LICENCIA-INTERINATO,
  ...), 9 mean a payment, 3 mean a reiterated expense. The mapping has to be written by hand
  and will need new entries as the crawl goes back in time.
- The same tema means different acts in different departamentos: `AUTORIZACIONES` is a
  transfer of money in Recursos Financieros, a building start or an implantación in Desarrollo
  Urbano, an occupation of public space in Movilidad.
- How often is the tema misleading? On the stratified gold: 8.6% of rows are nameable acts
  filed under a catch-all or unmapped tema; 2.6% are filed only by stage (PROMULGACIONES DE
  DECRETO, PROYECTOS DE DECRETO) with the subject hidden; 4.6% (7 of 151) are filed under a
  tema that names a different act (an extensión horaria under ACCIONES JUDICIALES, 4763/26; a
  purchase under AUTORIZACIONES PAGO/GASTOS, 4853/26; a stand-in under LICENCIA ANUAL
  REGLAMENTARIA, 142/26/6300; a compensation under TRIBUNALES DE CONCURSOS, 4846/26).
- The stage problem is what breaks counting. Every height exception in the hand set is filed
  as a decree or under AUTORIZACIONES / VARIOS (recall 0.00), and 7 of 13 fines are under
  PROMULGACIONES DE DECRETO (recall 0.46).
- When the tema does name an act it is usually right (0.918), which makes it a good fallback.

## B. Rules

The rule-based classifier reads the opening of the summary and the RESUELVE section. Its
vocabulary (38 values) is finer than this label set in staff matters (`horas_extras`,
`compensacion`, `extension_horaria` are all `retribucion` here) and coarser elsewhere; the
mapping is `knn_classifier.ACTOS_MAP`.

Its 16 errors on gold after mapping, by cause:

- Vocabulary boundaries, 7: its `designacion` also holds jury and commission members
  (`comision_grupo` here, 3) and stand-ins (`asignacion_tareas`, 2; `licencia`, 1), which is
  why `designacion` precision is 0.54 on the hand set; `urbanismo_otros` mixes building
  starts, impact studies and alineaciones (1 on gold, 6 on the hand set).
- No rule fired (`otros` or `personal_otros`), 5: descansos compensatorios (2), the approval
  of a shop extension, and two corrections of earlier resolutions (of a promulgación and of
  a payment) whose own text does not say what the corrected act was.
- Wrong reading, 4: a compensation paid to concurso tribunal members read as
  `llamado_concurso`, a viático read as `pago`, a prize after a jury verdict read as `pago`,
  a cesión de créditos read as `convenio`.

None of the errors touch the height-exception, exoneration, fine, appeal or reiterated-expense
labels. The rules were written on this same December corpus, so their score here is partly
in-sample; expect it to drop on older years until the rules meet older wordings.

## C. Embeddings

**C1, clusters.** k-means beats average-linkage agglomerative and HDBSCAN on every measure
except silhouette; HDBSCAN leaves 37% (min size 5) to 46% (min size 8) of the corpus as noise
and agglomerative puts 170 to 778 rows in one cluster.

| run | clusters | noise | largest | V-measure vs hand | homogeneity | completeness | ARI vs hand | ARI vs tema | silhouette | mapped acc on gold | mapped macro-F1 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| kmeans-15 | 15 | 0 | 126 | 0.57 | 0.50 | 0.66 | 0.19 | 0.52 | 0.27 | 0.470 | 0.248 |
| kmeans-25 | 25 | 0 | 109 | 0.59 | 0.56 | 0.62 | 0.19 | 0.57 | 0.28 | 0.563 | 0.292 |
| kmeans-40 | 40 | 0 | 98 | 0.65 | 0.65 | 0.65 | 0.24 | 0.63 | 0.31 | 0.583 | 0.468 |
| kmeans-60 | 60 | 0 | 98 | 0.70 | 0.75 | 0.66 | 0.26 | 0.60 | 0.33 | 0.629 | 0.511 |
| agglo-15 | 15 | 0 | 778 | 0.36 | 0.24 | 0.68 | 0.07 | 0.07 | 0.08 | 0.205 | 0.059 |
| agglo-25 | 25 | 0 | 272 | 0.55 | 0.46 | 0.70 | 0.20 | 0.29 | 0.19 | 0.305 | 0.157 |
| agglo-40 | 40 | 0 | 203 | 0.66 | 0.61 | 0.71 | 0.26 | 0.44 | 0.26 | 0.510 | 0.323 |
| agglo-60 | 60 | 0 | 170 | 0.71 | 0.71 | 0.71 | 0.30 | 0.56 | 0.29 | 0.609 | 0.486 |
| hdbscan-5 | 49 | 464 | 106 | 0.51 | 0.43 | 0.61 | 0.04 | 0.14 | 0.54 | 0.404 | 0.385 |
| hdbscan-8 | 27 | 579 | 109 | 0.40 | 0.29 | 0.64 | 0.04 | 0.12 | 0.60 | 0.344 | 0.287 |

"Mapped accuracy" names each cluster after the majority label of its labelled members outside
gold and scores gold with that. Clusters agree with the tema (ARI 0.60) far more than with the
kind of act (0.26): the tema is prefixed to the embedded text, and the vector follows the
wording of the document. Clusters are an exploration tool, not a classifier.

The 10 most coherent clusters of kmeans-60 (mean cosine to the centroid), with automatic
labels from the top TF-IDF terms of the summaries:

| # | size | coherence | TF-IDF label | what it is | examples |
|---|---|---|---|---|---|
| 6 | 34 | 0.99 | convalida pago, convalidación cód. | validations of payments already made, Gestión Humana | 1744/26/5000, 1687/26/5000, 1688/26/5000 |
| 4 | 98 | 0.97 | acceso información, solicitud acceso | access-to-information decisions | 1881/26/1000, 1870/26/1000, 1875/26/1000 |
| 25 | 12 | 0.96 | prórroga hábiles, plazo contestar | deadline extensions for answering access requests | 1908/26/1000, 1971/26/1000, 1978/26/1000 |
| 43 | 16 | 0.96 | prorrogan asignaciones, interinatos | yearly renewal of task assignments and interim posts, one resolution per office | 5140/26, 5122/26, 5022/26 |
| 16 | 27 | 0.96 | responsable evento, reincidencia | fines to organizers of events, with repeat-offence counts | 1821/26/1000, 1794/26/1000, 1853/26/1000 |
| 21 | 12 | 0.95 | factura, autoriza pago, seguros | payments of insurance invoices | 1550/26/5000, 1549/26/5000, 1758/26/5000 |
| 0 | 15 | 0.95 | mantenimiento áreas verdes, municipio | agreements for green-area upkeep, one per municipio | 4813/26, 4801/26, 4797/26 |
| 53 | 12 | 0.94 | custodia, mantenimiento baños | agreements for custody of public toilets | 4808/26, 4802/26, 4811/26 |
| 2 | 65 | 0.94 | reitera gasto dispuesto, cód. | reiterated expenses that point at an earlier resolution | 1809/26/5000, 1718/26/5000, 1712/26/5000 |
| 39 | 6 | 0.94 | autoriza transferencia, infraestructura metropolitana | transfers to the metropolitan infrastructure trust | 5176/26, 5174/26, 5175/26 |

The 5 most surprising, meaning categories that neither the tema nor the label set has:

| # | size | what it shows | examples |
|---|---|---|---|
| 25 | 12 | 11% of the ACCESO A LA INFORMACION rows decide nothing; they extend the deadline. A count of "requests answered" by tema or by label overstates by that much unless `resultado` is used. | 1908/26/1000, 1971/26/1000, 1978/26/1000 |
| 45 | 30 | Errata ("donde dice ... debe decir") are one family spread over 16 temas and 10 departamentos; the tema made for them holds 7. A "corrects an earlier act" flag is a separate dimension from the kind of act. | 1763/26/5000, 1764/26/5000, 1704/26/5000 |
| 12 | 33 | One spending line, hired vehicles ("móvil contratado"), is observed by the Tribunal de Cuentas and reiterated invoice by invoice every month. "Recurring observed expense" is a series, not a label; counting reiterations counts invoices. | 1656/26/1000, 1779/26/1000, 1652/26/1000 |
| 16 | 27 | A third of all fines are one subtype: event organizers fined per event, with the repeat-offence count in the summary. A fine subtype (events, waste, works in the street, closure violations) would be worth a column. | 1821/26/1000, 1794/26/1000, 1853/26/1000 |
| 33 | 40 | Interim designations and their ends are filed under 11 temas in 6 departamentos (TRASLADOS 10, DESIGNACIONES 9, ...). The source has no stable home for the act this corpus sees most in staff matters. | 5021/26, 110/26/6000, 4945/26 |

Two more worth knowing: cluster 1 (29 rows) is "promulgaciones" of every subject mixed (7
fines, 7 plain decrees, exonerations, urban exceptions), the clearest picture of why
embeddings follow form; cluster 26 (15 rows) is complaints to the Juzgado de Faltas over
breath tests, a series under ASESORIA JURIDICA / DENUNCIA PENAL (254/26/5400, 257/26/5400).

**C2, kNN.** Weighting matters more than k: with a plain majority vote accuracy falls from
0.781 (k=1) to 0.722 (k=5) and 0.656 (k=9), because rare labels have fewer than five seeds;
with weights exp((sim - sim_nearest) / 0.05) it stays at 0.79 for k = 3 to 7. More seeds help
(166 LLM seeds 0.742; 249 to 317 LLM + hand seeds 0.795) but slowly. Confusions follow form:
tenders read as payments (8), fines and plain promulgaciones read as exonerations (7 + 7)
because all three arrive as "se promulga el decreto ...". Other learned models on the same
seeds did no better (logistic regression on the vectors 0.795, linear SVM on TF-IDF of the
summary 0.788), so the ceiling is the number of labelled examples per label, not the model.

**C3, zero-shot.** 0.609. Good only for labels whose description shares words with every
summary (`exoneracion` 0.92 / 0.86, `reiteracion_gasto` recall 1.00). Not usable for counting.

## D. LLM

20 calls, 400 resolutions (151 gold rows, 83 boost, 166 others chosen with the same
stratification), 0 invalid answers, 173 s, USD 0.105 at list price. Its 17 disagreements with
the hand labels: 8 are residual decrees it gave a subject to (a commemorative plaque as
`permiso`, a general norm as `reglamentacion`), 2 are stand-ins labelled `licencia`, 3 are
`otros` it found a label for, 2 are errors by its own rules (an appeal upheld against a fine
labelled `multa`) and 2 are other boundary calls. One hand label was changed after reading the disagreements (4965/26,
`territorio` to `convenio`); all figures are after that change.

What the LLM adds on top of the rules: +6.6 points of accuracy on gold (0.894 to 0.960),
mostly in the labels where the two vocabularies draw the line differently and in the rows
where no rule fired; on the seven key labels the rules are already at or above the LLM.

## E. Recommended design, and what was built

```
rules (actos.tipo_acto)  ->  tema map where rules say 'otros'  ->  kNN where both do
                 \______ kNN confirms or flags ______/
LLM only for the flagged rows, if and when an LLM pass is acceptable
```

Measured on gold (cross-fitted), by `method` of the combined label:

| method | share of gold | accuracy | meaning |
|---|---|---|---|
| `rules+knn` | 73.5% | 0.991 | rules and nearest labelled neighbours agree |
| `rules` | 21.2% | 0.688 | neighbours say something else |
| `tema+knn` | 1.3% | 1.00 (2 rows) | no rule; tema and neighbours agree |
| `knn` | 0.7% | 1.00 (1 row) | only the neighbours, clear vote and a seed at cosine 0.80 or more |
| `none` | 3.3% | 0.60 | nothing names a label, `otros` |

- Why rules first: best local accuracy, and when rules and neighbours disagree the rules are
  right 70% of the time and the neighbours 11%. Neighbours never overrule.
- Why keep the neighbours: 13 of the 16 rule errors on gold (25 of 28 on hand) fall in the
  unconfirmed rows, so `method` is a usable confidence flag, and the combination is 2 points
  more accurate than rules alone (0.914 vs 0.894) with 2 points more coverage.
- Why the LLM only for the remainder: labelling the unconfirmed 25% of gold gives 0.954, the
  same as labelling everything (0.960). On the whole corpus, where the classifier has all 400
  seeds, 132 of the 1,030 rows outside the hand-labelled set are unconfirmed (12.8%): about
  USD 0.03 and one minute per 1,000 resolutions instead of USD 0.26 and seven.
- Rules alone are nearly enough for counting the seven key labels (precision and recall 1.00
  on five of them). The add-on is justified by the confidence tiers and by the other 22 labels,
  not by those seven.

`reso classify [--limit N] [--rebuild] [--seeds-dir DIR]` writes
`cls_labels(resolucion_id, label, method, score, version)`:

- seeds come from `gold.csv`, `gold_boost.csv` (hand, written as they are with method `gold`)
  and `seeds_llm.csv` (166 LLM labels, which only vote); numero and label only, no names;
- `score` is the neighbours' share of the vote for the chosen label;
- `version` is the classifier version plus a fingerprint of the seeds that matched local rows
  (plus `+rules` once the row has an acto), so a run only touches new rows, rows whose rules
  arrived later, and everything when the seed files change;
- rows not embedded yet are skipped until `reso embed` has run; every run is logged in
  `pipeline_runs` as `classify`.

First run on the live DB: 1,264 rows in 0.4 s: `rules+knn` 891, `gold` 234, `rules` 100,
`none` 25, `tema+knn` 7, `knn` 5, `tema` 2.

Counting with a confidence tier:

```sql
select label,
       count(*) as total,
       sum(method in ('gold', 'rules+knn', 'tema+knn')) as confirmed
from cls_labels group by label order by total desc;

-- review queue (or LLM queue)
select r.numero, l.label, l.method, r.resumen
from cls_labels l join resoluciones r on r.id = l.resolucion_id
where l.method in ('rules', 'tema', 'knn', 'none') order by r.fecha desc;
```

## What to do next

1. Converge the two vocabularies. Split the rules' `designacion` (appointments vs stand-ins vs
   commission members) and `urbanismo_otros` (building starts, impact studies, alineaciones),
   or adopt the rules' finer staff labels here. Seven of the 16 rule errors are boundary cases.
2. Add the two dimensions the clusters point at: "corrects / extends an earlier act" (already
   partly in `actos.resultado` and `resolucion_origen`) and a subtype for fines.
3. Re-score when the crawl reaches earlier years: label 100 more rows from 2022 to 2025 and
   re-run `classifier_eval score`. Expect new tema spellings (extend `TEMA_MAP`) and rule misses.
4. If an LLM pass is accepted for the pipeline, run it over `method in ('rules','tema','knn','none')`
   and store it as its own method; the harness already has the prompt and the parser.

## Caveats

- 234 hand labels by a single annotator (the same model family as approach D), no second
  annotator, no agreement measure. D's score is therefore optimistic relative to a human gold.
- Small supports: `recurso` 6, `designacion` 7 in the hand set; 11 labels have fewer than 5
  rows in gold. Per-label figures move by 10 to 15 points with one row.
- Date coverage is five months of 2026, 82% of it one December. End-of-year acts (yearly
  renewals, leave for January) are over-represented; nothing here says how any approach does
  on 2022 to 2025.
- The rules and the tema map were written on this corpus; the kNN seeds and the gold set come
  from it too. Only the cross-fitting keeps a row's own label out of its score.
- The boost set was chosen by tema, so "hand" over-represents decrees; use the gold columns
  for corpus-level expectations and the hand columns for the key labels.
- The chunk-0 text starts with the tema, so approaches C1 to C3 are not independent of A.
- Label boundaries are a choice (stage vs subject, stand-in vs leave). Another reasonable
  choice would move several points between approaches B and D.

## Reproduce

```bash
uv run python -m pipeline.transforms.classifier_eval gold                 # CSVs -> cls_gold
uv run python -m pipeline.transforms.classifier_eval llm --budget 400     # sends text to the Claude API
uv run python -m pipeline.transforms.classifier_eval score --max-id 1264 --out score.json
uv run --with scikit-learn python -m pipeline.transforms.classifier_eval cluster --max-id 1264 --out cluster.json
uv run reso classify
```

scikit-learn is used only by the `cluster` command and is not a project dependency.
