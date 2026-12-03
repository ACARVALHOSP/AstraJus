import { buscarJson, type Credencial } from '../../api/rest'
import type { ParteCapa } from './dadosCapa'

export type Advogado = {
  nome?: string
  numero_oab?: string
  uf_oab?: string
  polo?: string
  advogado?: Omit<Advogado, 'advogado'>
}

export type Movimento = { nome?: string; dataHora?: string }

export type ValorFonte = { valor: unknown; origem?: string }

export type Capa = {
  aviso?: string
  nome_processo?: string | null
  tipo_justica?: string | null
  tribunal?: string | null
  classe?: string | null
  orgao_julgador?: string | null
  data_distribuicao?: string | null
  assuntos?: string[] | null
  cidade?: string | null
  uf?: string | null
  grau?: string | null
  nivel_sigilo?: string | number | null
  atualizado_em?: string | null
  consultado_em?: string | null
  editado_em?: string | null
  monitorando?: boolean
  partes?: ParteCapa[] | null
  advogados?: Advogado[] | null
  movimentos?: Movimento[] | null
  area_direito?: string | null
  magistrado?: string | null
  valor_causa?: number | null
  fase?: string | null
  status_processo?: string | null
  origens?: Record<string, string>
  valores_fonte?: Record<string, ValorFonte>
}

export const CAMPOS_MANUAIS = [
  ['area_direito', 'Área do direito'],
  ['magistrado', 'Magistrado'],
  ['valor_causa', 'Valor da causa'],
  ['fase', 'Fase'],
  ['status_processo', 'Status do processo'],
] as const

export type CampoManual = typeof CAMPOS_MANUAIS[number][0]
export type EdicaoCapa = Record<CampoManual, string>

export function urlCapa(casoId: string, numero: string): string {
  return `/casos/${encodeURIComponent(casoId)}/processos/${numero.replace(/\D/g, '')}/capa`
}

export function chaveCapa(token: string | undefined, casoId: string, numero: string) {
  return ['caso-capa', token, casoId, numero.replace(/\D/g, '')] as const
}

export function opcoesCapa(cliente: Credencial | null, casoId: string, numero: string) {
  const url = urlCapa(casoId, numero)
  return {
    queryKey: chaveCapa(cliente?.token, casoId, numero),
    enabled: Boolean(cliente),
    queryFn: ({ signal }: { signal: AbortSignal }) => buscarJson<Capa>(cliente, url, signal),
  }
}
