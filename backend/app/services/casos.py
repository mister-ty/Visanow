"""Casos de visa: alta, asignación, citas, estados, checklist e historial
(RF-020 a RF-028, RN-04, RN-05, RN-06).

Un caso es el trámite de **una persona**. La familia compra junta y paga junto,
pero cada quien tiene su pasaporte, su DS-160 y su resultado (decisión D-02).

Las reglas que este servicio hace cumplir, y que hoy ningún Excel puede:

- Los estados no se saltan: solo se avanza por las transiciones definidas en la
  base. Saltárselas exige permiso de administradora y un motivo, y queda como
  excepción en el historial y en la auditoría (RF-023).
- Antes de mandar a alguien a la entrevista, el checklist obligatorio tiene que
  estar completo (RF-025, RN-05). Dejar pasar a alguien sin un soporte es la
  otra mitad de esa misma excepción autorizada.
- Un caso activo no puede quedar sin responsable ni sin próxima acción (RN-04).
- El resultado consular y el cierre del servicio son cosas distintas: una visa
  negada puede quedar perfectamente finalizada (RN-06).
- Cada cambio queda en el historial, que solo crece (RF-028, RN-08).
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import Date, Select, and_, cast, func, or_, select
from sqlalchemy.orm import Session, selectinload

from app.core.errores import Conflicto, Invalido, NoEncontrado
from app.models.esquema import (
    Casos,
    CasosChecklist,
    CasosColaboradores,
    CasosHistorial,
    ChecklistItems,
    Checklists,
    Citas,
    EstadosOperativos,
    Negocios,
    Solicitantes,
    TransicionesOperativas,
    Usuarios,
)
from app.services.auditoria import auditar

BOGOTA = ZoneInfo('America/Bogota')
ESTADO_INICIAL = 'registrado'
#: El umbral de «quieto» del producto. Vive aquí y en un solo lugar a propósito:
#: el tablero de indicadores tenía el suyo —quince días— y la lista de trámites
#: este, así que un trámite quieto hace una semana salía en rojo en la pantalla
#: de quien lo trabaja y no estaba contado en el «En riesgo» que mira la
#: administradora. Dos números que se contradicen hacen que no se crea ninguno.
DIAS_RIESGO_MEDIO, DIAS_RIESGO_ALTO = 3, 5
RESULTADOS = ('aprobada', 'negada', 'proceso_administrativo', 'cancelado', 'no_continuo')
#: Los tres orígenes de RF-021. «Híbrido» es el trámite mixto: nació a mano y
#: después se amarró al SaaS, así que parte de lo que dice lo escribió una
#: persona aquí y parte llega de allá.
FUENTES = ('manual', 'saas', 'hibrido')
NIVELES_RIESGO = ('ninguno', 'bajo', 'medio', 'alto')
#: Cómo se ordena el tablero. Las dos primeras son las preguntas de RF-022:
#: cuánto lleva el trámite sin moverse, y cuánto lleva abierto. La tercera es
#: con la que se arma el día —«¿qué toca hoy?»— y faltaba: el dato estaba
#: guardado en cada trámite y no se podía ordenar ni filtrar por él, así que
#: para saber qué vencía esta semana había que abrirlos de uno en uno.
ORDENES = ('quieto', 'antiguedad', 'proxima')

#: Los estados en los que la pelota la tiene VisaNow, no el cliente ni el
#: consulado. Es la pregunta «¿qué está en gestión ahora mismo?», que antes
#: obligaba a marcar los estados uno por uno y a acordarse de cuáles eran.
#:
#: Quedan fuera a propósito los de espera: «registrado», «esperando info» e
#: «info incompleta» esperan al cliente, y «cita confirmada» y «esperando
#: resultado» esperan al consulado. Mezclarlos es lo que hace que la lista de
#: pendientes no sirva para repartir el trabajo del día.
EN_GESTION = ('info_en_revision', 'formulario_elaborando', 'formulario_enviado',
              'pago_consular_pend', 'busqueda_cita', 'preparacion', 'checklist')

CAMPOS_CASO = ('pais_id', 'tipo_visa_id', 'modalidad_id', 'sede_id', 'responsable_id', 'negocio_id',
               'proxima_accion', 'proxima_accion_fecha', 'id_externo', 'fuente')


def _ahora() -> datetime:
    return datetime.now(timezone.utc)


def _hoy(ahora: datetime | None = None) -> date:
    """Qué día es hoy en Bogotá, no en el reloj del servidor.

    El contenedor corre con TZ=UTC (Dockerfile), así que `date.today()` devuelve
    el día UTC. Colombia está en UTC-5: desde las siete de la noche de Bogotá,
    para el servidor ya es mañana. La agencia atiende de noche, y una visa
    aprobada el jueves a las ocho quedaba registrada el viernes.

    No es un detalle de presentación: `resultado_fecha` es la fecha en que el
    consulado resolvió, y de ella salen los conteos por día y por mes.

    Recibe el instante para poder probarse: este equipo está en Bogotá, así que
    una prueba que compare contra `date.today()` pasaría sin comprobar nada.
    """
    return (ahora or _ahora()).astimezone(BOGOTA).date()


def _historial(db: Session, caso_id: int, campo: str, anterior, nuevo, actor_id: int | None,
               observacion: str | None = None) -> None:
    """El historial solo se inserta: nunca se actualiza ni se borra (RN-08)."""
    db.add(CasosHistorial(caso_id=caso_id, campo=campo,
                          valor_anterior=None if anterior is None else str(anterior),
                          valor_nuevo=None if nuevo is None else str(nuevo),
                          usuario_id=actor_id, observacion=observacion))


def obtener(db: Session, caso_id: int, *, actor: Usuarios | None = None) -> Casos:
    caso = db.get(Casos, caso_id, options=[selectinload(Casos.solicitante), selectinload(Casos.estado)])
    if caso is None:
        raise NoEncontrado('El trámite no existe.')
    if actor is not None and actor.alcance != 'todos' and not _puede_verlo(db, caso, actor):
        # Se responde lo mismo que si no existiera: decir «existe pero no es
        # suyo» ya revela que ese cliente es cliente de VisaNow.
        raise NoEncontrado('El trámite no existe.')
    return caso


def _puede_verlo(db: Session, caso: Casos, actor: Usuarios) -> bool:
    """Es el responsable, o lo pusieron a colaborar (RF-026, RNF-03)."""
    if caso.responsable_id == actor.id:
        return True
    return db.scalar(select(CasosColaboradores.caso_id).where(
        CasosColaboradores.caso_id == caso.id,
        CasosColaboradores.usuario_id == actor.id)) is not None


def _estado(db: Session, codigo: str) -> EstadosOperativos:
    estado = db.scalar(select(EstadosOperativos).where(EstadosOperativos.codigo == codigo))
    if estado is None:
        raise Invalido(f'El estado «{codigo}» no existe.')
    return estado


def dias_sin_movimiento(caso: Casos) -> int:
    return (_ahora() - caso.ultima_actividad_en).days


def antiguedad(caso: Casos) -> int:
    """Días que lleva abierto el trámite, contados desde que entró (RF-022).

    No es lo mismo que `dias_sin_movimiento`, y confundirlos fue el error de la
    primera versión del tablero: un trámite que entró hace cien días y se movió
    ayer no está quieto, pero lleva cien días sin resolverse. La primera
    pregunta es «¿se le olvidó a alguien?» y la segunda «¿nos estamos
    demorando?». Para responder la segunda hace falta esta.
    """
    return (_ahora() - caso.creado_en).days


def riesgo(caso: Casos) -> str:
    """RF-022. Un caso final no corre riesgo por quedarse quieto."""
    if caso.estado.es_final:
        return 'ninguno'
    dias = dias_sin_movimiento(caso)
    return 'alto' if dias >= DIAS_RIESGO_ALTO else 'medio' if dias >= DIAS_RIESGO_MEDIO else 'bajo'


def _filtro_riesgo(nivel: str, ahora: datetime):
    """La misma cuenta de `riesgo()`, pero en SQL, para poder filtrar por ella.

    El riesgo se calculaba y se devolvía fila por fila, y no se podía filtrar:
    para encontrar los trece trámites en rojo había que recorrer las doscientas
    filas a ojo. Los umbrales son los de arriba —no hay un número escrito aquí—
    porque el día que la operación decida que «quieto» son otros días, la
    columna y el filtro tienen que moverse juntos.

    El corte se calcula en Python y no con `interval` de SQL para que sea el
    mismo instante que usa `riesgo()` al pintar la fila.
    """
    corte_medio = ahora - timedelta(days=DIAS_RIESGO_MEDIO)
    corte_alto = ahora - timedelta(days=DIAS_RIESGO_ALTO)
    if nivel == 'ninguno':
        return EstadosOperativos.es_final.is_(True)
    abierto = EstadosOperativos.es_final.is_(False)
    if nivel == 'alto':
        return and_(abierto, Casos.ultima_actividad_en <= corte_alto)
    if nivel == 'medio':
        return and_(abierto, Casos.ultima_actividad_en <= corte_medio,
                    Casos.ultima_actividad_en > corte_alto)
    return and_(abierto, Casos.ultima_actividad_en > corte_medio)


def _dia_bogota(columna):
    """El día de Bogotá de una columna con zona, para compararla contra una fecha.

    El servidor corre en UTC y la agencia atiende de noche: un trámite abierto a
    las 8 p. m. del 9 queda guardado como el 10. Quien pregunta «qué entró el
    martes» pregunta por el martes de la oficina (RN-10).
    """
    return cast(func.timezone('America/Bogota', columna), Date)


# --------------------------------------------------------------------- alta

def _sumar_colaboradores(db: Session, actor: Usuarios, caso: Casos, usuarios: list[int]) -> None:
    """Los demás que van a trabajar el trámite, puestos desde el alta (RF-020, RF-026).

    RF-020 habla de «responsables» en plural y el responsable sigue siendo uno
    solo a propósito: RN-04 pide que todo trámite activo tenga responsable, y un
    trámite con tres dueños no tiene ninguno. El plural son los colaboradores. Lo
    que no tenía sentido era que la única forma de sumarlos fuera abrir el
    trámite primero y acordarse después, cuando el reparto del trabajo se decide
    justo al dar de alta.
    """
    for usuario_id in dict.fromkeys(usuarios):
        if usuario_id == caso.responsable_id:
            continue      # ya responde por el trámite: nombrarlo dos veces no suma a nadie
        quien = db.get(Usuarios, usuario_id)
        if quien is None or not quien.activo:
            raise Invalido('Esa persona no existe o está inactiva.', codigo='usuario_invalido')
        db.add(CasosColaboradores(caso_id=caso.id, usuario_id=usuario_id, agregado_por=actor.id))
        _historial(db, caso.id, 'colaborador', None, quien.nombre, actor.id,
                   'Entra a colaborar en el trámite.')


def _abrir(db: Session, actor: Usuarios, solicitante: Solicitantes, datos: dict) -> Casos:
    """Un trámite nuevo con su línea de historial, sin confirmar la transacción.

    Queda sin `commit` porque el alta de una familia abre varios de una vez y o
    entran todos o no entra ninguno.
    """
    fuente = datos.get('fuente') or ('saas' if datos.get('id_externo') else 'manual')
    caso = Casos(solicitante_id=solicitante.id, estado=_estado(db, ESTADO_INICIAL), fuente=fuente,
                 ultima_actividad_en=_ahora(),
                 **{k: v for k, v in datos.items() if k in CAMPOS_CASO and k != 'fuente'})
    db.add(caso)
    db.flush()
    _historial(db, caso.id, 'creado', None, ESTADO_INICIAL, actor.id,
               f'Trámite creado ({fuente}) para {solicitante.nombre}')
    _sumar_colaboradores(db, actor, caso, datos.get('colaboradores') or [])
    return caso


def crear(db: Session, actor: Usuarios, datos: dict, ip: str | None = None) -> Casos:
    solicitante = db.get(Solicitantes, datos.get('solicitante_id'))
    if solicitante is None:
        raise NoEncontrado('El solicitante no existe.')
    if not datos.get('pais_id'):
        raise Invalido('Falta el país del trámite.')

    caso = _abrir(db, actor, solicitante, datos)
    auditar(db, operacion='insert', entidad='casos', usuario_id=actor.id, entidad_id=caso.id,
            despues={'solicitante_id': solicitante.id, 'fuente': caso.fuente}, ip=ip)
    db.commit()
    return caso


def crear_varios(db: Session, actor: Usuarios, datos: dict,
                 ip: str | None = None) -> list[Casos]:
    """El alta de una familia en una sola pasada (RF-020).

    La venta se cierra para el grupo y el trámite se abre por persona —cada
    quien tiene su pasaporte, su DS-160 y su resultado (D-02)—, así que para una
    familia de cuatro había que pasar cuatro veces por el mismo formulario
    eligiendo cuatro veces el mismo país, la misma modalidad y la misma sede. La
    cuarta salía distinta de la primera, y esa es exactamente la clase de
    diferencia que nadie encuentra después. Aquí los campos se eligen una vez y
    valen para todos.
    """
    personas_ids = list(dict.fromkeys(datos.get('solicitantes') or []))
    if not personas_ids:
        raise Invalido('Diga quiénes viajan: el trámite se abre sobre la persona, '
                       'no sobre el cliente.', codigo='sin_solicitantes')
    if not datos.get('pais_id'):
        raise Invalido('Falta el país del trámite.')

    # Se buscan todas antes de abrir nada: media familia dada de alta es peor
    # que ninguna, porque nadie sabe cuáles quedaron y el segundo intento
    # duplica los que sí entraron.
    personas = []
    for solicitante_id in personas_ids:
        persona = db.get(Solicitantes, solicitante_id)
        if persona is None:
            raise NoEncontrado(f'La persona #{solicitante_id} no existe.')
        personas.append(persona)

    casos = [_abrir(db, actor, persona, datos) for persona in personas]
    auditar(db, operacion='insert', entidad='casos', usuario_id=actor.id, entidad_id=casos[0].id,
            despues={'solicitantes': [p.id for p in personas], 'casos': [c.id for c in casos],
                     'fuente': casos[0].fuente}, ip=ip)
    db.commit()
    return casos


def editar(db: Session, actor: Usuarios, caso_id: int, cambios: dict, *,
           motivo: str | None = None, ip: str | None = None) -> Casos:
    """Cambios de datos del caso (responsable, sede, tipo de visa, próxima acción).
    El estado no se cambia por aquí: tiene sus propias reglas.

    El motivo es opcional y queda en la misma línea del historial que el dato
    que cambió (RF-028). Hasta ahora el historial de un cambio de campo decía
    qué cambió, de qué a qué, cuándo y quién, pero no había dónde escribir el
    por qué: la pregunta que de verdad se hace tres meses después es «por qué
    le cambiaron el responsable a este trámite», y eso no se podía responder.
    En el cambio de estado el motivo ya existía; en el de campos, no.
    """
    caso = obtener(db, caso_id, actor=actor)
    for campo, valor in cambios.items():
        if campo not in CAMPOS_CASO:
            continue
        anterior = getattr(caso, campo)
        if anterior != valor:
            setattr(caso, campo, valor)
            _historial(db, caso.id, campo, anterior, valor, actor.id, motivo)
    caso.ultima_actividad_en = _ahora()
    auditar(db, operacion='update', entidad='casos', usuario_id=actor.id, entidad_id=caso.id,
            despues=cambios | ({'motivo': motivo} if motivo else {}), ip=ip)
    db.commit()
    return caso


# -------------------------------------------------------------- procedencia

def fuente_al_vincular(anterior: str | None) -> str:
    """Qué origen le queda a un trámite cuando se le amarra una solicitud del SaaS.

    RF-021 nombra tres: SaaS, manual e híbrido. El híbrido es justo este caso:
    alguien abrió el trámite a mano, lo cotizó y lo empezó a trabajar, y después
    apareció la solicitud en el SaaS y se amarraron. Llamarlo «saas» borra esa
    mitad de la historia, y es la mitad que explica por qué hay datos que el
    SaaS nunca va a traer y por qué el responsable no sale de ninguna
    importación. El que sí nació en el SaaS sigue siendo del SaaS.
    """
    return 'saas' if anterior == 'saas' else 'hibrido'


def anotar_fuente(db: Session, caso: Casos, anterior: str | None, actor: Usuarios,
                  observacion: str | None = None) -> None:
    """Deja el cambio de origen en el historial del trámite, no solo en auditoría.

    Auditoría la lee quien audita; el historial del trámite lo lee quien atiende
    al cliente (RF-028). Que un trámite pase de manual a híbrido cambia de dónde
    sale cada dato y por qué de un día para otro la etapa se movió sola, y eso
    tiene que poder leerse en la ficha y no en una tabla técnica.
    """
    _historial(db, caso.id, 'fuente', anterior, caso.fuente, actor.id, observacion)


def marcar_fuente(db: Session, actor: Usuarios, caso_id: int, *, fuente: str,
                  id_externo: str | None = None, ip: str | None = None) -> Casos:
    """RF-021: marca el trámite como SaaS, manual o híbrido, con su número de solicitud.

    Vive en el servicio y no en la ruta por dos razones. La primera es que decide
    quién puede tocar cuál trámite (RNF-03) y una comprobación que solo esté en
    la pantalla se la salta cualquiera que llame la API directo. La segunda es
    que el número de solicitud es único: si dos trámites lo tienen, la
    importación siguiente no sabe a cuál de los dos actualizar (RF-032).
    """
    if fuente not in FUENTES:
        raise Invalido(f'Origen inválido. Opciones: {", ".join(FUENTES)}.')
    caso = obtener(db, caso_id, actor=actor)

    numero = (caso.id_externo if id_externo is None else id_externo) or ''
    numero = numero.strip() or None
    if fuente in ('saas', 'hibrido') and not numero:
        raise Invalido('Un trámite del SaaS necesita su número de solicitud: es la llave '
                       'con la que la importación lo reconoce.', codigo='falta_numero')
    if numero and numero != caso.id_externo:
        otro = db.scalars(select(Casos).where(Casos.id_externo == numero,
                                              Casos.id != caso.id)).first()
        if otro is not None:
            raise Conflicto(f'El número de solicitud ya es del trámite #{otro.id}. '
                            f'Una solicitud del SaaS no puede ser de dos trámites.',
                            codigo='solicitud_ya_vinculada')

    antes_fuente, antes_numero = caso.fuente, caso.id_externo
    # Volverlo «manual» no le borra el número: el trámite sí pasó por el SaaS y
    # ese número es la única forma de volver a encontrarlo allá. RF-021 pide
    # conservar el identificador externo, no sincronizar con él.
    caso.fuente, caso.id_externo = fuente, numero
    if caso.id_externo != antes_numero:
        _historial(db, caso.id, 'id_externo', antes_numero, caso.id_externo, actor.id)
    if caso.fuente != antes_fuente:
        anotar_fuente(db, caso, antes_fuente, actor)
    caso.ultima_actividad_en = _ahora()
    auditar(db, operacion='update', entidad='casos', usuario_id=actor.id, entidad_id=caso.id,
            antes={'fuente': antes_fuente, 'id_externo': antes_numero},
            despues={'fuente': caso.fuente, 'id_externo': caso.id_externo}, ip=ip)
    db.commit()
    return caso


# ------------------------------------------------------------------ tablero

def alcance_de(actor: Usuarios | None):
    """La condición que limita lo que un usuario puede ver (RNF-03).

    El alcance vive en el usuario desde el principio, pero hasta ahora no lo
    leía ninguna consulta: quien tenía «solo casos asignados» veía todos los
    trámites con solo no enviar el filtro de responsable. El filtro de la
    pantalla es una comodidad del usuario; esto es un control de acceso, y por
    eso se aplica aquí, en el servicio, y no se puede desactivar desde la API.
    """
    if actor is None or actor.alcance == 'todos':
        return None
    # «propios» y «asignados» coinciden en un trámite: lo propio de alguien en
    # la operación es aquello de lo que es responsable, más aquello en lo que
    # lo pusieron a colaborar (RF-026). Sin esta segunda parte ser colaborador
    # no serviría de nada: se vería el nombre en la ficha y no se podría abrir.
    return or_(Casos.responsable_id == actor.id,
               Casos.id.in_(select(CasosColaboradores.caso_id)
                            .where(CasosColaboradores.usuario_id == actor.id)))


def listar(db: Session, *, actor: Usuarios | None = None, estado: str | None = None,
           responsable_id: int | None = None, solicitante_id: int | None = None,
           pais_id: int | None = None, servicio_id: int | None = None,
           fuente: str | None = None, riesgo_nivel: str | None = None,
           desde: date | None = None, hasta: date | None = None,
           antiguedad_min: int | None = None, sin_asignar: bool = False,
           sin_venta: bool = False, incluir_finalizados: bool = False,
           en_gestion: bool = False, vence_en_dias: int | None = None,
           texto: str | None = None, orden: str = 'quieto',
           pagina: int = 1, tamano: int = 50) -> tuple[int, list[Casos]]:
    """El tablero operativo por las siete dimensiones de RF-022.

    Estado, responsable, país, servicio, fecha de entrada, antigüedad y riesgo.
    Las tres últimas no existían: la fecha de entrada no se podía ni filtrar ni
    ver, la antigüedad se confundía con el tiempo sin movimiento, y el riesgo se
    calculaba solo para pintarlo.
    """
    if riesgo_nivel is not None and riesgo_nivel not in NIVELES_RIESGO:
        raise Invalido(f'Riesgo inválido. Opciones: {", ".join(NIVELES_RIESGO)}.')
    if orden not in ORDENES:
        raise Invalido(f'Orden inválido. Opciones: {", ".join(ORDENES)}.')
    ahora = _ahora()

    consulta: Select = (select(Casos)
                        .join(EstadosOperativos, EstadosOperativos.id == Casos.estado_id)
                        .join(Solicitantes, Solicitantes.id == Casos.solicitante_id)
                        # El servicio vendido es una de las siete dimensiones y vive
                        # en la venta. El join va por fuera: un trámite sin venta es
                        # un trámite real —la operación y el dinero viven hoy en
                        # archivos distintos— y con un join por dentro desaparecían
                        # de la lista sin que nadie lo hubiera pedido.
                        .outerjoin(Negocios, Negocios.id == Casos.negocio_id)
                        .options(selectinload(Casos.solicitante), selectinload(Casos.estado),
                                 selectinload(Casos.responsable), selectinload(Casos.pais),
                                 selectinload(Casos.negocio).selectinload(Negocios.servicio)))
    limite = alcance_de(actor)
    if limite is not None:
        consulta = consulta.where(limite)
    if not incluir_finalizados:
        consulta = consulta.where(EstadosOperativos.es_final.is_(False))
    if estado:
        consulta = consulta.where(EstadosOperativos.codigo == estado)
    if responsable_id:
        consulta = consulta.where(Casos.responsable_id == responsable_id)
    # El historial de trámites de UNA persona (RF-004). Va después del alcance y
    # no en su lugar: el trámite es de la persona, pero quién puede verlo sigue
    # dependiendo de quién pregunta. Pedirlo por id no asciende a nadie.
    if solicitante_id:
        consulta = consulta.where(Casos.solicitante_id == solicitante_id)
    if sin_asignar:
        consulta = consulta.where(Casos.responsable_id.is_(None))
    if sin_venta:
        consulta = consulta.where(Casos.negocio_id.is_(None))
    if pais_id:
        consulta = consulta.where(Casos.pais_id == pais_id)
    if servicio_id:
        consulta = consulta.where(Negocios.servicio_id == servicio_id)
    if fuente:
        consulta = consulta.where(Casos.fuente == fuente)
    if riesgo_nivel:
        consulta = consulta.where(_filtro_riesgo(riesgo_nivel, ahora))
    # Fecha de entrada: el día de Bogotá en que se abrió el trámite.
    if desde:
        consulta = consulta.where(_dia_bogota(Casos.creado_en) >= desde)
    if hasta:
        consulta = consulta.where(_dia_bogota(Casos.creado_en) <= hasta)
    if antiguedad_min:
        consulta = consulta.where(Casos.creado_en <= ahora - timedelta(days=antiguedad_min))
    if en_gestion:
        consulta = consulta.where(EstadosOperativos.codigo.in_(EN_GESTION))
    if vence_en_dias is not None:
        # «¿Qué toca esta semana?». Un trámite sin fecha de próxima acción no
        # vence nunca, así que queda fuera: meterlo aquí haría que la lista de
        # lo urgente trajera justo lo que nadie programó.
        consulta = consulta.where(
            Casos.proxima_accion_fecha.isnot(None),
            Casos.proxima_accion_fecha <= _hoy(ahora) + timedelta(days=vence_en_dias))
    if texto := (texto or '').strip():
        consulta = consulta.where(or_(
            Solicitantes.nombre_busqueda.like(func.lower(func.sin_tildes(f'%{texto}%'))),
            Casos.id_externo == texto))

    total = db.scalar(select(func.count()).select_from(consulta.subquery()))
    pagina, tamano = max(1, pagina), min(max(1, tamano), 200)
    # Los dos órdenes del requisito: el más quieto primero, o el que lleva más
    # tiempo abierto primero. El id desempata para que dos páginas seguidas no
    # puedan repetir ni saltarse una fila.
    if orden == 'proxima':
        # Lo que vence antes, primero. Y los que no tienen fecha, al final: un
        # trámite sin próxima acción programada no es urgente, es que nadie le
        # puso fecha, y ponerlo arriba taparía justo lo que sí vence hoy.
        por = Casos.proxima_accion_fecha.asc().nullslast()
    else:
        por = Casos.creado_en if orden == 'antiguedad' else Casos.ultima_actividad_en
    filas = db.scalars(consulta.order_by(por, Casos.id)
                       .offset((pagina - 1) * tamano).limit(tamano)).unique().all()
    return total, list(filas)


def resumen_por_estado(db: Session) -> list[tuple[str, str, int]]:
    """Para las columnas del tablero: cuántos casos activos hay en cada estado."""
    filas = db.execute(
        select(EstadosOperativos.codigo, EstadosOperativos.nombre, func.count(Casos.id))
        .join(Casos, Casos.estado_id == EstadosOperativos.id, isouter=True)
        .where(EstadosOperativos.activo.is_(True), EstadosOperativos.es_final.is_(False))
        .group_by(EstadosOperativos.codigo, EstadosOperativos.nombre, EstadosOperativos.orden)
        .order_by(EstadosOperativos.orden)).all()
    return [(c, n, t) for c, n, t in filas]


# ------------------------------------------------------- máquina de estados

def destinos_posibles(db: Session, caso: Casos) -> list[EstadosOperativos]:
    return list(db.scalars(
        select(EstadosOperativos)
        .join(TransicionesOperativas, TransicionesOperativas.estado_destino_id == EstadosOperativos.id)
        .where(TransicionesOperativas.estado_origen_id == caso.estado_id,
               EstadosOperativos.activo.is_(True))
        .order_by(EstadosOperativos.orden)))


def _validar_campos(db: Session, caso: Casos, exigidos: list[str]) -> None:
    faltan = []
    for campo in exigidos:
        if campo == 'cita_fecha':
            # No es una columna: significa que tiene que haber una cita agendada
            hay = db.scalar(select(func.count()).select_from(Citas)
                            .where(Citas.caso_id == caso.id, Citas.estado != 'cancelada'))
            if not hay:
                faltan.append('una cita agendada')
        elif not getattr(caso, campo, None):
            faltan.append(campo.replace('_id', '').replace('_', ' '))
    if faltan:
        raise Invalido('Para avanzar falta registrar: ' + ', '.join(faltan), codigo='faltan_campos')


def _validar_checklist(db: Session, caso: Casos) -> None:
    pendientes = [i.nombre for i, fila in checklist_de(db, caso)
                  if i.obligatorio and not (fila and fila.cumplido)]
    if pendientes:
        raise Invalido('El checklist obligatorio está incompleto: ' + ', '.join(pendientes),
                       codigo='checklist_incompleto')


def cambiar_estado(db: Session, actor: Usuarios, caso_id: int, *, codigo_destino: str,
                   motivo: str | None = None, cambios: dict | None = None, forzar: bool = False,
                   ip: str | None = None) -> Casos:
    caso = obtener(db, caso_id, actor=actor)
    origen, destino = caso.estado, _estado(db, codigo_destino)
    if origen.id == destino.id:
        raise Invalido('El trámite ya está en ese estado.')

    # Los datos que llegan con el cambio se aplican antes de validar: así se puede
    # registrar el resultado y pasar a «con resultado» en un solo paso.
    #
    # Una `resultado_fecha` vacía NO borra la que ya está guardada. La pantalla
    # manda siempre `resultado_fecha: datos.resultado_fecha || null`, así que
    # mover de estado un trámite que ya tenía fecha —sin intención de tocarla—
    # llegaba acá como «ponla en null»: una visa aprobada el 15 de marzo perdía
    # su fecha y el autollenado de más abajo le ponía la de hoy. Encima el
    # historial quedaba diciendo «2026-03-15 → None», que no era ni lo que había
    # antes ni lo que quedó guardado, y eso es justo lo que RF-028 promete que no
    # pasa. Por esta vía no existe «borrar la fecha» a propósito: el campo vacío
    # siempre significa «no la estoy tocando».
    for campo, valor in (cambios or {}).items():
        if campo == 'resultado_fecha' and valor is None:
            continue
        if campo in CAMPOS_CASO or campo in ('resultado', 'resultado_fecha', 'resultado_nota'):
            anterior = getattr(caso, campo)
            if anterior != valor:
                setattr(caso, campo, valor)
                _historial(db, caso.id, campo, anterior, valor, actor.id)

    # La excepción (RF-023) es la llave que abre TODO el control de esta
    # función: el orden de los estados, los campos que exige la transición y el
    # checklist obligatorio. Antes solo abría el orden, así que la
    # administradora podía mandar un trámite a un estado que no seguía, pero no
    # podía dejar pasar a «esperando resultado» a quien le faltaba un soporte
    # —que es el caso real: el cliente llega con la carta laboral el mismo día
    # de la entrevista y alguien tiene que decidir—. El permiso casos.excepcion
    # existe justamente para eso (ver app/seed.py, PERMISOS_EXTRA).
    #
    # Lo que la excepción NO abre son las reglas del negocio que no dependen de
    # la transición: RN-04 (responsable y próxima acción) y RN-06 (decir en qué
    # quedó antes de cerrar) se siguen exigiendo más abajo. Saltarse el proceso
    # no es quedarse sin dueño ni cerrar un trámite sin saber qué pasó.
    transicion = db.get(TransicionesOperativas, (origen.id, destino.id))
    if forzar:
        if not motivo:
            raise Invalido('Saltarse el orden de los estados exige un motivo.', codigo='falta_motivo')
    elif transicion is None:
        permitidos = ', '.join(e.nombre for e in destinos_posibles(db, caso)) or 'ninguno'
        raise Conflicto(f'No se puede pasar de «{origen.nombre}» a «{destino.nombre}». '
                        f'Desde aquí se puede ir a: {permitidos}.', codigo='transicion_no_permitida')
    else:
        _validar_campos(db, caso, list(transicion.campos_obligatorios or []))
        if transicion.requiere_checklist:
            _validar_checklist(db, caso)

    # DESPUÉS de validar, nunca antes. Un resultado sin fecha no se puede contar
    # por día ni por mes, y el camino normal —cerrar el trámite y decir en qué
    # quedó en el mismo movimiento— no le pide la fecha a nadie, así que se pone
    # la de hoy en Bogotá, igual que cuando el resultado se registra por su
    # propia pantalla (RF-027).
    #
    # Pero esto corría ANTES de `_validar_campos`, y con eso rompía RF-023: la
    # transición «esperando resultado → con resultado» declara `resultado_fecha`
    # como campo obligatorio, y el autollenado la dejaba siempre puesta, así que
    # la exigencia no podía fallar nunca. Medido: mandar el resultado sin fecha
    # devolvía 422 antes y pasaba con la fecha de hoy después. El efecto sobre
    # los datos es el que importa: de ahí en adelante el camino normal para
    # registrar un resultado habría sellado el día en que alguien lo digitó, no
    # el de la decisión del consulado, y los conteos por mes se corren.
    #
    # Y solo cuando el resultado llega en ESTE movimiento: a los trámites que
    # vienen de los archivos con resultado y sin fecha no se les puede poner la
    # de hoy, porque entonces una visa aprobada en marzo aparecería aprobada hoy
    # por el solo hecho de que alguien la movió de estado.
    if (cambios or {}).get('resultado') and not caso.resultado_fecha:
        caso.resultado_fecha = _hoy()

    if destino.requiere_motivo and not motivo:
        raise Invalido(f'Pasar a «{destino.nombre}» exige un motivo.', codigo='falta_motivo')

    # RN-06 y RF-027: el resultado consular no es lo mismo que terminar el
    # servicio, pero ningún trámite se cierra sin saber en qué quedó. Vale para
    # los dos cierres y no solo para «finalizado»: «cancelado» y «no continuó»
    # son dos de los cinco resultados de RF-027 y son exactamente los del
    # trámite que se manda a excepción. Mientras no se pidieran aquí, un
    # trámite cancelado quedaba cerrado con el resultado en blanco y el informe
    # por resultado no sumaba lo mismo que el tablero.
    if destino.es_final and not caso.resultado:
        raise Invalido('Para cerrar el trámite hay que registrar el resultado (aprobada, negada, '
                       'proceso administrativo, cancelado o no continuó).', codigo='falta_resultado')
    # RN-04: un caso que sigue abierto necesita quién lo mueve y qué sigue
    if not destino.es_final:
        if not caso.responsable_id:
            raise Invalido('Asigne un responsable antes de mover el trámite.', codigo='falta_responsable')
        if not caso.proxima_accion:
            raise Invalido('Escriba cuál es la próxima acción.', codigo='falta_proxima_accion')

    # Retomar un trámite le quita el resultado, y es el espejo exacto de la
    # regla de arriba. Un trámite que volvió a abrirse —el cliente que desistió
    # y volvió, la cita que se reprogramó— se quedaba con el «cancelado» pegado:
    # salía cancelado en la exportación estando en curso, y si el resultado era
    # «aprobada» disparaba la alerta de visa aprobada sin cerrar
    # (services/alertas.py). Cerrar sin decir en qué quedó y reabrir sin
    # soltarlo son la misma inconsistencia por los dos lados.
    #
    # Lo anterior queda en el historial: el resultado no se pierde, se deja de
    # afirmar. Si el trámite vuelve a cerrarse hay que registrarlo otra vez, que
    # es justo lo que se quiere —el resultado de un trámite reabierto no es el
    # de antes de reabrirlo—.
    if origen.es_final and not destino.es_final and caso.resultado:
        for campo in ('resultado', 'resultado_fecha', 'resultado_nota'):
            anterior = getattr(caso, campo)
            if anterior is not None:
                setattr(caso, campo, None)
                _historial(db, caso.id, campo, anterior, None, actor.id, motivo)

    # Se asigna el objeto, no solo el id: si no, la relación ya cargada sigue
    # apuntando al estado anterior y la respuesta devolvería el estado viejo.
    caso.estado = destino
    caso.ultima_actividad_en = _ahora()
    # Queda como excepción cada vez que se usó el permiso, aunque la transición
    # existiera: lo que la hace excepción es que alguien autorizó saltarse un
    # control, y la casilla de la pantalla dice eso mismo. Si solo se marcara
    # cuando el estado no seguía, haber dejado pasar un checklist incompleto no
    # se distinguiría de un avance normal, y eso es precisamente lo que RF-023
    # manda auditar.
    _historial(db, caso.id, 'excepcion' if forzar else 'estado',
               origen.codigo, destino.codigo, actor.id, motivo)
    auditar(db, operacion='update', entidad='casos', usuario_id=actor.id, entidad_id=caso.id,
            antes={'estado': origen.codigo},
            despues={'estado': destino.codigo, 'motivo': motivo, 'excepcion': forzar}, ip=ip)
    db.commit()
    return caso


def registrar_resultado(db: Session, actor: Usuarios, caso_id: int, *, resultado: str,
                        fecha: date | None = None, nota: str | None = None,
                        ip: str | None = None) -> Casos:
    """RF-027. Queda registrado aunque el trámite siga abierto: una visa negada
    puede tener todavía pendiente la entrega del pasaporte (RN-06)."""
    if resultado not in RESULTADOS:
        raise Invalido(f'Resultado inválido. Opciones: {", ".join(RESULTADOS)}.')
    caso = obtener(db, caso_id, actor=actor)
    anterior = caso.resultado
    caso.resultado, caso.resultado_fecha, caso.resultado_nota = resultado, fecha or _hoy(), nota
    caso.ultima_actividad_en = _ahora()
    _historial(db, caso.id, 'resultado', anterior, resultado, actor.id, nota)
    auditar(db, operacion='update', entidad='casos', usuario_id=actor.id, entidad_id=caso.id,
            antes={'resultado': anterior}, despues={'resultado': resultado}, ip=ip)
    db.commit()
    return caso


# --------------------------------------------------------------------- citas

def agendar_cita(db: Session, actor: Usuarios, caso_id: int, datos: dict, ip: str | None = None) -> Citas:
    caso = obtener(db, caso_id, actor=actor)
    cita = Citas(caso_id=caso.id, **datos)
    db.add(cita)
    db.flush()
    # Si el trámite todavía no tenía sede, la toma de la cita: es la misma sede
    # y pedirla dos veces solo hace perder tiempo.
    if cita.sede_id and not caso.sede_id:
        caso.sede_id = cita.sede_id
        _historial(db, caso.id, 'sede_id', None, cita.sede_id, actor.id, 'Tomada de la cita agendada')
    caso.ultima_actividad_en = _ahora()
    _historial(db, caso.id, f'cita_{cita.tipo}', None, str(cita.inicia_en), actor.id, datos.get('observaciones'))
    auditar(db, operacion='insert', entidad='citas', usuario_id=actor.id, entidad_id=cita.id,
            despues={'caso_id': caso.id, 'tipo': cita.tipo, 'inicia_en': cita.inicia_en.isoformat()}, ip=ip)
    db.commit()
    return cita


def actualizar_cita(db: Session, actor: Usuarios, cita_id: int, cambios: dict,
                    ip: str | None = None) -> Citas:
    cita = db.get(Citas, cita_id)
    if cita is None:
        raise NoEncontrado('La cita no existe.')
    # Entra por el id de la cita, pero el alcance se decide sobre su tramite:
    # si no, bastaba con saber el numero de la cita para tocar la de cualquiera.
    obtener(db, cita.caso_id, actor=actor)

    antes_fecha, antes_estado = cita.inicia_en, cita.estado
    cambiados = []
    for campo, valor in cambios.items():
        if (campo in ('sede_id', 'inicia_en', 'zona_horaria', 'estado', 'observaciones')
                and getattr(cita, campo) != valor):
            setattr(cita, campo, valor)
            cambiados.append(campo)

    # Una sola línea de historial por acción. Mover una cita cambia la fecha, el
    # estado y la observación a la vez, y escribir una entrada por campo dejaba
    # tres renglones casi idénticos para algo que la persona vivió como un solo
    # acto: «el consulado me corrió la cita».
    if 'inicia_en' in cambiados:
        _historial(db, cita.caso_id, f'cita_{cita.tipo}_inicia_en',
                   antes_fecha, cita.inicia_en, actor.id, cambios.get('observaciones'))
    elif 'estado' in cambiados:
        _historial(db, cita.caso_id, f'cita_{cita.tipo}_estado',
                   antes_estado, cita.estado, actor.id, cambios.get('observaciones'))
    elif cambiados:
        _historial(db, cita.caso_id, f'cita_{cita.tipo}_{cambiados[0]}',
                   None, None, actor.id, cambios.get('observaciones'))
    auditar(db, operacion='update', entidad='citas', usuario_id=actor.id, entidad_id=cita.id,
            despues=cambios, ip=ip)
    db.commit()
    return cita


def citas_de(db: Session, caso_id: int) -> list[Citas]:
    return list(db.scalars(select(Citas).where(Citas.caso_id == caso_id).order_by(Citas.inicia_en)))


def agenda(db: Session, *, actor: Usuarios | None = None,
           desde: date, hasta: date,
           responsable_id: int | None = None, sede_id: int | None = None,
           tipo: str | None = None, incluir_canceladas: bool = False) -> list[Citas]:
    """Las citas de TODOS los trámites entre dos fechas, para la agenda.

    Hasta ahora una cita solo se veía abriendo el trámite al que pertenece. Eso
    sirve para responder «¿cuándo es la cita de Ana?» y no sirve para la
    pregunta con la que se arma el día: «¿qué hay mañana?». Sin eso, saber si el
    jueves hay tres entrevistas en Bogotá significaba abrir los trámites de uno
    en uno, y por eso la agenda seguía viviendo en la cabeza de alguien.

    Las fechas son DÍAS DE BOGOTÁ, no instantes UTC: quien pregunta por el 20 de
    noviembre quiere las citas de ese día acá. Una cita de las 8 de la mañana en
    Bogotá son las 13:00 UTC, así que filtrar por el día UTC dejaría fuera las de
    la tarde y metería las de la madrugada del día siguiente.

    El alcance (RNF-03) se aplica acá y no en la ruta: quien tiene «solo lo
    asignado» no ve en la agenda las citas de trámites que no puede abrir.
    """
    inicio = datetime.combine(desde, time.min, tzinfo=BOGOTA)
    fin = datetime.combine(hasta, time.max, tzinfo=BOGOTA)

    consulta = (select(Citas)
                .join(Casos, Casos.id == Citas.caso_id)
                .options(selectinload(Citas.caso).selectinload(Casos.solicitante),
                         selectinload(Citas.caso).selectinload(Casos.responsable),
                         selectinload(Citas.caso).selectinload(Casos.pais),
                         selectinload(Citas.caso).selectinload(Casos.estado))
                .where(Citas.inicia_en >= inicio, Citas.inicia_en <= fin))

    limite = alcance_de(actor)
    if limite is not None:
        consulta = consulta.where(limite)
    if responsable_id:
        consulta = consulta.where(Casos.responsable_id == responsable_id)
    if sede_id:
        consulta = consulta.where(Citas.sede_id == sede_id)
    if tipo:
        consulta = consulta.where(Citas.tipo == tipo)
    # Una cita cancelada no desaparece: queda para saber que se perdió el cupo.
    # Pero no estorba en la agenda del día, así que hay que pedirla.
    if not incluir_canceladas:
        consulta = consulta.where(Citas.estado != 'cancelada')

    return list(db.scalars(consulta.order_by(Citas.inicia_en, Citas.id)))


# ----------------------------------------------------------------- checklist

def checklist_de(db: Session, caso: Casos) -> list[tuple[ChecklistItems, CasosChecklist | None]]:
    """Los documentos que aplican a este trámite, con lo que ya está cumplido.

    Se toma **el checklist más específico**, no todos los que encajan: el de
    «renovación USA» manda sobre el de la B1/B2 y sobre el general. Si se
    acumularan, la persona vería «Pasaporte vigente» tres veces.

    Las tres cosas que lo hacen específico son las de RF-025 —país, tipo de
    visa y modalidad— y pesan en ese orden al revés: lo que más cambia la lista
    de papeles es la MODALIDAD. Una renovación no lleva soportes económicos y un
    menor lleva la autorización de los padres, y eso vale igual para una B1/B2
    que para una F1. Hasta ahora la modalidad no se consultaba: el trámite de un
    menor recibía la lista de primera vez, al de una renovación se le colaba la
    «visa anterior» o no, según el tipo de visa, y la ficha del cliente decía
    que la modalidad «decide qué checklist de documentos se aplica».

    Devuelve la fila de cumplimiento completa y no solo el sí/no para que la
    ficha pueda mostrar quién marcó cada documento, cuándo y con qué nota: el
    servicio ya lo guardaba y solo se veía en el historial.
    """
    candidatos = db.scalars(select(Checklists).where(
        Checklists.activo.is_(True),
        or_(Checklists.pais_id.is_(None), Checklists.pais_id == caso.pais_id),
        or_(Checklists.tipo_visa_id.is_(None), Checklists.tipo_visa_id == caso.tipo_visa_id),
        or_(Checklists.modalidad_id.is_(None), Checklists.modalidad_id == caso.modalidad_id))).all()
    if not candidatos:
        return []
    precision = lambda c: ((c.modalidad_id is not None) * 4 + (c.tipo_visa_id is not None) * 2
                           + (c.pais_id is not None))
    mejor = max(precision(c) for c in candidatos)
    aplicables = [c.id for c in candidatos if precision(c) == mejor]
    items = db.scalars(select(ChecklistItems).where(ChecklistItems.checklist_id.in_(aplicables))
                       .order_by(ChecklistItems.checklist_id, ChecklistItems.orden)).all()
    cumplidos = {c.item_id: c for c in db.scalars(
        select(CasosChecklist).where(CasosChecklist.caso_id == caso.id)
        .options(selectinload(CasosChecklist.usuarios)))}
    return [(i, cumplidos.get(i.id)) for i in items]


def marcar_item(db: Session, actor: Usuarios, caso_id: int, item_id: int, *, cumplido: bool,
                observacion: str | None = None, ip: str | None = None) -> None:
    caso = obtener(db, caso_id, actor=actor)
    item = db.get(ChecklistItems, item_id)
    if item is None:
        raise NoEncontrado('El documento del checklist no existe.')
    fila = db.scalar(select(CasosChecklist).where(CasosChecklist.caso_id == caso.id,
                                                  CasosChecklist.item_id == item_id))
    if fila is None:
        fila = CasosChecklist(caso_id=caso.id, item_id=item_id)
        db.add(fila)
    fila.cumplido = cumplido
    fila.cumplido_en = _ahora() if cumplido else None
    fila.cumplido_por = actor.id if cumplido else None
    # La nota solo se toca cuando viene en la petición. Marcar la casilla no
    # puede llevarse por delante el «falta la apostilla» que alguien escribió
    # ayer; para quitarla se manda vacía.
    if observacion is not None:
        fila.observacion = observacion.strip() or None
    caso.ultima_actividad_en = _ahora()
    _historial(db, caso.id, f'checklist:{item.codigo}', None, 'cumplido' if cumplido else 'pendiente',
               actor.id, observacion)
    db.commit()


# ---------------------------------------------------------------- historial

def historial_de(db: Session, caso_id: int) -> list[CasosHistorial]:
    return list(db.scalars(select(CasosHistorial).where(CasosHistorial.caso_id == caso_id)
                           .options(selectinload(CasosHistorial.usuario))
                           .order_by(CasosHistorial.ocurrido_en.desc(), CasosHistorial.id.desc())))


# ------------------------------------------------------------ colaboradores

def colaboradores(db: Session, caso_id: int, *, actor: Usuarios | None = None) -> list[dict]:
    """Quiénes trabajan en el trámite además del responsable (RF-026)."""
    obtener(db, caso_id, actor=actor)
    filas = db.execute(
        select(CasosColaboradores, Usuarios.nombre, Usuarios.rol_id)
        .join(Usuarios, Usuarios.id == CasosColaboradores.usuario_id)
        .where(CasosColaboradores.caso_id == caso_id)
        .order_by(Usuarios.nombre)).all()
    return [{'usuario_id': c.usuario_id, 'nombre': nombre, 'rol_id': rol_id,
             'agregado_en': c.agregado_en, 'agregado_por': c.agregado_por}
            for c, nombre, rol_id in filas]


def agregar_colaborador(db: Session, actor: Usuarios, caso_id: int, usuario_id: int, *,
                        ip: str | None = None) -> list[dict]:
    """Suma a alguien al trámite sin quitarle la responsabilidad a nadie.

    El responsable sigue siendo uno solo a propósito: RN-04 pide que todo
    trámite activo tenga responsable, y un trámite con tres dueños no tiene
    ninguno. Colaborar es otra cosa —acompañar una cita, cubrir una ausencia,
    atender al cliente mientras el responsable no está— y hasta hoy obligaba a
    reasignar el trámite, que cambia quién responde por él.
    """
    caso = obtener(db, caso_id, actor=actor)
    quien = db.get(Usuarios, usuario_id)
    if quien is None or not quien.activo:
        raise Invalido('Esa persona no existe o está inactiva.', codigo='usuario_invalido')
    if caso.responsable_id == usuario_id:
        raise Conflicto('Ya es el responsable del trámite; no hace falta agregarlo '
                        'como colaborador.', codigo='ya_es_responsable')
    ya = db.get(CasosColaboradores, (caso_id, usuario_id))
    if ya is not None:
        raise Conflicto('Ya está colaborando en este trámite.', codigo='ya_colabora')

    db.add(CasosColaboradores(caso_id=caso_id, usuario_id=usuario_id, agregado_por=actor.id))
    _historial(db, caso_id, 'colaborador', None, quien.nombre, actor.id,
               'Entra a colaborar en el trámite.')
    caso.ultima_actividad_en = _ahora()
    db.flush()
    auditar(db, operacion='insert', entidad='casos_colaboradores', usuario_id=actor.id,
            entidad_id=caso_id, despues={'usuario_id': usuario_id}, ip=ip)
    db.commit()
    return colaboradores(db, caso_id, actor=actor)


def quitar_colaborador(db: Session, actor: Usuarios, caso_id: int, usuario_id: int, *,
                       ip: str | None = None) -> list[dict]:
    """Lo saca del trámite, y con eso deja de verlo si su alcance es limitado."""
    # No se guarda el resultado a propósito: esta línea ES el control de acceso
    # (RNF-03), no una consulta. Asignarla a una variable que nadie usa la hacía
    # parecer borrable, y borrarla deja a cualquiera sacando colaboradores de
    # trámites que no puede ni abrir.
    obtener(db, caso_id, actor=actor)
    fila = db.get(CasosColaboradores, (caso_id, usuario_id))
    if fila is None:
        raise NoEncontrado('Esa persona no está colaborando en este trámite.')
    quien = db.get(Usuarios, usuario_id)

    db.delete(fila)
    _historial(db, caso_id, 'colaborador', quien.nombre if quien else usuario_id,
               None, actor.id, 'Deja de colaborar en el trámite.')
    db.flush()
    auditar(db, operacion='delete', entidad='casos_colaboradores', usuario_id=actor.id,
            entidad_id=caso_id, antes={'usuario_id': usuario_id}, ip=ip)
    db.commit()
    return colaboradores(db, caso_id, actor=actor)
