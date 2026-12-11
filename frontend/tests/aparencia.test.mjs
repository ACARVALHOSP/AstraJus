import test from 'node:test'
import assert from 'node:assert/strict'
import { visivelNosFundos, corDoEscritorio, corEfetiva, ehHexMarca, escalaDaMarca, razaoContraste, textoSobre } from '../src/aparencia.ts'

test('corDoEscritorio aceita nome da lista e hex; o resto vira vazio', () => {
  assert.equal(corDoEscritorio('teal'), 'teal')
  assert.equal(corDoEscritorio('#1A7F5C'), '#1a7f5c')
  for (const ruim of ['', 'azul', '#12345', 'url(x)', null, undefined, 7]) assert.equal(corDoEscritorio(ruim), '')
})

test('corEfetiva: escolha da pessoa vence o escritório; sem escolha vale o escritório; sem nada, índigo', () => {
  assert.deepEqual(corEfetiva('crimson', 'teal'), { nome: 'crimson', marca: null })
  assert.deepEqual(corEfetiva(null, 'teal'), { nome: 'teal', marca: null })
  assert.deepEqual(corEfetiva(null, '#1A7F5C'), { nome: 'indigo', marca: '#1a7f5c' })
  assert.deepEqual(corEfetiva(null, ''), { nome: 'indigo', marca: null })
  assert.deepEqual(corEfetiva('indigo', '#1a7f5c'), { nome: 'indigo', marca: null })
})

test('contraste e texto sobre a marca', () => {
  assert.ok(razaoContraste('#000000', '#ffffff') > 20)
  assert.equal(textoSobre('#1d4ed8'), '#ffffff')
  assert.equal(textoSobre('#facc15'), '#111111')
  assert.ok(visivelNosFundos('#1d4ed8'))
  assert.ok(!visivelNosFundos('#f5f5f5'))
  assert.ok(!visivelNosFundos('#0a0a0a'))
})

test('escalaDaMarca: passo 9 é a marca, 1 a 12 existem e o claro fica mais claro que o escuro', () => {
  const claro = escalaDaMarca('#1D4ED8', 'light'), escuro = escalaDaMarca('#1d4ed8', 'dark')
  for (const v of [claro, escuro]) {
    assert.equal(v['--accent-9'], '#1d4ed8')
    for (let i = 1; i <= 12; i++) { assert.ok(v[`--accent-${i}`], `--accent-${i}`); assert.ok(v[`--accent-a${i}`], `--accent-a${i}`) }
    assert.equal(v['--accent-contrast'], '#ffffff')
  }
  const luz = css => Number(/(\d+)%\)$/.exec(css)[1])
  assert.ok(luz(claro['--accent-2']) > 90 && luz(escuro['--accent-2']) < 20)
  assert.ok(luz(claro['--accent-12']) < 25 && luz(escuro['--accent-12']) > 85)
})

test('ehHexMarca', () => {
  assert.ok(ehHexMarca('#aBc123'))
  for (const ruim of ['aBc123', '#abc', '#abcdefg', '', null]) assert.ok(!ehHexMarca(ruim))
})

import { limitarEscala } from '../src/aparencia.ts'
test('limitarEscala limita à faixa, arredonda ao passo e ignora lixo', () => {
  assert.equal(limitarEscala(100), 100)
  assert.equal(limitarEscala('112'), 110)
  assert.equal(limitarEscala(10), 85)
  assert.equal(limitarEscala(500), 130)
  for (const ruim of ['abc', null, undefined, NaN, {}]) assert.equal(limitarEscala(ruim), 100)
})
