// Busca do "Tipo de prazo": os 15 mais usados, os prazos das tabelas do CPC, da CLT e do CPP e "Outro".
// Função pura (sem React), testada em tests/prazos-autocomplete.test.mjs.
import { PRAZOS_PADRAO } from './prazos.ts'
import { PRAZOS_CATALOGO, ROTULO_RAMO } from './prazosCatalogo.ts'

export type OpcaoPrazo = { id: string; rotulo: string; detalhe: string; grupo: string; busca: string }

const sem = (s: string) => s.normalize('NFD').replace(/[̀-ͯ]/g, '').toLowerCase()
const dias = (n: number, contagem: 'uteis' | 'corridos') => `${n} dia${n === 1 ? '' : 's'} ${contagem === 'uteis' ? 'úteis' : 'corridos'}`

export const ID_OUTRO = 'outro'
const GRUPO_MAIS_USADOS = 'Mais usados (CPC e Juizado Especial)'
export const OPCOES_PRAZO: readonly OpcaoPrazo[] = (() => {
  const vistos = new Set<string>()
  const lista: OpcaoPrazo[] = [
    ...PRAZOS_PADRAO.map(p => ({ id: p.id, rotulo: p.rotulo, detalhe: `${dias(p.dias, 'uteis')} (${p.base})`, grupo: GRUPO_MAIS_USADOS, busca: sem(`${p.rotulo} ${p.base}`) })),
    ...PRAZOS_CATALOGO.map(p => ({ id: p.id, rotulo: p.rotulo, detalhe: `${dias(p.dias, p.contagem)} (${p.base})`, grupo: `${ROTULO_RAMO[p.ramo]}: ${p.grupo}`, busca: sem(`${p.rotulo} ${p.base} ${p.grupo}`) })),
  ].filter(o => (vistos.has(o.id) ? false : (vistos.add(o.id), true)))
  return [...lista, { id: ID_OUTRO, rotulo: 'Outro (informar os dias)', detalhe: '', grupo: '', busca: 'outro informar os dias' }]
})()

/** Opções que contêm TODAS as palavras digitadas (sem acento, em qualquer ordem). Quem começa pelo texto vem primeiro.
 *  Sem texto: os mais usados e "Outro". */
export function filtrarPrazos(texto: string, limite = 12): OpcaoPrazo[] {
  const palavras = sem(texto).split(/\s+/).filter(Boolean)
  if (!palavras.length) return [...OPCOES_PRAZO.filter(o => o.grupo === GRUPO_MAIS_USADOS), OPCOES_PRAZO[OPCOES_PRAZO.length - 1]]
  const achadas = OPCOES_PRAZO.filter(o => palavras.every(p => o.busca.includes(p)))
  const comeca = (o: OpcaoPrazo) => (sem(o.rotulo).startsWith(palavras[0]) ? 0 : 1)
  return achadas.map((o, i) => ({ o, i })).sort((a, b) => comeca(a.o) - comeca(b.o) || a.i - b.i).slice(0, limite).map(x => x.o)
}

/** Título que a atividade ganha ao escolher o tipo de prazo; "Outro" não mexe no título. */
export const tituloDoPrazo = (id: string): string | null => (id === ID_OUTRO ? null : (OPCOES_PRAZO.find(o => o.id === id)?.rotulo ?? null))

export const rotuloDoPrazo = (id: string): string => OPCOES_PRAZO.find(o => o.id === id)?.rotulo ?? ''
