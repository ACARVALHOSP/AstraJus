import assert from 'node:assert/strict'
import test from 'node:test'
import { filtrarPrazos, OPCOES_PRAZO, rotuloDoPrazo, tituloDoPrazo } from '../src/routes/publicacoes-oab/prazosAutocomplete.ts'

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
