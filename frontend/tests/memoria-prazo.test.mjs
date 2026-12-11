import assert from 'node:assert/strict'
import test from 'node:test'
import { dataBr, observacoesLegiveis, resumoMemoria, separarObservacoes } from '../src/routes/casos/memoriaPrazo.ts'

const memoria = {
  publicacao: 'h1', link: 'https://eproc/doc', contagem: 'uteis', em_dobro: false, situacao_prazo: 'revisado',
  data_final: '2026-12-17', quantidade_dias: 5, data_base: '2026-12-09', termo_inicial: '2026-12-11',
  calendario: { municipio: 'Guarulhos', tribunal: 'tjsp', completo: false },
}
const obs = `Prazo revisado antes da confirmação.\nPublicação DJEN: h1\n${JSON.stringify(memoria)}`

test('separa memória e esconde as linhas do sistema', () => {
  assert.deepEqual(separarObservacoes(obs), { texto: '', memoria })
  assert.equal(separarObservacoes(`Juntar guia\n${obs}`).texto, 'Juntar guia')
})

test('sem memória válida, devolve o texto intacto', () => {
  assert.deepEqual(separarObservacoes('Nota\nPublicação DJEN: h1\n{"publicacao":"h1"}'), { texto: 'Nota\nPublicação DJEN: h1\n{"publicacao":"h1"}', memoria: null })
  assert.deepEqual(separarObservacoes(null), { texto: '', memoria: null })
  assert.equal(separarObservacoes('{quebrado\nok').memoria, null)
})

test('resumo legível', () => {
  assert.equal(dataBr('2026-12-17', true), 'qui., 17/12/2026')
  assert.deepEqual(resumoMemoria(memoria), [
    'Prazo revisado · vence qui., 17/12/2026', '5 dias úteis · contagem simples',
    'Disponibilizado em 09/12/2026 · início em 11/12/2026',
    'Calendário TJSP/Guarulhos; suspensões ainda não verificadas', 'Documento: https://eproc/doc',
  ])
  assert.equal(resumoMemoria({ ...memoria, situacao_prazo: 'pendente_revisao', data_final: null })[0], 'Pendente de revisão · sem vencimento confirmado')
  assert.ok(!observacoesLegiveis(obs).includes('{'))
})
