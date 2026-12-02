from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field


class CotizarEntrada(BaseModel):
    servicio_id: int
    personas: int = Field(default=1, ge=1, le=20)
    descuento: float = Field(default=0, ge=0)
    valor_pactado: float | None = Field(default=None, ge=0,
                                        description='El precio negociado, si no es el de lista')
    fecha: date | None = Field(default=None, description='Para cotizar con la tarifa de ese día')


class CotizacionSalida(BaseModel):
    servicio_id: int
    servicio: str
    personas: int
    valor_lista: float
    descuento: float
    valor_pactado: float
    moneda: str
    tarifa_id: int | None
    vigente_desde: date | None
    tasa_consular_valor: float | None
    tasa_consular_moneda: str | None
    tasa_consular_total: float | None = Field(
        default=None, description='La paga el cliente directo al consulado: no suma al pactado')
    avisos: list[str] = []


class ConvertirEntrada(BaseModel):
    servicio_id: int | None = Field(default=None, description='Si no se dice, el de la oportunidad')
    personas: int | None = Field(default=None, ge=1, le=20)
    descuento: float = Field(default=0, ge=0)
    valor_pactado: float | None = Field(default=None, ge=0)
    fecha_venta: date | None = None
    solicitantes_ids: list[int] | None = Field(
        default=None, description='Quiénes viajan. Si no se dice, todas las personas del cliente')
    pais_id: int | None = None
    observaciones: str | None = None
    abrir_tramites: bool = Field(default=True,
                                 description='Abre un trámite por persona que viaja (RF-014)')


class RegistrarVentaEntrada(ConvertirEntrada):
    """Una venta que ya se cerró, anotada sin pasar por el embudo (RF-014).

    Hereda de `ConvertirEntrada` a propósito: son la misma venta y tienen que
    pedir lo mismo. Lo único que cambia es de dónde salen el cliente y el
    vendedor, que aquí se dicen y allá vienen de la oportunidad.
    """
    cliente_id: int
    servicio_id: int = Field(description='Acá sí es obligatorio: no hay oportunidad de dónde '
                                         'sacarlo')
    vendedor_id: int | None = Field(default=None,
                                    description='Si no se dice, quien la registra')
    canal_id: int | None = Field(default=None, description='Por dónde llegó el cliente')


class CasoDeVenta(BaseModel):
    id: int
    solicitante_id: int
    solicitante: str


class VentaSalida(BaseModel):
    id: int
    cliente_id: int
    cliente: str
    oportunidad_id: int | None
    servicio_id: int
    servicio: str
    fecha_venta: date
    cantidad_solicitantes: int
    valor_lista: float
    descuento: float
    valor_pactado: float
    moneda: str
    vendedor_id: int | None
    observaciones: str | None
    creado_en: datetime
    casos: list[CasoDeVenta] = []


class CopiaDeVenta(BaseModel):
    """Una de las fichas que parecen ser la misma venta."""
    negocio_id: int
    origen: str = Field(description='La hoja del Excel de la que salió, o «creada en el sistema»')
    origen_archivo: str | None = None
    origen_fila: int | None = None
    pagos: int
    pagado: float
    tramites: int


class VentaRepetida(BaseModel):
    """Un grupo de ventas que parecen ser la misma anotada dos veces (RF-040).

    Mismo cliente, mismo servicio, misma fecha y mismo valor. Viene de la carga:
    la idempotencia es por `(archivo, hoja, fila)`, así que el mismo negocio
    anotado en dos hojas del mismo libro entró dos veces.

    Trae los pagos de cada copia porque sin eso no se puede decidir: en las 16
    que dejó la carga los pagos están repartidos entre las dos, así que no se
    trata de borrar una y ya.
    """
    cliente_id: int
    cliente: str | None = None
    servicio: str | None = None
    fecha_venta: date | None = None
    valor_pactado: float
    moneda: str | None = None
    copias: list[CopiaDeVenta]


class AnularVentaEntrada(BaseModel):
    motivo: str = Field(min_length=3, max_length=400,
                        description='Qué cambió y por qué: es lo que explica el movimiento '
                                    'en los totales del mes')


# ------------------------------- importar ventas desde la hoja PAGOS (RF-014)

class FilaPagosEntrada(BaseModel):
    """Una fila de la hoja PAGOS, ya leída por la pantalla.

    Llega leída en el navegador y no como archivo a propósito: las hojas
    ADELANTOS y CLIENTES GENERAL del mismo libro traen una columna CONTRASEÑA
    con las claves de los portales consulares en texto plano, y por D-09 eso no
    entra al sistema ni de paso. Si se subiera el libro entero, esas claves
    quedarían en el disco del servidor aunque nunca se leyeran.
    """
    fila: int = Field(ge=1, description='La fila del Excel, para poder volver a ella')
    cliente: str | None = None
    servicio: str | None = None
    cantidad: float | None = None
    valor: float | None = None
    fecha: str | None = None
    abonos: list[tuple[str | None, float | None]] = []
    vendedor: str | None = None
    medio: str | None = None
    banco: str | None = None


class ImportarVentasEntrada(BaseModel):
    filas: list[FilaPagosEntrada] = Field(min_length=1, max_length=5000)
    archivo: str | None = Field(default=None, max_length=200)


class DatosFilaPagos(BaseModel):
    """Lo que se guardó de la fila. Va descrito y no como `dict` suelto para que
    la pantalla pueda mostrarlo sin adivinar: con un diccionario sin forma, el
    tipo que se genera para el frontend es `{}` y acceder a `cliente` no
    compila."""
    cliente: str | None = None
    servicio: str | None = None
    cantidad: float | None = None
    valor: float | None = None
    fecha: str | None = None
    abonos: list[tuple[str | None, float | None]] = []
    vendedor: str | None = None
    medio: str | None = None
    banco: str | None = None


class FilaImportada(BaseModel):
    fila_numero: int
    resultado: Literal['nuevo', 'actualizado', 'sin_cambio', 'conflicto', 'rechazado']
    detalle: str | None
    datos: DatosFilaPagos


class ImportacionVentasSalida(BaseModel):
    id: int
    archivo_nombre: str | None
    filas_totales: int
    nuevos: int
    sin_cambios: int
    rechazados: int
    estado: str
    iniciada_en: datetime
    aplicada_en: datetime | None
    filas: list[FilaImportada] = []


class AplicarVentasSalida(BaseModel):
    importacion_id: int
    ventas: int
    clientes_nuevos: int
    saltadas: int = Field(description='Las que ya existían al momento de aplicar')
