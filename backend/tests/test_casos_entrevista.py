"""De la entrevista al resultado, sin dar la vuelta (RF-023, RF-027, RN-06).

La administradora lo preguntó así el 21/11: «si ya está aprobado, ¿por qué aún
sigue diciendo que el trámite está abierto?».

El resultado consular y el cierre del servicio son cosas distintas a propósito
(RN-06). Lo que estaba mal era otra cosa: **el camino para decirlo no existía**.
La entrevista pasa estando en «cita confirmada», y desde ahí solo se podía ir a
«preparación» o a «checklist», que son las dos cosas que se hacen ANTES. Para
registrar que la aprobaron había que recorrer tres estados hacia adelante
pasando por actividades ya ocurridas, pidiendo responsable y próxima acción en
cada uno.

Nadie hace eso: se registra el resultado y se deja el estado quieto. Por eso en
la base hay 19 trámites con resultado y en estado no final, y el estado «con
resultado» tiene cero.
"""
import datetime as dt

import pytest
from sqlalchemy import select

from app.models.esquema import Casos, EstadosOperativos, Paises
from tests.conftest import entrar

CASOS = '/api/v1/casos'


@pytest.fixture
def operaciones(cliente, usuario):
    p = usuario('operaciones')
    return entrar(cliente, p), p


@pytest.fixture
def pais_usa(db):
    return db.scalar(select(Paises.id).where(Paises.iso2 == 'US'))


@pytest.fixture
def con_cita(cliente, usuario, operaciones, pais_usa, db):
    """Un trámite con la cita confirmada: el momento justo antes de la entrevista."""
    cab, p = operaciones
    cc = entrar(cliente, usuario('comercial'))
    c = cliente.post('/api/v1/clientes', headers=cc, json={'nombre': 'Persona Con Cita'}).json()
    s = cliente.post('/api/v1/solicitantes', headers=cc,
                     json={'cliente_id': c['id'], 'nombre': 'Persona Con Cita'}).json()
    r = cliente.post(CASOS, headers=cab, json={
        'solicitante_id': s['id'], 'pais_id': pais_usa, 'responsable_id': p.u.id,
        'proxima_accion': 'Acompañar a la entrevista'})
    assert r.status_code == 201, r.text
    caso = r.json()
    db.execute(Casos.__table__.update().where(Casos.id == caso['id']).values(
        estado_id=db.scalar(select(EstadosOperativos.id)
                            .where(EstadosOperativos.codigo == 'cita_confirmada'))))
    db.commit()
    return caso['id'], cab


def estado_de(cliente, cab, caso_id) -> dict:
    r = cliente.get(f'{CASOS}/{caso_id}', headers=cab)
    assert r.status_code == 200, r.text
    return r.json()


# --------------------------------------------- el atajo que faltaba

def test_desde_la_cita_se_puede_decir_que_la_aprobaron(cliente, con_cita):
    """Es el caso de Estados Unidos, que son los 551 trámites cargados: en la
    ventanilla le dicen el resultado ahí mismo."""
    caso_id, cab = con_cita
    r = cliente.post(f'{CASOS}/{caso_id}/estado', headers=cab, json={
        'codigo_destino': 'con_resultado',
        'resultado': 'aprobada', 'resultado_fecha': dt.date.today().isoformat()})
    assert r.status_code == 200, r.text

    c = estado_de(cliente, cab, caso_id)
    assert c['estado'] == 'con_resultado'
    assert c['resultado'] == 'aprobada'


def test_desde_la_cita_tambien_se_puede_quedar_esperando(cliente, con_cita):
    """El otro caso: Canadá o Schengen, donde contestan después de la cita."""
    caso_id, cab = con_cita
    r = cliente.post(f'{CASOS}/{caso_id}/estado', headers=cab, json={
        'codigo_destino': 'esperando_resultado'})
    assert r.status_code == 200, r.text
    assert estado_de(cliente, cab, caso_id)['estado'] == 'esperando_resultado'


def test_el_atajo_no_deja_cerrar_sin_decir_en_que_quedo(cliente, con_cita):
    """La exigencia es la misma que la del camino largo. Sin ella el atajo sería
    la puerta por la que entran trámites cerrados con el resultado en blanco, que
    es justo lo que la regla existe para impedir."""
    caso_id, cab = con_cita
    r = cliente.post(f'{CASOS}/{caso_id}/estado', headers=cab,
                     json={'codigo_destino': 'con_resultado'})
    assert r.status_code == 422, r.text
    assert estado_de(cliente, cab, caso_id)['estado'] == 'cita_confirmada', (
        'el trámite no puede quedarse a medio camino')


def test_el_resultado_sin_fecha_tampoco_pasa(cliente, con_cita):
    """Un resultado sin fecha no se puede contar por día ni por mes."""
    caso_id, cab = con_cita
    r = cliente.post(f'{CASOS}/{caso_id}/estado', headers=cab, json={
        'codigo_destino': 'con_resultado', 'resultado': 'aprobada'})
    assert r.status_code == 422, r.text


def test_y_de_ahi_se_cierra_el_servicio_en_un_paso(cliente, con_cita):
    """El recorrido entero que antes eran cuatro movimientos: entrevista →
    resultado → cerrado."""
    caso_id, cab = con_cita
    assert cliente.post(f'{CASOS}/{caso_id}/estado', headers=cab, json={
        'codigo_destino': 'con_resultado', 'resultado': 'negada',
        'resultado_fecha': dt.date.today().isoformat()}).status_code == 200
    r = cliente.post(f'{CASOS}/{caso_id}/estado', headers=cab,
                     json={'codigo_destino': 'finalizado'})
    assert r.status_code == 200, r.text

    c = estado_de(cliente, cab, caso_id)
    assert c['estado'] == 'finalizado' and c['es_final'] is True
    assert c['resultado'] == 'negada', 'cerrar no borra en qué quedó'


def test_lo_que_ya_se_podia_hacer_se_sigue_pudiendo(cliente, con_cita):
    """La migración solo agrega dos salidas. Reprogramar la cita y preparar al
    cliente son los caminos de siempre y no se tocaron."""
    caso_id, cab = con_cita
    r = cliente.post(f'{CASOS}/{caso_id}/estado', headers=cab,
                     json={'codigo_destino': 'preparacion'})
    assert r.status_code == 200, r.text
    assert estado_de(cliente, cab, caso_id)['estado'] == 'preparacion'


def test_el_atajo_no_se_abrio_para_todo_el_mundo(cliente, usuario, operaciones, pais_usa, db):
    """Desde «esperando información» no se puede saltar al resultado: ahí no ha
    habido entrevista. El atajo es solo desde la cita."""
    cab, p = operaciones
    cc = entrar(cliente, usuario('comercial'))
    c = cliente.post('/api/v1/clientes', headers=cc, json={'nombre': 'Apenas Empieza'}).json()
    s = cliente.post('/api/v1/solicitantes', headers=cc,
                     json={'cliente_id': c['id'], 'nombre': 'Apenas Empieza'}).json()
    caso = cliente.post(CASOS, headers=cab, json={
        'solicitante_id': s['id'], 'pais_id': pais_usa, 'responsable_id': p.u.id,
        'proxima_accion': 'Pedir documentos'}).json()

    r = cliente.post(f'{CASOS}/{caso["id"]}/estado', headers=cab, json={
        'codigo_destino': 'con_resultado', 'resultado': 'aprobada',
        'resultado_fecha': dt.date.today().isoformat()})
    assert r.status_code == 409 and r.json()['codigo'] == 'transicion_no_permitida'
