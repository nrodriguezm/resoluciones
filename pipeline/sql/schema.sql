-- Resoluciones IMM: local SQLite schema.
-- Raw tier (what the site said) + normalized tier (what we parsed) + search/organize tier.
-- The vector table (chunks_vec) is created in pipeline/db.py because it needs sqlite-vec loaded.

-- One row per document discovered in a daily index. unid = Domino UNID, 32 lowercase hex chars.
create table if not exists raw_documents (
  unid            text primary key,
  source_url      text not null,
  fecha_aprobacion text,          -- ISO yyyy-mm-dd, the index date the doc was listed under
  numero          text,           -- as listed, e.g. '925/26/5110' or '5678/26'
  departamento    text,           -- top-level index category
  tema            text,           -- second-level index category
  resumen         text,           -- one-line summary shown in the index
  payload_path    text,           -- raw HTML path relative to RAW_DATA_DIR; null until fetched
  payload_hash    text,           -- sha256 of the raw bytes
  discovered_at   text not null default (datetime('now')),
  fetched_at      text
);
create index if not exists raw_documents_fecha on raw_documents(fecha_aprobacion);

-- One row per parsed resolution.
create table if not exists resoluciones (
  id            integer primary key,
  unid          text not null unique references raw_documents(unid),
  numero        text,
  expediente    text,
  departamento  text,
  tema          text,
  fecha         text,             -- ISO yyyy-mm-dd (Fecha de Aprobación)
  resumen       text,
  texto         text not null,    -- clean body text, from 'Montevideo, ...' / VISTO to the signature
  firmante      text,
  source_url    text,
  payload_hash  text,             -- hash of the raw payload this row was parsed from
  parsed_at     text not null default (datetime('now')),
  -- Canonical categories (pipeline/config/category_aliases.py): uppercase, no accents, reviewed
  -- aliases merged. Group and filter on these; departamento / tema keep the source spelling.
  -- Databases created before these columns get them from pipeline/db.py (alter table), which
  -- also creates the indexes over them.
  departamento_norm text,
  tema_norm     text
);
create index if not exists resoluciones_fecha on resoluciones(fecha);
create index if not exists resoluciones_depto_tema_fecha on resoluciones(departamento, tema, fecha);
create index if not exists resoluciones_numero on resoluciones(numero);
create index if not exists resoluciones_expediente on resoluciones(expediente);

-- Keyword search. External-content FTS kept in sync by triggers.
create virtual table if not exists resoluciones_fts using fts5(
  numero, resumen, tema, texto,
  content='resoluciones', content_rowid='id',
  tokenize='unicode61 remove_diacritics 2'
);
create trigger if not exists resoluciones_ai after insert on resoluciones begin
  insert into resoluciones_fts(rowid, numero, resumen, tema, texto)
  values (new.id, new.numero, new.resumen, new.tema, new.texto);
end;
create trigger if not exists resoluciones_ad after delete on resoluciones begin
  insert into resoluciones_fts(resoluciones_fts, rowid, numero, resumen, tema, texto)
  values ('delete', old.id, old.numero, old.resumen, old.tema, old.texto);
end;
create trigger if not exists resoluciones_au after update on resoluciones begin
  insert into resoluciones_fts(resoluciones_fts, rowid, numero, resumen, tema, texto)
  values ('delete', old.id, old.numero, old.resumen, old.tema, old.texto);
  insert into resoluciones_fts(rowid, numero, resumen, tema, texto)
  values (new.id, new.numero, new.resumen, new.tema, new.texto);
end;

-- Text chunks that get embedded. chunks_vec.rowid = chunks.id.
create table if not exists chunks (
  id              integer primary key,
  resolucion_id   integer not null references resoluciones(id) on delete cascade,
  seq             integer not null,
  texto           text not null,
  embedding_model text,           -- null until embedded
  unique (resolucion_id, seq)
);

-- Entities mentioned in resolutions. (tipo, valor_norm) identifies an entity.
-- tipo: persona | organizacion | unidad | expediente | resolucion | norma | ci | rut | padron | matricula
--       | monto | licitacion. Tipos starting with '_' are reserved for internal use and never shown.
-- rol:  propio (the resolution's own numero/expediente) | cita | funcionario | ciudadano | pasante | firmante
--       | nomina | proveedor | '' (unknown)
create table if not exists entities (
  id          integer primary key,
  tipo        text not null,
  valor_norm  text not null,      -- normalized key: uppercase, no accents, canonical punctuation
  nombre      text not null,      -- display form as first seen
  nombre_norm text,               -- normalize.norm(nombre): the display name can differ from the key
                                  -- (aliases such as UDELAR, 'RUT n (Org Name)'), so it is searchable too.
                                  -- Indexed with valor_norm in entities_fts (trigram), see pipeline/db.py
  posible_persona_fisica integer, -- organizacion only (`reso aliases`): 1 = may be a natural person trading under
                                  -- their own name (sole proprietor), 0 = not; null = not computed / other tipos
  unique (tipo, valor_norm)
);
create table if not exists resolucion_entities (
  resolucion_id integer not null references resoluciones(id) on delete cascade,
  entity_id     integer not null references entities(id) on delete cascade,
  rol           text not null default '',   -- e.g. 'funcionario', 'firmante', 'proveedor', 'cita'
  contexto      text,                       -- short snippet around the mention
  extractor     text not null,              -- e.g. 'rules-v1'
  primary key (resolucion_id, entity_id, rol)
);
create index if not exists resolucion_entities_entity on resolucion_entities(entity_id);
create index if not exists resolucion_entities_rol on resolucion_entities(rol, entity_id, resolucion_id);

-- Which resolutions an extractor has processed, including those where it found nothing.
-- A resolution is pending for an extractor while it has no row here or its payload_hash differs
-- from resoluciones.payload_hash (the document changed since the extraction).
create table if not exists entity_extractions (
  resolucion_id integer not null references resoluciones(id) on delete cascade,
  extractor     text not null,
  extracted_at  text not null default (datetime('now')),
  mentions      integer not null default 0,
  payload_hash  text,
  primary key (resolucion_id, extractor)
);

-- Variants of one person or organization (`reso aliases`). One row per non-canonical entity;
-- an entity without a row is its own canonical. method: 'ci' | 'rut' | 'firmante' | 'sufijo'.
create table if not exists entity_aliases (
  entity_id    integer primary key references entities(id) on delete cascade,
  canonical_id integer not null references entities(id) on delete cascade,
  method       text not null,
  evidence     text
);
create index if not exists entity_aliases_canonical on entity_aliases(canonical_id);

-- Telemetry: every job run writes a row.
create table if not exists pipeline_runs (
  id          integer primary key,
  job_name    text not null,
  started_at  text not null default (datetime('now')),
  finished_at text,
  status      text,               -- 'ok' | 'error'
  metrics     text                -- JSON
);
