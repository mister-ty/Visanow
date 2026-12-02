"""Importar ventas desde la hoja PAGOS del Excel (RF-014, RF-040).

La administradora lo preguntó el 21/11: «¿cómo hago para cargar las nuevas
ventas?». No podía: cargar un Excel era una herramienta de desarrollo que
corría yo, ella me mandaba el archivo y yo lo subía. Eso no escala y además la
deja esperando.

**Solo la hoja PAGOS, y las filas, no el archivo.** La pantalla lee el libro en
el navegador y manda únicamente las filas de esa hoja. No es una comodidad: las
hojas `ADELANTOS` y `CLIENTES GENERAL` del mismo libro traen una columna
`CONTRASEÑA` con las claves de los portales consulares en texto plano, y por
D-09 eso no entra al sistema **ni de paso**. Si se subiera el archivo entero,
esas claves quedarían en el disco del servidor aunque nunca se leyeran. PAGOS no
tiene esa columna: cliente, servicio, cantidad, valor, fechas y abonos.

**Previsualizar no escribe nada.** Clasifica cada fila contra lo que ya hay y
guarda el veredicto; nada cambia hasta que alguien aplique. Es la misma máquina
que ya usa la importación del SaaS (`importaciones` + `importaciones_filas`).

La llave para decidir «esta venta ya está» es la de negocio —cliente, servicio,
fecha y valor—, la misma de `ventas.repetidas()` y la misma que usa la carga
desde la migración 0032. Que coincidan las cuatro y sean ventas distintas no
pasa por casualidad.
"""
from __future__ import annotations

import datetime as dt
import hashlib
from dataclasses import dataclass, field
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import homologacion as hom
from app.core.errores import Conflicto, Invalido
from app.migracion.normalizacion import clave_nombre
from app.models.esquema import (
    Clientes,
    Importaciones,
    ImportacionesFilas,
    Negocios,
    Pagos,
    Servicios,
    Solicitantes,
    Tarifas,
    Usuarios,
)
from app.services.auditoria import auditar

ORIGEN = 'ventas_excel'
BOGOTA = dt.timezone(dt.timedelta(hours=-5))


@dataclass
class FilaVenta:
    """Una fila de PAGOS ya leída por la pantalla."""
    fila: int
    cliente: str | None = None
    servicio: str | None = None
    cantidad: float | None = None
    valor: float | None = None
    fecha: dt.date | None = None
    abonos: list[tuple[dt.date | None, float]] = field(default_factory=list)
    vendedor: str | None = None
    medio: str | None = None
    banco: str | None = None
    problemas: list[str] = field(default_factory=list)

    @property
    def utilizable(self) -> bool:
        return not self.problemas


def _fecha(v) -> dt.date | None:
    if v in (None, ''):
        return None
    if isinstance(v, dt.datetime):
        return v.date()
    if isinstance(v, dt.date):
        return v
    try:
        return dt.date.fromisoformat(str(v)[:10])
    except ValueError:
        return None


def _monto(v) -> float | None:
    if v in (None, ''):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def normalizar(filas: list[dict]) -> list[FilaVenta]:
    """Convierte lo que manda la pantalla y dice qué le falta a cada fila.

    Una fila sin cliente, sin fecha o sin valor no se puede cargar, y una sin
    ningún abono tampoco: sería una deuda que el sistema le empezaría a reclamar
    a alguien sin que nadie haya confirmado que se cobró. Es la misma regla que
    aplica la carga desde la migración.
    """
    salida: list[FilaVenta] = []
    for cruda in filas:
        f = FilaVenta(fila=int(cruda.get('fila') or 0))
        f.cliente = (str(cruda.get('cliente') or '').strip() or None)
        f.servicio = (str(cruda.get('servicio') or '').strip() or None)
        f.cantidad = _monto(cruda.get('cantidad'))
        f.valor = _monto(cruda.get('valor'))
        f.fecha = _fecha(cruda.get('fecha'))
        f.vendedor = (str(cruda.get('vendedor') or '').strip() or None)
        f.medio = (str(cruda.get('medio') or '').strip() or None)
        f.banco = (str(cruda.get('banco') or '').strip() or None)
        for cuando, cuanto in (cruda.get('abonos') or []):
            monto = _monto(cuanto)
            if monto:
                f.abonos.append((_fecha(cuando), monto))

        if not f.cliente:
            f.problemas.append('sin nombre de cliente')
        if f.fecha is None:
            f.problemas.append('sin fecha de pago utilizable')
        if not f.valor:
            f.problemas.append('sin valor cobrado')
        if not f.abonos:
            f.problemas.append('sin ningún abono registrado: no se carga una deuda '
                               'que nadie confirmó')
        salida.append(f)
    return salida


def _huella(filas: list[FilaVenta]) -> str:
    crudo = '|'.join(f'{f.fila}:{f.cliente}:{f.servicio}:{f.fecha}:{f.valor}' for f in filas)
    return hashlib.sha256(crudo.encode('utf-8')).hexdigest()


def _servicio_id(db: Session, bruto: str | None) -> int | None:
    codigo, _ = hom.servicio(bruto)
    if not codigo:
        return None
    return db.scalar(select(Servicios.id).where(Servicios.codigo == codigo))


def _clientes_por_nombre(db: Session) -> dict[str, int]:
    return {clave_nombre(n): i for i, n in db.execute(select(Clientes.id, Clientes.nombre))}


def _ya_existe(db: Session, cliente_id: int, servicio_id: int,
               fecha: dt.date, valor: float) -> int | None:
    """La llave de negocio. Cuenta también la venta anulada: si se volviera a
    crear porque el Excel la sigue trayendo, se desharía el trabajo de quien la
    anuló y la cartera se inflaría sola."""
    return db.scalar(select(Negocios.id).where(
        Negocios.cliente_id == cliente_id, Negocios.servicio_id == servicio_id,
        Negocios.fecha_venta == fecha, Negocios.valor_pactado == valor).limit(1))


def previsualizar(db: Session, actor: Usuarios, filas: list[dict], *,
                  archivo: str | None = None, ip: str | None = None) -> Importaciones:
    """Clasifica la hoja sin tocar una sola venta. Nada cambia hasta aplicar."""
    leidas = normalizar(filas)
    if not leidas:
        raise Invalido('El archivo no trae filas para importar.', codigo='sin_filas')

    imp = Importaciones(origen=ORIGEN, archivo_nombre=archivo,
                        archivo_sha256=_huella(leidas), filas_totales=len(leidas),
                        nuevos=0, actualizados=0, sin_cambios=0, conflictos=0, rechazados=0,
                        estado='previsualizada', ejecutada_por=actor.id)
    db.add(imp)
    db.flush()

    conocidos = _clientes_por_nombre(db)
    vistas: set[tuple] = set()
    for f in leidas:
        resultado, detalle = 'rechazado', None

        if not f.utilizable:
            detalle = '; '.join(f.problemas)
        else:
            servicio_id = _servicio_id(db, f.servicio)
            if servicio_id is None:
                detalle = f'no reconozco el servicio «{(f.servicio or "")[:40]}»'
            else:
                cliente_id = conocidos.get(clave_nombre(f.cliente))
                llave = (cliente_id or f.cliente, servicio_id, f.fecha, f.valor)
                if llave in vistas:
                    detalle = 'esta misma venta está repetida dentro del archivo'
                elif cliente_id and _ya_existe(db, cliente_id, servicio_id, f.fecha, f.valor):
                    resultado, detalle = 'sin_cambio', 'ya está cargada'
                    vistas.add(llave)
                else:
                    resultado = 'nuevo'
                    detalle = ('se creará también la ficha del cliente'
                               if not cliente_id else None)
                    vistas.add(llave)

        db.add(ImportacionesFilas(importacion_id=imp.id, fila_numero=f.fila,
                                  datos=_a_json(f), resultado=resultado, detalle=detalle))
        if resultado == 'nuevo':
            imp.nuevos += 1
        elif resultado == 'sin_cambio':
            imp.sin_cambios += 1
        else:
            imp.rechazados += 1

    auditar(db, operacion='insert', entidad='importaciones', usuario_id=actor.id,
            entidad_id=imp.id, despues={'origen': ORIGEN, 'filas': imp.filas_totales,
                                        'nuevos': imp.nuevos}, ip=ip)
    db.commit()
    db.refresh(imp)
    return imp


def _a_json(f: FilaVenta) -> dict:
    return {'cliente': f.cliente, 'servicio': f.servicio, 'cantidad': f.cantidad,
            'valor': f.valor, 'fecha': f.fecha.isoformat() if f.fecha else None,
            'abonos': [[c.isoformat() if c else None, m] for c, m in f.abonos],
            'vendedor': f.vendedor, 'medio': f.medio, 'banco': f.banco}


def aplicar(db: Session, actor: Usuarios, importacion_id: int, *,
            ip: str | None = None) -> dict:
    """Crea las ventas que la previsualización marcó como nuevas.

    Se vuelve a comprobar la llave de negocio fila por fila, y no por
    desconfianza del paso anterior: entre previsualizar y aplicar pueden pasar
    horas, y en ese rato alguien pudo registrar la misma venta a mano. Sin esta
    segunda comprobación, la pantalla hecha para no duplicar ventas sería capaz
    de duplicarlas.
    """
    imp = db.get(Importaciones, importacion_id)
    if imp is None or imp.origen != ORIGEN:
        raise Invalido('Esa importación no existe.', codigo='no_existe')
    if imp.estado != 'previsualizada':
        raise Conflicto(f'Esa importación ya está «{imp.estado}».', codigo='ya_resuelta')

    conocidos = _clientes_por_nombre(db)
    creadas = clientes_nuevos = saltadas = 0

    filas = db.scalars(select(ImportacionesFilas)
                       .where(ImportacionesFilas.importacion_id == imp.id,
                              ImportacionesFilas.resultado == 'nuevo')
                       .order_by(ImportacionesFilas.fila_numero)).all()
    for fila in filas:
        d = fila.datos
        servicio_id = _servicio_id(db, d.get('servicio'))
        fecha = _fecha(d.get('fecha'))
        valor = _monto(d.get('valor'))
        if servicio_id is None or fecha is None or not valor:
            saltadas += 1
            continue

        clave = clave_nombre(d['cliente'])
        cliente_id = conocidos.get(clave)
        if cliente_id is None:
            cliente = Clientes(nombre=d['cliente'].strip(), consentimiento=False,
                               origen_archivo=imp.archivo_nombre, origen_hoja='PAGOS',
                               origen_fila=fila.fila_numero)
            db.add(cliente)
            db.flush()
            # La persona que viaja: sin ella el trámite no se puede abrir, porque
            # se abre sobre la persona y no sobre el cliente (D-02).
            db.add(Solicitantes(cliente_id=cliente.id, nombre=cliente.nombre,
                                relacion_con_cliente='titular',
                                origen_archivo=imp.archivo_nombre, origen_hoja='PAGOS',
                                origen_fila=fila.fila_numero))
            cliente_id = cliente.id
            conocidos[clave] = cliente_id
            clientes_nuevos += 1

        if _ya_existe(db, cliente_id, servicio_id, fecha, valor):
            fila.resultado, fila.detalle = 'sin_cambio', 'ya existía al aplicar'
            saltadas += 1
            continue

        cantidad = int(d.get('cantidad') or 1) or 1
        lista = db.scalar(select(Tarifas.valor).where(Tarifas.servicio_id == servicio_id)
                          .order_by(Tarifas.personas).limit(1)) or Decimal(str(valor))
        negocio = Negocios(cliente_id=cliente_id, servicio_id=servicio_id, fecha_venta=fecha,
                           cantidad_solicitantes=cantidad,
                           valor_lista=max(Decimal(str(lista)), Decimal(str(valor))),
                           descuento=max(Decimal('0'),
                                         Decimal(str(lista)) - Decimal(str(valor))),
                           valor_pactado=Decimal(str(valor)), moneda='COP',
                           origen_archivo=imp.archivo_nombre, origen_hoja='PAGOS',
                           origen_fila=fila.fila_numero)
        db.add(negocio)
        db.flush()

        for i, (cuando, monto) in enumerate(d.get('abonos') or []):
            db.add(Pagos(negocio_id=negocio.id, fecha=_fecha(cuando) or fecha,
                         monto_bruto=Decimal(str(monto)), costo_medio=0, moneda='COP',
                         estado='confirmado',
                         referencia=f'PAGOS fila {fila.fila_numero} abono {i + 1}',
                         origen_archivo=imp.archivo_nombre, origen_hoja='PAGOS',
                         origen_fila=fila.fila_numero))
        creadas += 1

    imp.estado = 'aplicada'
    imp.aplicada_en = dt.datetime.now(BOGOTA)
    auditar(db, operacion='update', entidad='importaciones', usuario_id=actor.id,
            entidad_id=imp.id,
            despues={'estado': 'aplicada', 'ventas': creadas,
                     'clientes_nuevos': clientes_nuevos, 'saltadas': saltadas}, ip=ip)
    db.commit()
    return {'importacion_id': imp.id, 'ventas': creadas,
            'clientes_nuevos': clientes_nuevos, 'saltadas': saltadas}


def descartar(db: Session, actor: Usuarios, importacion_id: int, *,
              ip: str | None = None) -> Importaciones:
    imp = db.get(Importaciones, importacion_id)
    if imp is None or imp.origen != ORIGEN:
        raise Invalido('Esa importación no existe.', codigo='no_existe')
    if imp.estado != 'previsualizada':
        raise Conflicto(f'Esa importación ya está «{imp.estado}».', codigo='ya_resuelta')
    imp.estado = 'descartada'
    auditar(db, operacion='update', entidad='importaciones', usuario_id=actor.id,
            entidad_id=imp.id, despues={'estado': 'descartada'}, ip=ip)
    db.commit()
    db.refresh(imp)
    return imp


def listar(db: Session, limite: int = 20) -> list[Importaciones]:
    return list(db.scalars(select(Importaciones).where(Importaciones.origen == ORIGEN)
                           .order_by(Importaciones.id.desc()).limit(limite)))


def obtener(db: Session, importacion_id: int) -> Importaciones:
    imp = db.get(Importaciones, importacion_id)
    if imp is None or imp.origen != ORIGEN:
        raise Invalido('Esa importación no existe.', codigo='no_existe')
    return imp


def filas_de(db: Session, importacion_id: int) -> list[ImportacionesFilas]:
    return list(db.scalars(select(ImportacionesFilas)
                           .where(ImportacionesFilas.importacion_id == importacion_id)
                           .order_by(ImportacionesFilas.fila_numero)))
