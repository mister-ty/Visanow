"""Con qué se arma el día: qué vence y qué está en gestión (RF-022, notas 5 y 10).

Las dos cosas que pidió la administradora el 21/11 y que no se podían contestar
sin abrir los trámites de uno en uno.

**Por fecha próxima.** Cada trámite guarda su próxima acción y la fecha en que
toca, pero la lista solo se podía ordenar por «el más quieto» o por antigüedad.
O sea que el dato con el que se reparte el trabajo del día estaba guardado y no
se podía usar: «¿qué vence esta semana?» había que contestarlo abriendo trámites.

**En gestión.** La otra mitad de la misma pregunta. De los dieciséis estados,
unos están en manos de VisaNow y otros esperan al cliente o al consulado, y
mezclarlos hace que la lista de pendientes no sirva para repartir trabajo: sale
igual de «pendiente» el que espera respuesta del consulado —donde no hay nada
que hacer— que el que tiene el formulario a medio llenar.
"""
import datetime as dt

import pytest
from sqlalchemy import select

from app.models.esquema import Paises
from tests.conftest import entrar

CASOS = '/api/v1/casos'


@pytest.fixture
def operaciones(cliente, usuario):
    p = usuario('operaciones')
    return entrar(cliente, p), p


@pytest.fixture
def pais_usa(db):
    return db.scalar(select(Paises.id).where(Paises.iso2 == 'US'))


def persona(cliente, usuario, nombre: str) -> int:
    cab = entrar(cliente, usuario('comercial'))
    c = cliente.post('/api/v1/clientes', headers=cab, json={'nombre': nombre}).json()
    s = cliente.post('/api/v1/solicitantes', headers=cab,
                     json={'cliente_id': c['id'], 'nombre': nombre}).json()
    return s['id']


def crear(cliente, cab, solicitante_id, pais_id, usuario_id, **extra):
    r = cliente.post(CASOS, headers=cab, json={
        'solicitante_id': solicitante_id, 'pais_id': pais_id, 'responsable_id': usuario_id,
        'proxima_accion': 'Pedir documentos al cliente', **extra})
    assert r.status_code == 201, r.text
    return r.json()


def nombres(respuesta) -> list[str]:
    return [c['solicitante'] for c in respuesta.json()['items']]


# ------------------------------------------------------- orden por fecha próxima

def test_los_tramites_salen_en_el_orden_en_que_vencen(cliente, operaciones, pais_usa, usuario):
    """Lo que vence antes, primero. Es el orden con el que se arma el día."""
    cab, p = operaciones
    hoy = dt.date.today()
    agenda = {'Pasado Manana Perez': hoy + dt.timedelta(days=2),
              'Hoy Mismo Gomez': hoy,
              'Manana Temprano Ruiz': hoy + dt.timedelta(days=1)}
    for nombre, cuando in agenda.items():
        crear(cliente, cab, persona(cliente, usuario, nombre), pais_usa, p.u.id,
              proxima_accion_fecha=cuando.isoformat())

    r = cliente.get(f'{CASOS}?orden=proxima&tamano=200', headers=cab)
    assert r.status_code == 200, r.text
    salieron = [n for n in nombres(r) if n in agenda]
    assert salieron == ['Hoy Mismo Gomez', 'Manana Temprano Ruiz', 'Pasado Manana Perez']


def test_el_que_no_tiene_fecha_no_se_cuela_de_primero(cliente, operaciones, pais_usa, usuario):
    """Un trámite sin fecha de próxima acción no es urgente: es que nadie le puso
    fecha. Arriba taparía justo lo que sí vence hoy."""
    cab, p = operaciones
    crear(cliente, cab, persona(cliente, usuario, 'Sin Fecha Alguna'), pais_usa, p.u.id)
    crear(cliente, cab, persona(cliente, usuario, 'Vence Hoy Mismo'), pais_usa, p.u.id,
          proxima_accion_fecha=dt.date.today().isoformat())

    orden = [n for n in nombres(cliente.get(f'{CASOS}?orden=proxima&tamano=200', headers=cab))
             if n in ('Sin Fecha Alguna', 'Vence Hoy Mismo')]
    assert orden == ['Vence Hoy Mismo', 'Sin Fecha Alguna']


def test_se_puede_pedir_solo_lo_que_vence_esta_semana(cliente, operaciones, pais_usa, usuario):
    cab, p = operaciones
    hoy = dt.date.today()
    crear(cliente, cab, persona(cliente, usuario, 'Vence En Tres Dias'), pais_usa, p.u.id,
          proxima_accion_fecha=(hoy + dt.timedelta(days=3)).isoformat())
    crear(cliente, cab, persona(cliente, usuario, 'Vence En Veinte Dias'), pais_usa, p.u.id,
          proxima_accion_fecha=(hoy + dt.timedelta(days=20)).isoformat())
    crear(cliente, cab, persona(cliente, usuario, 'No Tiene Fecha Puesta'), pais_usa, p.u.id)

    r = cliente.get(f'{CASOS}?vence_en_dias=7&tamano=200', headers=cab)
    assert r.status_code == 200, r.text
    salieron = nombres(r)
    assert 'Vence En Tres Dias' in salieron
    assert 'Vence En Veinte Dias' not in salieron
    assert 'No Tiene Fecha Puesta' not in salieron, (
        'un trámite sin fecha no vence nunca: meterlo aquí haría que la lista de '
        'lo urgente trajera justo lo que nadie programó')


def test_lo_ya_vencido_tambien_sale(cliente, operaciones, pais_usa, usuario):
    """«Vence en 7 días» tiene que traer lo atrasado: es lo primero que hay que
    mirar, no lo que se deja fuera."""
    cab, p = operaciones
    crear(cliente, cab, persona(cliente, usuario, 'Se Vencio Hace Un Mes'), pais_usa, p.u.id,
          proxima_accion_fecha=(dt.date.today() - dt.timedelta(days=30)).isoformat())
    assert 'Se Vencio Hace Un Mes' in nombres(
        cliente.get(f'{CASOS}?vence_en_dias=7&tamano=200', headers=cab))


def test_un_orden_que_no_existe_se_rechaza(cliente, operaciones):
    cab, _ = operaciones
    assert cliente.get(f'{CASOS}?orden=loquesea', headers=cab).status_code == 422


# ------------------------------------------------------------------ en gestión

def test_en_gestion_deja_fuera_al_que_espera_al_cliente(cliente, operaciones, pais_usa, usuario):
    """Un trámite recién registrado espera documentos del cliente: no hay nada
    que gestionar hoy. Si sale en «en gestión», la lista no sirve para repartir
    el trabajo."""
    cab, p = operaciones
    crear(cliente, cab, persona(cliente, usuario, 'Recien Registrado Diaz'), pais_usa, p.u.id)

    assert 'Recien Registrado Diaz' not in nombres(
        cliente.get(f'{CASOS}?en_gestion=true&tamano=200', headers=cab))
    assert 'Recien Registrado Diaz' in nombres(
        cliente.get(f'{CASOS}?tamano=200', headers=cab)), 'sin el filtro sí tiene que salir'


def test_en_gestion_trae_al_que_esta_en_manos_de_visanow(cliente, operaciones, admin,
                                                         pais_usa, usuario, db):
    """El que tiene la información en revisión sí está en gestión: la pelota la
    tiene VisaNow."""
    from app.models.esquema import Casos, EstadosOperativos

    cab, p = operaciones
    caso = crear(cliente, cab, persona(cliente, usuario, 'En Revision Osorio'), pais_usa, p.u.id)
    # Se pone el estado directo: el camino por transiciones ya tiene sus pruebas
    # y lo que se mide aquí es el filtro, no el recorrido.
    db.execute(Casos.__table__.update().where(Casos.id == caso['id']).values(
        estado_id=db.scalar(select(EstadosOperativos.id)
                            .where(EstadosOperativos.codigo == 'info_en_revision'))))
    db.commit()

    assert 'En Revision Osorio' in nombres(
        cliente.get(f'{CASOS}?en_gestion=true&tamano=200', headers=cab))


def test_en_gestion_deja_fuera_al_que_espera_al_consulado(cliente, operaciones, pais_usa,
                                                          usuario, db):
    """Con la cita confirmada no hay nada que hacer hasta la entrevista. Es la
    espera que más infla la lista de pendientes."""
    from app.models.esquema import Casos, EstadosOperativos

    cab, p = operaciones
    caso = crear(cliente, cab, persona(cliente, usuario, 'Cita Puesta Mejia'), pais_usa, p.u.id)
    db.execute(Casos.__table__.update().where(Casos.id == caso['id']).values(
        estado_id=db.scalar(select(EstadosOperativos.id)
                            .where(EstadosOperativos.codigo == 'cita_confirmada'))))
    db.commit()

    assert 'Cita Puesta Mejia' not in nombres(
        cliente.get(f'{CASOS}?en_gestion=true&tamano=200', headers=cab))


@pytest.fixture
def admin(cliente, usuario):
    return entrar(cliente, usuario('administradora'))
