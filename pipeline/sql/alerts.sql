-- Alerts and evaluation tier. Applied by the jobs that use it (reso watch / digest / eval,
-- pipeline/alerts and pipeline/eval), not by db.connect(). Only 'create ... if not exists'.

-- What somebody follows. kind:
--   entity      value = entities.id (resolved through entity_aliases at match time)
--   rut         value = digits of a RUT
--   padron      value = digits of a parcel number
--   expediente  value = 'AAAA-NNNN-98-NNNNNN'
--   matricula   value = plate, uppercase letters and digits (matches traffic-fine rows only)
--   tema        value = canonical tema (resoluciones.tema_norm)
--   tipo_acto   value = actos.tipo_acto
--   text        value = an FTS5 expression
--   semantic    value = a phrase; min_similarity is the cosine floor
create table if not exists watches (
  id             integer primary key,
  kind           text not null,
  value          text not null,
  label          text,
  created_at     text not null default (datetime('now')),
  active         integer not null default 1,
  min_similarity real,                 -- semantic watches only
  unique (kind, value)
);

-- Which resolution was already reported for which watch, so a digest never repeats a hit.
create table if not exists watch_hits (
  watch_id      integer not null references watches(id) on delete cascade,
  resolucion_id integer not null references resoluciones(id) on delete cascade,
  reported_at   text not null default (datetime('now')),
  digest_since  text,                  -- period of the digest run that reported it
  digest_until  text,
  detail        text,                  -- e.g. similarity of a semantic hit, fines of a plate
  primary key (watch_id, resolucion_id)
);
create index if not exists watch_hits_reported on watch_hits(reported_at);

-- Catalog replay (`reso eval`): one row per case and run.
create table if not exists eval_runs (
  id            integer primary key,
  run_id        text not null,         -- one value per `reso eval` invocation (UTC timestamp)
  started_at    text not null default (datetime('now')),
  mode          text not null,         -- 'recipes' | 'chat'
  engine        text,
  model         text,
  case_id       text not null,
  recipe_ok     integer not null,      -- 1 = the recipe ran and returned what the catalog promises
  recipe_count  integer,               -- ground-truth count at run time (null when the case has none)
  recipe_rows   integer,
  recipe_error  text,
  answer        text,                  -- chat mode: the answer graded
  checks        text,                  -- JSON: {check: {ok, detail}}
  passed        integer not null,      -- recipes mode: recipe_ok; chat mode: every check ok
  seconds       real,
  cost_usd      real,
  corpus        text                   -- JSON: {count, fecha_min, fecha_max} when the run was made
);
create index if not exists eval_runs_run on eval_runs(run_id);
create index if not exists eval_runs_case on eval_runs(case_id, mode, id);
