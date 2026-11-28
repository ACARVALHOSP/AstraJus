import assert from 'node:assert/strict'
import test from 'node:test'
import { modeloSugerido } from '../src/routes/publicacoes-oab/minutaSugerida.ts'

const MODELOS = [
  { id: 1, nome: 'Minuta - Manifestação simples' },
  { id: 2, nome: 'Minuta - Contestação' },
  { id: 3, nome: 'Minuta - Contrarrazões de apelação' },
  { id: 4, nome: 'Minuta - Apelação' },
  { id: 5, nome: 'Minuta - Réplica' },
]

test('sugere a minuta pelo prazo que a publicação abre', () => {
  assert.equal(modeloSugerido(MODELOS, 'contestacao'), 2)
  assert.equal(modeloSugerido(MODELOS, 'replica'), 5)
  assert.equal(modeloSugerido(MODELOS, 'manifestacao'), 1)
  assert.equal(modeloSugerido(MODELOS, 'documentos'), 1)
})

test('apelação não leva às contrarrazões, que também citam "apelação"', () => {
  assert.equal(modeloSugerido(MODELOS, 'apelacao'), 4)
  assert.equal(modeloSugerido(MODELOS, 'contrarrazoes'), 3)
  assert.equal(modeloSugerido([MODELOS[2]], 'apelacao'), undefined)
})

test('sem prazo, prazo desconhecido ou sem minuta parecida, não sugere', () => {
  assert.equal(modeloSugerido(MODELOS, undefined), undefined)
  assert.equal(modeloSugerido(MODELOS, null), undefined)
  assert.equal(modeloSugerido(MODELOS, 'nenhum'), undefined)
  assert.equal(modeloSugerido([MODELOS[0]], 'contestacao'), undefined)
})
