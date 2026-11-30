from datetime import date

from fastapi import APIRouter, Depends, Query, Request, status
from sqlalchemy.orm import Session

from app.api.paginacion import Pagina, Tamano
from app.core.deps import ip_cliente, requiere
from app.core.errores import Prohibido
from app.db.session import get_db
from app.models.esquema import Casos, Usuarios
from app.schemas import casos as esq
from app.services import casos as servicio
from app.services.historial import describir
from app.services.usuarios import permisos_de_rol

router = APIRouter(tags=['trámites'])


def _salida(db: Session, c: Casos) -> esq.CasoSalida:
    return esq.CasoSalida(
        id=c.id, solicitante_id=c.solicitante_id, solicitante=c.solicitante.nombre,
        estado=c.estado.codigo, estado_nombre=c.estado.nombre, es_final=c.estado.es_final,
        responsable=c.responsable.nombre if c.responsable else None, responsable_id=c.responsable_id,
        pais=c.pais.nombre if c.pais else None,
        servicio=c.negocio.servicio.nombre if c.negocio else None,
        fuente=c.fuente, id_externo=c.id_externo,
        resultado=c.resultado, proxima_accion=c.proxima_accion,
        proxima_accion_fecha=c.proxima_accion_fecha,
        creado_en=c.creado_en, antiguedad_dias=servicio.antiguedad(c),
        dias_sin_movimiento=servicio.dias_sin_movimiento(c), riesgo=servicio.riesgo(c),
        sin_venta=c.negocio_id is None, ultima_actividad_en=c.ultima_actividad_en)


@router.get('/casos', response_model=esq.PaginaCasos)
def listar(estado: str | None = None, responsable_id: int | None = None,
           solicitante_id: int | None = None, pais_id: int | None = None,
           servicio_id: int | None = None, fuente: esq.Fuente | None = None,
           riesgo: esq.NivelRiesgo | None = None,
           desde: date | None = Query(default=None, description='Entró desde este día de Bogotá'),
           hasta: date | None = Query(default=None, description='Entró hasta este día de Bogotá'),
           antiguedad_min: int | None = Query(default=None, ge=0,
                                              description='Lleva abierto al menos estos días'),
           sin_asignar: bool = False, sin_venta: bool = False,
           incluir_finalizados: bool = False,
           en_gestion: bool = Query(default=False,
                                    description='Solo los que están en manos de VisaNow, '
                                                'no esperando al cliente ni al consulado'),
           vence_en_dias: int | None = Query(default=None, ge=0,
                                             description='La próxima acción vence dentro de '
                                                         'estos días (0 = hoy o antes)'),
           texto: str | None = None,
           orden: esq.OrdenTablero = 'quieto', pagina: Pagina = 1, tamano: Tamano = 50,
           actor: Usuarios = Depends(requiere('casos.ver')), db: Session = Depends(get_db)):
    """Tablero operativo (RF-022) por las siete dimensiones del requisito: estado,
    responsable, país, servicio, fecha de entrada, antigüedad y riesgo.

    Con `solicitante_id` responde además el historial de trámites de una sola
    persona, que es lo que pide RF-004: la familia compra junta, pero cada quien
    tiene su trámite y su resultado.

    Lo que devuelve depende del alcance del usuario (RNF-03): quien tiene «solo
    casos asignados» ve los suyos aunque no filtre por responsable, y pedir una
    persona por su id no se lo salta."""
    total, filas = servicio.listar(db, actor=actor, estado=estado,
                                   responsable_id=responsable_id, solicitante_id=solicitante_id,
                                   pais_id=pais_id,
                                   servicio_id=servicio_id, fuente=fuente, riesgo_nivel=riesgo,
                                   desde=desde, hasta=hasta, antiguedad_min=antiguedad_min,
                                   sin_asignar=sin_asignar, sin_venta=sin_venta,
                                   incluir_finalizados=incluir_finalizados,
                                   en_gestion=en_gestion, vence_en_dias=vence_en_dias,
                                   texto=texto,
                                   orden=orden, pagina=pagina, tamano=tamano)
    return esq.PaginaCasos(total=total, pagina=pagina, tamano=tamano,
                           items=[_salida(db, c) for c in filas])


@router.get('/casos/resumen', response_model=list[esq.ResumenEstado])
def resumen(_: Usuarios = Depends(requiere('casos.ver')), db: Session = Depends(get_db)):
    return [esq.ResumenEstado(codigo=c, nombre=n, total=t) for c, n, t in servicio.resumen_por_estado(db)]


@router.post('/casos', response_model=esq.CasoDetalle, status_code=status.HTTP_201_CREATED)
def crear(datos: esq.CasoCrear, request: Request,
          actor: Usuarios = Depends(requiere('casos.crear')), db: Session = Depends(get_db)):
    caso = servicio.crear(db, actor, datos.model_dump(exclude_unset=True), ip=ip_cliente(request))
    return detalle(caso.id, actor, db)


@router.post('/casos/lote', response_model=list[esq.CasoDetalle],
             status_code=status.HTTP_201_CREATED)
def crear_lote(datos: esq.CasoLoteCrear, request: Request,
               actor: Usuarios = Depends(requiere('casos.crear')), db: Session = Depends(get_db)):
    """El alta de una familia en una sola pasada (RF-020).

    Un trámite por cada persona que viaja —cada quien tiene su pasaporte y su
    propio resultado—, con el país, el tipo de visa, la modalidad, la sede y el
    equipo elegidos una sola vez. O entran todos o no entra ninguno.
    """
    casos = servicio.crear_varios(db, actor, datos.model_dump(exclude_unset=True),
                                  ip=ip_cliente(request))
    return [detalle(caso.id, actor, db) for caso in casos]


@router.get('/casos/{caso_id}', response_model=esq.CasoDetalle)
def detalle(caso_id: int, actor: Usuarios = Depends(requiere('casos.ver')),
            db: Session = Depends(get_db)):
    c = servicio.obtener(db, caso_id, actor=actor)
    return esq.CasoDetalle(
        **_salida(db, c).model_dump(), pais_id=c.pais_id, tipo_visa_id=c.tipo_visa_id, modalidad_id=c.modalidad_id,
        sede_id=c.sede_id, negocio_id=c.negocio_id, etapa_saas=c.etapa_saas,
        resultado_fecha=c.resultado_fecha, resultado_nota=c.resultado_nota,
        citas=[esq.CitaSalida.model_validate(x, from_attributes=True) for x in servicio.citas_de(db, c.id)],
        checklist=[esq.ItemChecklist(
            item_id=i.id, codigo=i.codigo, nombre=i.nombre, obligatorio=i.obligatorio,
            cumplido=bool(f and f.cumplido), observacion=f.observacion if f else None,
            cumplido_en=f.cumplido_en if f else None,
            cumplido_por=f.usuarios.nombre if f and f.usuarios else None)
            for i, f in servicio.checklist_de(db, c)],
        estados_posibles=[esq.EstadoPosible(codigo=e.codigo, nombre=e.nombre)
                          for e in servicio.destinos_posibles(db, c)])


@router.patch('/casos/{caso_id}', response_model=esq.CasoDetalle)
def editar(caso_id: int, datos: esq.CasoEdicion, request: Request,
           actor: Usuarios = Depends(requiere('casos.editar')), db: Session = Depends(get_db)):
    """Cambia los datos del trámite. El motivo, si viene, queda en el historial
    junto al campo que cambió (RF-028)."""
    servicio.editar(db, actor, caso_id, datos.model_dump(exclude_unset=True, exclude={'motivo'}),
                    motivo=datos.motivo, ip=ip_cliente(request))
    return detalle(caso_id, actor, db)


@router.post('/casos/{caso_id}/fuente', response_model=esq.CasoDetalle)
def marcar_fuente(caso_id: int, datos: esq.FuenteEntrada, request: Request,
                  actor: Usuarios = Depends(requiere('casos.editar')),
                  db: Session = Depends(get_db)):
    """Marca el trámite como SaaS, manual o híbrido (RF-021).

    Híbrido es el que nació a mano y después se amarró al SaaS: parte de lo que
    dice lo escribió una persona aquí y parte llega de allá. El número de
    solicitud se conserva aunque el trámite se marque manual: es la única forma
    de volver a encontrarlo en el otro sistema.
    """
    servicio.marcar_fuente(db, actor, caso_id, fuente=datos.fuente,
                           id_externo=datos.id_externo, ip=ip_cliente(request))
    return detalle(caso_id, actor, db)


@router.post('/casos/{caso_id}/estado', response_model=esq.CasoDetalle)
def cambiar_estado(caso_id: int, datos: esq.CambioEstado, request: Request,
                   actor: Usuarios = Depends(requiere('casos.editar')), db: Session = Depends(get_db)):
    """Avanza el trámite respetando el orden de los estados (RF-023)."""
    if datos.forzar and 'casos.excepcion' not in permisos_de_rol(db, actor.rol_id):
        raise Prohibido('Saltarse el orden de los estados solo lo puede autorizar la administradora.',
                        codigo='sin_permiso')
    cambios = datos.cambios.model_dump(exclude_unset=True) if datos.cambios else {}
    if datos.resultado:
        cambios |= {'resultado': datos.resultado, 'resultado_fecha': datos.resultado_fecha}
    servicio.cambiar_estado(db, actor, caso_id, codigo_destino=datos.codigo_destino, motivo=datos.motivo,
                            cambios=cambios, forzar=datos.forzar, ip=ip_cliente(request))
    return detalle(caso_id, actor, db)


@router.post('/casos/{caso_id}/resultado', response_model=esq.CasoDetalle)
def registrar_resultado(caso_id: int, datos: esq.ResultadoEntrada, request: Request,
                        actor: Usuarios = Depends(requiere('casos.editar')), db: Session = Depends(get_db)):
    """RF-027. El resultado se registra aunque el trámite siga abierto: una visa
    negada puede tener pendiente la entrega del pasaporte (RN-06)."""
    servicio.registrar_resultado(db, actor, caso_id, resultado=datos.resultado, fecha=datos.fecha,
                                 nota=datos.nota, ip=ip_cliente(request))
    return detalle(caso_id, actor, db)


@router.get('/casos/{caso_id}/historial', response_model=list[esq.HistorialSalida])
def historial(caso_id: int, _: Usuarios = Depends(requiere('casos.ver')), db: Session = Depends(get_db)):
    """Cada cambio del trámite, con quién lo hizo. Solo crece (RF-028).

    Los códigos y los ids se traducen aquí, contra los catálogos, para que la
    pantalla no tenga que adivinar qué es «sede_id: — → 2»."""
    filas = servicio.historial_de(db, caso_id)
    return [esq.HistorialSalida(titulo=titulo, campo=h.campo, valor_anterior=h.valor_anterior,
                                valor_nuevo=h.valor_nuevo,
                                usuario=h.usuario.nombre if h.usuario else None,
                                observacion=h.observacion, ocurrido_en=h.ocurrido_en)
            # strict: describir devuelve un titulo por fila. Si algun dia
            # devolviera menos, sin esto el historial perderia entradas en
            # silencio, que es la peor forma de perderlas.
            for h, titulo in zip(filas, describir(db, filas), strict=True)]


@router.post('/casos/{caso_id}/citas', response_model=esq.CitaSalida, status_code=status.HTTP_201_CREATED)
def agendar_cita(caso_id: int, datos: esq.CitaCrear, request: Request,
                 actor: Usuarios = Depends(requiere('casos.editar')), db: Session = Depends(get_db)):
    """RF-024. La hora se guarda con zona horaria y se muestra en la del usuario (RN-10)."""
    cita = servicio.agendar_cita(db, actor, caso_id, datos.model_dump(), ip=ip_cliente(request))
    return esq.CitaSalida.model_validate(cita, from_attributes=True)


@router.patch('/citas/{cita_id}', response_model=esq.CitaSalida)
def actualizar_cita(cita_id: int, datos: esq.CitaEditar, request: Request,
                    actor: Usuarios = Depends(requiere('casos.editar')), db: Session = Depends(get_db)):
    cita = servicio.actualizar_cita(db, actor, cita_id, datos.model_dump(exclude_unset=True),
                                    ip=ip_cliente(request))
    return esq.CitaSalida.model_validate(cita, from_attributes=True)


@router.post('/casos/{caso_id}/checklist/{item_id}', status_code=status.HTTP_204_NO_CONTENT)
def marcar_checklist(caso_id: int, item_id: int, datos: esq.MarcarItem, request: Request,
                     actor: Usuarios = Depends(requiere('casos.editar')), db: Session = Depends(get_db)):
    servicio.marcar_item(db, actor, caso_id, item_id, cumplido=datos.cumplido,
                         observacion=datos.observacion, ip=ip_cliente(request))


# ------------------------------------------------------------ colaboradores

@router.get('/casos/{caso_id}/colaboradores', response_model=list[esq.ColaboradorSalida])
def colaboradores(caso_id: int, actor: Usuarios = Depends(requiere('casos.ver')),
                  db: Session = Depends(get_db)):
    """Quiénes trabajan en el trámite además del responsable (RF-026)."""
    return [esq.ColaboradorSalida(**c) for c in servicio.colaboradores(db, caso_id, actor=actor)]


@router.post('/casos/{caso_id}/colaboradores', response_model=list[esq.ColaboradorSalida],
             status_code=status.HTTP_201_CREATED)
def agregar_colaborador(caso_id: int, datos: esq.ColaboradorEntrada, request: Request,
                        actor: Usuarios = Depends(requiere('casos.editar')),
                        db: Session = Depends(get_db)):
    """Suma a alguien al trámite sin quitarle la responsabilidad a nadie.

    El responsable sigue siendo uno solo: RN-04 pide que todo trámite activo
    tenga responsable, y un trámite con tres dueños no tiene ninguno.
    """
    return [esq.ColaboradorSalida(**c) for c in servicio.agregar_colaborador(
        db, actor, caso_id, datos.usuario_id, ip=ip_cliente(request))]


@router.delete('/casos/{caso_id}/colaboradores/{usuario_id}',
               response_model=list[esq.ColaboradorSalida])
def quitar_colaborador(caso_id: int, usuario_id: int, request: Request,
                       actor: Usuarios = Depends(requiere('casos.editar')),
                       db: Session = Depends(get_db)):
    """Lo saca del trámite; con eso deja de verlo si su alcance es limitado."""
    return [esq.ColaboradorSalida(**c) for c in servicio.quitar_colaborador(
        db, actor, caso_id, usuario_id, ip=ip_cliente(request))]


@router.get('/agenda', response_model=list[esq.CitaAgenda])
def agenda(desde: date = Query(description='Primer día de Bogotá que se quiere ver'),
           hasta: date = Query(description='Último día, incluido'),
           responsable_id: int | None = None, sede_id: int | None = None,
           tipo: esq.TipoCita | None = None, incluir_canceladas: bool = False,
           actor: Usuarios = Depends(requiere('casos.ver')), db: Session = Depends(get_db)):
    """Las citas de todos los trámites entre dos fechas (RF-024).

    Una cita solo se veía abriendo el trámite al que pertenece. Eso contesta
    «¿cuándo es la cita de Ana?» y no contesta la pregunta con la que se arma el
    día: «¿qué hay mañana?». Saber si el jueves hay tres entrevistas en Bogotá
    significaba abrir los trámites de uno en uno, así que la agenda seguía
    viviendo en la cabeza de alguien.

    Las fechas son días de Bogotá, no instantes UTC: quien pregunta por el 20 de
    noviembre quiere las citas de ese día acá (RN-10). El alcance se aplica en
    el servicio: quien tiene «solo lo asignado» no ve las citas de trámites que
    no puede abrir.
    """
    return [
        esq.CitaAgenda(
            id=c.id, tipo=c.tipo, sede_id=c.sede_id, inicia_en=c.inicia_en,
            zona_horaria=c.zona_horaria, estado=c.estado, observaciones=c.observaciones,
            caso_id=c.caso_id,
            solicitante=c.caso.solicitante.nombre,
            pais=c.caso.pais.nombre if c.caso.pais else None,
            estado_tramite=c.caso.estado.nombre if c.caso.estado else None,
            responsable=c.caso.responsable.nombre if c.caso.responsable else None)
        for c in servicio.agenda(db, actor=actor, desde=desde, hasta=hasta,
                                 responsable_id=responsable_id, sede_id=sede_id,
                                 tipo=tipo, incluir_canceladas=incluir_canceladas)]
