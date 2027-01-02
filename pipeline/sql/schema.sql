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

-- Actors (`reso aliases`, pipeline/transforms/actores.py): one row per real-world party. A group of
-- persona / organizacion entities that are one company, body, organization or person, plus the RUT
-- entity of its RUT. actor_id is the lowest entity id of the group (for a company known only by its
-- RUT, the id of the RUT entity). No C.I. is stored here: it is only a join key inside the job.
create table if not exists actores (
  actor_id       integer primary key,
  tipo           text not null,      -- empresa | organismo_publico | organizacion | persona_fisica
  nombre         text not null,      -- canonical display name (legal-suffix form, else the most frequent form). For an actor
                                     -- known only by RUT: the name in the supplier register, else 'RUT <number>'
  nombre_norm    text not null,      -- uppercase, no accents
  rut            text,               -- 12 digits, when known; two actors can claim one RUT (a conflict in the source)
  n_ruts         integer not null default 0,   -- distinct RUTs seen for the actor (more than 1: rut is the most frequent)
  n_variantes    integer not null default 1,   -- name entities merged into the actor
  posible_persona_fisica integer not null default 0,  -- 1 = a natural person (persona_fisica, or a sole proprietor)
  nombre_ranking text not null,      -- nombre, or '(personas físicas)' when posible_persona_fisica = 1: group rankings on it
  entity_id      integer,            -- the entity whose name is shown (null for an actor known only by RUT)
  n_resoluciones integer not null default 0,   -- resolutions that mention any of its forms
  rut_fuente     text,               -- where rut comes from: texto (printed in a resolution with the name) | registro
                                     -- (the name was matched to the supplier register, no text links the two)
  rut_valido     integer,            -- check digit of rut: 1 right, 0 wrong (a typo of the source, kept as printed)
  rut_estado     text,               -- status of rut in the supplier register, null when it is not there
  rut_nombre     text,               -- official name of rut in the supplier register (not for natural persons)
  sigla          text                -- short name that the resolutions use ('CUTCSA'), companies and bodies only. Null when none is known
);
create index if not exists actores_rut on actores(rut);
create index if not exists actores_nombre_norm on actores(nombre_norm);
-- entity -> actor. via: canonico (the name shown) | ci | rut | firmante | sufijo (entity_aliases) |
-- mismo_nombre (persona and organizacion with one name in one resolution) | rut_unico (the single RUT
-- of the acts that name it) | registro (its name is the register's name of the actor's RUT) | rut_entidad (the
-- RUT entity itself) | manual (a line of pipeline/config/actor_aliases.csv, reviewed by a person).
create table if not exists actor_entities (
  entity_id integer primary key references entities(id) on delete cascade,
  actor_id  integer not null,
  via       text not null
);
create index if not exists actor_entities_actor on actor_entities(actor_id);

-- National supplier register (RUPE), companies and organizations only. Loaded by `reso aliases` from an optional
-- file (pipeline/jobs/registro.py), empty without it. The query tools cannot read it (tools/core.HIDDEN_TABLES):
-- what they need of it is in actores.
create table if not exists rut_registro (
  rut         text primary key,      -- 12 digits
  nombre      text not null,         -- official name
  estado      text,                  -- ACTIVO | EN INGRESO | BAJA DGI | BAJA VOLUNTARIA
  nombre_norm text not null          -- words without accents or punctuation, legal form as a code
) without rowid;

-- What a person should look at: RUTs and names that disagree with the register. Rebuilt by `reso aliases`. motivo:
-- rut_invalido (wrong check digit) | rut_estructura (right check digit, but not the usual shape: office 01 to 22, 00 in
-- positions 9 and 10) | otro_rut (the register gives the name another RUT) | otro_nombre (the register
-- gives the RUT an unrelated name) | rut_de_otro_actor (the name matches a RUT that an actor with an unrelated name
-- has) | varios_rut (its names match several) | otra_forma_legal (X SRL here, X LTDA there) | otro_departamento (the
-- only match is registered outside Montevideo). In the last four nothing was assigned.
create table if not exists rut_revision (
  actor_id        integer not null,
  motivo          text not null,
  rut             text not null default '',   -- the RUT of the texts
  rut_registro    text not null default '',   -- the one the register suggests
  nombre          text not null,              -- actores.nombre_ranking
  nombre_registro text,                       -- official name of rut_registro, else of rut
  otro_actor_id   integer,                    -- the actor that has rut_registro
  primary key (actor_id, motivo, rut, rut_registro)
) without rowid;

-- Telemetry: every job run writes a row.
create table if not exists pipeline_runs (
  id          integer primary key,
  job_name    text not null,
  started_at  text not null default (datetime('now')),
  finished_at text,
  status      text,               -- 'ok' | 'error'
  metrics     text                -- JSON
);
