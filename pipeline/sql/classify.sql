-- Classification tier (prefix cls_): "what kind of act is this" as one label per resolution.
-- Written only by `reso classify` (pipeline/jobs/classify.py) and by the evaluation harness
-- (pipeline/transforms/classifier_eval.py). Label set: pipeline/transforms/knn_classifier.py.
-- Only 'create ... if not exists' statements; applied by the job, not by db.connect().

-- Labelled examples the kNN classifier learns from. Loaded from docs/classification/*.csv
-- (numero + label only), matched to local rows by numero.
create table if not exists cls_seeds (
  resolucion_id integer primary key references resoluciones(id) on delete cascade,
  numero        text not null,
  label         text not null,
  source        text not null          -- 'gold' | 'gold_boost' (hand) | 'llm' (silver)
);

-- One label per resolution, from the local classifier.
create table if not exists cls_labels (
  resolucion_id integer primary key references resoluciones(id) on delete cascade,
  label         text not null,         -- knn_classifier.LABELS
  method        text not null,         -- 'seed' | 'knn' | 'knn+tema' | 'tema' | 'low'
  score         real not null,         -- share of the neighbour vote won by the label, 0..1
  version       text not null,         -- classifier version + seed-set fingerprint
  created_at    text not null default (datetime('now'))
);
create index if not exists cls_labels_label on cls_labels(label, method);
create index if not exists cls_labels_version on cls_labels(version);

-- Evaluation only -----------------------------------------------------------------------
-- Hand-labelled gold set (split 'stratified' = the 150 scored everywhere, 'boost' = extra
-- rows of the rare labels people count).
create table if not exists cls_gold (
  resolucion_id integer primary key references resoluciones(id) on delete cascade,
  numero        text not null,
  label         text not null,
  split         text not null
);
-- Labels given by an LLM pass (approach D).
create table if not exists cls_llm_labels (
  resolucion_id integer primary key references resoluciones(id) on delete cascade,
  label         text not null,
  model         text not null,
  batch         integer not null,
  created_at    text not null default (datetime('now'))
);
-- Unsupervised clusters (approach C1), one row per resolution and run.
create table if not exists cls_clusters (
  run           text not null,         -- e.g. 'kmeans-40'
  resolucion_id integer not null references resoluciones(id) on delete cascade,
  cluster       integer not null,
  primary key (run, resolucion_id)
);
