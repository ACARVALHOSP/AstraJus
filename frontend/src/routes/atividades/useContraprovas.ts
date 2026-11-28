import { useQuery } from '@tanstack/react-query'
import { useCliente } from '../../api/ClienteContext'
import { buscarJson } from '../../api/rest'

/** Conferência auxiliar do prazo: o servidor conta de novo e compara com a data lançada. Não é garantia. */
export type Contraprova = {
  atividade_id: number | string
  veredito: 'confere' | 'divergencia' | 'pendente' | 'sem_memoria' | 'sem_calendario'
  data_lancada?: string | null
  data_contraprova?: string | null
  mais_conservadora?: string | null
  ressalvas: string[]
  mensagem: string
}
type PrazoAtividade = { id: string | number; tipo: string; status?: string; data?: string | null }
const SEM_RESULTADO: Record<string, Contraprova> = {}

/** Contraprova dos prazos abertos da lista (até 100 por tela). Falhou ou demorou: a lista aparece como sempre, sem selo. */
export function useContraprovas(atividades: PrazoAtividade[]): Record<string, Contraprova> {
  const { cliente } = useCliente()
  const prazos = atividades.filter(a => a.tipo === 'prazo' && a.status !== 'concluida').slice(0, 100)
  const ids = prazos.map(a => a.id).join(',')
  const datas = prazos.map(a => a.data ?? '').join(',') // mudou a data, conferir de novo
  const consulta = useQuery({
    queryKey: ['contraprova', cliente?.token, ids, datas],
    enabled: Boolean(cliente) && prazos.length > 0,
    staleTime: 10 * 60 * 1000,
    retry: false,
    queryFn: ({ signal }) => buscarJson<{ contraprovas: Record<string, Contraprova> }>(cliente, `/atividades/contraprova?ids=${ids}`, signal).then(r => r.contraprovas),
  })
  return consulta.data ?? SEM_RESULTADO
}
