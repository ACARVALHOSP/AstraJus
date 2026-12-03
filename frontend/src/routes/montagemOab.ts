// Lógica pura da montagem do escritório pela OAB (sem imports, para os testes rodarem direto no Node).

type Publicacao = {
  caso_id?: string | null
  numero_processo?: string
  dados?: { numeroprocessocommascara?: string; siglaTribunal?: string; destinatarioadvogados?: Array<{ numero_oab?: string; uf_oab?: string }> }
}
export type ProcessoDaOab<T> = { numero: string; tribunal: string; publicacoes: T[] }

const iso = (d: Date) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
const semZeros = (oab: string | undefined) => String(oab ?? '').replace(/\D/g, '').replace(/^0+/, '')

/** Janelas mensais dos últimos `meses` até hoje: uma captura por mês mostra progresso e não perde tudo se uma falhar. */
export function janelasMensais(meses: number, hoje = new Date()): Array<{ inicio: string; fim: string }> {
  const fimDoDia = new Date(hoje.getFullYear(), hoje.getMonth(), hoje.getDate())
  const janelas: Array<{ inicio: string; fim: string }> = []
  let cursor = new Date(fimDoDia.getFullYear(), fimDoDia.getMonth() - meses, fimDoDia.getDate())
  while (cursor <= fimDoDia) {
    const fim = new Date(cursor.getFullYear(), cursor.getMonth() + 1, cursor.getDate() - 1)
    janelas.push({ inicio: iso(cursor), fim: iso(fim > fimDoDia ? fimDoDia : fim) })
    cursor = new Date(fim.getFullYear(), fim.getMonth(), fim.getDate() + 1)
  }
  return janelas
}

/** Publicações sem processo cadastrado em que esta OAB aparece como advogado, agrupadas por número CNJ
 *  (as com mais publicações primeiro). Publicação sem CNJ de 20 dígitos fica de fora. */
export function processosDaOab<T extends Publicacao>(publicacoes: T[], numeroOab: string, uf: string): ProcessoDaOab<T>[] {
  const grupos = new Map<string, ProcessoDaOab<T>>()
  for (const p of publicacoes) {
    const minha = (p.dados?.destinatarioadvogados ?? []).some(a =>
      semZeros(a.numero_oab) === semZeros(numeroOab) && (a.uf_oab ?? '').toUpperCase() === uf.toUpperCase())
    const numero = String(p.numero_processo || p.dados?.numeroprocessocommascara || '').replace(/\D/g, '')
    if (p.caso_id || !minha || numero.length !== 20) continue
    const grupo = grupos.get(numero) ?? { numero, tribunal: (p.dados?.siglaTribunal ?? '').toUpperCase(), publicacoes: [] }
    grupo.publicacoes.push(p)
    grupos.set(numero, grupo)
  }
  return [...grupos.values()].sort((a, b) => b.publicacoes.length - a.publicacoes.length)
}
