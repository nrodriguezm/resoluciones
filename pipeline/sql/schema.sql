-- Resoluciones IMM — Schema v1
-- Two-tier pattern: raw snapshots (source of truth) + normalized tables

create table if not exists raw_page_snapshots (
  id bigserial primary key,
  external_id text not null,
  source_url text not null,
  fetched_at timestamptz default now(),
  publish_date date,
  payload_path text,
  payload_hash text not null,
  unique (external_id, payload_hash)
);

create table if not exists resoluciones (
  id bigserial primary key,
  external_id text not null unique,
  numero text,
  fecha date,
  tipo text,
  titulo text,
  cuerpo_texto text,
  source_url text,
  classification_model text,
  classified_at timestamptz,
  raw_snapshot_id bigint references raw_page_snapshots(id),
  created_at timestamptz default now()
);

create table if not exists infracciones (
  id bigserial primary key,
  resolucion_id bigint references resoluciones(id) on delete cascade,
  fecha date,
  matricula text,
  tipo_infraccion text,
  articulo text,
  monto numeric,
  ubicacion text,
  extraction_model text,
  extracted_at timestamptz,
  confidence numeric,
  raw_line text
);

create table if not exists pipeline_runs (
  id bigserial primary key,
  job_name text not null,
  started_at timestamptz default now(),
  finished_at timestamptz,
  status text,
  metrics jsonb
);
