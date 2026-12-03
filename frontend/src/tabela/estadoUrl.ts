import { createParser, parseAsArrayOf, parseAsString } from 'nuqs'
import type { ColumnVisibilityState, SortingState } from '@tanstack/react-table'

/** Parser nuqs para ordenação TanStack Table na URL: "proximo:asc" ou "vencimento:desc". */
export const parseAsOrdenacao = createParser<SortingState>({
  parse(valor) {
    if (!valor) return null
    const partes = valor.split(',').map(p => p.trim()).filter(Boolean)
    const sorting: SortingState = []
    for (const parte of partes) {
      const [id, dir] = parte.split(':')
      if (!id) continue
      sorting.push({ id, desc: dir === 'desc' })
    }
    return sorting.length ? sorting : null
  },
  serialize(valor) {
    if (!valor?.length) return ''
    return valor.map(s => `${s.id}:${s.desc ? 'desc' : 'asc'}`).join(',')
  },
})

/** Parser nuqs para lista de colunas ocultas na URL: "responsavel,compromisso". */
export const parseAsColunasOcultas = parseAsArrayOf(parseAsString, ',')

export function serializarOrdenacao(sorting: SortingState): string {
  return parseAsOrdenacao.serialize(sorting)
}

export function lerOrdenacao(valor: string | undefined, padrao: SortingState): SortingState {
  if (!valor) return padrao
  return parseAsOrdenacao.parse(valor) ?? padrao
}

export function serializarColunasOcultas(visibilidade: ColumnVisibilityState): string {
  const ocultas = Object.entries(visibilidade)
    .filter(([, visivel]) => visivel === false)
    .map(([chave]) => chave)
    .sort()
  return ocultas.length ? parseAsColunasOcultas.serialize(ocultas) : ''
}

export function lerColunasOcultas(valor: string | undefined, padraoOcultas: string[] = []): ColumnVisibilityState {
  const lista = valor === undefined
    ? padraoOcultas
    : valor === '_' || valor === ''
      ? []
      : (parseAsColunasOcultas.parse(valor) ?? padraoOcultas)
  const vis: ColumnVisibilityState = {}
  for (const chave of lista) vis[chave] = false
  return vis
}
