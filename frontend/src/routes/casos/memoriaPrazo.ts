// Leitura da memória de cálculo que AtividadePublicacao grava nas observações de um prazo
// (frase de situação, "Publicação DJEN: <hash>" e o JSON na última linha). O texto fica como está
// no banco, porque o backend o lê (prazos_contraprova.ler_memoria); aqui só se monta a versão legível.

export type MemoriaPrazo = {
  publicacao?: string; link?: string | null; numero_processo?: string | null
  prazo_padrao?: string; contagem?: 'uteis' | 'corridos'; em_dobro?: boolean
  situacao_prazo?: 'revisado' | 'pendente_revisao'; data_final?: string | null; sugestao_data_final?: string | null
  quantidade_dias?: number | null; data_base?: string | null; termo_inicial?: string | null; regra?: string
  suspensao_cpc?: boolean; ajuste_manual?: boolean
  calendario?: { municipio?: string; tribunal?: string; anos?: number[]; fonte?: string; consultadoEm?: string; completo?: boolean; quantidade_impedimentos?: number } | null
}

const FRASES_SISTEMA = ['Prazo revisado antes da confirmação.', 'Pendente de revisão do prazo; sem vencimento confirmado.']
const SEMANA = ['dom.', 'seg.', 'ter.', 'qua.', 'qui.', 'sex.', 'sáb.']

/** Separa o texto livre da memória. Sem memória válida, devolve as observações intactas. */
export function separarObservacoes(observacoes: string | null | undefined): { texto: string; memoria: MemoriaPrazo | null } {
  const linhas = (observacoes ?? '').split('\n')
  for (let i = linhas.length - 1; i >= 0; i--) {
    const linha = linhas[i].trim()
    if (!linha.startsWith('{')) continue
    let memoria: unknown
    try { memoria = JSON.parse(linha) } catch { continue }
    // Mesmo critério do backend: só conta como memória com data_base e quantidade_dias.
    if (!memoria || typeof memoria !== 'object' || !(memoria as MemoriaPrazo).data_base || !(memoria as MemoriaPrazo).quantidade_dias) continue
    const texto = linhas.filter((l, j) => j !== i && !l.startsWith('Publicação DJEN: ') && !FRASES_SISTEMA.includes(l.trim())).join('\n').trim()
    return { texto, memoria: memoria as MemoriaPrazo }
  }
  return { texto: (observacoes ?? '').trim(), memoria: null }
}

/** "17/12/2026"; com `semana`, "qui., 17/12/2026". */
export function dataBr(iso: string | null | undefined, semana = false): string {
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(iso ?? '')
  if (!m) return ''
  const dia = `${m[3]}/${m[2]}/${m[1]}`
  return semana ? `${SEMANA[new Date(Date.UTC(+m[1], +m[2] - 1, +m[3])).getUTCDay()]}, ${dia}` : dia
}

/** Linhas curtas da memória, usadas no .ics (e espelhadas no backend para o Google Agenda). */
export function resumoMemoria(m: MemoriaPrazo): string[] {
  const c = m.calendario
  return [
    m.situacao_prazo === 'revisado' && m.data_final ? `Prazo revisado · vence ${dataBr(m.data_final, true)}` : 'Pendente de revisão · sem vencimento confirmado',
    [m.quantidade_dias && `${m.quantidade_dias} dias ${m.contagem === 'corridos' ? 'corridos' : 'úteis'}`, m.em_dobro ? 'em dobro' : 'contagem simples'].filter(Boolean).join(' · '),
    [m.data_base && `Disponibilizado em ${dataBr(m.data_base)}`, m.termo_inicial && `início em ${dataBr(m.termo_inicial)}`].filter(Boolean).join(' · '),
    c ? `Calendário ${[c.tribunal?.toUpperCase(), c.municipio].filter(Boolean).join('/')}${c.completo === false ? '; suspensões ainda não verificadas' : ''}` : '',
    m.link ? `Documento: ${m.link}` : '',
  ].filter(Boolean)
}

/** Observações para exportação: texto livre + resumo, sem JSON. */
export function observacoesLegiveis(observacoes: string | null | undefined): string {
  const { texto, memoria } = separarObservacoes(observacoes)
  return [...(memoria ? resumoMemoria(memoria) : []), texto].filter(Boolean).join('\n')
}
