"""Un trámite se puede pausar sin cerrarlo (RF-023, RN-04).

La administradora lo pidió así el 21/11: «¿cómo podría poner el estado, por
ejemplo, pausado?». Hoy no se puede, y lo que hay en su lugar hace daño.

El único sitio donde cabía era `excepcion`, que se llama «Cancelado / no
continuó / suspendido» —tres cosas distintas en una— y además **es final**.
O sea que pausar un trámite equivale a cerrarlo: desaparece de los activos y
cuenta como cerrado en los informes. Un trámite pausado no está cerrado: está
esperando a que el cliente vuelva, y la diferencia es justo la que hace que la
cuenta de «cuántos tenemos en curso» signifique algo.

**La fecha de revisión no necesita columna nueva.** `pausado` no es final, así
que RN-04 ya obliga a que tenga responsable y próxima acción. Pausar es decir
«responsable Fulana, próxima acción: volver a mirar el 15 de enero», y como
`proxima_accion_fecha` es la que ordena «lo que vence primero», el trámite
pausado reaparece solo el día que toca revisarlo. Si se hubiera agregado una
columna aparte, esa fecha no habría salido en ninguna lista.

Exige motivo, como `excepcion`: un trámite que lleva tres meses quieto y nadie
sabe por qué es el que termina perdiéndose.

**Las transiciones.** Se puede pausar desde cualquier estado no final, y desde
la pausa se vuelve a cualquiera de ellos: no se asume por dónde iba, porque la
pausa puede durar meses y al volver el trámite puede tener que retroceder
—la cita se venció, el DS-160 caducó—. Lo que había antes queda en el historial.
Y desde `pausado` se puede ir a `excepcion`, que es el cliente que no volvió.

Revision ID: 0033_estado_pausado
Revises: 0032_llave_de_negocio
Create Date: 2026-11-30
"""
from typing import Sequence, Union

from alembic import op

revision: str = '0033_estado_pausado'
down_revision: Union[str, None] = '0032_llave_de_negocio'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

#: Desde dónde se puede pausar y a dónde se vuelve. Son todos los no finales:
#: el cliente puede desaparecer en cualquier punto del trámite.
PAUSABLES = (
    'registrado', 'esperando_info', 'info_incompleta', 'info_en_revision',
    'formulario_elaborando', 'formulario_enviado', 'pago_consular_pend',
    'busqueda_cita', 'cita_confirmada', 'preparacion', 'checklist',
    'esperando_resultado', 'con_resultado', 'entrega_documento',
)


def upgrade() -> None:
    # Orden 145: después del último estado activo (entrega, 140) y antes de
    # «finalizado» (150), así en el tablero queda como la última columna de lo
    # que sigue vivo y no mezclado con lo cerrado.
    op.execute("""
        insert into estados_operativos (codigo, nombre, fase, orden, es_final, requiere_motivo)
        values ('pausado', 'Pausado / esperando al cliente', 'pausa', 145, false, true)
        on conflict (codigo) do nothing
    """)

    pares = [(o, 'pausado') for o in PAUSABLES] + [('pausado', d) for d in PAUSABLES]
    pares.append(('pausado', 'excepcion'))
    for origen, destino in pares:
        op.execute(f"""
            insert into transiciones_operativas
                   (estado_origen_id, estado_destino_id, requiere_checklist, campos_obligatorios)
            select o.id, d.id, false, '[]'::jsonb
              from estados_operativos o, estados_operativos d
             where o.codigo = '{origen}' and d.codigo = '{destino}'
            on conflict do nothing
        """)


def downgrade() -> None:
    # Los trámites que estén pausados vuelven a «esperando información», que es
    # donde habrían estado sin este estado. Se hace antes de borrar el estado
    # para no dejarlos apuntando a una fila que ya no existe.
    op.execute("""
        update casos set estado_id = (select id from estados_operativos
                                       where codigo = 'esperando_info')
         where estado_id = (select id from estados_operativos where codigo = 'pausado')
    """)
    op.execute("""
        delete from transiciones_operativas t
         using estados_operativos e
         where e.codigo = 'pausado'
           and (t.estado_origen_id = e.id or t.estado_destino_id = e.id)
    """)
    op.execute("delete from estados_operativos where codigo = 'pausado'")
