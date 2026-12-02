"""Importar ventas desde la hoja PAGOS (RF-014, RF-040).

La administradora lo preguntó el 21/11: «¿cómo hago para cargar las nuevas
ventas?». No podía: cargar un Excel era una herramienta de desarrollo que corría
yo, ella me mandaba el archivo y yo lo subía.

Dos cosas son el corazón de esto y las dos están probadas abajo:

**No duplicar.** La llave es la de negocio —cliente, servicio, fecha y valor—,
la misma de `ventas.repetidas()` y la misma que la carga usa desde la migración
0032. Y se vuelve a comprobar al aplicar, porque entre previsualizar y aplicar
pueden pasar horas y en ese rato alguien pudo registrar la venta a mano.

**No tocar nada hasta aplicar.** Previsualizar clasifica y guarda el veredicto;
la cartera es el número con el que se decide a quién se le cobra, así que nadie
debería moverla sin haber visto antes qué se iba a mover.
"""

import pytest
from sqlalchemy import func, select

from app.models.esquema import Clientes, Negocios, Pagos, Servicios
from tests.conftest import entrar

IMPORTAR = '/api/v1/ventas/importar'


@pytest.fixture
def admin(cliente, usuario):
    """Quien importa es la administradora: crear ventas mueve la cartera, así
    que exige `negocios.crear`, que admin no tiene."""
    return entrar(cliente, usuario('administradora'))


def servicio_nombre(db) -> str:
    # Lo que trae el Excel, no el nombre del catalogo: la homologacion traduce
    # la grafia de la hoja al codigo del sistema.
    return 'ADELANTO'


def fila(n: int, nombre: str, *, valor: float = 700000, fecha: str = '2026-11-02',
         abonos=None, servicio: str | None = None) -> dict:
    return {'fila': n, 'cliente': nombre, 'servicio': servicio, 'cantidad': 1,
            'valor': valor, 'fecha': fecha,
            'abonos': abonos if abonos is not None else [[fecha, valor]],
            'vendedor': None, 'medio': None, 'banco': None}


def previsualizar(cliente, cab, filas, archivo='CUENTAS VISANOW.xlsx'):
    r = cliente.post(f'{IMPORTAR}/previsualizar', headers=cab,
                     json={'filas': filas, 'archivo': archivo})
    assert r.status_code == 201, r.text
    return r.json()


# ------------------------------------------------- la trampa del orden de rutas

def test_la_lista_de_importaciones_se_pide_por_su_direccion(cliente, admin):
    """`/ventas/{negocio_id}` se declara en el mismo router y FastAPI resuelve
    por orden: si quedara antes, la palabra «importar» entraría como si fuera un
    id de negocio y la respuesta sería un 422. Ya pasó una vez con
    `/ventas/repetidas`; esta prueba existe para que no pase una tercera."""
    r = cliente.get(IMPORTAR, headers=admin)
    assert r.status_code == 200, (
        'la ruta fija quedó detrás de la variable: «importar» se está leyendo '
        'como un id de negocio')
    assert isinstance(r.json(), list)


# ------------------------------------------------------------- previsualizar

def test_previsualizar_no_crea_ni_una_venta(cliente, admin, db):
    """Lo más importante de la pantalla: mirar antes de mover la cartera."""
    antes = db.scalar(select(func.count()).select_from(Negocios))
    d = previsualizar(cliente, admin,
                      [fila(2, 'Importada Primera Persona', servicio=servicio_nombre(db))])

    assert d['nuevos'] == 1 and d['estado'] == 'previsualizada'
    assert db.scalar(select(func.count()).select_from(Negocios)) == antes, (
        'previsualizar escribió una venta'
    )


def test_una_venta_que_ya_esta_sale_marcada_como_tal(cliente, admin, comercial, familia, db):
    """La llave de negocio. Si no reconociera lo que ya está, cada importación
    volvería a crear todo el libro."""
    cab, _ = comercial
    venta = cliente.post('/api/v1/ventas', headers=cab, json={
        'cliente_id': familia, 'servicio_id': db.scalar(
            select(Servicios.id).where(Servicios.codigo == 'adelantos')),
        'fecha_venta': '2026-11-02', 'abrir_tramites': False}).json()
    nombre = db.scalar(select(Clientes.nombre).where(Clientes.id == familia))

    d = previsualizar(cliente, admin, [
        fila(2, nombre, valor=venta['valor_pactado'], servicio=servicio_nombre(db))])

    assert d['sin_cambios'] == 1 and d['nuevos'] == 0
    assert d['filas'][0]['detalle'] == 'ya está cargada'


def test_la_fila_sin_abonos_se_rechaza(cliente, admin, db):
    """Es la regla de la carga y vale igual acá: una venta sin ningún abono es
    una deuda que el sistema le empezaría a reclamar a alguien sin que nadie
    haya confirmado que se cobró."""
    d = previsualizar(cliente, admin,
                      [fila(2, 'Sin Abono Alguno', abonos=[], servicio=servicio_nombre(db))])
    assert d['rechazados'] == 1
    assert 'abono' in d['filas'][0]['detalle']


def test_la_fila_ilegible_dice_que_le_falta(cliente, admin, db):
    d = previsualizar(cliente, admin, [
        fila(2, '', servicio=servicio_nombre(db)),
        fila(3, 'Sin Fecha Persona', fecha=None, servicio=servicio_nombre(db)),
        fila(4, 'Servicio Raro Persona', servicio='un servicio que no existe'),
    ])
    assert d['rechazados'] == 3
    detalles = ' | '.join(f['detalle'] for f in d['filas'])
    assert 'sin nombre de cliente' in detalles
    assert 'sin fecha' in detalles
    assert 'no reconozco el servicio' in detalles


def test_la_misma_venta_repetida_dentro_del_archivo_entra_una_sola_vez(cliente, admin, db):
    """Es lo que dejó la carga de septiembre: la misma venta en dos sitios. Si
    el archivo la trae dos veces, entra una."""
    srv = servicio_nombre(db)
    d = previsualizar(cliente, admin, [fila(2, 'Repetida En El Archivo', servicio=srv),
                                          fila(3, 'Repetida En El Archivo', servicio=srv)])
    assert d['nuevos'] == 1 and d['rechazados'] == 1
    assert 'repetida dentro del archivo' in d['filas'][1]['detalle']


# -------------------------------------------------------------------- aplicar

def test_aplicar_crea_la_venta_con_sus_abonos(cliente, admin, db):
    srv = servicio_nombre(db)
    d = previsualizar(cliente, admin, [
        fila(2, 'Aplicada Con Abonos', valor=700000,
             abonos=[['2026-11-02', 300000], ['2026-11-20', 400000]], servicio=srv)])

    r = cliente.post(f'{IMPORTAR}/{d["id"]}/aplicar', headers=admin)
    assert r.status_code == 200, r.text
    assert r.json() == {'importacion_id': d['id'], 'ventas': 1,
                        'clientes_nuevos': 1, 'saltadas': 0}

    cid = db.scalar(select(Clientes.id).where(Clientes.nombre == 'Aplicada Con Abonos'))
    negocio = db.scalar(select(Negocios).where(Negocios.cliente_id == cid))
    assert float(negocio.valor_pactado) == 700000
    pagos = db.scalars(select(Pagos).where(Pagos.negocio_id == negocio.id)).all()
    assert sorted(float(p.monto_bruto) for p in pagos) == [300000, 400000]
    assert all(p.estado == 'confirmado' for p in pagos)


def test_aplicar_deja_al_cliente_nuevo_con_su_persona_que_viaja(cliente, admin, db):
    """El trámite se abre sobre la persona, no sobre el cliente (D-02). Un
    cliente importado sin persona no se puede tramitar, y eso no se nota hasta
    que alguien intenta abrirle el trámite."""
    from app.models.esquema import Solicitantes

    d = previsualizar(cliente, admin,
                      [fila(2, 'Importada Con Persona', servicio=servicio_nombre(db))])
    assert cliente.post(f'{IMPORTAR}/{d["id"]}/aplicar', headers=admin).status_code == 200

    cid = db.scalar(select(Clientes.id).where(Clientes.nombre == 'Importada Con Persona'))
    personas = db.scalars(select(Solicitantes).where(Solicitantes.cliente_id == cid)).all()
    assert len(personas) == 1
    assert personas[0].relacion_con_cliente == 'titular'


def test_aplicar_vuelve_a_mirar_la_llave_por_si_la_registraron_mientras_tanto(
        cliente, admin, comercial, familia, db):
    """Entre previsualizar y aplicar pueden pasar horas. Sin esta segunda
    comprobación, la pantalla hecha para no duplicar ventas sería capaz de
    duplicarlas."""
    cab, _ = comercial
    nombre = db.scalar(select(Clientes.nombre).where(Clientes.id == familia))
    srv_id = db.scalar(select(Servicios.id).where(Servicios.codigo == 'adelantos'))

    d = previsualizar(cliente, admin,
                      [fila(2, nombre, valor=1700000, fecha='2026-11-02',
                            servicio=servicio_nombre(db))])
    assert d['nuevos'] == 1, 'al previsualizar todavía no existía'

    # Alguien la registra a mano en el intervalo.
    cliente.post('/api/v1/ventas', headers=cab, json={
        'cliente_id': familia, 'servicio_id': srv_id, 'fecha_venta': '2026-11-02',
        'abrir_tramites': False})

    r = cliente.post(f'{IMPORTAR}/{d["id"]}/aplicar', headers=admin)
    assert r.status_code == 200, r.text
    assert r.json()['ventas'] == 0 and r.json()['saltadas'] == 1, (
        'se creó una venta que ya existía'
    )


def test_no_se_aplica_dos_veces(cliente, admin, db):
    d = previsualizar(cliente, admin, [fila(2, 'Aplicada Dos Veces',
                                               servicio=servicio_nombre(db))])
    assert cliente.post(f'{IMPORTAR}/{d["id"]}/aplicar', headers=admin).status_code == 200
    r = cliente.post(f'{IMPORTAR}/{d["id"]}/aplicar', headers=admin)
    assert r.status_code == 409 and r.json()['codigo'] == 'ya_resuelta'


def test_una_importacion_descartada_ya_no_se_aplica(cliente, admin, db):
    d = previsualizar(cliente, admin, [fila(2, 'Descartada Persona',
                                               servicio=servicio_nombre(db))])
    assert cliente.post(f'{IMPORTAR}/{d["id"]}/descartar',
                        headers=admin).status_code == 200
    r = cliente.post(f'{IMPORTAR}/{d["id"]}/aplicar', headers=admin)
    assert r.status_code == 409
    assert db.scalar(select(func.count()).select_from(Clientes)
                     .where(Clientes.nombre == 'Descartada Persona')) == 0


# ------------------------------------------------------------------ permisos

def test_importar_ventas_no_lo_hace_cualquiera(cliente, usuario, db):
    """Cargar ventas mueve la cartera: exige `negocios.crear`."""
    cab = entrar(cliente, usuario('operaciones'))
    r = cliente.post(f'{IMPORTAR}/previsualizar', headers=cab,
                     json={'filas': [fila(2, 'No Deberia Entrar',
                                          servicio=servicio_nombre(db))]})
    assert r.status_code == 403


@pytest.fixture
def comercial(cliente, usuario):
    p = usuario('comercial')
    return entrar(cliente, p), p


@pytest.fixture
def familia(cliente, comercial):
    cab, _ = comercial
    c = cliente.post('/api/v1/clientes', headers=cab,
                     json={'nombre': 'Importacion Familia Prueba'}).json()
    for nombre in ('Importacion Familia Prueba', 'Otra Persona Prueba', 'Tercera Prueba'):
        cliente.post('/api/v1/solicitantes', headers=cab,
                     json={'cliente_id': c['id'], 'nombre': nombre})
    return c['id']


