import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import type { ColumnVisibilityState, SortingState } from '@tanstack/react-table'
import { useCliente } from '../api/ClienteContext'
import { buscarJson, enviarJson } from '../api/rest'

export type EstadoViewTabela = {
  filtros?: Record<string, string>
  sorting?: SortingState
  columnVisibility?: ColumnVisibilityState
}

export type ViewSalva = {
  id: string
  tela: string
  nome: string
  usuario: string
  compartilhada: boolean
  propria: boolean
  estado: EstadoViewTabela
  criado_em: string
  atualizado_em: string
}

export function useViewsSalvas(tela: string) {
  const { cliente } = useCliente()
  const queryClient = useQueryClient()
  const chave = ['views-salvas', tela, cliente?.token]

  const consulta = useQuery({
    queryKey: chave,
    enabled: Boolean(cliente),
    staleTime: 60_000,
    queryFn: ({ signal }) =>
      buscarJson<{ views: ViewSalva[] }>(cliente, `/views?tela=${encodeURIComponent(tela)}`, signal).then(r => r.views ?? []),
  })

  const criar = useMutation({
    mutationFn: (dados: { nome: string; compartilhada: boolean; estado: EstadoViewTabela }) =>
      enviarJson<{ view: ViewSalva }>(cliente, '/views', { tela, ...dados }, 'POST').then(r => r.view),
    onSuccess: (nova) => {
      queryClient.setQueryData<ViewSalva[]>(chave, atual => [...(atual ?? []), nova])
    },
  })

  const excluir = useMutation({
    mutationFn: (id: string) => enviarJson<{ ok: boolean }>(cliente, `/views/${encodeURIComponent(id)}`, {}, 'DELETE'),
    onSuccess: (_, id) => {
      queryClient.setQueryData<ViewSalva[]>(chave, atual => (atual ?? []).filter(v => v.id !== id))
    },
  })

  return {
    views: consulta.data ?? [],
    carregando: consulta.isPending,
    criarView: criar.mutateAsync,
    criando: criar.isPending,
    excluirView: excluir.mutateAsync,
    excluindo: excluir.isPending,
  }
}
