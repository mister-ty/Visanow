"""Pausar un trámite sin cerrarlo (RF-023, RN-04).

La administradora lo pidió así el 21/11: «¿cómo podría poner el estado, por
ejemplo, pausado?».

El único sitio donde cabía era `excepcion`, que junta cancelado, no continuó y
suspendido, y además es final. O sea que pausar equivalía a cerrar: el trámite
desaparecía de los activos y contaba como cerrado en los informes. Un trámite
pausado no está cerrado, está esperando a que el cliente vuelva, y esa
diferencia es la que hace que «cuántos tenemos en curso» signifique algo.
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
def tramite(cliente, usuario, operaciones, pais_usa):
    cab, p = operaciones
    cc = entrar(cliente, usuario('comercial'))
    c = cliente.post('/api/v1/clientes', headers=cc, json={'nombre': 'Cliente Pausa'}).json()
    s = cliente.post('/api/v1/solicitantes', headers=cc,
                     json={'cliente_id': c['id'], 'nombre': 'Persona Pausa'}).json()
    r = cliente.post(CASOS, headers=cab, json={
        'solicitante_id': s['id'], 'pais_id': pais_usa, 'responsable_id': p.u.id,
        'proxima_accion': 'Pedir documentos'})
    assert r.status_code == 201, r.text
    return r.json()['id'], cab


def ficha(cliente, cab, caso_id) -> dict:
    r = cliente.get(f'{CASOS}/{caso_id}', headers=cab)
    assert r.status_code == 200, r.text
    return r.json()


def pausar(cliente, cab, caso_id, **extra):
    cuerpo = {'codigo_destino': 'pausado',
              'motivo': 'El cliente dijo que lo retoma después de las fiestas',
              'cambios': {'proxima_accion': 'Volver a llamar',
                          'proxima_accion_fecha': (dt.date.today()
                                                   + dt.timedelta(days=45)).isoformat()}}
    cuerpo.update(extra)
    return cliente.post(f'{CASOS}/{caso_id}/estado', headers=cab, json=cuerpo)


# ----------------------------------------------------------------- pausar

def test_un_tramite_pausado_sigue_contando_como_abierto(cliente, tramite):
    """La diferencia con `excepcion`, que es toda la razón de este estado. Si
    pausar cerrara, la cuenta de activos mentiría y el trámite no volvería a
    aparecerle a nadie."""
    caso_id, cab = tramite
    assert pausar(cliente, cab, caso_id).status_code == 200

    c = ficha(cliente, cab, caso_id)
    assert c['estado'] == 'pausado'
    assert c['es_final'] is False, 'pausar no es cerrar'


def test_pausar_exige_motivo(cliente, tramite):
    """Un trámite tres meses quieto y nadie sabe por qué es el que se pierde."""
    caso_id, cab = tramite
    r = pausar(cliente, cab, caso_id, motivo=None)
    assert r.status_code == 422, r.text
    assert r.json()['codigo'] == 'falta_motivo'
    assert ficha(cliente, cab, caso_id)['estado'] != 'pausado'


def test_pausar_exige_cuando_se_vuelve_a_mirar(cliente, tramite):
    """No hace falta columna nueva: `pausado` no es final, así que RN-04 ya
    obliga a responsable y próxima acción. Pausar es decir cuándo se revisa."""
    caso_id, cab = tramite
    r = pausar(cliente, cab, caso_id, cambios={'proxima_accion': ''})
    assert r.status_code == 422, r.text
    assert r.json()['codigo'] == 'falta_proxima_accion'


def test_el_pausado_reaparece_el_dia_que_toca_revisarlo(cliente, tramite):
    """Es el efecto que se buscaba al no inventar una columna aparte: la fecha
    de revisión es la misma que ordena «lo que vence primero», así que el
    trámite pausado vuelve solo a la lista del día."""
    caso_id, cab = tramite
    assert pausar(cliente, cab, caso_id, cambios={
        'proxima_accion': 'Volver a llamar',
        'proxima_accion_fecha': dt.date.today().isoformat()}).status_code == 200

    r = cliente.get(f'{CASOS}?vence_en_dias=0&tamano=200', headers=cab)
    assert caso_id in [c['id'] for c in r.json()['items']]


def test_el_pausado_no_sale_en_lo_que_esta_en_gestion(cliente, tramite):
    """La pelota la tiene el cliente, no VisaNow. Si saliera, la lista para
    repartir el trabajo del día traería justo lo que no se puede trabajar."""
    caso_id, cab = tramite
    assert pausar(cliente, cab, caso_id).status_code == 200
    r = cliente.get(f'{CASOS}?en_gestion=true&tamano=200', headers=cab)
    assert caso_id not in [c['id'] for c in r.json()['items']]


# ---------------------------------------------------------------- retomar

def test_de_la_pausa_se_vuelve_al_trabajo(cliente, tramite):
    """El cliente volvió. No se asume por dónde iba: la pausa puede durar meses
    y el trámite puede tener que retroceder —la cita se venció, el DS-160
    caducó—, así que se elige a dónde se vuelve."""
    caso_id, cab = tramite
    assert pausar(cliente, cab, caso_id).status_code == 200

    r = cliente.post(f'{CASOS}/{caso_id}/estado', headers=cab, json={
        'codigo_destino': 'info_en_revision',
        'cambios': {'proxima_accion': 'Revisar los documentos que mandó'}})
    assert r.status_code == 200, r.text
    assert ficha(cliente, cab, caso_id)['estado'] == 'info_en_revision'


def test_de_la_pausa_tambien_se_puede_cerrar(cliente, tramite):
    """El cliente que no volvió. Cerrar sigue exigiendo decir en qué quedó."""
    caso_id, cab = tramite
    assert pausar(cliente, cab, caso_id).status_code == 200

    r = cliente.post(f'{CASOS}/{caso_id}/estado', headers=cab, json={
        'codigo_destino': 'excepcion', 'motivo': 'No volvió a contestar en seis meses',
        'resultado': 'no_continuo'})
    assert r.status_code == 200, r.text
    c = ficha(cliente, cab, caso_id)
    assert c['estado'] == 'excepcion' and c['es_final'] is True


def test_se_puede_pausar_desde_cualquier_punto_del_tramite(cliente, tramite, db):
    """El cliente puede desaparecer en cualquier momento, también con la cita
    ya confirmada."""
    caso_id, cab = tramite
    db.execute(Casos.__table__.update().where(Casos.id == caso_id).values(
        estado_id=db.scalar(select(EstadosOperativos.id)
                            .where(EstadosOperativos.codigo == 'cita_confirmada'))))
    db.commit()

    assert pausar(cliente, cab, caso_id).status_code == 200
    assert ficha(cliente, cab, caso_id)['estado'] == 'pausado'


def test_el_motivo_de_la_pausa_queda_en_el_historial(cliente, tramite, db):
    """Tres meses después, «¿por qué está parado esto?» tiene que poder
    contestarse sin preguntarle a quien lo pausó."""
    caso_id, cab = tramite
    assert pausar(cliente, cab, caso_id).status_code == 200

    historial = cliente.get(f'{CASOS}/{caso_id}/historial', headers=cab).json()
    assert any('fiestas' in (h.get('observacion') or '') for h in historial), (
        'el motivo de la pausa no quedó registrado')


def test_pausado_cuenta_como_activo_en_el_resumen(cliente, tramite, db):
    """El resumen por estado solo trae los no finales. Si `pausado` no saliera,
    los trámites pausados desaparecerían del tablero sin estar cerrados."""
    caso_id, cab = tramite
    assert pausar(cliente, cab, caso_id).status_code == 200

    resumen = cliente.get(f'{CASOS}/resumen', headers=cab).json()
    pausados = next((r for r in resumen if r['codigo'] == 'pausado'), None)
    assert pausados is not None, 'pausado no aparece en el resumen del tablero'
    assert pausados['total'] >= 1
