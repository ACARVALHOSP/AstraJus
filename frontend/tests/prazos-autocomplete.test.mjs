import assert from 'node:assert/strict'
import test from 'node:test'
import { ehJusticaDoTrabalho, filtrarPrazos, OPCOES_PRAZO, prazoDaPublicacao, rotuloDoPrazo, tituloDoPrazo } from '../src/routes/publicacoes-oab/prazosAutocomplete.ts'

test('sem texto: os mais usados e "Outro"', () => {
  const r = filtrarPrazos('')
  assert.equal(r.length, 16)
  assert.equal(r[0].id, 'contestacao')
  assert.equal(r.at(-1).id, 'outro')
})

test('acha sem acento, sem maiúscula e com as palavras em qualquer ordem', () => {
  assert.equal(filtrarPrazos('contestacao')[0].id, 'contestacao')
  assert.equal(filtrarPrazos('CONTESTAÇÃO')[0].id, 'contestacao')
  const ids = filtrarPrazos('declaração embargos').map(o => o.id)
  assert.ok(ids.includes('embargos_declaracao'))
})

test('quem começa pelo texto vem antes', () => {
  const r = filtrarPrazos('apelacao')
  assert.equal(r[0].id, 'apelacao')
})

test('procura também na base legal e respeita o limite', () => {
  assert.ok(filtrarPrazos('art. 335').some(o => o.id === 'contestacao'))
  assert.ok(filtrarPrazos('prazo', 5).length <= 5)
  assert.deepEqual(filtrarPrazos('zzzzzz'), [])
})

test('ids únicos e "Outro" por último', () => {
  const ids = OPCOES_PRAZO.map(o => o.id)
  assert.equal(new Set(ids).size, ids.length)
  assert.equal(ids.at(-1), 'outro')
})

test('o título vira o tipo escolhido, menos em "Outro"', () => {
  assert.equal(tituloDoPrazo('contestacao'), 'Contestação')
  assert.equal(tituloDoPrazo('replica'), 'Réplica')
  assert.equal(tituloDoPrazo('outro'), null)
  assert.equal(tituloDoPrazo('nao-existe'), null)
  assert.equal(rotuloDoPrazo('apelacao'), 'Apelação')
})

const triagem = (valor, faixa = 'revisar') => ({ prazo_padrao: { valor, confianca: 0.7 }, faixas: { prazo_padrao: faixa } })

test('prazo da publicação: triagem confiável vence o texto; triagem baixa cai no texto', () => {
  const texto = 'Intime-se a ré para apresentar contestação.'
  assert.equal(prazoDaPublicacao(texto, triagem('impugnacao_cumprimento')), 'impugnacao_cumprimento')
  assert.equal(prazoDaPublicacao(texto, triagem('impugnacao_cumprimento', 'baixa')), 'contestacao')
  assert.equal(prazoDaPublicacao(texto, null), 'contestacao')
})

test('Justiça do Trabalho: troca pelo prazo da CLT ou não sugere', () => {
  assert.ok(ehJusticaDoTrabalho('trt2') && ehJusticaDoTrabalho('TST') && !ehJusticaDoTrabalho('tjsp'))
  assert.equal(prazoDaPublicacao('', triagem('impugnacao_cumprimento'), 'trt2'), 'clt-21')
  assert.equal(prazoDaPublicacao('', triagem('apelacao'), 'trt15'), 'clt-8')
  assert.equal(prazoDaPublicacao('apresentar contestação', null, 'trt2'), null)
  assert.equal(prazoDaPublicacao('apresentar contestação', null, 'tjsp'), 'contestacao')
})
