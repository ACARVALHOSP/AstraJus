// Qual minuta oferecer primeiro: a que combina com o prazo que a publicação abre. Sem combinação, não sugere nada
// (a pessoa escolhe na lista). Função pura, testada em tests/minuta-sugerida.test.mjs.
const PALAVRAS: Record<string, string[]> = {
  contestacao: ['contest'], replica: ['replic'], apelacao: ['apela'], contrarrazoes: ['contrarraz'],
  embargos_declaracao: ['embargos'], embargos_declaracao_je: ['embargos'], embargos_execucao: ['embargos'],
  agravo_instrumento: ['agravo'], agravo_interno: ['agravo'], recurso_inominado: ['inominad'], recurso_especial: ['especial'],
  impugnacao_cumprimento: ['impugn'], cumprimento_pagamento: ['cumprimento'], manifestacao: ['manifest'], documentos: ['manifest'],
}
// "Apelação" também aparece no nome das contrarrazões de apelação.
const EVITAR: Record<string, string[]> = { apelacao: ['contrarraz'] }
const sem = (s: string) => s.normalize('NFD').replace(/[̀-ͯ]/g, '').toLowerCase()

export function modeloSugerido(modelos: Array<{ id: number; nome: string }>, prazoId?: string | null): number | undefined {
  const palavras = prazoId ? PALAVRAS[prazoId] : undefined
  if (!palavras) return undefined
  const evitar = (prazoId && EVITAR[prazoId]) || []
  return modelos.find(m => {
    const nome = sem(m.nome)
    return palavras.some(p => nome.includes(p)) && !evitar.some(p => nome.includes(p))
  })?.id
}
