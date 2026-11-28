// Gera test_dados/prazos_paridade.json: casos de cálculo de prazo feitos pelo prazos.ts da tela, para o Python
// (prazos_contraprova.py) provar que conta igual. Rode: node --experimental-strip-types scripts/gerar_paridade_prazos.mjs
import { writeFileSync, mkdirSync } from 'node:fs'
import { calcularPrazo } from '../frontend/src/routes/publicacoes-oab/prazos.ts'

const feriados = ['2026-01-01', '2026-02-16', '2026-02-17', '2026-04-03', '2026-04-21', '2026-05-01', '2026-06-04', '2026-09-07',
  '2026-10-12', '2026-11-02', '2026-11-20', '2026-12-25', '2027-01-01', '2027-02-08', '2027-02-09']
const impedimentos = [
  ...feriados.map(d => ({ inicio: d, fim: d })),
  { inicio: '2026-03-10', fim: '2026-03-11', tipo: 'suspensao' },
  { inicio: '2026-11-23', fim: '2026-11-24', tipo: 'suspensao' },
]
const calendario = { municipio: 'Teste', tribunal: 'tjsp', anos: [2026, 2027], fonte: 'teste', consultadoEm: '2026-01-01', completo: true,
  impedimentos: impedimentos.map(i => ({ ...i, descricao: 'teste' })) }

const casos = []
function adicionar(entrada) {
  const r = calcularPrazo(entrada.base, entrada.dias, entrada.regra, calendario, entrada.suspensao_cpc,
    { contagem: entrada.contagem, emDobro: entrada.em_dobro, consulta: entrada.consulta })
  casos.push({ entrada: { ...entrada, impedimentos }, saida: { termo_inicial: r.termoInicial, data_final: r.dataFinal, prorrogado: r.prorrogado } })
}
const bases = ['2026-03-04', '2026-03-06', '2026-04-02', '2026-12-10', '2026-12-18', '2026-11-19', '2026-01-14', '2026-11-30']
let i = 0
for (const regra of ['dje', 'portal', 'inicio']) for (const contagem of ['uteis', 'corridos']) for (const em_dobro of [false, true]) for (const suspensao_cpc of [false, true]) {
  for (const k of [0, 3, 5]) {
    const base = bases[(i + k) % bases.length]
    adicionar({ base, dias: [5, 10, 15, 30][(i + k) % 4], regra, contagem, em_dobro, suspensao_cpc })
  }
  i++
}
// Portal: com consulta dentro dos 10 dias, em fim de semana, fora da janela e na data do envio.
for (const consulta of ['2026-03-06', '2026-03-07', '2026-03-12', '2026-03-20', '2026-03-04']) {
  adicionar({ base: '2026-03-04', dias: 15, regra: 'portal', contagem: 'uteis', em_dobro: false, suspensao_cpc: false, consulta })
}
// Suspensões listadas dentro da contagem, em corridos e em úteis.
for (const contagem of ['uteis', 'corridos']) adicionar({ base: '2026-03-09', dias: 5, regra: 'inicio', contagem, em_dobro: false, suspensao_cpc: false })
// Vencimento caindo em fim de semana e em feriado, em dias corridos (prorrogação).
adicionar({ base: '2026-04-06', dias: 15, regra: 'inicio', contagem: 'corridos', em_dobro: false, suspensao_cpc: false })
adicionar({ base: '2026-04-03', dias: 18, regra: 'inicio', contagem: 'corridos', em_dobro: false, suspensao_cpc: false })
mkdirSync('test_dados', { recursive: true })
writeFileSync('test_dados/prazos_paridade.json', JSON.stringify(casos, null, 1) + '\n')
console.log(casos.length, 'casos')
