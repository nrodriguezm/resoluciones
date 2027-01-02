-- Structured facts tier: what each resolution DOES, as columns that SQL can count.
-- Written only by `reso facts` (pipeline/jobs/facts.py). Rule-based, see
-- pipeline/transforms/acto_classifier.py and pipeline/transforms/multas_parser.py.
-- Everything here can be rebuilt from `resoluciones` with `reso facts --rebuild`.
-- Only 'create ... if not exists' statements: db.connect() runs this file on every connection.
-- After editing a view, `reso facts` notices the change and recreates the v_ views.
-- A column added to a table here also needs its guarded `alter table` in facts.ensure_schema (_ADDED_COLUMNS).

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
  created_at      text not null default (datetime('now')),
  accion          text,                   -- clausura: clausura | levantamiento | modificacion | prorroga | otros. permiso_transporte:
                                          -- transferencia | formalizacion | continuidad | vigencia | revocacion | sancion | vehiculo
                                          -- | subsidio | modificacion | otros. null for the other kinds of act
  motivo          text,                   -- why. clausura: acto_classifier.MOTIVOS_CLAUSURA (a lifting takes it from its closure).
                                          -- multa: same as subtipo. reiteracion_gasto: its acto_motivos joined with ','
  duplicado_de    integer                 -- null, or the resolucion_id of the copy that counts: the source publishes some
                                          -- resolutions twice (same numero, date, summary and text under another document id).
                                          -- The lowest id counts. Every view leaves the other copies out (facts.link)
  , n_multas      integer                 -- multa: fines the act applies or asks the Junta for ('nueve multas'), monto is their sum,
                                          -- null when it applies none or says 'multas' without how many
  , reaplica      integer                 -- multa: 1 = annuls or amends a fine and applies one in the same act, often the
                                          -- same fine moved from a vehicle to its owner. resultado is the annulment
  , efecto        text                    -- what the act does with the right it is about (acto_classifier.EFECTOS): otorga | reemplaza
                                          -- (annuls or amends an earlier act and grants in the same one) | deja_sin_efecto | modifica
                                          -- | prorroga | no_otorga | solicita (only asks the Junta). null for acts that grant nothing
  , modifica_id   integer                 -- adjudicacion, pago, reiteracion_gasto: resolucion_id of the first act this one amends or
                                          -- annuls, when it is loaded. It repeats the money of that one (facts.link_modificaciones)
  , conjunta      integer                 -- reiteracion_gasto: 1 = one expense of several companies. The part of
                                          -- each is in acto_partes when the act states it
  , tema_pedido   text                    -- acceso_informacion: what is asked for, by keywords of the request (acto_classifier.TEMAS_PEDIDO)
  , decreto_discrepancia text             -- promulgacion: 'resumen 38573; visto 39573; resuelve 39507' when the act prints different numbers
                                          -- of its decree: decreto_numero is the one of the VISTO. Null when they agree
);
create index if not exists actos_tipo on actos(tipo_acto, etapa, resultado);
create index if not exists actos_caso on actos(caso_clave);
create index if not exists actos_beneficiario on actos(beneficiario_entity_id);
create index if not exists actos_origen on actos(resolucion_origen);
create index if not exists actos_extractor on actos(extractor);

-- Legal grounds of an observed expense (tipo_acto = 'reiteracion_gasto'): one row per act and ground the text states
-- for the observation of the Tribunal de Cuentas (acto_classifier.MOTIVOS_GASTO). Every reiteration has at least one
-- row ('no_indicado' when the text names none), and one act can have several.
create table if not exists acto_motivos (
  resolucion_id integer not null references actos(resolucion_id) on delete cascade,
  motivo        text not null,      -- tocaf_33 | tocaf_13 | tocaf_15 | tocaf_otro | constitucion_86
                                    -- | constitucion_211_ejecucion | digesto_d30 | observacion_previa | no_indicado
  primary key (resolucion_id, motivo)
);
create index if not exists acto_motivos_motivo on acto_motivos(motivo);

-- Building-parameter cases (tipo_acto = 'excepcion_urbanistica').
create table if not exists acto_urbanismo (
  resolucion_id          integer primary key references actos(resolucion_id) on delete cascade,
  tipo_modificacion      text,      -- modificacion_cualificada | modificacion_simple | tolerancia | implantacion | otros
  altura_reglamentaria_m real,
  altura_propuesta_m     real,      -- highest "alcanzando ... metros" / "altura máxima de +N" figure in the text
  niveles                integer,
  supera_altura          integer not null default 0,   -- 1 when the act lets a building go above the zone's height limit
  padrones               text,      -- comma separated, digits only
  precio_compensatorio   real,      -- Unidades Indexadas (UI): the appraisal, of which the act orders to pay a percentage
  exoneracion_pct        real,      -- % of the precio compensatorio that is waived, when stated
  notes                  text,      -- other departures seen: estacionamiento, retiro, FOS, acordamiento ...
  regimen_altura         text,      -- only when supera_altura = 1: 'apartamiento' (a departure from the rules: modificación
                                    -- cualificada / simple, tolerancia) | 'decreto_37912' (Alturas en Avenidas: extra height
                                    -- the decree allows against payment, no departure declared)
  a_pagar_pct            real,      -- % of precio_compensatorio that the act orders to pay (10 or 15 in most)
  a_pagar_ui             real       -- UI to pay as printed, before exoneracion_pct; two concepts (10 % and 15 %) added
  , precio_compensatorio_2 real     -- UI: the appraisal of the second concept (retorno de valorización), when there are two
  , a_pagar_pct_2        real       -- % of it that the act orders to pay
  , cooperativa          text       -- the housing cooperative the case is for, when the act names one
);

-- Expropriations (tipo_acto = 'expropiacion'). Read them per case through v_expropiaciones.
create table if not exists acto_expropiacion (
  resolucion_id integer primary key references actos(resolucion_id) on delete cascade,
  tramite       text not null,      -- designacion | modificacion | indemnizacion | desafectacion | otros
  padrones      text,               -- every parcel of the act, comma separated, digits only
  destino       text                -- purpose as the act states it: 'cartera de tierras', 'obras: ...'
);

-- One row per fine line of the bulk traffic-fine resolutions (tipo_acto = 'multas_transito_lote').
create table if not exists multas_transito (
  resolucion_id integer not null references resoluciones(id) on delete cascade,
  fila          integer not null,   -- row number printed in the document
  matricula     text not null,      -- normalized: uppercase letters and digits only ('SINMATRICULA' = no plate)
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
  regimen       text,               -- 'transito' (traffic ordinance, UR) | 'sucive_patente' (Art 7007: fine of 25% of the patente for circulating with unpaid patente)
  dudosa        integer not null default 0,   -- 1 = recovered from a defect of the source (row number or UR missing or glued, two rows joined, next row lost): check raw_line
  primary key (resolucion_id, fila)
);
create index if not exists multas_transito_matricula on multas_transito(matricula);
create index if not exists multas_transito_articulo on multas_transito(articulo);

-- Completeness check per bulk document.
create table if not exists multas_transito_docs (
  resolucion_id   integer primary key references resoluciones(id) on delete cascade,
  layout          text,             -- header of the table as printed
  lote            text,             -- batch id from the summary (ResolucionInterna_<id>_<timestamp>)
  lineas_tabla    integer not null, -- non-empty lines between the table header and the closing numeral (two rows joined in one line count twice)
  filas           integer not null, -- rows extracted
  fila_max        integer,          -- highest row number printed
  filas_duplicadas integer not null default 0,  -- lines whose row number was already used (kept out)
  lineas_no_fila  integer not null default 0,   -- lines in the table area that are not a fine row
  filas_reparadas integer not null default 0,   -- rows with accented letters that came as UTF-8 bytes and were re-decoded (routine, not an error)
  filas_dudosas   integer not null default 0,   -- rows recovered from a defect of the source (multas_transito.dudosa = 1)
  total_declarado integer,          -- total stated by the document, when it states one
  completo        integer not null, -- 1 when filas = lineas_tabla = fila_max (and = total_declarado if stated)
  extractor       text not null
);

-- One row per plate, counted by `reso facts` (facts.refresh_matriculas) whenever the fine lists or the exact copies
-- change: grouping every fine row on each query takes longer than the query limit. Read it through v_multas_top_matriculas.
create table if not exists multas_matriculas (
  matricula     text primary key,
  n_multas      integer not null,
  n_resoluciones integer not null,
  total_ur      real,
  n_sin_monto   integer not null,
  primera_fecha text,               -- of the resolution, as every date of this tier
  ultima_fecha  text,
  categorias    text,               -- comma separated, in alphabetical order
  puesto        integer not null    -- rank by n_multas, 1 = most fined, equal counts share it
);
create index if not exists multas_matriculas_puesto on multas_matriculas(n_multas desc, matricula);

-- Parties of each act (`reso facts`, pass link_partes): which entity an act is about, and in which capacity.
-- The actor is reached through actor_entities (`reso aliases`), so a later merge of two names needs no rewrite here.
-- Traffic-fine rows (multas_transito) are never linked: a plate is not joined to a person or an actor.
create table if not exists acto_partes (
  resolucion_id integer not null references actos(resolucion_id) on delete cascade,
  entity_id     integer not null references entities(id) on delete cascade,   -- a persona, organizacion or rut entity
  rol           text not null,      -- capacity: adjudicatario | beneficiario | sancionado | exonerado | contraparte | cesionario
                                    -- | recurrente | parte | titular | funcionario | interesado
  fuente        text not null,      -- beneficiario (actos.beneficiario_entity_id) | rut (actos.beneficiario_rut, no name linked)
                                    -- | resumen (the one organization the summary names) | proveedor (second party of a cesion)
  principal     integer not null default 0,   -- 1 = the party of the act (at most one per act)
  monto         real,               -- part of this supplier when an award names several with an amount for each (fuente 'reparto' =
  moneda        text,               -- the suppliers other than the principal one); null = the amount of the act
  primary key (resolucion_id, entity_id)
);
create index if not exists acto_partes_entity on acto_partes(entity_id);
create unique index if not exists acto_partes_principal on acto_partes(resolucion_id) where principal = 1;

-- The suppliers of an award to several, as printed: input of acto_partes.monto. Not public (names and RUTs).
create table if not exists acto_reparto (
  resolucion_id integer not null references actos(resolucion_id) on delete cascade,
  orden         integer not null,
  numero        text not null,      -- RUT or supplier number
  nombre        text not null,      -- normalized text before it
  monto         real not null,
  moneda        text not null,
  primary key (resolucion_id, orden)
);

-- ------------------------------------------------------------------ views for the chatbot
-- Conventions (a deployed bot reads these views: only ever APPEND columns, never rename or remove):
--  * one row per resolution -> resolucion_id, numero, fecha, source_url, tema_norm, departamento_norm.
--    Join on resolucion_id = resoluciones.id, never on numero: the source publishes a few numbers twice.
--    Exact copies count once: every view keeps actos.duplicado_de is null (money would be added twice otherwise).
--  * one row per case -> numero_ultimo, resolucion_id_ultimo and source_url, all three of the latest
--    resolution of the case (the one to cite), next to the list `numeros` and the dates of the case.
--  * posible_persona_fisica (last column of the views that name a beneficiary, supplier, infractor or appellant):
--    1 = that party is a natural person (a persona entity, or an organizacion that `reso aliases` flagged as a
--    possible sole proprietor, entities.posible_persona_fisica), 0 = a company or body, or no linked entity.
--    The chatbot counts those rows in rankings instead of naming them.
--  * actor_id, actor_nombre, actor_tipo, actor_ranking (appended to v_actos, v_adjudicaciones, v_multas): the party of
--    the act as ONE actor whatever the spelling (tables actores / acto_partes). actor_ranking is the actor's name, or
--    '(personas físicas)' for every natural person: rankings group on it. Null when the act has no linked party.
--  * actor_rut = the RUT of that actor, null for a possible natural person: the column to filter on. Most acts print a
--    supplier number or only the name. `rut` (v_adjudicaciones, v_multas) and `beneficiario_rut` (v_exoneraciones,
--    v_exoneraciones_no_tributarias) are the RUT the act prints, else the actor's. Only v_actos.beneficiario_rut is
--    strictly what the act prints.
--  * modifica_a (last columns of v_actos, v_adjudicaciones, v_actor_actos, v_gasto_observado_motivos): numero of the award,
--    payment or reiteration that the act amends or annuls. It states the same money again: sum with `modifica_a is null`, as
--    v_actor_resumen does. An amendment whose first act is not loaded has null and counts. When the first act has an amount
--    and the amendment another one, the total keeps the first.
--  * actor_clase (last columns, next to actor_tipo) = actor_tipo with the sole proprietors apart: empresa | unipersonal (a natural
--    person trading under their own name, which actor_tipo counts as 'empresa') | organizacion | organismo_publico | persona_fisica.
--  * actor_sigla = short name of a company or body, one that the resolutions themselves use. Null when none is known.
--  * cita (last columns of every view with a numero and a link) = 'Res. 1234/26 del 05/03/2026 (https://...)', ready to copy: number, date
--    and link of the same resolution. cita_proyecto is that of numero_proyecto. In a view that adds acts, cita is its largest act.
--  * anio is an INTEGER (cast of the year of fecha): anio = 2026 and anio = '2026' both match.

create view if not exists v_actos as
select a.resolucion_id, r.numero, r.fecha, cast(substr(r.fecha, 1, 4) as integer) as anio, r.departamento, r.tema,
       a.organo_emisor, o.nombre as organo_nombre, a.tipo_acto, a.subtipo, a.etapa, a.resultado,
       a.decreto_numero, a.resolucion_origen, a.monto, a.moneda,
       a.beneficiario_nombre, a.beneficiario_rut, a.beneficiario_entity_id, a.licitacion,
       a.n_personas, a.caso_clave, a.confianza, r.expediente, r.resumen, r.source_url,
       r.tema_norm, r.departamento_norm,
       case when be.tipo = 'persona' then 1
            else coalesce(be.posible_persona_fisica, ac.posible_persona_fisica, 0) end as posible_persona_fisica,
       ac.actor_id, ac.nombre as actor_nombre, ac.tipo as actor_tipo, ac.nombre_ranking as actor_ranking,
       a.accion, a.motivo, case when ac.posible_persona_fisica = 0 then ac.rut end as actor_rut,
       a.efecto, (select m.numero from resoluciones m where m.id = a.modifica_id) as modifica_a,
       a.resolucion_id as id,
       -- taxi, remise ... permits: 1 = the act transfers the permit (also when it formalises the transfer), 0 = any other act:
       -- annuls or amends a transfer, asks the Junta, revokes, extends
       case when a.tipo_acto = 'permiso_transporte'
            then coalesce(a.accion in ('transferencia', 'formalizacion') and a.efecto in ('otorga', 'reemplaza'), 0) end as cuenta_como_transferencia,
       a.conjunta,      -- 1 = one expense of several companies: counted here once, and split in v_actor_actos when the act states the parts
       case when ac.posible_persona_fisica = 1 and ac.tipo <> 'persona_fisica' then 'unipersonal' else ac.tipo end as actor_clase, ac.sigla as actor_sigla,
       case when a.moneda = 'UR' then a.monto end as monto_ur,      -- monto under the name of v_multas
       'Res. ' || r.numero || ' del ' || strftime('%d/%m/%Y', r.fecha) || ' (' || r.source_url || ')' as cita,
       -- 1 = annuls or amends an earlier act AND grants in the same one (efecto = 'reemplaza'), 0 = any other act. One with
       -- resultado = 'deja_sin_efecto' and 0 here only annuls
       coalesce(a.efecto = 'reemplaza', 0) as anula_y_otorga, a.decreto_discrepancia
from actos a
join resoluciones r on r.id = a.resolucion_id
left join organos o on o.codigo = a.organo_emisor
left join entities be on be.id = a.beneficiario_entity_id
left join acto_partes ap on ap.resolucion_id = a.resolucion_id and ap.principal = 1
left join actor_entities ae on ae.entity_id = ap.entity_id
left join actores ac on ac.actor_id = ae.actor_id
where a.duplicado_de is null;

-- Why spending was observed: one row per reiteration (tipo_acto = 'reiteracion_gasto') and legal ground the text gives
-- for the observation. motivo: tocaf_33 (procedimiento: how it was contracted) | tocaf_13 (ejercicio: expense of another
-- budget year) | tocaf_15 (disponibilidad: no budget credit) | tocaf_otro (another TOCAF article) | constitucion_86 (not
-- foreseen in the budget) | constitucion_211_ejecucion (principio de ejecución: spent before the control) | digesto_d30
-- | observacion_previa (extends a contract that was already observed) | no_indicado (the text names none).
-- An act can state several grounds, so the counts per motivo overlap: count(distinct resolucion_id) is the number of acts.
-- Art. 211 B of the Constitution and Art. 114 TOCAF as the reiteration mechanism are never a motivo.
create view if not exists v_gasto_observado_motivos as
select m.motivo, a.resolucion_id, r.numero, r.fecha, cast(substr(r.fecha, 1, 4) as integer) as anio,
       a.organo_emisor, o.nombre as organo_nombre, a.motivo as motivos, a.monto, a.moneda,
       ac.actor_id, ac.nombre as actor_nombre, ac.tipo as actor_tipo, ac.nombre_ranking as actor_ranking,
       r.resumen, r.source_url, r.tema_norm, r.departamento_norm, case when ac.posible_persona_fisica = 0 then ac.rut end as actor_rut,
       (select o2.numero from resoluciones o2 where o2.id = a.modifica_id) as modifica_a,
       -- conjunta = 1: one expense of several companies. actor_* is the first one and partes lists them
       -- when the act states the part of each (amounts: v_actor_actos.monto), else read resumen
       a.conjunta, (select group_concat(nombre, ' + ') from (select distinct pa.nombre_ranking as nombre from acto_partes pp join actor_entities pe on pe.entity_id = pp.entity_id
                join actores pa on pa.actor_id = pe.actor_id where pp.resolucion_id = a.resolucion_id and pp.monto is not null order by pp.monto desc)) as partes,
       case when ac.posible_persona_fisica = 1 and ac.tipo <> 'persona_fisica' then 'unipersonal' else ac.tipo end as actor_clase, ac.sigla as actor_sigla,
       'Res. ' || r.numero || ' del ' || strftime('%d/%m/%Y', r.fecha) || ' (' || r.source_url || ')' as cita
from acto_motivos m
join actos a on a.resolucion_id = m.resolucion_id
join resoluciones r on r.id = a.resolucion_id
left join organos o on o.codigo = a.organo_emisor
left join acto_partes ap on ap.resolucion_id = a.resolucion_id and ap.principal = 1
left join actor_entities ae on ae.entity_id = ap.entity_id
left join actores ac on ac.actor_id = ae.actor_id
where a.tipo_acto = 'reiteracion_gasto' and a.duplicado_de is null;

-- One row per real-world case: every resolution that shares a caso_clave, with the stage it reached
-- and the outcome of its latest resolution. When a case has several resolutions of one stage, numero_promulgacion is the
-- latest promulgation and numero_proyecto the latest project that is not later than it (the latest one when there is no
-- promulgation): a project sent after the decree came back is a new request, listed in `numeros`.
create view if not exists v_casos as
with d as (
  select a.caso_clave, a.resolucion_id, a.tipo_acto, a.subtipo, a.etapa, a.resultado, a.decreto_numero,
         r.numero, r.fecha, r.source_url, r.id, r.resumen,
         max(case when a.etapa = 'promulgacion' then r.fecha end) over (partition by a.caso_clave) as f_prom
  from actos a join resoluciones r on r.id = a.resolucion_id
  where a.duplicado_de is null
), x as (
  select d.*,
         row_number() over (partition by caso_clave order by fecha desc, id desc) as rn_last,
         row_number() over (partition by caso_clave order by fecha, id) as rn_first,
         row_number() over (partition by caso_clave, etapa
                            order by case when etapa = 'proyecto_decreto' and fecha > f_prom then 1 else 0 end,
                                     fecha desc, id desc) as rn_etapa
  from d
)
select caso_clave,
       max(case when rn_first = 1 then tipo_acto end) as tipo_acto,
       max(case when rn_first = 1 then subtipo end) as subtipo,
       count(*) as n_resoluciones,
       min(fecha) as fecha_inicio,
       max(fecha) as fecha_fin,
       cast(substr(max(fecha), 1, 4) as integer) as anio,
       case max(case etapa when 'promulgacion' then 3 when 'directa' then 2 when 'delegada' then 2
                           when 'proyecto_decreto' then 1 else 0 end)
         when 3 then 'promulgacion'
         when 2 then max(case when etapa in ('directa', 'delegada') then etapa end)
         when 1 then 'proyecto_decreto' end as etapa_alcanzada,
       max(case when rn_last = 1 then resultado end) as resultado,
       coalesce(max(case when etapa = 'promulgacion' and rn_etapa = 1 then decreto_numero end), max(decreto_numero)) as decreto_numero,
       max(case when etapa = 'proyecto_decreto' and rn_etapa = 1 and (f_prom is null or fecha <= f_prom) then numero end) as numero_proyecto,
       max(case when etapa = 'promulgacion' and rn_etapa = 1 then numero end) as numero_promulgacion,
       max(case when rn_last = 1 then numero end) as numero_ultimo,
       group_concat(numero, ', ') as numeros,
       max(case when rn_last = 1 then resolucion_id end) as resolucion_id_ultimo,
       max(case when rn_last = 1 then source_url end) as source_url,
       max(case when etapa = 'proyecto_decreto' and rn_etapa = 1 and (f_prom is null or fecha <= f_prom) then resolucion_id end) as resolucion_id_proyecto,
       max(case when etapa = 'promulgacion' and rn_etapa = 1 then resolucion_id end) as resolucion_id_promulgacion,
       max(case when rn_first = 1 then resumen end) as resumen,
       max(case when rn_last = 1 then numero end) as numero, max(fecha) as fecha,     -- numero_ultimo and fecha_fin, by their common name
       max(case when rn_last = 1 then 'Res. ' || numero || ' del ' || strftime('%d/%m/%Y', fecha) || ' (' || source_url || ')' end) as cita
from x
group by caso_clave;

-- Decree pipeline: proyecto sent to the Junta and (when it came back) its promulgation.
create view if not exists v_decretos as
select c.caso_clave, c.tipo_acto, c.etapa_alcanzada, c.decreto_numero,
       c.numero_proyecto, pr.fecha as fecha_proyecto,
       c.numero_promulgacion, pm.fecha as fecha_promulgacion,
       cast(julianday(pm.fecha) - julianday(pr.fecha) as integer) as dias_en_junta,
       coalesce(pm.resumen, pr.resumen) as resumen,
       c.resolucion_id_proyecto, c.resolucion_id_promulgacion,
       coalesce(pm.source_url, pr.source_url) as source_url,     -- of the promulgation, else of the project
       pr.source_url as source_url_proyecto,
       coalesce(c.numero_promulgacion, c.numero_proyecto) as numero, coalesce(pm.fecha, pr.fecha) as fecha,     -- those of source_url
       coalesce('Res. ' || pm.numero || ' del ' || strftime('%d/%m/%Y', pm.fecha) || ' (' || pm.source_url || ')', 'Res. ' || pr.numero || ' del ' || strftime('%d/%m/%Y', pr.fecha) || ' (' || pr.source_url || ')') as cita,
       'Res. ' || pr.numero || ' del ' || strftime('%d/%m/%Y', pr.fecha) || ' (' || pr.source_url || ')' as cita_proyecto,
       -- 1 = the newest of its etapa_alcanzada: "the latest" are the rows with orden_reciente <= N, all of them
       row_number() over (partition by c.etapa_alcanzada order by coalesce(pm.fecha, pr.fecha) desc,
                          cast(coalesce(c.numero_promulgacion, c.numero_proyecto) as integer) desc) as orden_reciente,
       -- the stage in words, and the citation with it: a request names, exempts or authorises nothing yet
       case when c.etapa_alcanzada = 'promulgacion' then 'promulgada' else 'solicitud a la Junta, sin promulgación cargada' end as situacion,
       case when c.etapa_alcanzada = 'promulgacion'
            then 'Res. ' || pm.numero || ' del ' || strftime('%d/%m/%Y', pm.fecha) || ' (' || pm.source_url || '), promulgada'
            else 'Res. ' || pr.numero || ' del ' || strftime('%d/%m/%Y', pr.fecha) || ' (' || pr.source_url || '), solicitud a la Junta, sin promulgación cargada'
            end as cita_con_situacion,
       (select a.decreto_discrepancia from actos a where a.resolucion_id = c.resolucion_id_promulgacion) as decreto_discrepancia
from v_casos c
left join resoluciones pr on pr.id = c.resolucion_id_proyecto
left join resoluciones pm on pm.id = c.resolucion_id_promulgacion
where c.etapa_alcanzada in ('proyecto_decreto', 'promulgacion')
  and (c.numero_proyecto is not null or c.numero_promulgacion is not null);

-- Expropriations, one row per case: the designation of parcels (project and promulgation), the compensation or the release
-- of one. The parcels, purpose and tramite are those of the promulgation, else of the project, else of the latest act. The
-- compensation of a designated parcel usually has its own expediente, so it is another case: join on the parcel.
create view if not exists v_expropiaciones as
with d as (
  select a.caso_clave, a.resolucion_id, a.etapa, a.resultado, a.decreto_numero,
         r.numero, r.fecha, r.expediente, r.resumen, r.source_url, x.tramite, x.padrones, x.destino,
         length(x.padrones) - length(replace(x.padrones, ',', '')) + 1 as n_padrones,
         max(case when a.etapa = 'promulgacion' then r.fecha end) over (partition by a.caso_clave) as f_prom
  from actos a
  join resoluciones r on r.id = a.resolucion_id
  left join acto_expropiacion x on x.resolucion_id = a.resolucion_id
  where a.caso_clave in (select c.caso_clave from acto_expropiacion y join actos c on c.resolucion_id = y.resolucion_id
                         where y.tramite <> 'otros' or y.padrones is not null)
    and a.tipo_acto in ('expropiacion', 'promulgacion', 'proyecto_decreto')
    and a.duplicado_de is null
), x as (
  select d.*,
         row_number() over (partition by caso_clave order by fecha desc, resolucion_id desc) as rn_last,
         row_number() over (partition by caso_clave
                            order by tramite is null, case etapa when 'promulgacion' then 0 when 'proyecto_decreto' then 1 else 2 end,
                                     fecha desc, resolucion_id desc) as rn_acto,
         -- the resolution that stands for its stage, as in v_casos
         row_number() over (partition by caso_clave, etapa
                            order by case when etapa = 'proyecto_decreto' and fecha > f_prom then 1 else 0 end,
                                     fecha desc, resolucion_id desc) as rn_etapa
  from d
)
select caso_clave,
       max(case when rn_last = 1 then expediente end) as expediente,
       cast(substr(max(fecha), 1, 4) as integer) as anio,
       case when max(etapa in ('promulgacion', 'proyecto_decreto') and tramite = 'designacion') = 1 then 'designacion'
            else max(case when rn_acto = 1 then tramite end) end as tramite,
       -- a direct act does not enact a designation: with a request at the Junta the case is still pending
       case max(case etapa when 'promulgacion' then 3 when 'proyecto_decreto' then 2 else 1 end)
         when 3 then 'promulgacion'
         when 2 then 'proyecto_decreto'
         else max(etapa) end as etapa_alcanzada,
       max(case when rn_last = 1 then resultado end) as resultado,
       coalesce(max(case when rn_acto = 1 then padrones end),
                max(case when etapa = 'proyecto_decreto' and rn_etapa = 1 then padrones end)) as padrones,
       coalesce(max(case when rn_acto = 1 then destino end),
                max(case when etapa = 'proyecto_decreto' and rn_etapa = 1 then destino end)) as destino,
       max(case when etapa = 'promulgacion' and rn_etapa = 1 then decreto_numero end) as decreto_numero,
       max(case when etapa = 'proyecto_decreto' and rn_etapa = 1 and (f_prom is null or fecha <= f_prom) then numero end) as numero_proyecto,
       max(case when etapa = 'proyecto_decreto' and rn_etapa = 1 and (f_prom is null or fecha <= f_prom) then fecha end) as fecha_proyecto,
       max(case when etapa = 'promulgacion' and rn_etapa = 1 then numero end) as numero_promulgacion,
       max(case when etapa = 'promulgacion' and rn_etapa = 1 then fecha end) as fecha_promulgacion,
       max(case when rn_last = 1 then numero end) as numero_ultimo,
       max(fecha) as fecha_ultimo,
       count(*) as n_resoluciones,
       group_concat(numero, ', ') as numeros,
       max(case when rn_acto = 1 then resumen end) as resumen,
       max(case when rn_last = 1 then resolucion_id end) as resolucion_id_ultimo,
       max(case when rn_last = 1 then source_url end) as source_url,
       max(case when etapa = 'proyecto_decreto' and rn_etapa = 1 and (f_prom is null or fecha <= f_prom) then source_url end) as source_url_proyecto,
       -- how many parcels `padrones` lists
       coalesce(max(case when rn_acto = 1 then n_padrones end),
                max(case when etapa = 'proyecto_decreto' and rn_etapa = 1 then n_padrones end)) as n_padrones,
       max(case when rn_last = 1 then numero end) as numero, max(fecha) as fecha, min(fecha) as fecha_inicio, max(fecha) as fecha_fin,
       max(case when rn_last = 1 then 'Res. ' || numero || ' del ' || strftime('%d/%m/%Y', fecha) || ' (' || source_url || ')' end) as cita,
       max(case when etapa = 'proyecto_decreto' and rn_etapa = 1 and (f_prom is null or fecha <= f_prom) then 'Res. ' || numero || ' del ' || strftime('%d/%m/%Y', fecha) || ' (' || source_url || ')' end) as cita_proyecto
from x
group by caso_clave;

-- The parcels of v_expropiaciones, one row per case and parcel. A parcel designated twice is in two cases, so the number of
-- parcels is count(distinct padron), never sum(n_padrones).
create view if not exists v_expropiaciones_padrones as
with recursive p(caso_clave, padron, resto) as (
  select caso_clave, null, replace(padrones, ' ', '') || ',' from v_expropiaciones where padrones is not null
  union all
  select caso_clave, substr(resto, 1, instr(resto, ',') - 1), substr(resto, instr(resto, ',') + 1) from p where resto <> ''
)
select p.padron, v.tramite, v.etapa_alcanzada, v.destino, v.numero, v.fecha, v.anio, v.source_url, v.caso_clave, v.cita
from p join v_expropiaciones v on v.caso_clave = p.caso_clave where p.padron <> '';

-- What the designated parcels are for, one row per purpose, the one with most parcels first (puesto). padrones lists them ALL: an
-- answer about the parcels copies it. The works of sanitation and the wordings of urban renewal are one purpose each. A parcel
-- designated twice for one purpose counts once. cita = the latest case of that purpose.
create view if not exists v_expropiaciones_destinos as
with x as (
  select case when destino like 'obras:%saneamiento%' then 'obras de saneamiento y drenaje pluvial'
              when destino like 'renovaci%' then 'renovación y rehabilitación urbana'
              else coalesce(destino, '(no indica)') end as destino,
         padron, caso_clave, numero, etapa_alcanzada, fecha || cita as fecha_cita
  from v_expropiaciones_padrones where tramite = 'designacion'
)
select row_number() over (order by count(distinct padron) desc, destino) as puesto, destino, count(distinct padron) as n_padrones,
       group_concat(distinct padron) as padrones, count(distinct caso_clave) as n_casos,
       count(distinct case when etapa_alcanzada = 'proyecto_decreto' then caso_clave end) as n_casos_en_junta,
       group_concat(distinct numero) as numeros, substr(max(fecha_cita), 11) as cita
from x group by destino;

-- Building-parameter departures, one row per case (proyecto + promulgación count once).
create view if not exists v_excepciones_urbanisticas as
with d as (
  select a.caso_clave, a.resolucion_id, a.etapa, a.resultado, a.subtipo, a.decreto_numero,
         r.numero, r.fecha, r.resumen, r.source_url,
         -- what the act that waives a price cites. Only those few texts are read
         case when u.exoneracion_pct > 0 then r.texto like '%inter_s social%' or r.texto like '%18.795%' end as ex_social,
         case when u.exoneracion_pct > 0 then r.texto like '%M_s Cerca%' or r.texto like '%37.912%' end as ex_cerca,
         case when u.exoneracion_pct > 0 then r.texto like '%223.40.7%' end as ex_patrimonio,
         u.tipo_modificacion, u.altura_reglamentaria_m, u.altura_propuesta_m, u.niveles,
         u.supera_altura, u.padrones, u.precio_compensatorio, u.exoneracion_pct, u.notes, u.regimen_altura,
         u.a_pagar_pct, u.a_pagar_ui, u.precio_compensatorio_2, u.a_pagar_pct_2, u.cooperativa,
         case when coalesce(be.tipo, 'persona') = 'persona' or coalesce(be.posible_persona_fisica, 0) = 1
                   or coalesce(ac.posible_persona_fisica, 0) = 1 then null
              else coalesce(ac.nombre, a.beneficiario_nombre) end as organizacion,
         case when be.tipo = 'persona' or coalesce(be.posible_persona_fisica, ac.posible_persona_fisica, 0) = 1 then 'persona_fisica'
              else ac.tipo end as parte_tipo,
         max(case when a.etapa = 'promulgacion' then r.fecha end) over (partition by a.caso_clave) as f_prom
  from actos a
  join resoluciones r on r.id = a.resolucion_id
  left join acto_urbanismo u on u.resolucion_id = a.resolucion_id
  left join entities be on be.id = a.beneficiario_entity_id
  left join actor_entities ae on ae.entity_id = a.beneficiario_entity_id
  left join actores ac on ac.actor_id = ae.actor_id
  where a.caso_clave in (select caso_clave from actos where tipo_acto = 'excepcion_urbanistica')
    and a.tipo_acto in ('excepcion_urbanistica', 'promulgacion', 'proyecto_decreto')
    and a.duplicado_de is null
), x as (
  select d.*,
         row_number() over (partition by caso_clave order by fecha desc, resolucion_id desc) as rn_last,
         row_number() over (partition by caso_clave order by fecha, resolucion_id) as rn_first,
         -- the resolution that stands for its stage, as in v_casos
         row_number() over (partition by caso_clave, case when etapa = 'delegada' then 'directa' else etapa end
                            order by case when etapa = 'proyecto_decreto' and fecha > f_prom then 1 else 0 end,
                                     fecha desc, resolucion_id desc) as rn_etapa
  from d
)
select caso_clave,
       cast(substr(max(fecha), 1, 4) as integer) as anio,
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
       coalesce(max(case when etapa = 'promulgacion' and rn_etapa = 1 then decreto_numero end), max(decreto_numero)) as decreto_numero,
       max(case when etapa = 'proyecto_decreto' and rn_etapa = 1 and (f_prom is null or fecha <= f_prom) then numero end) as numero_proyecto,
       max(case when etapa = 'promulgacion' and rn_etapa = 1 then numero end) as numero_promulgacion,
       max(case when etapa in ('directa', 'delegada') and rn_etapa = 1 then numero end) as numero_directa,
       count(*) as n_resoluciones,
       max(case when rn_first = 1 then resumen end) as resumen,
       max(regimen_altura) as regimen_altura,    -- 'apartamiento' | 'decreto_37912' (wins when both appear) | null
       group_concat(numero, ', ') as numeros,
       max(case when rn_last = 1 then numero end) as numero_ultimo,
       max(case when rn_last = 1 then resolucion_id end) as resolucion_id_ultimo,
       max(case when rn_last = 1 then source_url end) as source_url,
       -- other departures seen in any act of the case (acto_urbanismo.notes, its codes in their order)
       nullif(substr(case when max(notes like '%estacionamiento%') = 1 then ', estacionamiento' else '' end
            || case when max(notes like '%retiro%') = 1 then ', retiro' else '' end
            || case when max(notes like '%FOS%') = 1 then ', FOS' else '' end
            || case when max(notes like '%FIS%') = 1 then ', FIS' else '' end
            || case when max(notes like '%acordamiento%') = 1 then ', acordamiento' else '' end
            || case when max(notes like '%galibo%') = 1 then ', galibo' else '' end
            || case when max(notes like '%mayor_aprovechamiento%') = 1 then ', mayor_aprovechamiento' else '' end
            || case when max(notes like '%tolerancia%') = 1 then ', tolerancia' else '' end
            || case when max(notes like '%precario_revocable%') = 1 then ', precario_revocable' else '' end
            || case when max(notes like '%regimen_especifico%') = 1 then ', regimen_especifico' else '' end
            || case when max(notes like '%decreto_37912%') = 1 then ', decreto_37912' else '' end, 3), '') as notes,
       -- link of numero_proyecto (the resolution that states the heights and the price), to cite next to source_url
       max(case when etapa = 'proyecto_decreto' and rn_etapa = 1 and (f_prom is null or fecha <= f_prom) then source_url end) as source_url_proyecto,
       -- precio_compensatorio_ui is an appraisal. What is paid: a percentage of it (and of a second concept when the act
       -- has two), less the exemption. Null when the act does not say the percentage.
       max(a_pagar_pct) as a_pagar_pct,
       round(max(a_pagar_ui) * (1 - coalesce(max(exoneracion_pct), 0) / 100), 2) as a_pagar_ui,
       -- the second concept, already added in a_pagar_ui
       max(precio_compensatorio_2) as precio_compensatorio_2_ui, max(a_pagar_pct_2) as a_pagar_pct_2,
       max(case when rn_last = 1 then numero end) as numero, max(fecha) as fecha,
       -- for whom, when the act names it: the housing cooperative, else the organization. beneficiario_tipo = 'cooperativa' |
       -- the tipo of the actor | 'persona_fisica' (never named) | null (the act names nobody)
       coalesce(max(cooperativa), max(organizacion)) as beneficiario,
       case when max(cooperativa) is not null then 'cooperativa'
            else coalesce(max(case when organizacion is not null then parte_tipo end), max(parte_tipo)) end as beneficiario_tipo,
       max(case when rn_last = 1 then 'Res. ' || numero || ' del ' || strftime('%d/%m/%Y', fecha) || ' (' || source_url || ')' end) as cita,
       max(case when etapa = 'proyecto_decreto' and rn_etapa = 1 and (f_prom is null or fecha <= f_prom) then 'Res. ' || numero || ' del ' || strftime('%d/%m/%Y', fecha) || ' (' || source_url || ')' end) as cita_proyecto,
       -- the departures of `notes`, 1 or 0, to add: a case can have several. sin_detalle = 1: the act states none
       max(coalesce(notes like '%retiro%', 0)) as aparta_retiro, max(coalesce(notes like '%FOS%', 0)) as aparta_fos,
       max(coalesce(notes like '%estacionamiento%', 0)) as aparta_estacionamiento, max(notes) is null as sin_detalle,
       -- exoneracion_pct > 0: every ground that the act cites, joined with ', ' : cooperativa | vivienda_interes_social (Ley 18.795) |
       -- montevideo_mas_cerca (Decreto 37.912) | patrimonio (D.223.40.7) | otro
       case when max(exoneracion_pct) > 0 then coalesce(nullif(substr(
            case when max(cooperativa) is not null then ', cooperativa' else '' end || case when max(ex_social) = 1 then ', vivienda_interes_social' else '' end
            || case when max(ex_cerca) = 1 then ', montevideo_mas_cerca' else '' end || case when max(ex_patrimonio) = 1 then ', patrimonio' else '' end, 3), ''), 'otro')
            end as exoneracion_motivo
from x
group by caso_clave;

-- The owner's headline question: cases where a building is allowed above the zone's height limit.
-- Counts a case when any of its resolutions (a) says so in its summary, VISTO or operative part ("exceder / superar la
-- altura", "sobre la altura máxima", "sobre el nivel de gálibo", a level added above the acordamiento), (b) gives a
-- measured excess or a proposed height above the regulatory one anywhere in its text, or (c) authorises a building
-- under Decreto 37.912 (Alturas en Avenidas). regimen_altura tells (a)/(b) = 'apartamiento' from (c) = 'decreto_37912':
-- only the first are exceptions in the legal sense, the second is extra height the decree itself allows for a price.
-- Granted and in force = etapa_alcanzada in ('promulgacion','directa','delegada') and resultado = 'autoriza'.
-- etapa_alcanzada = 'proyecto_decreto' means the request is still at the Junta (or its promulgation is not crawled yet).
-- Not counted: heights only discussed in the reports of an impact study (tipo_acto = 'urbanismo_otros').
create view if not exists v_excepciones_altura as
select * from v_excepciones_urbanisticas where supera_altura = 1;

-- Exemptions from TRIBUTES (taxes and tasas), one row per case: contribución inmobiliaria, patente, espectáculos
-- públicos, baldíos, tasas and tarifas, and the exemptions whose summary does not name the tribute (tributo is null).
-- Not here: exemptions from prices (v_exoneraciones_no_tributarias) and from the precio compensatorio of a building
-- (v_excepciones_urbanisticas.exoneracion_pct). A revoked exemption stays, with resultado = 'deja_sin_efecto';
-- etapa_alcanzada = 'proyecto_decreto' is a request still at the Junta. General rules about exemptions (a decree that
-- lets the Intendencia exempt a class of properties) are cases too: read `beneficiario` and `resumen`.
create view if not exists v_exoneraciones as
with x as (
  select a.*, r.numero, r.fecha, r.resumen, r.source_url,
         row_number() over (partition by a.caso_clave order by r.fecha desc, r.id desc) as rn_last,
         case when be.tipo = 'persona' then 1 else coalesce(be.posible_persona_fisica, 0) end as persona_fisica,
         case when ac.posible_persona_fisica = 0 then ac.rut end as actor_rut
  from actos a join resoluciones r on r.id = a.resolucion_id
  left join entities be on be.id = a.beneficiario_entity_id
  left join acto_partes ap on ap.resolucion_id = a.resolucion_id and ap.principal = 1
  left join actor_entities ae on ae.entity_id = ap.entity_id
  left join actores ac on ac.actor_id = ae.actor_id
  where a.tipo_acto = 'exoneracion'
    and (a.subtipo is null or a.subtipo not in ('uso_sala', 'documentos_vehiculares', 'canon', 'servicios', 'precio_compensatorio', 'multa'))
    and a.duplicado_de is null
)
select caso_clave,
       cast(substr(max(fecha), 1, 4) as integer) as anio,
       max(fecha) as fecha,
       case max(case etapa when 'promulgacion' then 3 when 'directa' then 2 when 'delegada' then 2
                           when 'proyecto_decreto' then 1 else 0 end)
         when 3 then 'promulgacion'
         when 2 then max(case when etapa in ('directa', 'delegada') then etapa end)
         when 1 then 'proyecto_decreto' end as etapa_alcanzada,
       max(case when rn_last = 1 then resultado end) as resultado,
       max(case when rn_last = 1 then subtipo end) as tributo,
       max(beneficiario_nombre) as beneficiario,
       coalesce(max(beneficiario_rut), max(actor_rut)) as beneficiario_rut,
       max(monto) as monto_estimado,      -- "dejará de percibir la suma aproximada de", when the summary states it
       max(case when monto is not null then moneda end) as moneda,
       max(decreto_numero) as decreto_numero,
       count(*) as n_resoluciones,
       group_concat(numero, ', ') as numeros,
       max(case when rn_last = 1 then resumen end) as resumen,
       max(case when rn_last = 1 then numero end) as numero_ultimo,
       max(case when rn_last = 1 then resolucion_id end) as resolucion_id_ultimo,
       max(case when rn_last = 1 then source_url end) as source_url,
       max(persona_fisica) as posible_persona_fisica, max(actor_rut) as actor_rut,
       max(case when rn_last = 1 then numero end) as numero,
       max(case when rn_last = 1 then 'Res. ' || numero || ' del ' || strftime('%d/%m/%Y', fecha) || ' (' || source_url || ')' end) as cita
from x
group by caso_clave;

-- Exemptions from charges that are NOT tributes, one row per case. concepto: uso_sala (hire of a room or venue),
-- documentos_vehiculares (plates and vehicle documents), canon (concession or market-stall fee), servicios (cost of a
-- municipal service, e.g. traffic inspectors at an event), precio_compensatorio, multa. Same columns as
-- v_exoneraciones except `concepto` in the place of `tributo`.
create view if not exists v_exoneraciones_no_tributarias as
with x as (
  select a.*, r.numero, r.fecha, r.resumen, r.source_url,
         row_number() over (partition by a.caso_clave order by r.fecha desc, r.id desc) as rn_last,
         case when be.tipo = 'persona' then 1 else coalesce(be.posible_persona_fisica, 0) end as persona_fisica,
         case when ac.posible_persona_fisica = 0 then ac.rut end as actor_rut
  from actos a join resoluciones r on r.id = a.resolucion_id
  left join entities be on be.id = a.beneficiario_entity_id
  left join acto_partes ap on ap.resolucion_id = a.resolucion_id and ap.principal = 1
  left join actor_entities ae on ae.entity_id = ap.entity_id
  left join actores ac on ac.actor_id = ae.actor_id
  where a.tipo_acto = 'exoneracion'
    and a.subtipo in ('uso_sala', 'documentos_vehiculares', 'canon', 'servicios', 'precio_compensatorio', 'multa')
    and a.duplicado_de is null
)
select caso_clave,
       cast(substr(max(fecha), 1, 4) as integer) as anio,
       max(fecha) as fecha,
       case max(case etapa when 'promulgacion' then 3 when 'directa' then 2 when 'delegada' then 2
                           when 'proyecto_decreto' then 1 else 0 end)
         when 3 then 'promulgacion'
         when 2 then max(case when etapa in ('directa', 'delegada') then etapa end)
         when 1 then 'proyecto_decreto' end as etapa_alcanzada,
       max(case when rn_last = 1 then resultado end) as resultado,
       max(case when rn_last = 1 then subtipo end) as concepto,
       max(beneficiario_nombre) as beneficiario,
       coalesce(max(beneficiario_rut), max(actor_rut)) as beneficiario_rut,
       max(monto) as monto_estimado,
       max(case when monto is not null then moneda end) as moneda,
       max(decreto_numero) as decreto_numero,
       count(*) as n_resoluciones,
       group_concat(numero, ', ') as numeros,
       max(case when rn_last = 1 then resumen end) as resumen,
       max(case when rn_last = 1 then numero end) as numero_ultimo,
       max(case when rn_last = 1 then resolucion_id end) as resolucion_id_ultimo,
       max(case when rn_last = 1 then source_url end) as source_url,
       max(persona_fisica) as posible_persona_fisica, max(actor_rut) as actor_rut,
       max(case when rn_last = 1 then numero end) as numero,
       max(case when rn_last = 1 then subtipo end) as tributo,     -- concepto, under the name of v_exoneraciones
       max(case when rn_last = 1 then 'Res. ' || numero || ' del ' || strftime('%d/%m/%Y', fecha) || ' (' || source_url || ')' end) as cita
from x
group by caso_clave;

-- Awards and their extensions, one row per resolution. monto is that of the whole act. When it names several suppliers with an
-- amount for each (n_adjudicatarios, else null) empresa / actor_* is the first one: the part of each is in v_actor_actos.monto
-- (grupo = 'compras', one row per supplier), the view for the awards of one company.
create view if not exists v_adjudicaciones as
select r.numero, r.fecha, cast(substr(r.fecha, 1, 4) as integer) as anio, a.organo_emisor, a.subtipo as procedimiento,
       a.resultado, a.beneficiario_nombre as empresa,
       coalesce(a.beneficiario_rut, case when ac.posible_persona_fisica = 0 then ac.rut end) as rut, a.beneficiario_entity_id,
       a.licitacion, a.monto, a.moneda, a.resolucion_origen, a.caso_clave, a.confianza, r.resumen,
       a.resolucion_id, r.source_url, r.tema_norm, r.departamento_norm,
       case when be.tipo = 'persona' then 1 else coalesce(be.posible_persona_fisica, 0) end as posible_persona_fisica,
       ac.actor_id, ac.nombre as actor_nombre, ac.tipo as actor_tipo, ac.nombre_ranking as actor_ranking,
       case when ac.posible_persona_fisica = 0 then ac.rut end as actor_rut,
       (select m.numero from resoluciones m where m.id = a.modifica_id) as modifica_a,
       (select nullif(count(p.monto), 0) from acto_partes p where p.resolucion_id = a.resolucion_id) as n_adjudicatarios,
       case when ac.posible_persona_fisica = 1 and ac.tipo <> 'persona_fisica' then 'unipersonal' else ac.tipo end as actor_clase, ac.sigla as actor_sigla,
       'Res. ' || r.numero || ' del ' || strftime('%d/%m/%Y', r.fecha) || ' (' || r.source_url || ')' as cita
from actos a join resoluciones r on r.id = a.resolucion_id
left join entities be on be.id = a.beneficiario_entity_id
left join acto_partes ap on ap.resolucion_id = a.resolucion_id and ap.principal = 1
left join actor_entities ae on ae.entity_id = ap.entity_id
left join actores ac on ac.actor_id = ae.actor_id
where a.tipo_acto = 'adjudicacion' and a.duplicado_de is null;

-- APPEALS proper, one row per resolution that decides one: tipo_recurso = reposicion | apelacion | revocacion |
-- jerarquico | anulacion, or null when the summary only says "recurso". A reposición with apelación en subsidio is one
-- row, typed reposicion. Not here: administrative petitions (v_peticiones) and the lifting of the stay that an appeal
-- against a tender carries (actos.subtipo = 'efecto_suspensivo': a procedural step, nothing is decided on the appeal).
-- decision groups resultado: rechazado (no_hace_lugar, no_accede, deniega) | acogido (hace_lugar, accede) |
-- acogido_parcial (parcial) | otro (the act revokes or amends an earlier decision on an appeal, or the summary does
-- not state the outcome). "Appeals rejected" = decision = 'rechazado'.
create view if not exists v_recursos as
select r.numero, r.fecha, cast(substr(r.fecha, 1, 4) as integer) as anio, a.subtipo as tipo_recurso, a.resultado,
       a.beneficiario_nombre as recurrente, a.resolucion_origen as resolucion_impugnada,
       case when a.resolucion_origen like '%/%/%'
            then substr(a.resolucion_origen, instr(a.resolucion_origen, '/') + 4)
            when a.resolucion_origen is not null then 'INTENDENTE' end as organo_impugnado,
       a.caso_clave, a.confianza, r.resumen,
       case when a.resultado in ('no_hace_lugar', 'no_accede', 'deniega') then 'rechazado'
            when a.resultado in ('hace_lugar', 'accede') then 'acogido'
            when a.resultado = 'parcial' then 'acogido_parcial'
            else 'otro' end as decision,
       a.resolucion_id, r.source_url, r.tema_norm, r.departamento_norm,
       case when be.tipo = 'persona' then 1 else coalesce(be.posible_persona_fisica, 0) end as posible_persona_fisica,
       'Res. ' || r.numero || ' del ' || strftime('%d/%m/%Y', r.fecha) || ' (' || r.source_url || ')' as cita
from actos a join resoluciones r on r.id = a.resolucion_id
left join entities be on be.id = a.beneficiario_entity_id
where a.tipo_acto = 'recurso' and (a.subtipo is null or a.subtipo not in ('peticion', 'efecto_suspensivo'))
  and a.duplicado_de is null;

-- Administrative petitions (peticiones administrativas, art. 318 of the Constitution), one row per resolution.
-- They ask for a decision; they do not challenge one, so they are not appeals. Same columns as v_recursos.
create view if not exists v_peticiones as
select r.numero, r.fecha, cast(substr(r.fecha, 1, 4) as integer) as anio, a.subtipo as tipo_recurso, a.resultado,
       a.beneficiario_nombre as recurrente, a.resolucion_origen as resolucion_impugnada,
       case when a.resolucion_origen like '%/%/%'
            then substr(a.resolucion_origen, instr(a.resolucion_origen, '/') + 4)
            when a.resolucion_origen is not null then 'INTENDENTE' end as organo_impugnado,
       a.caso_clave, a.confianza, r.resumen,
       case when a.resultado in ('no_hace_lugar', 'no_accede', 'deniega') then 'rechazado'
            when a.resultado in ('hace_lugar', 'accede') then 'acogido'
            when a.resultado = 'parcial' then 'acogido_parcial'
            else 'otro' end as decision,
       a.resolucion_id, r.source_url, r.tema_norm, r.departamento_norm,
       case when be.tipo = 'persona' then 1 else coalesce(be.posible_persona_fisica, 0) end as posible_persona_fisica,
       'Res. ' || r.numero || ' del ' || strftime('%d/%m/%Y', r.fecha) || ' (' || r.source_url || ')' as cita
from actos a join resoluciones r on r.id = a.resolucion_id
left join entities be on be.id = a.beneficiario_entity_id
where a.tipo_acto = 'recurso' and a.subtipo = 'peticion' and a.duplicado_de is null;

-- Administrative fines (not traffic), one row per resolution. n_multas = how many fines the act applies, monto_ur their
-- sum. reaplica = 1: the act annuls or amends a fine and applies one, often the same one moved from a vehicle to its owner.
-- It keeps the resultado of the annulment, so resultado = 'sanciona' leaves it out.
create view if not exists v_multas as
select r.numero, r.fecha, cast(substr(r.fecha, 1, 4) as integer) as anio, a.organo_emisor, a.etapa, a.resultado,
       a.subtipo as motivo, a.beneficiario_nombre as infractor,
       coalesce(a.beneficiario_rut, case when ac.posible_persona_fisica = 0 then ac.rut end) as rut,
       a.monto as monto_ur, a.moneda, a.decreto_numero, a.caso_clave, r.resumen,
       a.resolucion_id, r.source_url, r.tema_norm, r.departamento_norm,
       case when be.tipo = 'persona' then 1 else coalesce(be.posible_persona_fisica, 0) end as posible_persona_fisica,
       ac.actor_id, ac.nombre as actor_nombre, ac.tipo as actor_tipo, ac.nombre_ranking as actor_ranking,
       case when ac.posible_persona_fisica = 0 then ac.rut end as actor_rut,
       a.n_multas, a.reaplica, 'sanciones' as grupo,     -- as in v_actor_actos
       case when ac.posible_persona_fisica = 1 and ac.tipo <> 'persona_fisica' then 'unipersonal' else ac.tipo end as actor_clase,
       'Res. ' || r.numero || ' del ' || strftime('%d/%m/%Y', r.fecha) || ' (' || r.source_url || ')' as cita
from actos a join resoluciones r on r.id = a.resolucion_id
left join entities be on be.id = a.beneficiario_entity_id
left join acto_partes ap on ap.resolucion_id = a.resolucion_id and ap.principal = 1
left join actor_entities ae on ae.entity_id = ap.entity_id
left join actores ac on ac.actor_id = ae.actor_id
where a.tipo_acto = 'multa' and a.duplicado_de is null;

-- Access-to-information requests, one row per request (expediente).
create view if not exists v_acceso_informacion as
with x as (
  select a.caso_clave, a.resultado, a.resolucion_id, r.numero, r.fecha, r.expediente, r.source_url, r.resumen, a.tema_pedido,
         row_number() over (partition by a.caso_clave order by r.fecha desc, r.id desc) as rn_last
  from actos a join resoluciones r on r.id = a.resolucion_id
  where a.tipo_acto = 'acceso_informacion' and a.duplicado_de is null
)
select caso_clave, cast(substr(max(fecha), 1, 4) as integer) as anio, max(fecha) as fecha,
       max(case when rn_last = 1 then resultado end) as resultado,
       max(case when resultado = 'prorroga' then 1 else 0 end) as tuvo_prorroga,
       count(*) as n_resoluciones, group_concat(numero, ', ') as numeros,
       max(case when rn_last = 1 then numero end) as numero_ultimo,
       max(case when rn_last = 1 then resolucion_id end) as resolucion_id_ultimo,
       max(case when rn_last = 1 then source_url end) as source_url,
       max(case when rn_last = 1 then expediente end) as expediente,
       max(case when rn_last = 1 then numero end) as numero, max(case when rn_last = 1 then resumen end) as resumen,
       max(case when rn_last = 1 then 'Res. ' || numero || ' del ' || strftime('%d/%m/%Y', fecha) || ' (' || source_url || ')' end) as cita,
       -- what is asked for, by keywords of the request (the summary has only the file number): of the latest act that names a subject
       substr(min(case when tema_pedido is not null
                       then (tema_pedido in ('otros', 'un_expediente_o_resolucion')) || printf('%04d', rn_last) || tema_pedido end), 6) as tema_pedido
from x
group by caso_clave;

-- What the access-to-information requests are about: one row per tema_pedido, most requests first. Each request has one.
create view if not exists v_acceso_informacion_temas as
select row_number() over (order by count(*) desc, coalesce(tema_pedido, 'otros')) as puesto, coalesce(tema_pedido, 'otros') as tema_pedido, count(*) as n_pedidos,
       sum(resultado = 'accede') as n_concedidos, sum(resultado = 'parcial') as n_parciales, sum(resultado = 'no_accede') as n_negados,
       sum(count(*)) over () as pedidos_en_total, substr(max(fecha || cita), 11) as cita
from v_acceso_informacion group by coalesce(tema_pedido, 'otros');

-- ACTORS. One row per (actor, act): everything the Intendencia decided about a company, body, organization or person,
-- whatever the spelling of its name. rol = the capacity (adjudicatario, beneficiario, sancionado, exonerado, contraparte,
-- cesionario, recurrente, parte, titular, interesado), principal = 1 when the actor is the party of the act.
-- grupo: compras (adjudicacion: awards, direct purchases, extensions) | pagos (pago, incl. subtipo convalidacion) |
-- gasto_observado (reiteracion_gasto) | sanciones (multa, clausura) | exoneraciones | convenios | permisos (transport and
-- commercial permits, public space, viabilidad de uso, building exceptions) | recursos (appeals and petitions it filed) |
-- judicial | otros. monto is in `moneda` (UYU, USD, EUR, UR, UI): never add different currencies.
-- actor_rut_fuente: texto (a resolution prints the RUT) | registro (taken from the national supplier register by the
-- name). actor_rut_estado and actor_rut_nombre: status and official name of the RUT in that register.
-- actor_rut is null for every possible natural person, here and in every view that has it: use actor_id.
-- licitacion: the tender of the act, as in v_actos. monto: of the act, or of this supplier when an award has several.
-- NOT here: personnel acts about employees (v_actor_actos_personal) and traffic fines by plate (never linked to actors).
create view if not exists v_actor_actos as
select ac.actor_id, ac.nombre as actor_nombre, ac.tipo as actor_tipo,
       case when ac.posible_persona_fisica = 0 then ac.rut end as actor_rut,
       ac.posible_persona_fisica, ac.nombre_ranking as actor_ranking,
       ap.rol, ap.principal,
       case when a.tipo_acto = 'adjudicacion' then 'compras'
            when a.tipo_acto = 'pago' then 'pagos'
            when a.tipo_acto = 'reiteracion_gasto' then 'gasto_observado'
            when a.tipo_acto in ('multa', 'clausura') then 'sanciones'
            when a.tipo_acto = 'exoneracion' then 'exoneraciones'
            when a.tipo_acto = 'convenio' then 'convenios'
            when a.tipo_acto in ('permiso_transporte', 'permiso_comercial', 'espacio_publico', 'viabilidad_uso',
                                 'excepcion_urbanistica', 'urbanismo_otros') then 'permisos'
            when a.tipo_acto = 'recurso' then 'recursos'
            when a.tipo_acto = 'accion_judicial' then 'judicial'
            else 'otros' end as grupo,
       a.tipo_acto, a.subtipo, a.resultado, a.etapa, coalesce(ap.monto, a.monto) as monto, coalesce(ap.moneda, a.moneda) as moneda,
       r.fecha, cast(substr(r.fecha, 1, 4) as integer) as anio, r.numero, r.resumen, a.caso_clave, ap.fuente,
       a.resolucion_id, r.source_url, r.tema_norm, r.departamento_norm,
       case when ac.posible_persona_fisica = 0 then ac.rut_fuente end as actor_rut_fuente,
       ac.rut_estado as actor_rut_estado, ac.rut_nombre as actor_rut_nombre, a.licitacion,
       (select m.numero from resoluciones m where m.id = a.modifica_id) as modifica_a, a.motivo, a.n_multas,
       case when ac.posible_persona_fisica = 1 and ac.tipo <> 'persona_fisica' then 'unipersonal' else ac.tipo end as actor_clase, ac.sigla as actor_sigla,
       case when coalesce(ap.moneda, a.moneda) = 'UR' then coalesce(ap.monto, a.monto) end as monto_ur,
       'Res. ' || r.numero || ' del ' || strftime('%d/%m/%Y', r.fecha) || ' (' || r.source_url || ')' as cita, a.conjunta,
       ap.monto is not null as monto_de_parte      -- 1 = monto is the part of this company, 0 = the amount of the whole act
from acto_partes ap
join actor_entities ae on ae.entity_id = ap.entity_id
join actores ac on ac.actor_id = ae.actor_id
join actos a on a.resolucion_id = ap.resolucion_id
join resoluciones r on r.id = a.resolucion_id
where a.tipo_acto not in ('designacion', 'asignacion_tareas', 'contratacion', 'compensacion', 'horas_extras',
                          'extension_horaria', 'licencia', 'traslado', 'renuncia_baja', 'personal_otros', 'sumario',
                          'llamado_concurso')
  and a.duplicado_de is null;

-- Personnel acts about a person (designations, tasks, hiring, pay supplements, overtime, leave, transfers, resignations,
-- disciplinary files). SENSITIVE: kept out of v_actor_actos and of every summary. Use it only when the user asks about the
-- personnel acts of one named person, or for aggregates without names. Same columns as v_actor_actos, grupo = 'personal'.
create view if not exists v_actor_actos_personal as
select ac.actor_id, ac.nombre as actor_nombre, ac.tipo as actor_tipo,
       case when ac.posible_persona_fisica = 0 then ac.rut end as actor_rut,
       ac.posible_persona_fisica, ac.nombre_ranking as actor_ranking,
       ap.rol, ap.principal, 'personal' as grupo,
       a.tipo_acto, a.subtipo, a.resultado, a.etapa, a.monto, a.moneda,
       r.fecha, cast(substr(r.fecha, 1, 4) as integer) as anio, r.numero, r.resumen, a.caso_clave, ap.fuente,
       a.resolucion_id, r.source_url, r.tema_norm, r.departamento_norm,
       case when ac.posible_persona_fisica = 0 then ac.rut_fuente end as actor_rut_fuente,
       ac.rut_estado as actor_rut_estado, ac.rut_nombre as actor_rut_nombre, a.licitacion,
       'Res. ' || r.numero || ' del ' || strftime('%d/%m/%Y', r.fecha) || ' (' || r.source_url || ')' as cita
from acto_partes ap
join actor_entities ae on ae.entity_id = ap.entity_id
join actores ac on ac.actor_id = ae.actor_id
join actos a on a.resolucion_id = ap.resolucion_id
join resoluciones r on r.id = a.resolucion_id
where a.tipo_acto in ('designacion', 'asignacion_tareas', 'contratacion', 'compensacion', 'horas_extras',
                      'extension_horaria', 'licencia', 'traslado', 'renuncia_baja', 'personal_otros', 'sumario',
                      'llamado_concurso')
  and a.duplicado_de is null;

-- Summary of an actor: one row per actor, grupo, rol and moneda. n_actos counts acts, n_con_monto those that state an
-- amount, total is their sum in `moneda` (moneda is null on the row of the acts without amount). Acts that amend or annul a
-- loaded award, payment or reiteration are left out (modifica_a): they state its money again. For the acts of one group
-- add n_actos over its rows. Rankings: group by actor_ranking (it folds every natural person into one line) and filter
-- one grupo and one moneda. Personnel acts are not included.
-- actor_rut is null for every natural person: grouping by actor_ranking folds them into one line, and a bare actor_rut on
-- that line would be the RUT of one of them. entity_resolutions still finds a given RUT.
-- n_sanciones_aplicadas / total_sanciones_aplicadas (grupo = 'sanciones', else null): only the acts that impose the
-- sanction. n_actos also counts the drafts sent to the Junta, which repeat the fine of their promulgation, and the acts that
-- annul or amend a fine.
create view if not exists v_actor_resumen as
select actor_id, actor_nombre, actor_tipo, case when posible_persona_fisica = 0 then actor_rut end as actor_rut,
       posible_persona_fisica, actor_ranking, grupo, rol, moneda,
       count(*) as n_actos, count(monto) as n_con_monto, round(sum(monto), 2) as total,
       min(fecha) as primera_fecha, max(fecha) as ultima_fecha,
       case when posible_persona_fisica = 0 then actor_rut_fuente end as actor_rut_fuente, actor_rut_estado, actor_rut_nombre,
       sum(case when grupo = 'sanciones' then resultado = 'sanciona' end) as n_sanciones_aplicadas,
       round(sum(case when grupo = 'sanciones' and resultado = 'sanciona' then monto end), 2) as total_sanciones_aplicadas,
       actor_clase, actor_sigla,
       -- the largest act of the row and its link. Not for a natural person
       max(monto) as mayor, case when posible_persona_fisica = 0 then substr(max(printf('%020.2f', coalesce(monto, 0)) || cita), 21) end as cita
from v_actor_actos
where modifica_a is null
group by actor_id, grupo, rol, moneda;

-- The same per year of the resolution.
create view if not exists v_actor_resumen_anual as
select actor_id, actor_nombre, actor_tipo, case when posible_persona_fisica = 0 then actor_rut end as actor_rut,
       posible_persona_fisica, actor_ranking, anio, grupo, rol, moneda,
       count(*) as n_actos, count(monto) as n_con_monto, round(sum(monto), 2) as total,
       min(fecha) as primera_fecha, max(fecha) as ultima_fecha,
       case when posible_persona_fisica = 0 then actor_rut_fuente end as actor_rut_fuente, actor_rut_estado, actor_rut_nombre,
       sum(case when grupo = 'sanciones' then resultado = 'sanciona' end) as n_sanciones_aplicadas,
       round(sum(case when grupo = 'sanciones' and resultado = 'sanciona' then monto end), 2) as total_sanciones_aplicadas,
       actor_clase, actor_sigla,
       -- the largest act of the row and its link. Not for a natural person
       max(monto) as mayor, case when posible_persona_fisica = 0 then substr(max(printf('%020.2f', coalesce(monto, 0)) || cita), 21) end as cita
from v_actor_actos
where modifica_a is null
group by actor_id, anio, grupo, rol, moneda;

-- Who the observed expenses were for, ranked. The one source of every such ranking (case 11, 11b): an expense of several companies is
-- split by company (n_conjuntas of the acts are of those: n_conjuntas_sin_reparto have the whole amount on the first company, because
-- the act states no parts), an act that amends another is out, and nobody is left out without a row that says so.
-- criterio = 'monto': one ranking per moneda, by total. criterio = 'actos': every act, with any currency or none, by n_actos. Filter one.
-- puesto = place inside actor_clase, of n_en_clase. puesto_proveedor = place among companies and organizations together (n_proveedores),
-- null for the others. Natural persons are never named: one line for persona_fisica and one for unipersonal, without place, with how
-- many they are (actores = n_proveedores_en_fila; the acts are n_actos). '(sin identificar)': acts whose party is not linked, no supplier. fila =
-- proveedor (the ranking) | organismo_publico | grupo (those lines of several or of nobody: never number them). orden = the order to list
-- them in: the suppliers by puesto_proveedor, then the public bodies, then the groups. cita = the largest act (the latest when criterio =
-- 'actos'), citas = the three first.
create view if not exists v_ranking_gasto_observado as
with a as (
  select actor_id as uno, case when posible_persona_fisica = 0 then actor_id end as actor_id, actor_clase,
         case when posible_persona_fisica = 0 then actor_nombre when actor_clase = 'unipersonal' then '(unipersonales)' else '(personas físicas)' end as actor_nombre,
         case when posible_persona_fisica = 0 then actor_sigla end as actor_sigla, actor_rut, monto, moneda, fecha, cita, conjunta,
         conjunta = 1 and not monto_de_parte as sin_reparto
  from v_actor_actos where tipo_acto = 'reiteracion_gasto' and modifica_a is null
  union all
  select null, null, 'sin_identificar', '(sin identificar)', null, null, monto, moneda, fecha, null, conjunta, conjunta = 1
  from v_actos v where tipo_acto = 'reiteracion_gasto' and modifica_a is null
    and not exists (select 1 from acto_partes p join actor_entities e on e.entity_id = p.entity_id where p.resolucion_id = v.resolucion_id)
), c as (
  select 'monto' as criterio, moneda as cual, a.* from a where monto is not null
  union all
  select 'actos', null, a.* from a
), n as (
  select c.*, row_number() over (partition by criterio, cual, actor_clase, actor_nombre, actor_id
                                 order by case when criterio = 'monto' then monto end desc, fecha desc, cita) as rn
  from c
), g as (
  select criterio, cual as moneda, actor_clase, actor_id, actor_nombre, max(actor_sigla) as actor_sigla, max(actor_rut) as actor_rut,
         nullif(count(distinct uno), 0) as actores, count(*) as n_actos, sum(coalesce(conjunta, 0)) as n_conjuntas, sum(coalesce(sin_reparto, 0)) as n_conjuntas_sin_reparto,
         case when criterio = 'monto' then round(sum(monto), 2) end as total, case when criterio = 'monto' then max(monto) end as mayor,
         case when actor_id is not null then max(case when rn = 1 then cita end) end as cita,
         case when actor_id is not null then max(case when rn = 1 then cita end) || coalesce(' | ' || max(case when rn = 2 then cita end), '')
              || coalesce(' | ' || max(case when rn = 3 then cita end), '') end as citas
  from n group by criterio, cual, actor_clase, actor_nombre, actor_id
)
select criterio, moneda,
       case when actor_id is not null and actor_clase in ('empresa', 'organizacion') then
            row_number() over (partition by criterio, moneda, actor_id is not null and actor_clase in ('empresa', 'organizacion')
                               order by coalesce(total, n_actos) desc, actor_nombre) end as puesto_proveedor,
       sum(actor_id is not null and actor_clase in ('empresa', 'organizacion')) over (partition by criterio, moneda) as n_proveedores,
       case when actor_id is not null then row_number() over (partition by criterio, moneda, actor_clase order by coalesce(total, n_actos) desc, actor_nombre) end as puesto,
       case when actor_id is not null then count(*) over (partition by criterio, moneda, actor_clase) end as n_en_clase,
       actor_clase, actor_nombre, actor_sigla, actor_rut, actores, n_actos, n_conjuntas, n_conjuntas_sin_reparto, total, mayor, cita, citas, actor_id,
       actores as n_proveedores_en_fila,
       case when actor_id is null then 'grupo' when actor_clase in ('empresa', 'organizacion') then 'proveedor' else 'organismo_publico' end as fila,
       row_number() over (partition by criterio, moneda order by actor_id is null, actor_clase not in ('empresa', 'organizacion'),
                          coalesce(total, n_actos) desc, actor_nombre) as orden
from g;

-- Who the acts of one kind are about, by class of party: one row per tipo_acto and parte (actor_clase, or 'sin_parte': the act names nobody that
-- could be linked, which is not 'nobody'). n_partes = different parties. n_efectivos, n_partes_efectivas: the same of the acts that grant or
-- impose (resultado autoriza | accede | sanciona): the prescriptions declared, the fines applied. Not the personnel acts.
create view if not exists v_partes_por_tipo as
with p as (
  select tipo_acto, coalesce(actor_clase, 'sin_parte') as parte, actor_id, resultado in ('autoriza', 'accede', 'sanciona') as efectivo
  from v_actos where tipo_acto not in ('designacion', 'asignacion_tareas', 'contratacion', 'compensacion', 'horas_extras', 'extension_horaria',
                                       'licencia', 'traslado', 'renuncia_baja', 'personal_otros', 'sumario', 'llamado_concurso')
)
select tipo_acto, parte, count(*) as n_actos, count(distinct actor_id) as n_partes, sum(efectivo) as n_efectivos,
       count(distinct case when efectivo then actor_id end) as n_partes_efectivas,
       sum(count(*)) over (partition by tipo_acto) as actos_en_total, sum(sum(efectivo)) over (partition by tipo_acto) as efectivos_en_total
from p group by tipo_acto, parte;

-- Debts declared prescribed, or not (tipo_acto = 'prescripcion'), by kind of debt as the summary names it, the one with most acts first
-- (puesto). An act can be about several, so the rows add up to more than the acts (actos_en_total, the same in every row).
create view if not exists v_prescripciones_deuda as
with p as (
  select resolucion_id, resumen, resultado, fecha || cita as fecha_cita from v_actos where tipo_acto = 'prescripcion'
), d as (
  select 'patente_rodados' as deuda, * from p where resumen like '%patente%' or resumen like '%rodados%'
  union all select 'multas', * from p where resumen like '%multa%'
  union all select 'tarifa_saneamiento', * from p where resumen like '%saneamiento%'
  union all select 'contribucion_inmobiliaria', * from p where resumen like '%inmobiliaria%'
  union all select 'tasa_general', * from p where resumen like '%tasa general%'
  union all select 'tasa_mercantil', * from p where resumen like '%mercantil%'
  union all select 'tributos_domiciliarios', * from p where resumen like '%domiciliario%'
  union all select 'otra_o_no_indicada', * from p where not coalesce(resumen like '%patente%' or resumen like '%rodados%' or resumen like '%multa%'
            or resumen like '%saneamiento%' or resumen like '%inmobiliaria%' or resumen like '%tasa general%' or resumen like '%mercantil%'
            or resumen like '%domiciliario%', 0)
)
select row_number() over (order by count(*) desc, deuda) as puesto, deuda, count(*) as n_actos, sum(resultado = 'autoriza') as n_declaradas,
       sum(resultado = 'no_hace_lugar') as n_rechazadas, (select count(*) from p) as actos_en_total, substr(max(fecha_cita), 11) as cita
from d group by deuda;

-- Traffic fines. IMPORTANT: the documents carry NO date, time or place of the offence. The only date
-- is the approval date of the resolution that made the fine firm, so every date column here is
-- named *_resolucion. Plates are never joined to person names or C.I. in these views.

-- Plate lookup: every fine row, filter with  where matricula = 'SBC1234'  (uppercase, no spaces).
create view if not exists v_multas_por_matricula as
select m.matricula, r.numero, r.fecha as fecha_resolucion, m.articulo, m.descripcion, m.categoria,
       m.banda_velocidad, m.monto_ur, m.descargos, m.forma, m.fila,
       case when r.numero like '%/%/%' then substr(r.numero, length(r.numero) - 3) end as organo_emisor,
       r.tema, m.resolucion_id, r.source_url, m.regimen,
       r.fecha,                                  -- the same as fecha_resolucion, under the name of the other views
       -- cinturon_casco joins several offences: casco | cinturon | menores (child seat) | reflectivos | otros. Null in other categories
       case when m.categoria = 'cinturon_casco' then case when m.descripcion like '%casco%' then 'casco' when m.descripcion like '%reflect%' then 'reflectivos'
            when m.descripcion like '%cintur%' then 'cinturon' when m.descripcion like '%menor%' or m.descripcion like '%ret. inf%' then 'menores' else 'otros' end end as subcategoria,
       'Res. ' || r.numero || ' del ' || strftime('%d/%m/%Y', r.fecha) || ' (' || r.source_url || ')' as cita
from multas_transito m join resoluciones r on r.id = m.resolucion_id
where (not exists (select 1 from actos where duplicado_de is not null and tipo_acto = 'multas_transito_lote')
       or m.resolucion_id not in (select resolucion_id from actos where duplicado_de is not null and tipo_acto = 'multas_transito_lote'));

-- Fines per year of the resolution and category, ranked inside each year. n_velocidad_sin_banda: speeding rows whose text
-- states no range (the old articles 1/103/2A to 2C, most rows up to February 2024), so bands cannot be compared with later years.
create view if not exists v_multas_ranking_anual as
select cast(substr(r.fecha, 1, 4) as integer) as anio_resolucion, m.categoria,
       count(*) as n_multas, count(distinct m.matricula) as n_matriculas,
       round(sum(m.monto_ur), 2) as total_ur,
       sum(case when m.monto_ur is null then 1 else 0 end) as n_sin_monto,
       rank() over (partition by substr(r.fecha, 1, 4) order by count(*) desc) as puesto,
       sum(case when m.categoria = 'exceso_velocidad' and m.banda_velocidad is null then 1 else 0 end) as n_velocidad_sin_banda,
       max(m.regimen) as regimen      -- each category is of one
from multas_transito m join resoluciones r on r.id = m.resolucion_id
where (not exists (select 1 from actos where duplicado_de is not null and tipo_acto = 'multas_transito_lote')
       or m.resolucion_id not in (select resolucion_id from actos where duplicado_de is not null and tipo_acto = 'multas_transito_lote'))
group by 1, 2;

-- Same per month of the resolution.
create view if not exists v_multas_ranking_mensual as
select substr(r.fecha, 1, 7) as mes_resolucion, m.categoria,
       count(*) as n_multas, count(distinct m.matricula) as n_matriculas,
       round(sum(m.monto_ur), 2) as total_ur,
       sum(case when m.monto_ur is null then 1 else 0 end) as n_sin_monto,
       rank() over (partition by substr(r.fecha, 1, 7) order by count(*) desc) as puesto,
       sum(case when m.categoria = 'exceso_velocidad' and m.banda_velocidad is null then 1 else 0 end) as n_velocidad_sin_banda,
       max(m.regimen) as regimen      -- each category is of one
from multas_transito m join resoluciones r on r.id = m.resolucion_id
where (not exists (select 1 from actos where duplicado_de is not null and tipo_acto = 'multas_transito_lote')
       or m.resolucion_id not in (select resolucion_id from actos where duplicado_de is not null and tipo_acto = 'multas_transito_lote'))
group by 1, 2;

-- Totals: one row overall ('TOTAL'), one per year and one per month of the resolution.
create view if not exists v_multas_totales as
select 'total' as nivel, 'TOTAL' as periodo_resolucion, count(*) as n_multas,
       count(distinct m.matricula) as n_matriculas, count(distinct m.resolucion_id) as n_resoluciones,
       round(sum(m.monto_ur), 2) as total_ur, sum(case when m.monto_ur is null then 1 else 0 end) as n_sin_monto,
       min(r.fecha) as primera_fecha_resolucion, max(r.fecha) as ultima_fecha_resolucion
from multas_transito m join resoluciones r on r.id = m.resolucion_id
where (not exists (select 1 from actos where duplicado_de is not null and tipo_acto = 'multas_transito_lote')
       or m.resolucion_id not in (select resolucion_id from actos where duplicado_de is not null and tipo_acto = 'multas_transito_lote'))
union all
select 'anio', substr(r.fecha, 1, 4), count(*), count(distinct m.matricula), count(distinct m.resolucion_id),
       round(sum(m.monto_ur), 2), sum(case when m.monto_ur is null then 1 else 0 end), min(r.fecha), max(r.fecha)
from multas_transito m join resoluciones r on r.id = m.resolucion_id
where (not exists (select 1 from actos where duplicado_de is not null and tipo_acto = 'multas_transito_lote')
       or m.resolucion_id not in (select resolucion_id from actos where duplicado_de is not null and tipo_acto = 'multas_transito_lote')) group by 2
union all
select 'mes', substr(r.fecha, 1, 7), count(*), count(distinct m.matricula), count(distinct m.resolucion_id),
       round(sum(m.monto_ur), 2), sum(case when m.monto_ur is null then 1 else 0 end), min(r.fecha), max(r.fecha)
from multas_transito m join resoluciones r on r.id = m.resolucion_id
where (not exists (select 1 from actos where duplicado_de is not null and tipo_acto = 'multas_transito_lote')
       or m.resolucion_id not in (select resolucion_id from actos where duplicado_de is not null and tipo_acto = 'multas_transito_lote')) group by 2;

-- By type of fine: category and article (all dates together; add your own date filter on multas_transito for a period).
create view if not exists v_multas_por_tipo as
select m.categoria, m.articulo, max(m.descripcion) as descripcion, m.banda_velocidad,
       count(*) as n_multas, count(distinct m.matricula) as n_matriculas,
       round(sum(m.monto_ur), 2) as total_ur, min(m.monto_ur) as ur_min, max(m.monto_ur) as ur_max,
       sum(count(*)) over (partition by m.categoria) as n_multas_categoria,
       min(r.fecha) as primera_fecha_resolucion, max(r.fecha) as ultima_fecha_resolucion,
       max(m.regimen) as regimen, sum(m.monto_ur is null) as n_sin_monto,
       case when m.categoria = 'cinturon_casco' then case when max(m.descripcion) like '%casco%' then 'casco' when max(m.descripcion) like '%reflect%' then 'reflectivos'
            when max(m.descripcion) like '%cintur%' then 'cinturon' when max(m.descripcion) like '%menor%' or max(m.descripcion) like '%ret. inf%' then 'menores' else 'otros' end end as subcategoria
from multas_transito m join resoluciones r on r.id = m.resolucion_id
where (not exists (select 1 from actos where duplicado_de is not null and tipo_acto = 'multas_transito_lote')
       or m.resolucion_id not in (select resolucion_id from actos where duplicado_de is not null and tipo_acto = 'multas_transito_lote'))
group by m.categoria, m.articulo, m.banda_velocidad;

-- Most-fined plates (order by n_multas desc or total_ur desc, puesto ranks by n_multas). Counted beforehand, see
-- multas_matriculas. 'SINMATRICULA' (rows printed SIN MATRICULA: no plate, not one vehicle) is left out.
create view if not exists v_multas_top_matriculas as
select matricula, n_multas, n_resoluciones, total_ur, n_sin_monto, primera_fecha as primera_fecha_resolucion,
       ultima_fecha as ultima_fecha_resolucion, categorias, puesto
from multas_matriculas
order by n_multas desc, matricula;

-- Bookkeeping of this tier (e.g. the hash of the view definitions last applied).
create table if not exists facts_meta (
  key   text primary key,
  value text
);
