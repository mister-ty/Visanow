"""La fila del Excel deja de ser la identidad del registro (RF-004, RN-01).

La carga era idempotente por `(archivo, hoja, fila)`. Eso da por hecho que la
fila 150 sigue siendo el mismo hecho entre una versión del libro y la
siguiente, y dejó de ser cierto: al volver a mandar los libros el 30/11, de 263
filas de PAGOS solo 106 seguían en su sitio, y en PAGOS RECIBIDOS 221 de 223
habían cambiado de posición.

Con la llave por posición eso no es un detalle. El ensayo contra una copia de
producción reventó en la fila 2 de la hoja 2026, que existe desde septiembre y
hoy es otra persona: o la carga falla, o escribe los datos de alguien encima de
los de otro.

Lo que vigila este archivo es lo que reemplazó a la posición, y que es lo único
que ahora impide duplicar: la llave de negocio, comprobada en el cargador.
"""
import datetime as dt

import pytest
from sqlalchemy import text

from app.migracion.carga import Carga, Resultado
from app.migracion.fuentes import Aporte
from app.migracion.lectura import Fila
from tests.conftest import entrar


def fila(archivo='CUENTAS VISANOW.xlsx', hoja='PAGOS', numero=150) -> Fila:
    return Fila(archivo=archivo, hoja=hoja, numero_fila=numero, celdas={})


@pytest.fixture
def carga(db):
    c = Carga(db)
    c._catalogos_de_carga()
    return c


@pytest.fixture
def cliente_id(cliente, db, usuario) -> int:
    cab = entrar(cliente, usuario('administradora'))
    return cliente.post('/api/v1/clientes', headers=cab,
                        json={'nombre': 'Llave De Negocio Prueba'}).json()['id']


def servicio_y_tarifa(db) -> tuple[str, int]:
    cod, sid = db.execute(text("select codigo, id from servicios order by id limit 1")).first()
    return cod, sid


# ------------------------------------------------------------------ ventas

def test_la_misma_venta_no_entra_dos_veces_aunque_la_fila_se_mueva(carga, db, cliente_id):
    """El corazón del arreglo. Mismo cliente, servicio, fecha y valor: es la
    misma venta, esté en la fila 150 o en la 900."""
    cod, _ = servicio_y_tarifa(db)
    hoy = dt.datetime.now()

    def aporte() -> Aporte:
        a = Aporte()
        a.servicio, a.valor_cobrado, a.fecha_venta = cod, 700000.0, hoy
        a.abonos = [(hoy, 700000.0)]
        return a

    r = Resultado()
    assert carga._escribir_dinero(r, fila(numero=150), aporte(), cliente_id) is True
    db.flush()
    assert r.negocios == 1

    # La misma venta, ahora en otra fila: el libro se reordenó.
    r2 = Resultado()
    assert carga._escribir_dinero(r2, fila(numero=900), aporte(), cliente_id) is False
    assert r2.negocios == 0

    total = db.scalar(text('select count(*) from negocios where cliente_id = :c').bindparams(
        c=cliente_id))
    assert total == 1, 'la venta entró dos veces: la llave por posición volvió a mandar'


def test_una_venta_anulada_no_la_resucita_la_recarga(carga, db, cliente_id):
    """La administradora anuló 16 ventas repetidas el 21/11. Si la recarga las
    volviera a crear porque el Excel las sigue trayendo, desharía su trabajo sin
    que nadie se entere, y la cartera volvería a inflarse sola."""
    cod, _ = servicio_y_tarifa(db)
    hoy = dt.datetime.now()

    def aporte() -> Aporte:
        a = Aporte()
        a.servicio, a.valor_cobrado, a.fecha_venta = cod, 500000.0, hoy
        a.abonos = [(hoy, 500000.0)]
        return a

    assert carga._escribir_dinero(Resultado(), fila(numero=10), aporte(), cliente_id) is True
    db.flush()
    db.execute(text('update negocios set anulada_en = now() where cliente_id = :c'),
               {'c': cliente_id})
    db.flush()

    r = Resultado()
    assert carga._escribir_dinero(r, fila(numero=777), aporte(), cliente_id) is False
    assert r.negocios == 0
    sigue = db.execute(text('select count(*) from negocios where cliente_id = :c '
                            'and anulada_en is not null'), {'c': cliente_id}).scalar()
    assert sigue == 1, 'la venta anulada tiene que seguir anulada y sola'


def test_una_venta_de_verdad_distinta_si_entra(carga, db, cliente_id):
    """La otra mitad de la regla. Si la llave bloqueara de más, el cliente que
    vuelve a comprar quedaría sin registrar y la plata no entraría a la cartera."""
    cod, _ = servicio_y_tarifa(db)
    hoy = dt.datetime.now()

    def aporte(valor: float) -> Aporte:
        a = Aporte()
        a.servicio, a.valor_cobrado, a.fecha_venta = cod, valor, hoy
        a.abonos = [(hoy, valor)]
        return a

    assert carga._escribir_dinero(Resultado(), fila(numero=1), aporte(300000.0), cliente_id)
    db.flush()
    assert carga._escribir_dinero(Resultado(), fila(numero=2), aporte(450000.0), cliente_id)
    db.flush()

    total = db.scalar(text('select count(*) from negocios where cliente_id = :c').bindparams(
        c=cliente_id))
    assert total == 2, 'dos ventas por valores distintos son dos ventas'


# --------------------------------------------------------------- trámites

@pytest.fixture
def solicitante_id(cliente, db, usuario, cliente_id) -> int:
    cab = entrar(cliente, usuario('administradora'))
    return cliente.post('/api/v1/solicitantes', headers=cab,
                        json={'cliente_id': cliente_id,
                              'nombre': 'Llave De Negocio Prueba'}).json()['id']


def test_el_mismo_tramite_no_entra_dos_veces_al_recargar_la_hoja(carga, db, solicitante_id):
    """Una hoja como 2026 es la foto del estado de hoy: una fila es el trámite
    que esa persona tiene en curso, no uno nuevo."""
    a = Aporte()
    a.pais_cita = 'Estados Unidos'
    a.estado = 'registrado'
    a.persona = 'Llave De Negocio Prueba'

    r = Resultado()
    assert carga._escribir_operacion(r, fila('VISANOW CLIENTES.xlsx', '2026', 5),
                                     a, solicitante_id) is True
    db.flush()
    assert r.casos == 1

    r2 = Resultado()
    assert carga._escribir_operacion(r2, fila('VISANOW CLIENTES.xlsx', '2026', 310),
                                     a, solicitante_id) is False
    assert r2.casos == 0
    total = db.scalar(text('select count(*) from casos where solicitante_id = :s').bindparams(
        s=solicitante_id))
    assert total == 1


def test_tampoco_lo_resucita_si_el_tramite_ya_se_cerro(carga, db, solicitante_id):
    """Es la parte que faltaba y que el ensayo destapó: 362 de los 551 trámites
    están finalizados, y mirando solo los abiertos la recarga le creaba un
    trámite nuevo a cada uno. El ensayo pasó de 81 grupos repetidos a 267."""
    a = Aporte()
    a.pais_cita = 'Estados Unidos'
    a.estado = 'registrado'
    a.persona = 'Llave De Negocio Prueba'
    assert carga._escribir_operacion(Resultado(), fila('VISANOW CLIENTES.xlsx', '2026', 5),
                                     a, solicitante_id) is True
    db.flush()
    db.execute(text("""update casos set estado_id = (select id from estados_operativos
                                                      where codigo = 'finalizado')
                        where solicitante_id = :s"""), {'s': solicitante_id})
    db.flush()

    r = Resultado()
    assert carga._escribir_operacion(r, fila('VISANOW CLIENTES.xlsx', '2026', 410),
                                     a, solicitante_id) is False
    assert r.casos == 0


def test_un_tramite_abierto_en_otra_hoja_tampoco_se_duplica(carga, db, solicitante_id):
    """Los 81 grupos repetidos que dejó la primera carga son esto: la misma
    persona anotada en 2026 y en GENERAL."""
    a = Aporte()
    a.pais_cita = 'Estados Unidos'
    a.estado = 'registrado'
    a.persona = 'Llave De Negocio Prueba'
    assert carga._escribir_operacion(Resultado(), fila('VISANOW CLIENTES.xlsx', '2026', 5),
                                     a, solicitante_id) is True
    db.flush()

    r = Resultado()
    assert carga._escribir_operacion(r, fila('VISANOW CLIENTES.xlsx', 'GENERAL', 44),
                                     a, solicitante_id) is False
    assert r.casos == 0


def test_la_proxima_accion_del_excel_llega_al_tramite(carga, db, solicitante_id):
    """La administradora lleva «Prox accion» y «Prox segui» a mano desde
    noviembre. Sin esa fecha el trámite migrado no vence nunca y no sale en «lo
    que vence primero», que es la lista con la que arma el día."""
    a = Aporte()
    a.pais_cita = 'Estados Unidos'
    a.estado = 'registrado'
    a.persona = 'Llave De Negocio Prueba'
    a.proxima_accion = 'Llamar para confirmar documentos'
    a.proxima_accion_fecha = dt.date.today() + dt.timedelta(days=3)

    assert carga._escribir_operacion(Resultado(), fila('VISANOW CLIENTES.xlsx', '2026', 7),
                                     a, solicitante_id) is True
    db.flush()
    guardado = db.execute(text('select proxima_accion, proxima_accion_fecha from casos '
                               'where solicitante_id = :s'), {'s': solicitante_id}).first()
    assert guardado[0] == 'Llamar para confirmar documentos'
    assert guardado[1] == a.proxima_accion_fecha
