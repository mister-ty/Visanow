"""De la entrevista al resultado, sin dar la vuelta (RF-023, RF-027, RN-06).

La administradora lo preguntó así el 21/11: «si ya está aprobado, ¿por qué aún
sigue diciendo que el trámite está abierto?». No era un error —el resultado
consular y el cierre del servicio son cosas distintas a propósito (RN-06): una
visa negada puede tener todavía el pasaporte por devolver—. El error estaba en
otro sitio, y es este: **el camino para decirlo no existía**.

La entrevista pasa estando en `cita_confirmada`. Desde ahí el grafo solo dejaba
ir a `preparacion` o a `checklist`, que son las dos cosas que se hacen ANTES de
la entrevista. Para registrar que la aprobaron había que recorrer
`preparacion` → `esperando_resultado` → `con_resultado`: tres pasos hacia
adelante pasando por actividades que ya habían ocurrido, y cada uno pidiendo
responsable y próxima acción (RN-04).

Nadie hace eso. Lo que se hace es registrar el resultado y dejar el estado
quieto, que es exactamente lo que está en la base: **19 trámites con resultado
y en un estado no final**, y el estado `con_resultado` —que existe desde el
primer día y significa justo «aprobada / negada / proceso administrativo»— con
**cero**.

Se agregan las dos salidas que faltaban:

- `cita_confirmada → esperando_resultado`: fue a la entrevista y hay que esperar
  respuesta. Es el caso de Canadá o Schengen, donde contestan después.
- `cita_confirmada → con_resultado`: se lo dijeron en la ventanilla. Es el caso
  de Estados Unidos, que son los 551 trámites cargados, y por eso la falta se
  siente todos los días.

La segunda exige `resultado` y `resultado_fecha`, igual que la que ya venía de
`esperando_resultado`: cerrar diciendo en qué quedó no se negocia, y si la
exigencia no estuviera, este atajo se volvería la puerta por la que entran
trámites cerrados con el resultado en blanco.

No se toca ninguna transición existente ni ningún trámite. Solo se agregan dos
filas: lo que antes se podía hacer, se sigue pudiendo hacer igual.

Revision ID: 0031_entrevista_a_resultado
Revises: 0030_anular_una_venta_repetida
Create Date: 2026-11-30
"""
from typing import Sequence, Union

from alembic import op

revision: str = '0031_entrevista_a_resultado'
down_revision: Union[str, None] = '0030_anular_una_venta_repetida'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

NUEVAS = [
    # (origen, destino, campos obligatorios)
    ('cita_confirmada', 'esperando_resultado', '[]'),
    ('cita_confirmada', 'con_resultado', '["resultado", "resultado_fecha"]'),
]


def upgrade() -> None:
    for origen, destino, obligatorios in NUEVAS:
        op.execute(f"""
            insert into transiciones_operativas
                   (estado_origen_id, estado_destino_id, requiere_checklist, campos_obligatorios)
            select o.id, d.id, false, '{obligatorios}'::jsonb
              from estados_operativos o, estados_operativos d
             where o.codigo = '{origen}' and d.codigo = '{destino}'
            on conflict do nothing
        """)


def downgrade() -> None:
    for origen, destino, _ in NUEVAS:
        op.execute(f"""
            delete from transiciones_operativas t
             using estados_operativos o, estados_operativos d
             where t.estado_origen_id = o.id and t.estado_destino_id = d.id
               and o.codigo = '{origen}' and d.codigo = '{destino}'
        """)
