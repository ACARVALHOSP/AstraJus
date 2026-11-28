import assert from 'node:assert/strict'
import test from 'node:test'
import { ErroMCP } from '../src/api/mcpClient.ts'
import { esperaDaTentativa, tokenFoiRecusado } from '../src/api/reconexao.ts'

test('só o 401 faz o token ser esquecido', () => {
  assert.equal(tokenFoiRecusado(new ErroMCP(401, 'Token inválido')), true)
  for (const status of [0, 429, 500, 502, 503, 504, 404, 200]) assert.equal(tokenFoiRecusado(new ErroMCP(status, 'x')), false, String(status))
  assert.equal(tokenFoiRecusado(new Error('falha de rede')), false)
  assert.equal(tokenFoiRecusado(undefined), false)
})

test('a espera cresce e para em 30 segundos', () => {
  assert.deepEqual([1, 2, 3, 4, 5, 6, 20].map(esperaDaTentativa), [2000, 4000, 8000, 16000, 30000, 30000, 30000])
  assert.equal(esperaDaTentativa(0), 2000)
})
