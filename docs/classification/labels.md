# Label set: kind of act

29 labels plus `otros`. Defined in `pipeline/transforms/knn_classifier.py` (`LABELS`); the description column is also the text embedded for the zero-shot approach and shown to the LLM.

Rules for the annotator (human or LLM):

1. The label says what the act is about, not its stage. A *proyecto de decreto* or a *promulgación* that exonerates a tax is `exoneracion`; one that authorizes exceeding the height limit or an *implantación* is `excepcion_urbanistica`; one that applies a fine is `multa`. `proyecto_decreto` and `promulgacion` are residual. The stage belongs in another column (`actos.etapa`).
2. A resolution that corrects, extends or revokes an earlier one keeps the label of the earlier one's subject.
3. Reiterating an expense is always `reiteracion_gasto`, whatever the expense.
4. `licencia` only when the act grants the leave (with or without naming the stand-in); a stand-in named on its own is `asignacion_tareas`.
5. `designacion` is entry or continuation of employment (appointments, staff contracts, pasantías, presupuestaciones); members of juries, commissions and working groups are `comision_grupo`.
6. Nothing fits: `otros` (seen: cesión de créditos, tareas aliviadas, acumulación de cargos, bienes funerarios, cuidado de predios).

| label | description (IMM wording) | source temas mapped to it | `actos.tipo_acto` mapped to it |
|---|---|---|---|
| `excepcion_urbanistica` | Se autoriza desde el punto de vista urbanístico exceder la altura reglamentaria, apartamientos normativos, modificación cualificada o simple del Plan de Ordenamiento Territorial, mayor aprovechamiento, tolerancia, implantación urbana de un edificio. | - | excepcion_urbanistica |
| `viabilidad_uso` | Viabilidad de uso. Se autoriza con carácter temporal, precario y revocable la viabilidad de uso de un establecimiento en un padrón; se aprueba el estudio de impacto territorial de un establecimiento. | VIABILIDAD DE USO | viabilidad_uso |
| `permiso` | Permiso o autorización a un particular: uso de espacio público, puesto de feria, escaparate, quiosco, venta callejera, permiso de taxi, inicio anticipado de obras; otorgar, transferir, regularizar, dar de baja o declarar caduco el permiso. | AUTORIZACIONES, ESPACIO PUBLICO, FERIAS, JUEGOS PARQUES, PERMISOS DE TAXI, PERMISOS ESCAPARATES, PERMISOS QUIOSCOS, PERMISOS QUIOSCOS RODANTES, VENTA CALLEJERA | permiso, permiso_comercial, espacio_publico, permiso_transporte, urbanismo_otros |
| `territorio` | Proyecto de modificación de alineaciones, expropiación de un padrón, designar con un nombre una calle o espacio público, fraccionamiento. | ALINEACIONES | territorio, nomenclatura, expropiacion |
| `exoneracion` | Exoneración. Se exonera del pago de la contribución inmobiliaria, tributos, tasas, patente de rodados o del costo de uso de una sala. | EXONERACIONES | exoneracion |
| `deuda_prescripcion` | Se declara la prescripción de adeudos, remisión de deuda, convenio de pago, facilidades, refinanciación, plazos de pago de tributos. | PLAZOS CONTRIBUCION INMOBILIARIA, REFINANCIACION | deuda_prescripcion, prescripcion |
| `adjudicacion` | Adjudicación de una licitación pública o abreviada o compra directa a una empresa, ampliación de la licitación, se adjudica el pedido, se autoriza la compra. | ADJUDICACIONES, AMPLIACIONES | adjudicacion |
| `reiteracion_gasto` | Se reitera el gasto observado por el Tribunal de Cuentas a favor de un proveedor. | REITERACION DE GASTO, REITERACION DE GASTOS, REITERACIONES PAGO/GASTOS | reiteracion_gasto |
| `pago` | Se autoriza o convalida un pago, gasto, transferencia, partida, apoyo o ayuda económica a favor de una empresa, institución o persona. | APOYO ECONOMICO, AUTORIZACION DE PAGO, AUTORIZACIONES DE PAGO, AUTORIZACIONES DE PAGOS, AUTORIZACIONES PAGO/GASTOS, AYUDA ECONOMICA, AYUDA EONCOMICA PAGOS, PAGO, PAGOS | pago |
| `multa` | Se aplica una multa en unidades reajustables a una empresa o persona por una infracción: residuos, ruidos, obras, eventos, violación de clausura. | MULTAS | multa |
| `multas_transito_lote` | Aplicar a los propietarios de los vehículos cuya matrícula se detalla en la planilla las multas de tránsito o de patente. | MULTAS CGM, MULTAS PATENTES | multas_transito_lote |
| `clausura` | Se clausura un establecimiento comercial, o se levanta la clausura. | CLAUSURAS | clausura |
| `recurso` | Recurso de reposición o apelación, o petición administrativa: se hace lugar o no se hace lugar al recurso interpuesto contra una resolución. | NO HACER LUGAR, RECURSO DE REPOSICION, RECURSOS | recurso |
| `acceso_informacion` | Se accede o no se accede a la solicitud de acceso a la información pública. | ACCESO A LA INFORMACION | acceso_informacion |
| `accion_judicial` | Se encomienda promover acciones judiciales, una denuncia penal o ante el juzgado, obtener una orden de allanamiento. | ACCIONES JUDICIALES, DENUNCIA PENAL, ORDEN DE ALLANAMIENTO | accion_judicial |
| `designacion` | Se designa o se contrata a una persona como funcionario, se prorroga la contratación, pasantía de estudiantes, presupuestación, resultado de un concurso. | CONTRATACIONES, DESIGNACIONES, PASANTIAS, PRESUPUESTACIONES | designacion, contratacion |
| `asignacion_tareas` | Se asignan tareas y responsabilidades de un puesto, interinato, designación interina, encargatura o subrogación de una dirección. | ASIGNACION DE TAREAS, ENCARGATURA | asignacion_tareas |
| `retribucion` | Compensación especial o adicional a un funcionario, horas extras, extensión horaria, viático, descanso compensatorio. | COMPENSACIONES ADICIONALES, DESCANSOS COMPENSATORIOS, EXTENSIONES HORARIAS, HORAS EXTRAS, HORAS EXTRAS 175 6, PARTIDAS ESPECIALES, VIATICOS | retribucion, horas_extras, compensacion, extension_horaria |
| `licencia` | Licencia anual, médica o extraordinaria de un funcionario, misión de servicio, licencia de un director y designación de su subrogante. | INTERINATO POR LICENCIA, LICENCIA, LICENCIA ANUAL REGLAMENTARIA, LICENCIA CON GOCE DE SUELDO, LICENCIA EXTRAORDINARIA, LICENCIA INTERINATO, LICENCIAS, LICENCIAS EXTRAORDINARIAS, LICENCIAS INTERINATOS, MISION DE SERVICIO | licencia |
| `traslado` | Traslado de un funcionario a otra dependencia, pase en comisión. | PASES EN COMISION, TRASLADOS | traslado |
| `cese` | Se acepta la renuncia de un funcionario, baja por edad o fallecimiento, renuncia tácita, cese. | BAJAS, RENUNCIA TACITA POR D 47, RENUNCIAS | cese, renuncia_baja |
| `disciplina` | Sumario administrativo, investigación administrativa, sanción o suspensión sin goce de sueldo a un funcionario, destitución. | INVESTIGACIONES ADMINISTRATIVAS, PASE A UNIDAD DE INSTRUCCION ESPECIALIZADA, SANCIONES/SUSPENSIONES, SUMARIOS | disciplina, sumario |
| `convenio` | Se aprueba el texto de un convenio o contrato a suscribirse con una institución, comodato, arrendamiento, se acepta una donación. | CONTRATOS DE COMODATO, CONVENIO, CONVENIOS, CONVENIOS/CONTRATOS, DONACION | convenio |
| `declaracion_interes` | Se declara de interés de esta Intendencia un evento o actividad, auspicio. | DECLARAR DE INTERES | declaracion_interes |
| `concurso_llamado` | Llamado a concurso o convocatoria, se aprueban las bases, lista de prelación, se homologa el fallo del jurado, premios. | APROBAR BASES, HOMOLOGAR, LLAMADOS, TRIBUNALES DE CONCURSOS | concurso_llamado, llamado_concurso |
| `comision_grupo` | Se crea una comisión o grupo de trabajo, se designan sus integrantes, representantes o miembros de un jurado o tribunal. | COMISIONES/GRUPOS DE TRABAJO, GRUPO DE TRABAJO | comision_grupo |
| `reglamentacion` | Se aprueba una reglamentación, reglamento, protocolo o tarifas de alcance general. | REGLAMENTOS | reglamentacion |
| `proyecto_decreto` | Se remite a consideración de la Junta Departamental un proyecto de decreto (sin otro asunto más específico). | PROYECTOS DE DECRETO | proyecto_decreto |
| `promulgacion` | Se promulga un decreto sancionado por la Junta Departamental (sin otro asunto más específico). | PROMULGACIONES DE DECRETO | promulgacion |
| `otros` | Ninguna de las anteriores. | - | personal_otros, datos_personales |

Catch-all temas (no kind of act): CORRECCION ERROR FORMAL POR DELEGACION, DEJAR SIN EFECTO, FUNCIONARIOS, MODIFICACION DE RESOLUCION, RESUMEN, VARIOS.

Labels asked for most often when counting (`KEY_LABELS`): `excepcion_urbanistica`, `exoneracion`, `adjudicacion`, `reiteracion_gasto`, `recurso`, `designacion`, `multa`.
