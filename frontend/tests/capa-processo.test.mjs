import test from 'node:test'
import assert from 'node:assert/strict'
import {
  abreviarNomeProcesso,
  clienteDaParte,
  dataCapa,
  dataHoraLocal,
  lerValor,
  marcarClientes,
  mascaraValor,
  poloDaParte,
  rotuloGrau,
  textoValor,
} from '../src/routes/casos/dadosCapa.ts'

test('identificação de cliente na parte respeita vínculo, CPF e unicidade', () => {
  const registros = [{ id: '1', nome: 'João Silva', cpf_cnpj: '123.456.789-01', perfil: 'cliente' }]
  assert.equal(clienteDaParte({ nome: ' JOAO  SILVA ' }, registros, ['1'])?.id, '1')
  assert.equal(clienteDaParte({ nome: 'João Silva' }, registros, []), undefined)
  assert.equal(clienteDaParte({ nome: 'João Silva' }, [...registros, { id: '2', nome: 'João Silva' }], ['1']), undefined)
  assert.equal(clienteDaParte({ nome: 'João Silva', cpf_cnpj: '99999999999' }, registros, ['1']), undefined)
  assert.equal(clienteDaParte({ nome: 'Outro nome', cpf_cnpj: '12345678901' }, registros, ['1'])?.id, '1')
  assert.equal(clienteDaParte({ cliente_id: '2', nome: 'João Silva' }, registros, ['1']), undefined)
  assert.equal(clienteDaParte({ nome: 'João Silva' }, [{ ...registros[0], perfil: 'parte_contraria' }], ['1']), undefined)
  assert.equal(clienteDaParte({ nome: '' }, registros, ['1']), undefined)
})

test('polos e datas da capa sem conversão de fuso', () => {
  assert.equal(poloDaParte({ polo: ' AT ' }), 'ativo')
  assert.equal(poloDaParte({ polo: 'P' }), 'passivo')
  assert.equal(poloDaParte({}), 'outro')
  assert.equal(dataCapa('20260102123456'), '02/01/2026')
  assert.equal(dataCapa('2026-01-02T00:00:00Z'), '02/01/2026')
  assert.equal(dataCapa(null), '')
  assert.equal(dataHoraLocal('2026-01-02T01:30:00+00:00', 'America/Sao_Paulo'), '01/01/2026, 22:30')
})

test('grau e abreviação do nome do processo', () => {
  assert.equal(rotuloGrau('G1'), '1º grau')
  assert.equal(rotuloGrau('g2'), '2º grau')
  assert.equal(rotuloGrau('G3'), 'Tribunal Superior')
  assert.equal(rotuloGrau('SUP'), 'Tribunal Superior')
  assert.equal(rotuloGrau('JE'), 'Juizado Especial')
  assert.equal(rotuloGrau('TR'), 'Turma Recursal')
  assert.equal(rotuloGrau('OUTRO'), 'OUTRO')
  assert.equal(rotuloGrau(''), '')

  // Regra das partes: até 2 por polo aparecem; acima disso, "e mais N".
  assert.deepEqual(abreviarNomeProcesso('Ana / Beto x Caio'), { curto: 'Ana / Beto x Caio', completo: 'Ana / Beto x Caio' })
  assert.deepEqual(abreviarNomeProcesso('Ana x Beto / Caio / Davi'), { curto: 'Ana x Beto e mais 2', completo: 'Ana x Beto / Caio / Davi' })
})

test('máscara e leitura de valor monetário', () => {
  assert.equal(textoValor(1234.56), '1.234,56')
  assert.equal(textoValor(null), '')
  assert.equal(mascaraValor('1234,5'), '1.234,5')
  assert.equal(mascaraValor('1234,567'), '1.234,56')
  assert.equal(lerValor('1.234,56'), 1234.56)
  assert.equal(lerValor(''), null)
  assert.equal(lerValor('abc'), undefined)
})

test('marcarClientes só infere pelo polo quando há uma única parte sem registro', () => {
  const tresPartes = [{ nome: 'Parte 1' }, { nome: 'Parte 2' }, { nome: 'Parte 3' }]
  const resVarios = marcarClientes(tresPartes, [], ['c1'], [{ cliente_id: 'c1', nome: 'Pendente' }])
  assert.equal(resVarios.partes.every(p => p.cliente === undefined), true)
  assert.deepEqual(resVarios.semParte, ['Pendente'])

  const umaParte = [{ nome: 'Parte Única' }]
  const resUm = marcarClientes(umaParte, [], ['c1'], [{ cliente_id: 'c1', nome: 'Pendente' }])
  assert.equal(resUm.partes[0].cliente, 'Pendente')
  assert.deepEqual(resUm.semParte, [])
})

test('sugerirFase: classe, grau e movimentações; sem pista, nada', async () => {
  const { sugerirFase } = await import('../src/routes/casos/dadosCapa.ts')
  assert.equal(sugerirFase({ classe: 'Cumprimento de Sentença', grau: 'G1' }).fase, 'Cumprimento de sentença')
  assert.equal(sugerirFase({ classe: 'Execução de Título Extrajudicial', grau: 'G1' }).fase, 'Execução')
  assert.equal(sugerirFase({ classe: 'Apelação Cível', grau: 'G2' }).fase, 'Recursal')
  assert.equal(sugerirFase({ classe: 'Procedimento Comum Cível', grau: 'G1', movimentos: [{ nome: 'Juntada de Petição', dataHora: '2026-01-01' }] }).fase, 'Conhecimento')
  const t = sugerirFase({ classe: 'Procedimento Comum Cível', grau: 'G1', movimentos: [{ nome: 'Transitado em Julgado', dataHora: '2026-10-02T10:00:00' }] })
  assert.equal(t.fase, 'Cumprimento de sentença')
  assert.match(t.motivo, /02\/10\/2026/)
  assert.equal(sugerirFase({}), null)
})

test('regra das partes: resumirPartes e tituloProcesso', async () => {
  const { resumirPartes, tituloProcesso } = await import('../src/utils/formatadores.ts')
  assert.equal(resumirPartes(['Ana', 'Beto']), 'Ana / Beto')
  assert.equal(resumirPartes(['Ana', 'Beto', 'Carla']), 'Ana e mais 2')
  assert.equal(resumirPartes(['Ana', 'Beto', 'Cárla'], ['CARLA']), 'Cárla e mais 2') // o cliente fica à vista
  assert.equal(tituloProcesso('ADELMO / ANA / BETO X SUPERMERCADO CUCA LTDA'), 'Adelmo e mais 2 x Supermercado Cuca Ltda')
  assert.equal(tituloProcesso('ROBERTA DE FáTIMA X Parte Passiva'), 'Roberta de Fátima x Parte Passiva')
  assert.equal(tituloProcesso(null), '')
})
