"""Siembra los catálogos del sistema.

Los valores no se inventan: salen de los archivos de VisaNow y de la lista de
precios que envió la administradora el 19/09/2026, traducidos con el
diccionario de homologación de la actividad 0.5
(05_Migracion/Diccionario_Homologacion.md).

Es idempotente: se puede correr las veces que haga falta.

    python -m app.seed
"""
from __future__ import annotations

import json
import os
import pathlib
import sys
import unicodedata

import psycopg

RAIZ = pathlib.Path(__file__).resolve().parents[2]


def cargar_env() -> None:
    """La configuración: del entorno si ya está, y si no del archivo .env.

    En producción no hay archivo. La imagen de Docker no lo lleva —lo bloquea el
    .dockerignore, que para eso está— y las variables las pasa el compose. Exigir
    el archivo dejaba el seed sin poder correr en el servidor, que es justo el
    paso 6 de la guía de despliegue: la base quedaba migrada y vacía, sin roles
    ni permisos ni catálogo, y nadie podía siquiera entrar.
    """
    if os.environ.get('DATABASE_URL'):
        return
    env = RAIZ / '.env'
    if not env.exists():
        sys.exit(f'Falta {env} y tampoco hay DATABASE_URL en el entorno. '
                 f'En desarrollo, cópialo de .env.example y llénalo.')
    for linea in env.read_text(encoding='utf-8').splitlines():
        linea = linea.split('#')[0].strip()
        if '=' in linea:
            k, _, v = linea.partition('=')
            os.environ.setdefault(k.strip(), v.strip())


def norm(valor) -> str:
    s = unicodedata.normalize('NFKD', str(valor)).encode('ascii', 'ignore').decode()
    return ' '.join(s.lower().split())


# --------------------------------------------------------------------------
# Catálogos fijos: definidos por la especificación, no por los datos
# --------------------------------------------------------------------------

ROLES = [
    ('administradora', 'Administradora / CEO'),
    ('comercial',      'Comercial'),
    ('operaciones',    'Operaciones'),
    ('finanzas',       'Finanzas'),
    ('apoyo_externo',  'Apoyo externo'),
    ('solo_lectura',   'Solo lectura'),
]

# Permisos por módulo. El criterio de aceptación 9 exige que operaciones
# no pueda editar reglas de comisión ni valores conciliados.
MODULOS = ['clientes', 'solicitantes', 'oportunidades', 'negocios', 'casos',
           'pagos', 'ajustes', 'gastos', 'comisiones', 'catalogos',
           'usuarios', 'alertas', 'tableros', 'importacion', 'auditoria']
ACCIONES = ['ver', 'crear', 'editar', 'eliminar', 'exportar']

# Permisos que no encajan en el patrón módulo.acción. Saltarse el orden de los
# estados no puede ser parte de «todo sobre casos»: operaciones mueve los
# trámites todos los días, pero brincarse el checklist obligatorio lo autoriza
# la administradora (RF-023, RN-05).
PERMISOS_EXTRA = [
    ('casos.excepcion', 'Saltarse el orden de los estados de un trámite', 'casos'),
    # Respuesta de la administradora del 29/09: al del control de la operación
    # no hay que ocultarle nada «salvo lo de la contabilidad». Pero sin saber si
    # el cliente pagó el anticipo no puede arrancar el trámite: este permiso
    # muestra si está al día, sin mostrar montos.
    ('pagos.estado', 'Ver si un cliente está al día, sin ver los montos', 'pagos'),
    # Un documento marcado como reservado es el pasaporte escaneado, el DS-160
    # impreso: cosas que identifican a la persona por completo. Poder ver la
    # ficha de alguien no tiene por qué incluirlos. Lo necesita quien hace el
    # trámite —administradora y operaciones—, no quien vende ni quien consulta.
    ('solicitantes.reservado', ('Ver los documentos reservados de una persona '
                               '(pasaporte escaneado, DS-160)'), 'solicitantes'),
    # Reescribir la matriz es la llave maestra (RF-077): con ella se alcanza
    # cualquier otro permiso del sistema, incluido el propio. No puede ser parte
    # de «usuarios.editar», que es con lo que se le cambia el perfil a una
    # persona entre los que ya existen: el día que dar de alta cuentas se
    # delegue en alguien más, no se le entrega también la facultad de volverse
    # administradora. Es el mismo motivo de casos.excepcion.
    ('usuarios.permisos', 'Cambiar qué puede hacer cada rol', 'usuarios'),
]

# Qué puede hacer cada rol, por módulo. 'todo' = las cinco acciones.
MATRIZ = {
    'administradora': {m: 'todo' for m in MODULOS} | {
        'extra': ['casos.excepcion', 'pagos.estado', 'solicitantes.reservado',
                  'usuarios.permisos']},
    'comercial': {
        'clientes': ['ver', 'crear', 'editar'], 'solicitantes': ['ver', 'crear', 'editar'],
        'oportunidades': 'todo', 'negocios': ['ver', 'crear', 'editar'],
        'casos': ['ver'], 'pagos': ['ver'], 'alertas': ['ver', 'editar'],
        'tableros': ['ver'], 'catalogos': ['ver'],
        'extra': ['pagos.estado'],          # comercial cobra: ve saldo y montos
    },
    # Operaciones no ve la contabilidad (respuesta del 29/09): ni montos de
    # pagos, ni gastos, ni comisiones. Sí necesita saber si el cliente está al
    # día para poder arrancar el trámite, y eso es pagos.estado.
    'operaciones': {
        'clientes': ['ver', 'crear', 'editar'], 'solicitantes': ['ver', 'crear', 'editar'],
        'casos': 'todo', 'oportunidades': ['ver'], 'negocios': ['ver'],
        'importacion': ['ver', 'crear'], 'alertas': ['ver', 'editar'],
        'tableros': ['ver'], 'catalogos': ['ver'],
        # Operaciones hace el tramite: necesita el pasaporte escaneado.
        'extra': ['pagos.estado', 'solicitantes.reservado'],
    },
    'finanzas': {
        'extra': ['pagos.estado'],
        'clientes': ['ver'], 'negocios': ['ver', 'editar'], 'casos': ['ver'],
        'pagos': 'todo', 'ajustes': 'todo', 'gastos': 'todo',
        'comisiones': ['ver', 'crear', 'editar', 'exportar'],
        'alertas': ['ver', 'editar'], 'tableros': ['ver', 'exportar'], 'catalogos': ['ver'],
    },
    'apoyo_externo': {'casos': ['ver', 'editar'], 'solicitantes': ['ver'], 'alertas': ['ver']},
    'solo_lectura': {m: ['ver'] for m in MODULOS},
}

MODALIDADES = [
    ('primera_vez', 'Primera vez'),
    ('renovacion',  'Renovación'),
    ('grupal',      'Grupal / familiar'),
    ('menores',     'Menores de edad'),
]

MOTIVOS_PERDIDA = [
    ('precio',       'Precio'),
    ('no_respondio', 'No respondió'),
    ('aplazo',       'Aplazó el trámite'),
    ('no_califica',  'No califica'),
    ('competencia',  'Se fue con la competencia'),
    ('otro',         'Otro'),
]

MEDIOS_PAGO = [
    ('transferencia', 'Transferencia bancaria'),
    ('nequi',         'Nequi'),
    ('daviplata',     'Daviplata'),
    ('efectivo',      'Efectivo'),
    ('tarjeta',       'Tarjeta'),
    ('pasarela',      'Pasarela de pago'),
]

# Las 13 alertas de la sección 9 de la especificación (RF-062).
# anticipacion_valor negativo = el disparo es DESPUÉS del evento.
# repeticiones = a los cuántos días se vuelve a avisar.
# (codigo, nombre, entidad, valor, unidad, repeticiones, rol, severidad)
ALERTAS = [
    ('lead_sin_contacto',       'Lead sin primer contacto',       'oportunidad',  2, 'horas',        [],        'comercial',      'alta'),
    ('oport_sin_accion',        'Oportunidad sin próxima acción', 'oportunidad',  0, 'horas',        [],        'comercial',      'media'),
    ('cliente_sin_info',        'Cliente sin enviar información', 'caso',        -3, 'dias',         [7,14,21], 'operaciones',    'media'),
    ('caso_sin_movimiento',     'Caso sin movimiento',            'caso',        -5, 'dias_habiles', [],        'operaciones',    'alta'),
    ('pago_inicial_pendiente',  'Pago inicial pendiente',         'negocio',      0, 'dias',         [],        'finanzas',       'alta'),
    ('saldo_por_vencer',        'Saldo próximo a vencer',         'negocio',      3, 'dias',         [],        'finanzas',       'media'),
    ('saldo_vencido',           'Saldo vencido',                  'negocio',     -1, 'dias',         [7,15],    'finanzas',       'alta'),
    ('cita_cas',                'Cita CAS / biometría',           'cita',         7, 'dias',         [1],       'operaciones',    'alta'),
    ('preparacion_pendiente',   'Preparación pendiente',          'cita',         7, 'dias',         [],        'operaciones',    'media'),
    ('entrevista_proxima',      'Entrevista / radicación',        'cita',         7, 'dias',         [1],       'operaciones',    'alta'),
    ('resultado_no_registrado', 'Resultado no registrado',        'cita',        -2, 'dias',         [],        'operaciones',    'media'),
    ('pasaporte_por_entregar',  'Pasaporte por recoger o enviar', 'caso',        -2, 'dias',         [],        'operaciones',    'media'),
    ('sync_saas_fallida',       'Importación del SaaS',           'importacion', -1, 'dias',         [],        'administradora', 'alta'),
]


# --------------------------------------------------------------------------
# Catálogos extraídos de los archivos fuente
# --------------------------------------------------------------------------

# Catálogo de servicios de VisaNow: lista de precios que envió la administradora
# el 19/09/2026 (hoja PRECIOS de CUENTAS VISANOW en Google Sheets). Cierra D-11.
#
# (código, nombre, país ISO2, tipo, crea casos, tasa consular valor, moneda, nota)
#   tipo 'recaudo_terceros': plata del consulado que VisaNow recauda; no es ingreso.
#   crea casos = False: el servicio es un complemento de otra venta (preparación,
#   envío, actualización del DS-160) o no es un trámite de visa (análisis, pasaporte).
FECHA_LISTA_PRECIOS = '2026-09-19'
SERVICIOS = [
    ('asesoria_usa',              'Asesoría USA',                     'US', 'honorario', True,  185,    'USD', None),
    ('asesoria_adelanto',         'Asesoría USA + adelanto (Premium)', 'US', 'honorario', True,  185,    'USD', None),
    ('adelantos',                 'Adelanto de cita',                 'US', 'honorario', True,  None,   None,  None),
    ('renovacion',                'Renovación',                       'US', 'honorario', True,  185,    'USD', None),
    ('renovacion_completa',       'Renovación completa',              'US', 'honorario', True,  185,    'USD', None),
    ('renovacion_premium',        'Renovación premium',               'US', 'honorario', True,  185,    'USD', None),
    ('analisis_perfil',           'Análisis de perfil',               None, 'honorario', False, None,   None,  None),
    ('visa_usa_ninos',            'Visa USA niños',                   'US', 'honorario', True,  185,    'USD', None),
    ('pasaporte',                 'Trámite de pasaporte',             'CO', 'honorario', False, None,   None,  None),
    ('act_ds160',                 'Actualización de DS-160',          'US', 'honorario', False, None,   None,  None),
    ('preparacion_entrevista',    'Preparación para la entrevista',   'US', 'honorario', False, None,   None,  None),
    ('recoleccion_envio',         'Recolección / envío de documentos', None, 'honorario', False, None,  None,  None),
    ('visa_clientes_internacional', 'Visa USA clientes internacionales', 'US', 'honorario', True, 185,  'USD', None),
    ('visa_canada',               'Visa Canadá',                      'CA', 'honorario', True,  185,    'CAD', None),
    ('visa_uk',                   'Visa Reino Unido',                 'GB', 'honorario', True,  135,    'GBP', None),
    ('visa_australia',            'Visa Australia',                   'AU', 'honorario', True,  250,    'AUD', None),
    ('visa_japon',                'Visa Japón',                       'JP', 'honorario', True,  0,      'COP', 'Gratis para colombianos'),
    ('visa_china_estandar',       'Visa China estándar',              'CN', 'honorario', True,  311000, 'COP', None),
    ('visa_china_premium',        'Visa China premium',               'CN', 'honorario', True,  311000, 'COP', None),
    ('visa_china_negocios',       'Visa China negocios',              'CN', 'honorario', True,  None,   None,
     'Según la lista: 3270000 (una entrada) (2 entry 374.000). POR CONFIRMAR'),
    ('visa_china_internacional',  'Visa China clientes internacionales', 'CN', 'honorario', True, None, None, None),
    ('visa_vietnam',              'Visa Vietnam',                     'VN', 'honorario', True,  25,     'USD', None),
    ('visa_canada_dubai',         'Visa Canadá desde Dubái',          'CA', 'honorario', True,  185,    'CAD', None),
    ('entrega_documentos_ninos',  'Entrega de documentos niños',      'US', 'honorario', True,  0,      'COP', None),
    ('visa_premium_ninos',        'Visa premium niños',               'US', 'honorario', True,  185,    'USD', None),
    ('pago_visa',                 'Pago de tasa consular',            None, 'recaudo_terceros', False, None, None,
     'Se cobra aparte de la asesoría. Es plata del consulado: no cuenta como venta ni como base de comisión.'),
]

# Tarifas de la lista del 19/09/2026. (código, personas, valor, modalidad)
#   modalidad 'total': el valor es por todo el grupo de ese tamaño.
# Solo se cargan los escalones inequívocos: cuando la columna «V MINIMO / 2 +»
# es MAYOR que el precio individual es el precio total para 2 personas; cuando
# es MENOR, la columna significa «valor mínimo» o «precio por persona» y la
# lista no dice cuál. Esos casos van a VALORES_MINIMOS y quedan por confirmar.
TARIFAS = [
    ('asesoria_usa', 1, 600000, 'total'), ('asesoria_usa', 3, 1500000, 'total'),
    ('asesoria_adelanto', 1, 1200000, 'total'), ('asesoria_adelanto', 2, 2200000, 'total'),
    ('asesoria_adelanto', 3, 3300000, 'total'), ('asesoria_adelanto', 4, 4400000, 'total'),
    ('adelantos', 1, 700000, 'total'), ('adelantos', 2, 1200000, 'total'),
    ('adelantos', 3, 1700000, 'total'), ('adelantos', 4, 2300000, 'total'),
    ('renovacion', 1, 500000, 'total'), ('renovacion', 2, 800000, 'total'),
    ('renovacion', 3, 1200000, 'total'), ('renovacion', 4, 2000000, 'total'),
    ('renovacion_completa', 1, 900000, 'total'), ('renovacion_completa', 2, 1600000, 'total'),
    ('renovacion_completa', 3, 2000000, 'total'), ('renovacion_completa', 4, 3100000, 'total'),
    # La lista dice $33.000.000 para 3 personas: error de digitación de $3.300.000. POR CONFIRMAR
    ('renovacion_premium', 1, 1200000, 'total'), ('renovacion_premium', 2, 2200000, 'total'),
    ('renovacion_premium', 3, 3300000, 'total'), ('renovacion_premium', 4, 4400000, 'total'),
    ('analisis_perfil', 1, 80000, 'total'),
    ('visa_usa_ninos', 1, 500000, 'total'), ('visa_usa_ninos', 2, 800000, 'total'),
    ('pasaporte', 1, 120000, 'total'), ('pasaporte', 2, 200000, 'total'),
    ('act_ds160', 1, 250000, 'total'), ('act_ds160', 2, 450000, 'total'),
    ('preparacion_entrevista', 1, 280000, 'total'),
    ('recoleccion_envio', 1, 120000, 'total'), ('recoleccion_envio', 2, 180000, 'total'),
    ('visa_clientes_internacional', 1, 1100000, 'total'), ('visa_clientes_internacional', 2, 2000000, 'total'),
    ('visa_clientes_internacional', 3, 2900000, 'total'), ('visa_clientes_internacional', 4, 3900000, 'total'),
    ('visa_canada', 1, 600000, 'total'),
    ('visa_uk', 1, 600000, 'total'),
    ('visa_australia', 1, 600000, 'total'),
    ('visa_japon', 1, 600000, 'total'),
    # 3 personas: la lista dice «400.00». No se carga hasta confirmar. POR CONFIRMAR
    ('visa_china_estandar', 1, 460000, 'total'), ('visa_china_estandar', 2, 850000, 'total'),
    ('visa_china_premium', 1, 800000, 'total'),
    ('visa_china_negocios', 1, 500000, 'total'), ('visa_china_negocios', 2, 960000, 'total'),
    ('visa_china_internacional', 1, 600000, 'total'), ('visa_china_internacional', 2, 1150000, 'total'),
    ('visa_vietnam', 1, 350000, 'total'), ('visa_vietnam', 2, 680000, 'total'),
    ('visa_canada_dubai', 1, 700000, 'total'), ('visa_canada_dubai', 2, 1300000, 'total'),
    ('entrega_documentos_ninos', 1, 350000, 'total'),
    # La lista dice $440.000 para 4 personas: error de digitación de $4.400.000. POR CONFIRMAR
    ('visa_premium_ninos', 1, 1200000, 'total'), ('visa_premium_ninos', 2, 2200000, 'total'),
    ('visa_premium_ninos', 3, 3300000, 'total'), ('visa_premium_ninos', 4, 4400000, 'total'),
]

# Columna «V MINIMO / 2 +» cuando es menor que el precio individual. Se guarda como
# valor mínimo de negociación del precio individual (no se inventa un precio de
# grupo). Si resulta ser «precio por persona para 2 o más», se convierte en
# escalón desde la administración. POR CONFIRMAR con la administradora.
VALORES_MINIMOS = {
    'asesoria_usa': 550000, 'preparacion_entrevista': 230000, 'visa_canada': 480000,
    'visa_uk': 480000, 'visa_australia': 500000, 'visa_japon': 280000,
    'visa_china_premium': 700000, 'entrega_documentos_ninos': 300000,
}

# Códigos del catálogo provisional que se sembró antes de tener la lista real.
# Se desactivan (no se borran: la trazabilidad no se pierde).
SERVICIOS_PROVISIONALES = ['usa_premium', 'usa_estandar', 'busqueda_cita_serv', 'pago_consular',
                           'envio_documentos', 'representacion', 'actualizacion_ds160',
                           'visa_china', 'visa_schengen']

# Parámetros del negocio, editables desde la administración
PARAMETROS = [
    ('cartera.plazo_saldo_dias', 30,
     ('Días desde la venta para pagar el saldo. Pasado este plazo el saldo está en mora. '
     'Respuesta de la administradora del 19/09/2026: el saldo se paga al agendar la cita y, '
     'si no se ha pagado al mes, está en mora.')),
    ('cartera.anticipos_porcentaje', [20, 80],
     'Porcentajes de anticipo con que el cliente puede iniciar el trámite.'),
    ('login.max_intentos', 5, ('Intentos fallidos antes de bloquear la cuenta (informativo: se '
                              'configura en el servidor).')),
]

CANALES = [
    ('recomendado', 'Recomendación'),
    ('instagram',   'Instagram'),
    ('influencer',  'Influencer'),
    ('tiktok',      'TikTok'),
    ('publicidad',  'Publicidad pagada'),
    ('no_aplica',   'No aplica'),
]

CATEGORIAS_GASTO = [
    ('mensajeria',   'Mensajería y envíos'),
    ('publicidad',   'Publicidad'),
    ('honorarios',   'Honorarios de apoyo'),
    ('diseno',       'Diseño'),
    ('tasas',        'Tasas y pagos consulares'),
    ('operativo',    'Gasto operativo'),
    ('otro',         'Otro'),
]

# Transiciones permitidas entre los 16 estados operativos.
# La tabla existía en el esquema y nunca se sembró: sin esto, RF-023
# (transiciones controladas) no tiene contra qué validar.
TRANSICIONES = [
    ('registrado',            'esperando_info'),
    ('registrado',            'excepcion'),
    ('esperando_info',        'info_incompleta'),
    ('esperando_info',        'info_en_revision'),
    ('esperando_info',        'excepcion'),
    ('info_incompleta',       'esperando_info'),
    ('info_incompleta',       'info_en_revision'),
    ('info_incompleta',       'excepcion'),
    ('info_en_revision',      'formulario_elaborando'),
    ('info_en_revision',      'info_incompleta'),
    ('info_en_revision',      'excepcion'),
    ('formulario_elaborando', 'formulario_enviado'),
    ('formulario_elaborando', 'excepcion'),
    ('formulario_enviado',    'pago_consular_pend'),
    ('formulario_enviado',    'formulario_elaborando'),
    ('pago_consular_pend',    'busqueda_cita'),
    ('pago_consular_pend',    'excepcion'),
    ('busqueda_cita',         'cita_confirmada'),
    ('busqueda_cita',         'excepcion'),
    ('cita_confirmada',       'preparacion'),
    ('cita_confirmada',       'checklist'),
    ('cita_confirmada',       'busqueda_cita'),      # reprogramación
    # La entrevista pasa estando aquí. Sin estas dos salidas había que volver a
    # «preparación» —que es lo que se hace ANTES— para poder decir en qué quedó.
    ('cita_confirmada',       'esperando_resultado'),  # contestan después
    ('cita_confirmada',       'con_resultado'),        # se lo dicen en la ventanilla
    ('preparacion',           'checklist'),
    ('preparacion',           'esperando_resultado'),
    ('checklist',             'esperando_resultado'),
    ('checklist',             'preparacion'),
    ('esperando_resultado',   'con_resultado'),
    ('con_resultado',         'entrega_documento'),
    ('con_resultado',         'finalizado'),
    ('entrega_documento',     'finalizado'),
    # Pausar: se puede desde cualquier estado no final y se vuelve a
    # cualquiera de ellos. No se asume por donde iba, porque la pausa puede
    # durar meses y al volver el tramite puede tener que retroceder.
    ('registrado',              'pausado'),
    ('esperando_info',          'pausado'),
    ('info_incompleta',         'pausado'),
    ('info_en_revision',        'pausado'),
    ('formulario_elaborando',   'pausado'),
    ('formulario_enviado',      'pausado'),
    ('pago_consular_pend',      'pausado'),
    ('busqueda_cita',           'pausado'),
    ('cita_confirmada',         'pausado'),
    ('preparacion',             'pausado'),
    ('checklist',               'pausado'),
    ('esperando_resultado',     'pausado'),
    ('con_resultado',           'pausado'),
    ('entrega_documento',       'pausado'),
    ('pausado',               'registrado'),
    ('pausado',               'esperando_info'),
    ('pausado',               'info_incompleta'),
    ('pausado',               'info_en_revision'),
    ('pausado',               'formulario_elaborando'),
    ('pausado',               'formulario_enviado'),
    ('pausado',               'pago_consular_pend'),
    ('pausado',               'busqueda_cita'),
    ('pausado',               'cita_confirmada'),
    ('pausado',               'preparacion'),
    ('pausado',               'checklist'),
    ('pausado',               'esperando_resultado'),
    ('pausado',               'con_resultado'),
    ('pausado',               'entrega_documento'),
    ('pausado',               'excepcion'),

    # Un trámite se daña TARDE. Hasta aquí solo se podía declarar la excepción
    # en los primeros estados —donde todavía no ha pasado nada— y no desde los
    # de más adelante, que es donde el cliente desiste porque le negaron la
    # cita, se le vence el pasaporte o no aparece el día de la entrevista. Sin
    # estas salidas, la única forma de cerrar uno de esos era pedirle a la
    # administradora que se saltara el proceso, y entonces lo normal del
    # negocio quedaba registrado como una excepción.
    ('formulario_enviado',    'excepcion'),
    ('cita_confirmada',       'excepcion'),
    ('preparacion',           'excepcion'),
    ('checklist',             'excepcion'),
    ('esperando_resultado',   'excepcion'),
    ('con_resultado',         'excepcion'),
    ('entrega_documento',     'excepcion'),

    # Y una salida DE la excepción. «Cancelado / no continuó / suspendido» es
    # un estado final, pero el cliente que aplazó en marzo vuelve en agosto: sin
    # esto el trámite quedaba enterrado para siempre y había que crear otro,
    # perdiendo el historial y contándolo dos veces. Se retoma pidiéndole otra
    # vez la información —los documentos y el DS-160 ya están vencidos— o se
    # cierra formalmente dejando el resultado registrado.
    ('excepcion',             'esperando_info'),
    ('excepcion',             'finalizado'),
]

# Transiciones que exigen checklist completo antes de avanzar (RN-05).
CON_CHECKLIST = {('checklist', 'esperando_resultado'), ('preparacion', 'esperando_resultado')}

# Campos obligatorios por transición (RF-023).
OBLIGATORIOS = {
    ('busqueda_cita', 'cita_confirmada'):     ['cita_fecha', 'sede_id'],
    ('esperando_resultado', 'con_resultado'): ['resultado', 'resultado_fecha'],
    # El atajo desde la cita exige lo mismo que el camino largo: si no, se
    # vuelve la puerta por la que entran trámites cerrados sin decir en qué
    # quedaron, que es justo lo que la exigencia existe para impedir.
    ('cita_confirmada', 'con_resultado'):     ['resultado', 'resultado_fecha'],
    ('con_resultado', 'finalizado'):          ['resultado'],
}


def paises_desde_datos(cur) -> None:
    """Países observados en las hojas 'País de la Cita' y '_Listas'."""
    NOMBRE = {
        'CO': 'Colombia', 'AE': 'Emiratos Árabes Unidos', 'ES': 'España', 'AT': 'Austria',
        'MX': 'México', 'FR': 'Francia', 'PA': 'Panamá', 'CN': 'China', 'VE': 'Venezuela',
        'AR': 'Argentina', 'PT': 'Portugal', 'AU': 'Australia', 'IT': 'Italia',
        'DE': 'Alemania', 'BE': 'Bélgica', 'PL': 'Polonia', 'GB': 'Reino Unido',
        'HU': 'Hungría', 'RO': 'Rumania', 'US': 'Estados Unidos', 'CA': 'Canadá',
        'JP': 'Japón', 'VN': 'Vietnam',
    }
    for iso, nombre in NOMBRE.items():
        cur.execute("""insert into paises (iso2, nombre) values (%s, %s)
                       on conflict (iso2) do nothing""", (iso, nombre))
    return len(NOMBRE)


# Sedes donde se atienden las citas. Salen de la columna «País de la Cita» de los
# archivos: Colombia (253), Dubái (8), China (5), España (5), y unas pocas más.
# La administradora las ajusta desde /admin.
SEDES = [
    ('CO', 'Embajada de EE. UU. en Bogotá', 'Bogotá'),
    ('CO', 'CAS Bogotá (huellas y foto)', 'Bogotá'),
    ('AE', 'Consulado de EE. UU. en Dubái', 'Dubái'),
    ('AE', 'Embajada de EE. UU. en Abu Dabi', 'Abu Dabi'),
    ('ES', 'Embajada de EE. UU. en Madrid', 'Madrid'),
    ('MX', 'Embajada de EE. UU. en Ciudad de México', 'Ciudad de México'),
    ('PA', 'Embajada de EE. UU. en Panamá', 'Panamá'),
    ('AR', 'Embajada de EE. UU. en Buenos Aires', 'Buenos Aires'),
    ('PT', 'Embajada de EE. UU. en Lisboa', 'Lisboa'),
    ('FR', 'Embajada de EE. UU. en París', 'París'),
    ('CN', 'Embajada de China en Bogotá', 'Bogotá'),
    ('AU', 'Centro de solicitudes de Australia', 'Bogotá'),
]

# Tipos de visa por país. Son los que aparecen en las ventas; se amplían desde /admin.
TIPOS_VISA = [
    ('US', 'B1B2', 'Turismo y negocios (B1/B2)'),
    ('US', 'F1', 'Estudiante (F1)'),
    ('US', 'J1', 'Intercambio (J1)'),
    ('CA', 'TRV', 'Visitante (TRV)'),
    ('GB', 'VISITANTE', 'Visitante estándar'),
    ('CN', 'L', 'Turismo (L)'),
    ('CN', 'M', 'Negocios (M)'),
    ('AU', 'V600', 'Visitante (subclase 600)'),
    ('JP', 'CORTA', 'Corta estadía'),
    ('VN', 'EVISA', 'Turismo (e-visa)'),
    ('ES', 'SCHENGEN', 'Schengen turismo (C)'),
]

# Checklists de documentos (RF-025). El checklist se exige antes de dejar avanzar
# el caso a «esperando resultado»: es lo que evita que alguien llegue a la
# entrevista sin un soporte.
#
# (código, nombre, país ISO2, tipo de visa, MODALIDAD, ítems)
# Al trámite se le aplica el más específico de los que encajan, y la modalidad
# pesa más que el tipo de visa (ver services/casos.py → checklist_de): lo que de
# verdad cambia la lista de papeles es si es primera vez, renovación o un menor.
CHECKLISTS = [
    # Sin modalidad a propósito: es la lista base de la B1/B2 y la que llevan
    # los 895 trámites que vienen de los archivos, donde la modalidad casi nunca
    # está registrada. Si pidiera modalidad «primera vez», todos esos caerían en
    # la lista general y perderían los soportes económicos.
    ('usa_primera_vez', 'Visa USA por primera vez', 'US', 'B1B2', None, [
        ('pasaporte', 'Pasaporte vigente (mínimo 6 meses)', True),
        ('foto', 'Foto reciente con las medidas del consulado', True),
        ('ds160', 'DS-160 diligenciado y enviado', True),
        ('tasa', 'Tasa consular pagada', True),
        ('cita_cas', 'Cita del CAS agendada', True),
        ('cita_consular', 'Cita consular agendada', True),
        ('soportes_economicos', 'Soportes económicos (extractos de 3 meses)', True),
        ('carta_laboral', 'Carta laboral o certificado de ingresos', True),
        ('vinculos', 'Soportes de vínculos con el país (propiedades, familia)', False),
    ]),
    # La renovación es una MODALIDAD, no un tipo de visa: se renueva una B1/B2
    # igual que una F1, y lo que cambia es que ya hay visa anterior y que el
    # consulado no vuelve a pedir los soportes económicos. Estaba sembrada como
    # «Estados Unidos, cualquier tipo de visa», y así se le aplicaba a los
    # trámites de primera vez que no tenían tipo de visa registrado: pedían la
    # visa anterior de alguien que nunca ha tenido visa (RF-025).
    ('usa_renovacion', 'Renovación de visa USA', 'US', None, 'renovacion', [
        ('pasaporte', 'Pasaporte vigente', True),
        ('visa_anterior', 'Visa anterior o pasaporte con la visa', True),
        ('foto', 'Foto reciente', True),
        ('ds160', 'DS-160 diligenciado y enviado', True),
        ('tasa', 'Tasa consular pagada', True),
        ('entrega', 'Formato de entrega de documentos', True),
    ]),
    # Los menores son el otro caso donde la lista cambia de verdad, y es la
    # modalidad la que lo dice. Va completa y no solo con «lo que se agrega»:
    # al trámite se le aplica un único checklist, el más específico, para que
    # «Pasaporte vigente» no salga tres veces.
    ('usa_menores', 'Visa USA para menores de edad', 'US', None, 'menores', [
        ('pasaporte', 'Pasaporte vigente del menor', True),
        ('registro_civil', 'Registro civil de nacimiento', True),
        ('autorizacion_padres', 'Autorización de los padres, autenticada en notaría', True),
        ('documento_padres', 'Documento de identidad de los dos padres', True),
        ('foto', 'Foto reciente con las medidas del consulado', True),
        ('ds160', 'DS-160 diligenciado y enviado', True),
        ('tasa', 'Tasa consular pagada', True),
        ('cita_consular', 'Cita consular agendada', True),
        ('visa_padres', 'Pasaporte o visa de los padres, si la tienen', False),
    ]),
    ('general', 'Documentos básicos', None, None, None, [
        ('pasaporte', 'Pasaporte vigente', True),
        ('foto', 'Foto reciente', True),
        ('formulario', 'Formulario del consulado diligenciado', True),
        ('tasa', 'Tasa consular pagada', True),
    ]),
]


def sembrar_sedes_y_visas(cur) -> tuple[int, int]:
    for iso, nombre, ciudad in SEDES:
        cur.execute("""insert into sedes (pais_id, nombre, ciudad)
                       select id, %s, %s from paises where iso2 = %s
                       and not exists (select 1 from sedes s where s.nombre = %s)""",
                    (nombre, ciudad, iso, nombre))
    for iso, codigo, nombre in TIPOS_VISA:
        cur.execute("""insert into tipos_visa (pais_id, codigo, nombre, activo)
                       select id, %s, %s, true from paises where iso2 = %s
                       and not exists (select 1 from tipos_visa t where t.codigo = %s and t.pais_id =
                                       (select id from paises where iso2 = %s))""",
                    (codigo, nombre, iso, codigo, iso))
    return len(SEDES), len(TIPOS_VISA)


def sembrar_checklists(cur) -> int:
    items = 0
    for codigo, nombre, pais, tipo_visa, modalidad, lista in CHECKLISTS:
        # La modalidad se reescribe en cada corrida, y no solo al insertar: en
        # producción estas filas ya están sembradas sin modalidad, y si no se
        # corrigen aquí el checklist de renovación sigue aplicándose a los
        # trámites de primera vez. Es el único campo de clasificación que se
        # actualiza; el código, que es la llave, no se toca nunca.
        #
        # Y se actualiza con `coalesce`, o sea SOLO si está vacío. Con
        # `excluded.modalidad_id` a secas lo reescribía en cada arranque, y
        # `arranque.sh` corre el sembrado cada vez que el contenedor levanta:
        # /admin deja clasificar un checklist por modalidad —la perilla que
        # acaba de volverse útil— y el siguiente despliegue la devolvía al valor
        # del código, sin error y sin aviso. Esto rellena lo que falte en
        # producción, que es lo que el sembrado tiene que hacer, y no le
        # deshace a nadie lo que configuró a mano. Es el único campo así:
        # pais_id y tipo_visa_id nunca se tocan en el update.
        cur.execute("""insert into checklists (codigo, nombre, pais_id, tipo_visa_id, modalidad_id, activo)
                       values (%s, %s, (select id from paises where iso2 = %s),
                               (select t.id from tipos_visa t join paises p on p.id = t.pais_id
                                where t.codigo = %s and p.iso2 = %s),
                               (select id from modalidades where codigo = %s), true)
                       on conflict (codigo) do update set
                         nombre = excluded.nombre,
                         modalidad_id = coalesce(checklists.modalidad_id,
                                                 excluded.modalidad_id)""",
                    (codigo, nombre, pais, tipo_visa, pais, modalidad))
        for orden, (item, texto, obligatorio) in enumerate(lista, 1):
            cur.execute("""insert into checklist_items (checklist_id, codigo, nombre, obligatorio, orden)
                           select id, %s, %s, %s, %s from checklists where codigo = %s
                           on conflict (checklist_id, codigo) do update set
                             nombre = excluded.nombre, obligatorio = excluded.obligatorio,
                             orden = excluded.orden""",
                        (item, texto, obligatorio, orden, codigo))
            items += 1
    return items


def sembrar_catalogo(cur) -> tuple[int, int, int]:
    """Servicios, tarifas y valores mínimos de la lista del 19/09/2026.
    Las tarifas anteriores de un mismo servicio se cierran un día antes de la
    lista nueva: el historial de precios se conserva (RN-07)."""
    for codigo, nombre, pais, tipo, crea, tasa, moneda, nota in SERVICIOS:
        cur.execute("""
            insert into servicios (codigo, nombre, pais_id, tipo, crea_casos,
                                   tasa_consular_valor, tasa_consular_moneda, tasa_consular_nota, activo)
            values (%s, %s, (select id from paises where iso2 = %s), %s, %s, %s, %s, %s, true)
            -- Solo si no existe, igual que los parámetros. Estaba con `do update
            -- set ... activo = true`, y `arranque.sh` siembra en CADA arranque
            -- del contenedor: en el plan gratuito eso no es una vez por
            -- despliegue, es cada vez que el servicio despierta de los quince
            -- minutos de sueño, o sea varias veces al día. Así que un servicio
            -- que la administradora desactivara volvía a aparecer, y un nombre
            -- que corrigiera volvía al del código, sin error y sin aviso.
            --
            -- Publicar una lista de precios nueva es un acto deliberado, no un
            -- efecto secundario de que el contenedor se despierte. Para eso está
            -- el panel, o una migración.
            on conflict (codigo) do nothing""",
                    (codigo, nombre, pais, tipo, crea, tasa, moneda, nota))
    cur.execute('update servicios set activo = false where codigo = any(%s)', (SERVICIOS_PROVISIONALES,))
    retirados = cur.rowcount

    cur.execute("""update tarifas set vigente_hasta = %s::date - 1
                   where vigente_hasta is null and vigente_desde < %s::date""",
                (FECHA_LISTA_PRECIOS, FECHA_LISTA_PRECIOS))
    for codigo, personas, valor, modalidad in TARIFAS:
        minimo = VALORES_MINIMOS.get(codigo) if personas == 1 else None
        cur.execute("""
            insert into tarifas (servicio_id, personas, valor, modalidad, valor_minimo, moneda, vigente_desde)
            select id, %s, %s, %s, %s, 'COP', %s::date from servicios where codigo = %s
            -- Igual que arriba, y acá cuesta menos de lo que parece: la llave
            -- incluye `vigente_desde`, así que una lista de precios nueva crea
            -- filas nuevas de todas formas. El `do update` solo pisaba cuando la
            -- fecha era la misma, o sea justo cuando alguien había corregido un
            -- valor a mano.
            on conflict (servicio_id, personas, vigente_desde) do nothing""",
                    (personas, valor, modalidad, minimo, FECHA_LISTA_PRECIOS, codigo))
    return len(SERVICIOS), len(TARIFAS), retirados


def sembrar_parametros(cur) -> int:
    for clave, valor, descripcion in PARAMETROS:
        # Solo si no existe: si la administradora ya lo cambió, no se pisa
        cur.execute("""insert into parametros (clave, valor, descripcion) values (%s, %s::jsonb, %s)
                       on conflict (clave) do nothing""", (clave, json.dumps(valor), descripcion))
    return len(PARAMETROS)



# La regla de comisión, tal como la dio la administradora el 03/10/2026 (D-03).
#
# Angie comisiona el 7 % del valor de la venta. Sobre sus primeras diez ventas
# de servicio premium del periodo se le paga el 10 %, y de la once en adelante
# vuelve al 7 %. La renovación no cuenta para esas diez. La comisión se gana
# cuando el cliente termina de pagar toda la venta, no al cerrarla. Y la base es
# solo el valor del servicio: la tasa consular es plata del consulado y la paga
# el cliente directamente allá.
#
# La regla vive en una fila y no en el código porque RN-07 exige que cada venta
# congele la regla que tenía ese día: si en enero cambia el porcentaje, las
# comisiones de octubre no se mueven.
# El correo identifica a la dueña. `None` significa que la regla es general a
# propósito —«y a los demás»— y no que le falte dueña.
COMISIONES = [
    # base='vendido' porque dijo «el 7 % del valor de la venta». Que la comisión
    # se GANE cuando el cliente termina de pagar es el disparador, no la base, y
    # va en `se_causa_con`. Que la tasa consular quede fuera tampoco cabe en la
    # columna: va en `excluye_de_la_base`.
    #
    # El escalón del 10 % es solo de Angie y solo sobre un servicio: «el servicio
    # de usa premium, solo ese es el que aplica para las 10 (no aplica renovación
    # premium o china premium)». Ese servicio es `asesoria_adelanto` —«Asesoría
    # USA + adelanto (Premium)»—, que es el más vendido del catálogo. La fila
    # `usa_premium` del catálogo viejo no es: no tiene ni una venta ni una tarifa.
    ('Angie — 7 % con escalón del 10 % en las primeras 10 USA premium',
     'angielorena221003@gmail.com', 'vendido', 7.0, 10, {
        'se_causa_con': 'pago_total',
        'porcentaje_base': 7.0,
        'porcentaje_meta': 10.0,
        'meta_cantidad': 10,
        'meta_periodo': 'mes',
        'servicios_que_cuentan_para_la_meta': ['asesoria_adelanto'],
        'servicios_excluidos_de_la_meta': ['renovacion', 'renovacion_premium',
                                           'visa_china_premium', 'visa_premium_ninos'],
        'excluye_de_la_base': ['recaudo_terceros'],
        'dicho_por': 'Administradora VisaNow, WhatsApp del 03/10 y del 07/10/2026 (D-03)',
    }),
    # «yas ponle el 4 % de la venta y a los demás» (07/10). Sin escalón: el del
    # 10 % «solo aplica para angie».
    ('Yas — 4 % del valor de la venta',
     'yasvic1212@gmail.com', 'vendido', 4.0, None, {
        'se_causa_con': 'pago_total',
        'porcentaje_base': 4.0,
        'excluye_de_la_base': ['recaudo_terceros'],
        'dicho_por': 'Administradora VisaNow, WhatsApp del 07/10/2026 (decisión D-03)',
    }),
    # «y a los demás»: quien venda y no tenga regla propia comisiona al 4 %. Es
    # la única regla sin dueña, y lo es a propósito.
    ('General — 4 % del valor de la venta para el resto del equipo',
     None, 'vendido', 4.0, None, {
        'se_causa_con': 'pago_total',
        'porcentaje_base': 4.0,
        'excluye_de_la_base': ['recaudo_terceros'],
        'es_la_general': True,
        'dicho_por': 'Administradora VisaNow, WhatsApp del 07/10/2026 (decisión D-03)',
    }),
]


def sembrar_comisiones(cur) -> int:
    """Siembra las reglas, cada una amarrada a su vendedora por correo.

    El correo lo dio la administradora y es único, así que identifica a la dueña
    sin adivinar. Hay dos casos distintos que no se pueden confundir:

    - **Regla de una persona** cuya usuaria todavía no existe: entra inactiva.
      Si quedara activa y sin dueña se volvería la regla general de todo el
      mundo, y le pagaría a cualquiera el escalón del 10 % de Angie.
    - **Regla general** (`correo = None`): no tiene dueña a propósito. Es la del
      4 % para «los demás», y tiene que quedar activa.
    """
    n = 0
    for nombre, correo, base, porcentaje, meta, definicion in COMISIONES:
        duena, activo = None, True
        if correo is not None:
            cur.execute('select id from usuarios where lower(email) = %s', (correo,))
            fila = cur.fetchone()
            duena = fila[0] if fila else None
            activo = duena is not None
            if duena is None:
                definicion = dict(definicion, inactiva_porque=(
                    f'Todavía no hay usuaria con el correo {correo}. Créela, asígnele '
                    f'esta regla y actívela: mientras tanto no comisiona nadie con ella.'))
        cur.execute("""insert into comisiones_reglas
                           (nombre, vendedor_id, base, porcentaje, meta_cantidad,
                            vigente_desde, definicion, activo)
                       values (%s, %s, %s, %s, %s, date '2026-01-01', %s::jsonb, %s)
                       on conflict do nothing""",
                    (nombre, duena, base, porcentaje, meta, json.dumps(definicion), activo))
        n += cur.rowcount
    return n


def _dar_permiso(cur, rol: str, permiso: str) -> int:
    cur.execute("""insert into roles_permisos (rol_id, permiso_id)
                   select r.id, p.id from roles r, permisos p
                   where r.codigo=%s and p.codigo=%s
                   on conflict do nothing""", (rol, permiso))
    return cur.rowcount


def sembrar_matriz(cur, permisos_nuevos: set[str]) -> tuple[int, str]:
    """Reparte los permisos entre los roles sin pisar lo que ya se configuró.

    Esto empezaba con «delete from roles_permisos» y volvía a insertar la MATRIZ
    de este archivo. Mientras la matriz solo se podía cambiar editando código
    daba igual; desde que la administradora la cambia desde la pantalla
    (RF-077), significaba que el próximo despliegue le deshacía la decisión sin
    avisarle: le devolvía al rol el permiso que le había quitado, y a la semana
    siguiente nadie entendía por qué el comercial volvió a ver los pagos. Es el
    mismo problema que ya se resolvió en alertas_tipos.

    Así que la MATRIZ es el punto de partida de una instalación nueva, no la
    verdad permanente:

    - Si la tabla está vacía, es la primera vez: se reparte la MATRIZ completa.
    - Si ya tiene filas, la matriz es de la administradora y el seed no la toca.
      Lo único que sigue haciendo es dar de alta los permisos que trae una
      versión nueva del sistema, y solo al rol administradora, que es el que los
      tiene todos: una función nueva no puede nacer sin nadie que la pueda usar,
      pero tampoco hay que repartirla a dedo desde aquí.
    """
    cur.execute('select count(*) from roles_permisos')
    if cur.fetchone()[0] == 0:
        n = 0
        for rol, modulos in MATRIZ.items():
            for modulo, acciones in modulos.items():
                for accion in (ACCIONES if acciones == 'todo' else acciones):
                    n += _dar_permiso(cur, rol, accion if modulo == 'extra'
                                      else f'{modulo}.{accion}')
        return n, 'instalación nueva: se repartió la matriz de la especificación'

    n = sum(_dar_permiso(cur, 'administradora', p) for p in sorted(permisos_nuevos))
    if n:
        return n, 'permisos nuevos de esta versión, para la administradora'
    return 0, 'ya configurada: no se toca'


def main() -> None:
    cargar_env()
    url = os.environ['DATABASE_URL'].replace('postgresql+psycopg://', 'postgresql://')
    with psycopg.connect(url) as con:
        cur = con.cursor()

        for codigo, nombre in ROLES:
            cur.execute("insert into roles (codigo, nombre) values (%s,%s) "
                        "on conflict (codigo) do nothing", (codigo, nombre))
        print(f'  roles                 {len(ROLES)}')

        # Qué permisos conocía la base ANTES de esta corrida: lo que aparezca
        # después es lo que trae esta versión del sistema, y es lo único que hay
        # que repartir. La propia tabla lleva la cuenta, sin marcas aparte.
        cur.execute('select codigo from permisos')
        conocidos = {c for (c,) in cur.fetchall()}

        n = 0
        for modulo in MODULOS:
            for accion in ACCIONES:
                cur.execute("""insert into permisos (codigo, nombre, modulo)
                               values (%s,%s,%s) on conflict (codigo) do nothing""",
                            (f'{modulo}.{accion}', f'{accion.capitalize()} {modulo}', modulo))
                n += 1
        for codigo, nombre, modulo in PERMISOS_EXTRA:
            cur.execute("""insert into permisos (codigo, nombre, modulo) values (%s,%s,%s)
                           on conflict (codigo) do nothing""", (codigo, nombre, modulo))
            n += 1
        print(f'  permisos              {n}')

        cur.execute('select codigo from permisos')
        nuevos = {c for (c,) in cur.fetchall()} - conocidos
        repartidos, porque = sembrar_matriz(cur, nuevos)
        print(f'  roles_permisos        {repartidos}  ({porque})')

        print(f'  paises                {paises_desde_datos(cur)}')

        for codigo, nombre in MODALIDADES:
            cur.execute("insert into modalidades (codigo,nombre) values (%s,%s) "
                        "on conflict (codigo) do nothing", (codigo, nombre))
        print(f'  modalidades           {len(MODALIDADES)}')

        servicios, tarifas, retirados = sembrar_catalogo(cur)
        print(f'  servicios             {servicios}  (lista de precios del {FECHA_LISTA_PRECIOS}; '
              f'{retirados} provisionales desactivados)')
        print(f'  tarifas               {tarifas}')
        print(f'  parametros            {sembrar_parametros(cur)}')
        sedes, visas = sembrar_sedes_y_visas(cur)
        print(f'  sedes                 {sedes}')
        print(f'  tipos_visa            {visas}')
        print(f'  checklist_items       {sembrar_checklists(cur)}')

        for codigo, nombre in CANALES:
            cur.execute("insert into canales (codigo,nombre) values (%s,%s) "
                        "on conflict (codigo) do nothing", (codigo, nombre))
        print(f'  canales               {len(CANALES)}')

        for codigo, nombre in MOTIVOS_PERDIDA:
            cur.execute("insert into motivos_perdida (codigo,nombre) values (%s,%s) "
                        "on conflict (codigo) do nothing", (codigo, nombre))
        print(f'  motivos_perdida       {len(MOTIVOS_PERDIDA)}')

        for codigo, nombre in MEDIOS_PAGO:
            cur.execute("insert into medios_pago (codigo,nombre) values (%s,%s) "
                        "on conflict (codigo) do nothing", (codigo, nombre))
        print(f'  medios_pago           {len(MEDIOS_PAGO)}')

        for banco in ('Bancolombia', 'Davivienda', 'Nequi'):
            cur.execute("""insert into bancos_cuentas (banco) select %s
                           where not exists (select 1 from bancos_cuentas where banco=%s)""",
                        (banco, banco))
        print('  bancos_cuentas        3')

        for codigo, nombre in CATEGORIAS_GASTO:
            cur.execute("insert into categorias_gasto (codigo,nombre) values (%s,%s) "
                        "on conflict (codigo) do nothing", (codigo, nombre))
        print(f'  categorias_gasto      {len(CATEGORIAS_GASTO)}')

        n = 0
        for origen, destino in TRANSICIONES:
            cur.execute("""insert into transiciones_operativas
                             (estado_origen_id, estado_destino_id, requiere_checklist, campos_obligatorios)
                           select o.id, d.id, %s, %s::jsonb
                           from estados_operativos o, estados_operativos d
                           where o.codigo=%s and d.codigo=%s
                           on conflict do nothing""",
                        ((origen, destino) in CON_CHECKLIST,
                         json.dumps(OBLIGATORIOS.get((origen, destino), [])),
                         origen, destino))
            n += cur.rowcount
        print(f'  transiciones          {n}')

        try:
            n = 0
            for codigo, nombre, entidad, valor, unidad, reps, rol, sev in ALERTAS:
                cur.execute("""insert into alertas_tipos
                                 (codigo, nombre, entidad, anticipacion_valor,
                                  anticipacion_unidad, repeticiones, destinatario_rol_id,
                                  canal, severidad)
                               select %s,%s,%s,%s,%s,%s::jsonb, r.id, 'interna', %s
                               from roles r where r.codigo = %s
                               on conflict (codigo) do nothing""",
                            (codigo, nombre, entidad, valor, unidad,
                             json.dumps(reps), sev, rol))
                n += cur.rowcount
            print(f'  alertas_tipos         {n}')
        except psycopg.errors.UndefinedTable:
            con.rollback()
            print('  alertas_tipos         (tabla con otro nombre, revisar 002_brechas.sql)')
        except psycopg.errors.UndefinedColumn as e:
            con.rollback()
            print(f'  alertas_tipos         (columnas distintas: {str(e).splitlines()[0][:60]})')

        try:
            print(f'  comisiones_reglas     {sembrar_comisiones(cur)}')
        except psycopg.errors.UndefinedTable:
            con.rollback()
            print('  comisiones_reglas     (tabla ausente)')

        con.commit()
    print('\nSeed completo.')


if __name__ == '__main__':
    main()
