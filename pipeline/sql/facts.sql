-- Structured facts tier: what each resolution DOES, as columns that SQL can count.
-- Written only by `reso facts` (pipeline/jobs/facts.py). Rule-based, see
-- pipeline/transforms/acto_classifier.py and pipeline/transforms/multas_parser.py.
-- Everything here can be rebuilt from `resoluciones` with `reso facts --rebuild`.
-- Only 'create ... if not exists' statements: db.connect() runs this file on every connection.
-- After editing a view, `reso facts` notices the change and recreates the v_ views.

-- Issuing offices: 'INTENDENTE' or the last block of a delegated numero ('1794/26/1000' -> '1000').
create table if not exists organos (
  codigo  text primary key,
  nombre  text not null,
  fuente  text not null default 'catalogo'   -- 'catalogo' (docs/catalog) | 'datos' (most frequent departamento)
);
-- Seeded by the job (acto_classifier.ORGANOS) and completed from the data.

-- One row per resolution.
create table if not exists actos (
  resolucion_id   integer primary key references resoluciones(id) on delete cascade,
  organo_emisor   text not null,          -- organos.codigo
  tipo_acto       text not null,          -- closed vocabulary, see acto_classifier.TIPOS_ACTO
  subtipo         text,                   -- free, depends on tipo_acto
  etapa           text not null,          -- proyecto_decreto | promulgacion | directa | delegada
  resultado       text not null,          -- see acto_classifier.RESULTADOS
  decreto_numero  text,                   -- digits only ('39575'), promulgaciones
  resolucion_origen text,                 -- the resolution this one modifies / reiterates / appeals / promulgates ('4877/26')
  monto           real,                   -- principal amount, only when one is clearly the object of the act
  moneda          text,                   -- UYU | USD | EUR | UR | UI
  beneficiario_entity_id integer references entities(id) on delete set null,
  beneficiario_nombre text,               -- as written (beneficiary / supplier / infractor / appellant / employee)
  beneficiario_rut text,
  licitacion      text,                   -- tender or purchase id when the act names one ('P189782', 'E199989')
  n_personas      integer,                -- people the act applies to, when it can be told; null = unknown
  caso_clave      text not null,          -- one real-world case across its stages: 'EXP:<expediente>' | 'DEC:<decreto>' | 'RES:<numero>'
  confianza       text not null,          -- alta | media | baja
  reglas          text not null,          -- which rules fired, for audit ('tipo:label:EXONERACION;res:autoriza;monto:resumen')
  extractor       text not null,          -- extractor version that wrote the row
  payload_hash    text,                   -- resoluciones.payload_hash the row was derived from
  sin_entidades   integer not null default 0,  -- 1 = entities were not extracted yet when this ran (beneficiary link retried later)
  created_at      text not null default (datetime('now'))
);
create index if not exists actos_tipo on actos(tipo_acto, etapa, resultado);
create index if not exists actos_caso on actos(caso_clave);
create index if not exists actos_beneficiario on actos(beneficiario_entity_id);
create index if not exists actos_origen on actos(resolucion_origen);
create index if not exists actos_extractor on actos(extractor);

-- Building-parameter cases (tipo_acto = 'excepcion_urbanistica').
create table if not exists acto_urbanismo (
  resolucion_id          integer primary key references actos(resolucion_id) on delete cascade,
  tipo_modificacion      text,      -- modificacion_cualificada | modificacion_simple | tolerancia | implantacion | otros
  altura_reglamentaria_m real,
  altura_propuesta_m     real,      -- highest "alcanzando ... metros" / "altura máxima de" figure in the text
  niveles                integer,
  supera_altura          integer not null default 0,   -- 1 when the text says the height limit is exceeded
  padrones               text,      -- comma separated, digits only
  precio_compensatorio   real,      -- Unidades Indexadas (UI)
  exoneracion_pct        real,      -- % of the precio compensatorio that is waived, when stated
  notes                  text       -- other departures seen: estacionamiento, retiro, FOS, acordamiento ...
);

-- One row per fine line of the bulk traffic-fine resolutions (tipo_acto = 'multas_transito_lote').
create table if not exists multas_transito (
  resolucion_id integer not null references resoluciones(id) on delete cascade,
  fila          integer not null,   -- row number printed in the document
  matricula     text not null,      -- normalized: uppercase letters and digits only
  matricula_raw text not null,      -- as printed ('saa 1234')
  forma         text,               -- plate shape: A = letter, 9 = digit ('AAA9999')
  articulo      text,               -- '13.3.A', '18.9.1', '7007', '1/116'
  descripcion   text,               -- offence text, encoding repaired
  categoria     text not null,      -- closed vocabulary, see multas_parser.CATEGORIAS (exceso_velocidad, luz_roja, ...)
  banda_velocidad text,             -- only for exceso_velocidad: hasta_20 | 21_a_30 | 31_a_doble | doble_o_mas (km/h over the limit)
  monto_ur      real,               -- null in MULTAS PATENTES lists (the fine is 25% of the patente)
  descargos     text,               -- 'No' / 'Sí', only where the table has that column (/1500)
  reparada      integer not null default 0,   -- 1 = the row had UTF-8 bytes read as Latin-1 and was repaired
  raw_line      text not null,      -- the line as stored in resoluciones.texto
  primary key (resolucion_id, fila)
);
create index if not exists multas_transito_matricula on multas_transito(matricula);
create index if not exists multas_transito_articulo on multas_transito(articulo);

-- Completeness check per bulk document.
create table if not exists multas_transito_docs (
  resolucion_id   integer primary key references resoluciones(id) on delete cascade,
  layout          text,             -- header of the table as printed
  lote            text,             -- batch id from the summary (ResolucionInterna_<id>_<timestamp>)
  lineas_tabla    integer not null, -- non-empty lines between the table header and the closing numeral
  filas           integer not null, -- rows extracted
  fila_max        integer,          -- highest row number printed
  filas_duplicadas integer not null default 0,  -- lines whose row number was already used (kept out)
  lineas_no_fila  integer not null default 0,   -- lines in the table area that are not a fine row
  filas_reparadas integer not null default 0,   -- rows whose encoding was repaired
  filas_dudosas   integer not null default 0,   -- rows parsed by a fallback pattern (check raw_line)
  total_declarado integer,          -- total stated by the document, when it states one
  completo        integer not null, -- 1 when filas = lineas_tabla = fila_max (and = total_declarado if stated)
  extractor       text not null
);

-- ------------------------------------------------------------------ views for the chatbot

create view if not exists v_actos as
select a.resolucion_id, r.numero, r.fecha, substr(r.fecha, 1, 4) as anio, r.departamento, r.tema,
       a.organo_emisor, o.nombre as organo_nombre, a.tipo_acto, a.subtipo, a.etapa, a.resultado,
       a.decreto_numero, a.resolucion_origen, a.monto, a.moneda,
       a.beneficiario_nombre, a.beneficiario_rut, a.beneficiario_entity_id, a.licitacion,
       a.n_personas, a.caso_clave, a.confianza, r.expediente, r.resumen, r.source_url
from actos a
join resoluciones r on r.id = a.resolucion_id
left join organos o on o.codigo = a.organo_emisor;

-- One row per real-world case: every resolution that shares a caso_clave, with the stage it reached
-- and the outcome of its latest resolution.
create view if not exists v_casos as
with x as (
  select a.caso_clave, a.resolucion_id, a.tipo_acto, a.subtipo, a.etapa, a.resultado, a.decreto_numero,
         r.numero, r.fecha,
         row_number() over (partition by a.caso_clave order by r.fecha desc, r.id desc) as rn_last,
         row_number() over (partition by a.caso_clave order by r.fecha, r.id) as rn_first
  from actos a join resoluciones r on r.id = a.resolucion_id
)
select caso_clave,
       max(case when rn_first = 1 then tipo_acto end) as tipo_acto,
       max(case when rn_first = 1 then subtipo end) as subtipo,
       count(*) as n_resoluciones,
       min(fecha) as fecha_inicio,
       max(fecha) as fecha_fin,
       substr(max(fecha), 1, 4) as anio,
       case max(case etapa when 'promulgacion' then 3 when 'directa' then 2 when 'delegada' then 2
                           when 'proyecto_decreto' then 1 else 0 end)
         when 3 then 'promulgacion'
         when 2 then max(case when etapa in ('directa', 'delegada') then etapa end)
         when 1 then 'proyecto_decreto' end as etapa_alcanzada,
       max(case when rn_last = 1 then resultado end) as resultado,
       max(decreto_numero) as decreto_numero,
       max(case when etapa = 'proyecto_decreto' then numero end) as numero_proyecto,
       max(case when etapa = 'promulgacion' then numero end) as numero_promulgacion,
       max(case when rn_last = 1 then numero end) as numero_ultimo,
       group_concat(numero, ', ') as numeros
from x
group by caso_clave;

-- Decree pipeline: proyecto sent to the Junta and (when it came back) its promulgation.
create view if not exists v_decretos as
select c.caso_clave, c.tipo_acto, c.etapa_alcanzada, c.decreto_numero,
       c.numero_proyecto, pr.fecha as fecha_proyecto,
       c.numero_promulgacion, pm.fecha as fecha_promulgacion,
       cast(julianday(pm.fecha) - julianday(pr.fecha) as integer) as dias_en_junta,
       coalesce(pm.resumen, pr.resumen) as resumen
from v_casos c
left join resoluciones pr on pr.numero = c.numero_proyecto
left join resoluciones pm on pm.numero = c.numero_promulgacion
where c.etapa_alcanzada in ('proyecto_decreto', 'promulgacion')
  and (c.numero_proyecto is not null or c.numero_promulgacion is not null);

-- Building-parameter departures, one row per case (proyecto + promulgación count once).
create view if not exists v_excepciones_urbanisticas as
with x as (
  select a.caso_clave, a.resolucion_id, a.etapa, a.resultado, a.subtipo, a.decreto_numero,
         r.numero, r.fecha, r.resumen,
         u.tipo_modificacion, u.altura_reglamentaria_m, u.altura_propuesta_m, u.niveles,
         u.supera_altura, u.padrones, u.precio_compensatorio, u.exoneracion_pct, u.notes,
         row_number() over (partition by a.caso_clave order by r.fecha desc, r.id desc) as rn_last,
         row_number() over (partition by a.caso_clave order by r.fecha, r.id) as rn_first
  from actos a
  join resoluciones r on r.id = a.resolucion_id
  left join acto_urbanismo u on u.resolucion_id = a.resolucion_id
  where a.caso_clave in (select caso_clave from actos where tipo_acto = 'excepcion_urbanistica')
    and a.tipo_acto in ('excepcion_urbanistica', 'promulgacion', 'proyecto_decreto')
)
select caso_clave,
       substr(max(fecha), 1, 4) as anio,
       min(fecha) as fecha_inicio,
       max(fecha) as fecha_fin,
       case max(case etapa when 'promulgacion' then 3 when 'directa' then 2 when 'delegada' then 2
                           when 'proyecto_decreto' then 1 else 0 end)
         when 3 then 'promulgacion'
         when 2 then max(case when etapa in ('directa', 'delegada') then etapa end)
         when 1 then 'proyecto_decreto' end as etapa_alcanzada,
       max(case when rn_last = 1 then resultado end) as resultado,
       coalesce(max(case when tipo_modificacion <> 'otros' then tipo_modificacion end), max(tipo_modificacion)) as tipo_modificacion,
       max(coalesce(supera_altura, 0)) as supera_altura,
       max(altura_reglamentaria_m) as altura_reglamentaria_m,
       max(altura_propuesta_m) as altura_propuesta_m,
       max(niveles) as niveles,
       max(padrones) as padrones,
       max(precio_compensatorio) as precio_compensatorio_ui,
       max(exoneracion_pct) as exoneracion_pct,
       max(decreto_numero) as decreto_numero,
       max(case when etapa = 'proyecto_decreto' then numero end) as numero_proyecto,
       max(case when etapa = 'promulgacion' then numero end) as numero_promulgacion,
       max(case when etapa in ('directa', 'delegada') then numero end) as numero_directa,
       count(*) as n_resoluciones,
       max(case when rn_first = 1 then resumen end) as resumen
from x
group by caso_clave;

-- The owner's headline question: cases where the height limit is exceeded.
-- Granted and in force = etapa_alcanzada in ('promulgacion','directa','delegada') and resultado = 'autoriza'.
-- etapa_alcanzada = 'proyecto_decreto' means the request is still at the Junta (or its promulgation is not crawled yet).
create view if not exists v_excepciones_altura as
select * from v_excepciones_urbanisticas where supera_altura = 1;

-- Tax and fee exemptions, one row per case.
create view if not exists v_exoneraciones as
with x as (
  select a.*, r.numero, r.fecha, r.resumen,
         row_number() over (partition by a.caso_clave order by r.fecha desc, r.id desc) as rn_last
  from actos a join resoluciones r on r.id = a.resolucion_id
  where a.tipo_acto = 'exoneracion'
)
select caso_clave,
       substr(max(fecha), 1, 4) as anio,
       max(fecha) as fecha,
       case max(case etapa when 'promulgacion' then 3 when 'directa' then 2 when 'delegada' then 2
                           when 'proyecto_decreto' then 1 else 0 end)
         when 3 then 'promulgacion'
         when 2 then max(case when etapa in ('directa', 'delegada') then etapa end)
         when 1 then 'proyecto_decreto' end as etapa_alcanzada,
       max(case when rn_last = 1 then resultado end) as resultado,
       max(case when rn_last = 1 then subtipo end) as tributo,
       max(beneficiario_nombre) as beneficiario,
       max(beneficiario_rut) as beneficiario_rut,
       max(monto) as monto_estimado,      -- "dejará de percibir la suma aproximada de", when the summary states it
       max(case when monto is not null then moneda end) as moneda,
       max(decreto_numero) as decreto_numero,
       count(*) as n_resoluciones,
       group_concat(numero, ', ') as numeros,
       max(case when rn_last = 1 then resumen end) as resumen
from x
group by caso_clave;

-- Awards and their extensions, one row per resolution.
create view if not exists v_adjudicaciones as
select r.numero, r.fecha, substr(r.fecha, 1, 4) as anio, a.organo_emisor, a.subtipo as procedimiento,
       a.resultado, a.beneficiario_nombre as empresa, a.beneficiario_rut as rut, a.beneficiario_entity_id,
       a.licitacion, a.monto, a.moneda, a.resolucion_origen, a.caso_clave, a.confianza, r.resumen
from actos a join resoluciones r on r.id = a.resolucion_id
where a.tipo_acto = 'adjudicacion';

-- Appeals and petitions, one row per resolution.
create view if not exists v_recursos as
select r.numero, r.fecha, substr(r.fecha, 1, 4) as anio, a.subtipo as tipo_recurso, a.resultado,
       a.beneficiario_nombre as recurrente, a.resolucion_origen as resolucion_impugnada,
       case when a.resolucion_origen like '%/%/%'
            then substr(a.resolucion_origen, instr(a.resolucion_origen, '/') + 4)
            when a.resolucion_origen is not null then 'INTENDENTE' end as organo_impugnado,
       a.caso_clave, a.confianza, r.resumen
from actos a join resoluciones r on r.id = a.resolucion_id
where a.tipo_acto = 'recurso';

-- Administrative fines (not traffic), one row per resolution.
create view if not exists v_multas as
select r.numero, r.fecha, substr(r.fecha, 1, 4) as anio, a.organo_emisor, a.etapa, a.resultado,
       a.subtipo as motivo, a.beneficiario_nombre as infractor, a.beneficiario_rut as rut,
       a.monto as monto_ur, a.moneda, a.decreto_numero, a.caso_clave, r.resumen
from actos a join resoluciones r on r.id = a.resolucion_id
where a.tipo_acto = 'multa';

-- Access-to-information requests, one row per request (expediente).
create view if not exists v_acceso_informacion as
with x as (
  select a.caso_clave, a.resultado, r.numero, r.fecha,
         row_number() over (partition by a.caso_clave order by r.fecha desc, r.id desc) as rn_last
  from actos a join resoluciones r on r.id = a.resolucion_id
  where a.tipo_acto = 'acceso_informacion'
)
select caso_clave, substr(max(fecha), 1, 4) as anio, max(fecha) as fecha,
       max(case when rn_last = 1 then resultado end) as resultado,
       max(case when resultado = 'prorroga' then 1 else 0 end) as tuvo_prorroga,
       count(*) as n_resoluciones, group_concat(numero, ', ') as numeros
from x
group by caso_clave;

-- Traffic fines. IMPORTANT: the documents carry NO date, time or place of the offence. The only date
-- is the approval date of the resolution that made the fine firm, so every date column here is
-- named *_resolucion. Plates are never joined to person names or C.I. in these views.

-- Plate lookup: every fine row, filter with  where matricula = 'SBC1234'  (uppercase, no spaces).
create view if not exists v_multas_por_matricula as
select m.matricula, r.numero, r.fecha as fecha_resolucion, m.articulo, m.descripcion, m.categoria,
       m.banda_velocidad, m.monto_ur, m.descargos, m.forma, m.fila,
       case when r.numero like '%/%/%' then substr(r.numero, length(r.numero) - 3) end as organo_emisor,
       r.tema, m.resolucion_id, r.source_url
from multas_transito m join resoluciones r on r.id = m.resolucion_id;

-- Fines per year of the resolution and category, ranked inside each year.
create view if not exists v_multas_ranking_anual as
select substr(r.fecha, 1, 4) as anio_resolucion, m.categoria,
       count(*) as n_multas, count(distinct m.matricula) as n_matriculas,
       round(sum(m.monto_ur), 2) as total_ur,
       sum(case when m.monto_ur is null then 1 else 0 end) as n_sin_monto,
       rank() over (partition by substr(r.fecha, 1, 4) order by count(*) desc) as puesto
from multas_transito m join resoluciones r on r.id = m.resolucion_id
group by 1, 2;

-- Same per month of the resolution.
create view if not exists v_multas_ranking_mensual as
select substr(r.fecha, 1, 7) as mes_resolucion, m.categoria,
       count(*) as n_multas, count(distinct m.matricula) as n_matriculas,
       round(sum(m.monto_ur), 2) as total_ur,
       sum(case when m.monto_ur is null then 1 else 0 end) as n_sin_monto,
       rank() over (partition by substr(r.fecha, 1, 7) order by count(*) desc) as puesto
from multas_transito m join resoluciones r on r.id = m.resolucion_id
group by 1, 2;

-- Totals: one row overall ('TOTAL'), one per year and one per month of the resolution.
create view if not exists v_multas_totales as
select 'total' as nivel, 'TOTAL' as periodo_resolucion, count(*) as n_multas,
       count(distinct m.matricula) as n_matriculas, count(distinct m.resolucion_id) as n_resoluciones,
       round(sum(m.monto_ur), 2) as total_ur, sum(case when m.monto_ur is null then 1 else 0 end) as n_sin_monto,
       min(r.fecha) as primera_fecha_resolucion, max(r.fecha) as ultima_fecha_resolucion
from multas_transito m join resoluciones r on r.id = m.resolucion_id
union all
select 'anio', substr(r.fecha, 1, 4), count(*), count(distinct m.matricula), count(distinct m.resolucion_id),
       round(sum(m.monto_ur), 2), sum(case when m.monto_ur is null then 1 else 0 end), min(r.fecha), max(r.fecha)
from multas_transito m join resoluciones r on r.id = m.resolucion_id group by 2
union all
select 'mes', substr(r.fecha, 1, 7), count(*), count(distinct m.matricula), count(distinct m.resolucion_id),
       round(sum(m.monto_ur), 2), sum(case when m.monto_ur is null then 1 else 0 end), min(r.fecha), max(r.fecha)
from multas_transito m join resoluciones r on r.id = m.resolucion_id group by 2;

-- By type of fine: category and article (all dates together; add your own date filter on multas_transito for a period).
create view if not exists v_multas_por_tipo as
select m.categoria, m.articulo, max(m.descripcion) as descripcion, m.banda_velocidad,
       count(*) as n_multas, count(distinct m.matricula) as n_matriculas,
       round(sum(m.monto_ur), 2) as total_ur, min(m.monto_ur) as ur_min, max(m.monto_ur) as ur_max,
       sum(count(*)) over (partition by m.categoria) as n_multas_categoria,
       min(r.fecha) as primera_fecha_resolucion, max(r.fecha) as ultima_fecha_resolucion
from multas_transito m join resoluciones r on r.id = m.resolucion_id
group by m.categoria, m.articulo, m.banda_velocidad;

-- Most-fined plates (order by n_multas desc or total_ur desc; puesto ranks by n_multas).
create view if not exists v_multas_top_matriculas as
select m.matricula,
       count(*) as n_multas,
       count(distinct m.resolucion_id) as n_resoluciones,
       round(sum(m.monto_ur), 2) as total_ur,
       sum(case when m.monto_ur is null then 1 else 0 end) as n_sin_monto,
       min(r.fecha) as primera_fecha_resolucion,
       max(r.fecha) as ultima_fecha_resolucion,
       group_concat(distinct m.categoria) as categorias,
       rank() over (order by count(*) desc) as puesto
from multas_transito m join resoluciones r on r.id = m.resolucion_id
group by m.matricula;

-- Bookkeeping of this tier (e.g. the hash of the view definitions last applied).
create table if not exists facts_meta (
  key   text primary key,
  value text
);
