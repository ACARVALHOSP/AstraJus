import { useMemo, useState, type ReactNode } from 'react'
import type { SortingState } from '@tanstack/react-table'
import { AlertTriangle } from 'lucide-react'
import { Callout, Flex, Text, TextField } from '@radix-ui/themes'
import CabecalhoPagina from '../../CabecalhoPagina'
import Carregamento from '../../Carregamento'
import { useNavegacao } from '../../api/NavegacaoContext'
import { formatarMoeda } from '../../utils/formatadores'
import { useEstreita } from '../../utils/useEstreita'
import { TabelaDados, type ColunaMeta, type ColunaTabela } from '../../tabela'
import { useResumoFinanceiro } from './useResumoFinanceiro'
import type { ResumoProcesso } from './dadosResumo'
import './financeiro.scss'

/** Situação financeira de cada processo: honorários, custas, repasses e saldo. */
export default function PorProcesso({ abas }: { abas: ReactNode }) {
  const { resumo, carregando, erro, nomeCliente, tituloCaso } = useResumoFinanceiro()
  const { irPara } = useNavegacao()
  const estreita = useEstreita()
  const [busca, setBusca] = useState('')
  const [sorting, setSorting] = useState<SortingState>([{ id: 'saldo', desc: true }])
  const linhas = useMemo(() => {
    const termo = busca.trim().toLocaleLowerCase('pt-BR')
    const filtradas = (resumo?.processos ?? []).filter(p => !termo || `${tituloCaso(p.caso_id)} ${nomeCliente(p.cliente_id)}`.toLocaleLowerCase('pt-BR').includes(termo))
    const regra = sorting[0]
    if (!regra) return filtradas
    const fator = regra.desc ? -1 : 1
    return [...filtradas].sort((a, b) => {
      switch (regra.id) {
        case 'processo': return tituloCaso(a.caso_id).localeCompare(tituloCaso(b.caso_id), 'pt-BR') * fator
        case 'previsto': return (a.honorarios.previstos - b.honorarios.previstos) * fator
        case 'recebido': return (a.honorarios.recebidos - b.honorarios.recebidos) * fator
        case 'aberto': return (a.honorarios.em_aberto - b.honorarios.em_aberto) * fator
        case 'custas': return (a.custas.gastas - b.custas.gastas) * fator
        case 'cobrar': return (a.custas.a_reembolsar - b.custas.a_reembolsar) * fator
        case 'repasse': return (a.repasses.pendente - b.repasses.pendente) * fator
        case 'saldo': return (a.saldo - b.saldo) * fator
        default: return 0
      }
    })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [resumo, busca, sorting])
  const soma = (f: (p: ResumoProcesso) => number) => linhas.reduce((t, p) => t + f(p), 0)

  const colunasTabela: ColunaTabela<ResumoProcesso>[] = [
    {
      id: 'processo',
      header: 'Processo',
      cell: ({ row }) => {
        const p = row.original
        return (
          <>
            {p.caso_id
              ? <button type="button" className="fin-link" onClick={() => irPara('casos', { id: p.caso_id! })}>{tituloCaso(p.caso_id)}</button>
              : <Text size="2" weight="medium">Sem processo</Text>}
            <div className="fin-secundario">{nomeCliente(p.cliente_id)}</div>
          </>
        )
      },
    },
    { id: 'previsto', header: 'Previsto', meta: { monetaria: true } satisfies ColunaMeta, cell: ({ row }) => formatarMoeda(row.original.honorarios.previstos) },
    { id: 'recebido', header: 'Recebido', meta: { monetaria: true, className: 'fin-receita' } satisfies ColunaMeta, cell: ({ row }) => formatarMoeda(row.original.honorarios.recebidos) },
    {
      id: 'aberto',
      header: 'Em aberto',
      meta: { monetaria: true } satisfies ColunaMeta,
      cell: ({ row }) => (
        <>
          {formatarMoeda(row.original.honorarios.em_aberto)}
          {row.original.honorarios.vencidos > 0 && <div className="fin-secundario fin-alerta">{formatarMoeda(row.original.honorarios.vencidos)} vencidos</div>}
        </>
      ),
    },
    { id: 'custas', header: 'Custas', meta: { monetaria: true } satisfies ColunaMeta, cell: ({ row }) => formatarMoeda(row.original.custas.gastas) },
    {
      id: 'cobrar',
      header: 'A cobrar',
      meta: { monetaria: true } satisfies ColunaMeta,
      cell: ({ row }) => (
        <>
          {formatarMoeda(row.original.custas.a_reembolsar)}
          {row.original.custas.reembolso_pendente > 0 && <div className="fin-secundario">{formatarMoeda(row.original.custas.reembolso_pendente)} cobradas</div>}
        </>
      ),
    },
    { id: 'repasse', header: 'Repasse pend.', meta: { monetaria: true } satisfies ColunaMeta, cell: ({ row }) => formatarMoeda(row.original.repasses.pendente) },
    {
      id: 'saldo',
      header: 'Saldo',
      meta: { monetaria: true } satisfies ColunaMeta,
      cell: ({ row }) => (
        <span className={`fin-valor ${row.original.saldo < 0 ? 'fin-despesa' : 'fin-receita'}`}>
          {formatarMoeda(row.original.saldo)}
        </span>
      ),
    },
  ]

  return (
    <Flex direction="column" gap="5">
      <CabecalhoPagina titulo="Financeiro" abas={abas} descricao="Quanto cada processo rende e custa: honorários, custas adiantadas, repasses e saldo." />
      {erro && <Callout.Root color="red" size="1" role="alert"><Callout.Icon><AlertTriangle size={14} /></Callout.Icon><Callout.Text>{erro}</Callout.Text></Callout.Root>}
      {carregando && <Carregamento tipo="tabela" descricao="Carregando…" />}
      {resumo && <>
        <dl className="fin-resumo">
          <div><dt>Honorários a receber</dt><dd>{formatarMoeda(soma(p => p.honorarios.em_aberto))}</dd><p>{formatarMoeda(soma(p => p.honorarios.vencidos))} já vencidos</p></div>
          <div><dt>Honorários recebidos</dt><dd className="fin-receita">{formatarMoeda(soma(p => p.honorarios.recebidos))}</dd><p>de {formatarMoeda(soma(p => p.honorarios.previstos))} previstos</p></div>
          <div><dt>Custas a cobrar do cliente</dt><dd>{formatarMoeda(soma(p => p.custas.a_reembolsar))}</dd><p>{formatarMoeda(soma(p => p.custas.reembolso_pendente))} já cobradas e em aberto</p></div>
          <div><dt>Repasses pendentes</dt><dd className={soma(p => p.repasses.pendente) ? 'fin-despesa' : undefined}>{formatarMoeda(soma(p => p.repasses.pendente))}</dd><p>{formatarMoeda(soma(p => p.repasses.repassado))} já repassados</p></div>
        </dl>
        <div className="form-campo" style={{ maxInlineSize: 420 }}>
          <label className="form-campo-label" htmlFor="fin-proc-busca">Buscar</label>
          <TextField.Root id="fin-proc-busca" type="search" placeholder="Processo ou cliente" autoComplete="off" value={busca} onChange={e => setBusca(e.target.value)} />
        </div>
        {!linhas.length && <Text as="p" size="2" color="gray" role="status">{resumo.processos.length ? 'Nenhum processo encontrado.' : 'Nenhum lançamento vinculado a processos ainda.'}</Text>}
        {linhas.length > 0 && (estreita ? (
          <ul className="fin-cartoes">
            {linhas.map(p => (
              <li key={p.caso_id ?? 'sem-processo'} className="fin-cartao">
                {p.caso_id
                  ? <button type="button" className="fin-link" onClick={() => irPara('casos', { id: p.caso_id! })}>{tituloCaso(p.caso_id)}</button>
                  : <Text size="2" weight="medium">Sem processo</Text>}
                <Text size="2" color="gray">{nomeCliente(p.cliente_id)}</Text>
                <dl className="fin-mini">
                  <div><dt>Honorários em aberto</dt><dd>{formatarMoeda(p.honorarios.em_aberto)}</dd></div>
                  {p.honorarios.vencidos > 0 && <div><dt>Vencidos</dt><dd className="fin-despesa">{formatarMoeda(p.honorarios.vencidos)}</dd></div>}
                  <div><dt>Custas gastas</dt><dd>{formatarMoeda(p.custas.gastas)}</dd></div>
                  {p.custas.a_reembolsar > 0 && <div><dt>Custas a cobrar</dt><dd>{formatarMoeda(p.custas.a_reembolsar)}</dd></div>}
                  {p.repasses.pendente > 0 && <div><dt>Repasse pendente</dt><dd>{formatarMoeda(p.repasses.pendente)}</dd></div>}
                  <div><dt>Saldo</dt><dd className={p.saldo < 0 ? 'fin-despesa' : 'fin-receita'}>{formatarMoeda(p.saldo)}</dd></div>
                </dl>
              </li>
            ))}
          </ul>
        ) : (
          <TabelaDados
            dados={linhas}
            colunas={colunasTabela}
            getRowId={p => p.caso_id ?? 'sem-processo'}
            ariaLabel="Situação financeira por processo"
            className="fin-tabela"
            sorting={sorting}
            ordenacaoManual
            onSortingChange={atualizador => setSorting(typeof atualizador === 'function' ? atualizador(sorting) : atualizador)}
            atalhosTeclado={false}
            dicaAtalhos={false}
          />
        ))}
        <Text as="p" size="1" color="gray">Saldo = valores recebidos menos valores pagos (custas e repasses já quitados). Valores a receber ou a pagar não entram no saldo.</Text>
      </>}
    </Flex>
  )
}
