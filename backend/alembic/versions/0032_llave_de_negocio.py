"""La fila del Excel deja de ser la identidad del registro (RF-004, RN-01).

La carga era idempotente por `(archivo, hoja, fila)`, y dos índices únicos
—`ux_casos_origen` y `ux_negocios_origen`— lo sostenían desde la base. Eso daba
por hecho que la fila 150 de una hoja sigue siendo el mismo hecho entre una
versión del libro y la siguiente.

Dejó de ser cierto. Al volver a mandar los libros el 30/11, medido fila por
fila contra la versión de septiembre:

- `PAGOS` — de 263 filas, solo **106 seguían en su posición**; 78 se movieron y
  79 ya no estaban.
- `PAGOS RECIBIDOS` — **221 de 223 cambiaron de sitio**.
- `2026` — además le cambiaron el nombre a tres columnas.

Con la llave por posición esto no es un detalle: el ensayo contra una copia de
producción reventó en la fila 2 de `2026`, que existe desde septiembre y hoy es
**otra persona**. O la carga falla —que fue lo que pasó— o, peor, escribe los
datos de alguien encima de los de otro.

**Lo que reemplaza a la posición.** La llave de negocio, en el cargador:

- una venta es la misma si coinciden cliente, servicio, fecha y valor —la misma
  llave con la que `ventas.repetidas()` encuentra las repetidas—, y cuenta
  también la venta anulada, para no deshacer las 16 que la administradora anuló
  el 21/11;
- un trámite es el mismo si es la misma persona para el mismo país y **sigue
  abierto**. Abierto y no cualquiera, porque D-14 dice que si le niegan la visa
  y vuelve a aplicar, el reintento es un trámite nuevo.

**Lo que se pierde, dicho claro.** La garantía pasa de la base al cargador, y
una restricción de base es más fuerte que una comprobación en código. No hay
forma de dejarla abajo: un índice único sobre la llave de negocio prohibiría
que un cliente compre el mismo servicio dos veces el mismo día por el mismo
valor, y eso sí pasa. Donde vive la decisión es en el cargador, así que ahí
vive la comprobación, con pruebas que la vigilan.

Las columnas de origen **no se tocan**: siguen diciendo de qué archivo, hoja y
fila salió cada registro, que es para lo que existen (actividad 6.2). Solo
dejan de ser una identidad. Los índices quedan, sin la unicidad, porque se usan
para volver del registro a la celda que lo originó.

Revision ID: 0032_llave_de_negocio
Revises: 0031_entrevista_a_resultado
Create Date: 2026-11-30
"""
from typing import Sequence, Union

from alembic import op

revision: str = '0032_llave_de_negocio'
down_revision: Union[str, None] = '0031_entrevista_a_resultado'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLAS = (('casos', 'ux_casos_origen'), ('negocios', 'ux_negocios_origen'))


def upgrade() -> None:
    for tabla, indice in TABLAS:
        op.execute(f'drop index if exists {indice}')
        op.execute(f'create index {indice} on {tabla} '
                   '(origen_archivo, origen_hoja, origen_fila) '
                   'where origen_archivo is not null')


def downgrade() -> None:
    # Vuelve a ser único. Si para entonces ya hay dos registros con la misma
    # posición de origen —que es justo lo que esta migración permite—, falla, y
    # tiene que fallar: volver atrás con datos que la restricción no admite
    # dejaría la base diciendo algo que no es.
    for tabla, indice in TABLAS:
        op.execute(f'drop index if exists {indice}')
        op.execute(f'create unique index {indice} on {tabla} '
                   '(origen_archivo, origen_hoja, origen_fila) '
                   'where origen_archivo is not null')
