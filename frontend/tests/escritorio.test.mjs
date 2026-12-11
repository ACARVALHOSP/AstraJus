import assert from 'node:assert/strict'
import test from 'node:test'
import {
  camposAlterados, corpoDoForm, dimensoesLogo, erroArquivoLogo, formDoPerfil, iniciais, ultimaAlteracao,
} from '../src/routes/administracao/escritorio.ts'

const perfil = {
  nome: 'Guedes advogados', documento: '11222333000181', telefone: '51999998888', email: 'a@b.com', site: '',
  advogado_responsavel: 'ana', cor_principal: '#1a7f5c', cep: '90010000', logradouro: 'Rua A', numero: '1', complemento: '', bairro: 'Centro',
  cidade: 'Porto Alegre', uf: 'RS', atualizado_em: null, atualizado_por: null, tem_logo: false, logo_versao: null,
}

test('o formulário mostra máscaras e o corpo do envio volta a texto aparado', () => {
  const f = formDoPerfil(perfil)
  assert.equal(f.documento, '11.222.333/0001-81')
  assert.equal(f.telefone, '(51) 99999-8888')
  assert.equal(f.cep, '90010-000')
  assert.ok(!('tem_logo' in f) && !('atualizado_em' in f))
  const corpo = corpoDoForm({ ...f, nome: '  Guedes  ' })
  assert.equal(corpo.nome, 'Guedes')
  assert.equal(Object.keys(corpo).length, 14)
})

test('só conta como alterado o que mudou de verdade, ignorando espaços nas pontas', () => {
  const f = formDoPerfil(perfil)
  assert.deepEqual(camposAlterados(f, f), [])
  assert.deepEqual(camposAlterados({ ...f, nome: 'Guedes advogados ' }, f), [])
  assert.deepEqual(camposAlterados({ ...f, nome: 'Outro', uf: 'SP' }, f), ['nome', 'uf'])
})

test('iniciais do quadrado que substitui a logo', () => {
  assert.equal(iniciais('Guedes advogados'), 'GA')
  assert.equal(iniciais('Silva e Souza Advogados'), 'SS')
  assert.equal(iniciais('Souza'), 'SO')
  assert.equal(iniciais('   '), '?')
})

test('a logo só encolhe, mantém a proporção e respeita o maior lado', () => {
  assert.deepEqual(dimensoesLogo(200, 100), [200, 100])
  assert.deepEqual(dimensoesLogo(1024, 512), [512, 256])
  assert.deepEqual(dimensoesLogo(400, 2000, 500), [100, 500])
  assert.deepEqual(dimensoesLogo(5000, 1, 512), [512, 1])
})

test('arquivo de logo: só PNG ou JPG e tamanho razoável', () => {
  assert.equal(erroArquivoLogo({ type: 'image/png', size: 1000 }), null)
  assert.equal(erroArquivoLogo({ type: 'image/jpeg', size: 1000 }), null)
  assert.match(erroArquivoLogo({ type: 'image/svg+xml', size: 10 }), /PNG ou JPG/)
  assert.match(erroArquivoLogo({ type: 'image/png', size: 16 * 1024 * 1024 }), /grande demais/)
})

test('última alteração cita quem salvou quando é uma pessoa', () => {
  const nomeDe = l => (l === 'ana' ? 'Ana Admin' : l)
  assert.equal(ultimaAlteracao({ atualizado_em: null, atualizado_por: null }, nomeDe), 'Ainda não salvo.')
  assert.match(ultimaAlteracao({ atualizado_em: '2026-12-11T10:00:00+00:00', atualizado_por: 'usuario:ana' }, nomeDe), /por Ana Admin\.$/)
  assert.doesNotMatch(ultimaAlteracao({ atualizado_em: '2026-12-11T10:00:00+00:00', atualizado_por: 'bootstrap' }, nomeDe), /por /)
})
