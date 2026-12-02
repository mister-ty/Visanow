import type { Esquemas } from '../api/cliente'

export type FilaPagos = Esquemas['FilaPagosEntrada']

/** El nombre exacto de la hoja. Se lee SOLO esta.
 *
 *  No es una comodidad: las hojas `ADELANTOS` y `CLIENTES GENERAL` del mismo
 *  libro traen una columna `CONTRASEÑA` con las claves de los portales
 *  consulares en texto plano, y por D-09 eso no entra al sistema ni de paso.
 *  Leyendo solo PAGOS, esas columnas nunca salen del computador de quien sube
 *  el archivo: no viajan, no se guardan y no quedan en ningún registro. */
const HOJA = 'PAGOS'

// Encabezados normalizados (sin tildes, ni símbolos, ni mayúsculas) para que
// «F.PAGO» y «F PAGO» sean lo mismo.
const COLUMNAS: Record<string, string> = {
  cliente: 'cliente',
  servicio: 'servicio',
  cantidad: 'cantidad',
  valorcobrado: 'valor',
  fpago: 'fecha',
  vendedor: 'vendedor',
  medio: 'medio',
  banco: 'banco',
}

/** Los tres abonos de la hoja, cada uno con su fecha. La primera fecha es la
 *  misma `F.PAGO` que sirve de fecha de venta, que es como está armada la hoja. */
const ABONOS: [string, string][] = [
  ['fpago', 'abono1'],
  ['fpago2', 'abono2'],
  ['fpago3', 'abono3'],
]

const OBLIGATORIAS: Record<string, string> = {
  cliente: 'CLIENTE', valor: 'VALOR COBRADO', fecha: 'F.PAGO',
}

const normalizar = (t: string) =>
  t.normalize('NFD').replace(/[̀-ͯ]/g, '').toLowerCase().replace(/[^a-z0-9]/g, '')

const dos = (n: number) => String(n).padStart(2, '0')

/** Excel guarda las fechas como días desde 1899-12-30. Se leen como número y se
 *  arman con getters UTC: pasar por la zona del navegador correría el día. Acá
 *  solo interesa el día, no la hora: una venta tiene fecha, no momento. */
function aFecha(v: unknown): string | null {
  if (v === null || v === undefined || v === '') return null
  let fecha: Date | null = null
  if (typeof v === 'number') fecha = new Date(Math.round((v - 25569) * 86400 * 1000))
  else if (v instanceof Date) fecha = v
  else {
    const t = String(v).trim()
    const m = /^(\d{1,2})[/-](\d{1,2})[/-](\d{4})/.exec(t)
    if (m) return `${m[3]}-${dos(+m[2])}-${dos(+m[1])}`
    return /^\d{4}-\d{2}-\d{2}/.test(t) ? t.slice(0, 10) : null
  }
  if (Number.isNaN(fecha.getTime())) return null
  return `${fecha.getUTCFullYear()}-${dos(fecha.getUTCMonth() + 1)}-${dos(fecha.getUTCDate())}`
}

function aNumero(v: unknown): number | null {
  if (v === null || v === undefined || v === '') return null
  if (typeof v === 'number') return Number.isFinite(v) ? v : null
  // «$ 1.700.000» y «1,700,000»: se quita todo lo que no sea dígito
  const limpio = String(v).replace(/[^\d-]/g, '')
  if (limpio === '' || limpio === '-') return null
  const n = Number(limpio)
  return Number.isFinite(n) ? n : null
}

const aTexto = (v: unknown): string | null => {
  if (v === null || v === undefined) return null
  const t = String(v).trim()
  return t === '' ? null : t
}

export interface LecturaVentas {
  filas: FilaPagos[]
  /** Columnas obligatorias que el archivo no trae: avisar antes de mandar nada. */
  faltantes: string[]
  /** El libro no tiene la hoja PAGOS: casi siempre es que subieron otro archivo. */
  sinHoja: boolean
}

/** Lee la hoja PAGOS en el navegador. El archivo NO sube al servidor: solo
 *  viajan las filas de esa hoja, que es lo que el backend espera (RF-014). */
export async function leerExcelVentas(archivo: File): Promise<LecturaVentas> {
  // La librería se carga aquí y no arriba a propósito: pesa más de 900 kB y
  // solo la necesita esta pantalla.
  const XLSX = await import('xlsx')
  const libro = XLSX.read(await archivo.arrayBuffer(), { type: 'array' })
  const nombre = libro.SheetNames.find((n) => normalizar(n) === normalizar(HOJA))
  if (!nombre) return { filas: [], faltantes: [], sinHoja: true }

  const hoja = libro.Sheets[nombre]
  const crudas = XLSX.utils.sheet_to_json<unknown[]>(hoja, { header: 1, raw: true, defval: null })

  // El encabezado no siempre es la primera fila: estas hojas traen títulos
  // arriba. Se toma la primera con más de dos celdas con texto.
  let cabecera = -1
  for (let i = 0; i < Math.min(crudas.length, 10); i += 1) {
    const vivas = (crudas[i] ?? []).filter((c) => c !== null && String(c).trim() !== '')
    if (vivas.length > 2) { cabecera = i; break }
  }
  if (cabecera < 0) return { filas: [], faltantes: Object.values(OBLIGATORIAS), sinHoja: false }

  const encabezado = (crudas[cabecera] ?? []).map((c) => normalizar(String(c ?? '')))
  const indice = new Map<string, number>()
  encabezado.forEach((h, i) => {
    const campo = COLUMNAS[h]
    if (campo && !indice.has(campo)) indice.set(campo, i)
    if (!indice.has(`_${h}`)) indice.set(`_${h}`, i)
  })
  const faltantes = Object.entries(OBLIGATORIAS)
    .filter(([campo]) => !indice.has(campo)).map(([, etiqueta]) => etiqueta)

  const filas: FilaPagos[] = []
  crudas.slice(cabecera + 1).forEach((r, k) => {
    if (!r || r.every((c) => c === null || String(c).trim() === '')) return
    const v = (c: string) => (indice.has(c) ? r[indice.get(c)!] : null)
    const cruda = (c: string) => (indice.has(`_${c}`) ? r[indice.get(`_${c}`)!] : null)

    const abonos: [string | null, number | null][] = []
    ABONOS.forEach(([colFecha, colMonto]) => {
      const monto = aNumero(cruda(colMonto))
      if (monto) abonos.push([aFecha(cruda(colFecha)), monto])
    })

    filas.push({
      fila: cabecera + k + 2, // +2: la cabecera es 1-indexada y esta es la siguiente
      cliente: aTexto(v('cliente')),
      servicio: aTexto(v('servicio')),
      cantidad: aNumero(v('cantidad')),
      valor: aNumero(v('valor')),
      fecha: aFecha(v('fecha')),
      abonos,
      vendedor: aTexto(v('vendedor')),
      medio: aTexto(v('medio')),
      banco: aTexto(v('banco')),
    })
  })
  return { filas, faltantes, sinHoja: false }
}
