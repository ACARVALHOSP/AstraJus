import assert from 'node:assert/strict'
import test from 'node:test'
import { janelasMensais, processosDaOab } from '../src/routes/montagemOab.ts'

test('janelas mensais cobrem o período inteiro, sem buraco nem sobreposição, até hoje', () => {
  const j = janelasMensais(3, new Date(2026, 11, 1))
  assert.deepEqual(j[0], { inicio: '2026-09-01', fim: '2026-09-30' })
  assert.deepEqual(j.at(-1), { inicio: '2026-12-01', fim: '2026-12-01' })
  assert.equal(j.length, 4)
  for (let i = 1; i < j.length; i++) {
    const anterior = new Date(j[i - 1].fim + 'T12:00:00'); anterior.setDate(anterior.getDate() + 1)
    assert.equal(j[i].inicio, anterior.toISOString().slice(0, 10))
  }
})

test('agrupa por CNJ só as publicações sem processo em que a OAB aparece', () => {
  const adv = (numero_oab, uf_oab = 'SP') => ({ destinatarioadvogados: [{ numero_oab, uf_oab }] })
  const pubs = [
    { hash: 'a', numero_processo: '10063142720238260005', dados: { ...adv('0123456'), siglaTribunal: 'tjsp' } },
    { hash: 'b', numero_processo: '1006314-27.2023.8.26.0005', dados: adv('123456') },
    { hash: 'c', numero_processo: '10000000020248260100', dados: adv('123456') },
    { hash: 'd', numero_processo: '10000000020248260101', dados: adv('123456'), caso_id: 'x' },   // já cadastrado
    { hash: 'e', numero_processo: '10000000020248260102', dados: adv('123456', 'RJ') },            // outra UF
    { hash: 'f', numero_processo: '10000000020248260103', dados: adv('999') },                     // outro advogado
    { hash: 'g', numero_processo: '123', dados: adv('123456') },                                   // sem CNJ
  ]
  const r = processosDaOab(pubs, '123456', 'sp')
  assert.deepEqual(r.map(p => [p.numero, p.publicacoes.map(x => x.hash)]),
    [['10063142720238260005', ['a', 'b']], ['10000000020248260100', ['c']]])
  assert.equal(r[0].tribunal, 'TJSP')
})
