import LinhaFiltros from '../LinhaFiltros'
import CabecalhoPagina from '../CabecalhoPagina'
import Paginacao, { paginaPara, POR_PAGINA } from '../Paginacao'
import { ordenarLista } from '../OrdenacaoColunas'
import AcoesTabela from '../AcoesTabela'
import Carregamento from '../Carregamento'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { ColumnVisibilityState, RowSelectionState, SortingState } from '@tanstack/react-table'
import { useQueryClient } from '@tanstack/react-query'
import { useCasos, useClientes, useLancamentos, useNomePessoa } from '../api/consultas'
import { AlertTriangle, ChevronLeft, ChevronRight, Download, Info, PanelRight } from 'lucide-react'
import { AlertDialog, Badge, Button, Callout, Checkbox, Flex, IconButton, Select, Tabs, Text, TextField } from '@radix-ui/themes'
import { useCliente } from '../api/ClienteContext'
import { useNavegacao } from '../api/NavegacaoContext'
import { useFiltrosUrl } from '../api/useFiltrosUrl'
import { ErroMCP } from '../api/mcpClient'
import { enviarJson } from '../api/rest'
import { dataCurta, formatarMoeda, formatarNomeExibicao, isoLocal } from '../utils/formatadores'
import { useEstreita } from '../utils/useEstreita'
import { baixarCsv } from '../utils/csv'
import { useAvisos } from '../Avisos'
import {
  BarraLoteFlutuante,
  BarraViews,
  lerColunasOcultas,
  lerOrdenacao,
  SeletorColunasTabela,
  serializarColunasOcultas,
  serializarOrdenacao,
  SplitViewTabela,
  TabelaDados,
  useViewsSalvas,
  type ColunaMeta,
  type ColunaTabela,
  type ViewPadrao,
  type ViewSalva,
} from '../tabela'
import NovoLancamentoModal, { ROTULO_TIPO_LANCAMENTO, type Predefinido, type TipoLancamento } from './financeiro/NovoLancamentoModal'
import PorProcesso from './financeiro/PorProcesso'
import Inadimplencia from './financeiro/Inadimplencia'
import Contratos from './financeiro/Contratos'
import {
  calcularKpis, calcularTotais, contarPorSituacao, doPeriodo as lancamentosDoPeriodo, filtrarLancamentos, idsReembolsados,
  mesSomado, ORDEM_SITUACAO, partesDescricao, relativo, responsaveisDe, rotuloMes, situacaoDe, somar as soma,
  type Direcao, type Lancamento, type Situacao,
} from './financeiro/lancamentos'
import './financeiro/financeiro.scss'

const ORDEM_PADRAO_FIN: SortingState = [{ id: 'vencimento', desc: false }]
const COLUNAS_OPCIONAIS_FIN = [
  { id: 'cliente', rotulo: 'Cliente' },
  { id: 'situacao', rotulo: 'Situação' },
]

type Cliente = { id: string; nome?: string }
type Caso = { id: string; titulo?: string }
const SEM_CLIENTES: Cliente[] = []
const SEM_CASOS: Caso[] = []
type Atalho = '' | Situacao
type AbaFinanceiro = 'lancamentos' | 'processos' | 'inadimplencia' | 'contratos'
const ABAS_FINANCEIRO: AbaFinanceiro[] = ['lancamentos', 'processos', 'inadimplencia', 'contratos']

// Lançamentos, situação por processo, inadimplência e contratos: quatro visões do mesmo financeiro.
export default function Financeiro() {
  const { consumirPayload, versaoNavegacao, sincronizarUrl } = useNavegacao()
  const [aba, setAba] = useState<AbaFinanceiro>('lancamentos')
  const [novoContrato, setNovoContrato] = useState<{ clienteId?: string } | null>(null)
  const consumirNovoContrato = useCallback(() => setNovoContrato(null), [])
  const versaoLida = useRef(-1)
  useEffect(() => {
    if (versaoLida.current === versaoNavegacao) return // evita reler no StrictMode
    versaoLida.current = versaoNavegacao
    // Atalhos de outras telas (ex.: o resumo do escritório) abrem direto numa das abas.
    const destino = consumirPayload<{ aba?: AbaFinanceiro; novoContratoClienteId?: string }>('financeiro')
    // eslint-disable-next-line react/set-state-in-effect
    setAba(destino?.aba && ABAS_FINANCEIRO.includes(destino.aba) ? destino.aba : 'lancamentos')
    // A ficha do contato pede um contrato novo já com o cliente escolhido.
    setNovoContrato(destino?.novoContratoClienteId ? { clienteId: destino.novoContratoClienteId } : null)
  }, [consumirPayload, versaoNavegacao])
  // Na aba Lançamentos quem grava a URL é a lista (ela leva os filtros); nas outras, só a aba.
  useEffect(() => { if (aba !== 'lancamentos') sincronizarUrl('financeiro', { aba }) }, [aba, sincronizarUrl])
  const abas = (
    <Tabs.Root value={aba} onValueChange={(v) => setAba(v as AbaFinanceiro)}>
      <Tabs.List aria-label="Financeiro">
        <Tabs.Trigger value="lancamentos">Lançamentos</Tabs.Trigger>
        <Tabs.Trigger value="processos">Por processo</Tabs.Trigger>
        <Tabs.Trigger value="inadimplencia">Inadimplência</Tabs.Trigger>
        <Tabs.Trigger value="contratos">Contratos</Tabs.Trigger>
      </Tabs.List>
    </Tabs.Root>
  )
  if (aba === 'processos') return <PorProcesso abas={abas} />
  if (aba === 'inadimplencia') return <Inadimplencia abas={abas} />
  if (aba === 'contratos') return <Contratos abas={abas} novo={novoContrato} onNovoConsumido={consumirNovoContrato} />
  return <ListaLancamentos abas={abas} onNovoContrato={() => { setNovoContrato({}); setAba('contratos') }} />
}

function ListaLancamentos({ abas, onNovoContrato }: { abas: React.ReactNode; onNovoContrato: () => void }) {
  const { cliente } = useCliente()
  const nomePessoa = useNomePessoa()
  const { irPara } = useNavegacao()
  const estreita = useEstreita()
  const [hoje] = useState(() => isoLocal(new Date()))
  // Filtros na URL ("#/financeiro?mes=2026-11&direcao=RECEITA"): recarregar ou compartilhar mantém a lista.
  const [filtros, setFiltros] = useFiltrosUrl('financeiro',
    { mes: hoje.slice(0, 7), todos: '', atalho: '', direcao: '', tipo: '', cliente: '', responsavel: '', busca: '', ordem: serializarOrdenacao(ORDEM_PADRAO_FIN), colunas: '', view: '' },
    {
      fixos: ['mes'],
      normalizar: f => ({
        ...f,
        mes: /^\d{4}-(0[1-9]|1[0-2])$/.test(f.mes) ? f.mes : hoje.slice(0, 7),
        todos: f.todos === '1' ? '1' : '',
        atalho: ['aberto', 'vencido', 'quitado'].includes(f.atalho) ? f.atalho : '',
        direcao: f.direcao === 'RECEITA' || f.direcao === 'DESPESA' ? f.direcao : '',
      }),
    })
  const { views: viewsSalvas, criarView, criando: salvandoView, excluirView } = useViewsSalvas('financeiro')
  const [ativoId, setAtivoId] = useState<string | null>(null)
  const sorting = useMemo(() => lerOrdenacao(filtros.ordem, ORDEM_PADRAO_FIN), [filtros.ordem])
  const columnVisibility = useMemo<ColumnVisibilityState>(() => lerColunasOcultas(filtros.colunas, []), [filtros.colunas])
  const setSorting = (nova: SortingState) => setFiltros(f => ({ ...f, ordem: serializarOrdenacao(nova.length ? nova : ORDEM_PADRAO_FIN) }))
  const setColumnVisibility = (nova: ColumnVisibilityState) => setFiltros(f => ({ ...f, colunas: serializarColunasOcultas(nova) }))
  const mes = filtros.mes
  const todosMeses = filtros.todos === '1'
  const atalho = filtros.atalho as Atalho
  const direcao = filtros.direcao as Direcao
  const tipoFiltro = filtros.tipo
  const clienteFiltro = filtros.cliente
  const responsavelFiltro = filtros.responsavel
  const busca = filtros.busca
  const mudar = (parcial: Partial<typeof filtros>) => setFiltros(f => ({ ...f, ...parcial }))
  const setMes = (v: string | ((m: string) => string)) => setFiltros(f => ({ ...f, mes: typeof v === 'function' ? v(f.mes) : v }))
  const setTodosMeses = (v: (anterior: boolean) => boolean) => setFiltros(f => ({ ...f, todos: v(f.todos === '1') ? '1' : '' }))
  const setAtalho = (v: Atalho) => mudar({ atalho: v })
  const setDirecao = (v: Direcao) => mudar({ direcao: v })
  const setClienteFiltro = (v: string) => mudar({ cliente: v })
  const setResponsavelFiltro = (v: string) => mudar({ responsavel: v })
  const setBusca = (v: string) => mudar({ busca: v })
  const setTipoFiltro = (v: string) => mudar({ tipo: v })
  const [operando, setOperando] = useState(false)
  const { avisar } = useAvisos()
  const queryClient = useQueryClient()
  const consultaLancamentos = useLancamentos<Lancamento>()
  const consultaClientes = useClientes<Cliente>()
  const consultaCasos = useCasos<Caso>()
  const consultas = [consultaLancamentos, consultaClientes, consultaCasos]
  const carregando = consultas.some(c => c.isPending)
  const lancamentos: Lancamento[] | null = consultaLancamentos.data ?? null
  const clientes = consultaClientes.data ?? SEM_CLIENTES
  const casos = consultaCasos.data ?? SEM_CASOS
  const falha = consultas.find(c => c.error)?.error
  const erro = falha ? (falha instanceof ErroMCP ? falha.message : 'Não foi possível carregar os dados. Tente de novo.') : null
  const [selecionados, setSelecionados] = useState<Set<string>>(new Set())
  const [paraExcluir, setParaExcluir] = useState<Lancamento | null>(null)
  const [excluindo, setExcluindo] = useState(false)
  const [modalNovoAberto, setModalNovoAberto] = useState(false)
  const [predefinido, setPredefinido] = useState<Predefinido | null>(null)

  const carregar = async () => { await Promise.all(consultas.map(c => c.refetch())) }

  const nomeCliente = useCallback((id?: string | null) => formatarNomeExibicao(clientes.find(c => c.id === id)?.nome ?? '') || '—', [clientes])
  const tituloCaso = useCallback((id?: string | null) => (!id ? 'Sem processo' : formatarNomeExibicao(casos.find(c => c.id === id)?.titulo ?? '')), [casos])

  const doPeriodo = useMemo(() => lancamentosDoPeriodo(lancamentos ?? [], mes, todosMeses, hoje), [lancamentos, mes, todosMeses, hoje])
  const filtrados = useMemo(
    () => filtrarLancamentos(doPeriodo, { direcao, tipo: tipoFiltro, cliente: clienteFiltro, responsavel: responsavelFiltro, busca }, { cliente: nomeCliente, caso: tituloCaso }),
    [doPeriodo, direcao, tipoFiltro, clienteFiltro, responsavelFiltro, busca, nomeCliente, tituloCaso])
  const ordemAtual = { campo: sorting[0]?.id ?? 'vencimento', direcao: (sorting[0]?.desc ? 'desc' : 'asc') as 'asc' | 'desc' }
  const visiveis = ordenarLista(atalho ? filtrados.filter(l => situacaoDe(l, hoje) === atalho) : filtrados, ordemAtual, {
    vencimento: l => l.vencimento?.slice(0, 10),
    descricao: l => partesDescricao(l.descricao).texto,
    cliente: l => nomeCliente(l.cliente_id),
    valor: l => (l.direcao === 'DESPESA' ? -1 : 1) * (l.valor ?? 0),
    situacao: l => ORDEM_SITUACAO[situacaoDe(l, hoje)],
  })
  const contagem = useMemo(() => contarPorSituacao(filtrados, hoje), [filtrados, hoje])
  const kpis = useMemo(() => calcularKpis(filtrados, mes, todosMeses, hoje), [filtrados, mes, todosMeses, hoje])
  const totais = useMemo(() => calcularTotais(visiveis), [visiveis])

  const reembolsadas = useMemo(() => idsReembolsados(lancamentos ?? []), [lancamentos])
  const responsaveis = useMemo(() => responsaveisDe(lancamentos ?? []), [lancamentos])
  const clientesComLancamento = useMemo(() => {
    const ids = new Set((lancamentos ?? []).map(l => l.cliente_id))
    return clientes.filter(c => ids.has(c.id)).sort((a, b) => (a.nome ?? '').localeCompare(b.nome ?? '', 'pt-BR'))
  }, [lancamentos, clientes])
  const filtrosAtivos = Boolean(direcao || tipoFiltro || clienteFiltro || responsavelFiltro || busca)
  const lote = selecionados.size > 0
  // 20 por página; volta para a 1ª quando mês, atalho ou filtros mudam. Os totais somam a lista toda.
  const chavePagina = [mes, todosMeses, atalho, direcao, tipoFiltro, clienteFiltro, responsavelFiltro, busca, ordemAtual.campo, ordemAtual.direcao].join('|')
  const [estadoPagina, setEstadoPagina] = useState({ chave: chavePagina, pagina: 1 })
  const pagina = paginaPara(estadoPagina, chavePagina)
  const naPagina = useMemo(() => visiveis.slice((pagina - 1) * POR_PAGINA, pagina * POR_PAGINA), [visiveis, pagina])
  const rowSelection = useMemo<RowSelectionState>(() => {
    const m: RowSelectionState = {}
    selecionados.forEach(id => { m[id] = true })
    return m
  }, [selecionados])
  const indiceAtivo = ativoId ? naPagina.findIndex(l => l.id === ativoId) : -1
  const lancamentoAtivo = indiceAtivo >= 0 ? naPagina[indiceAtivo] : null

  function aplicarViewSalva(view: ViewSalva) {
    const f = view.estado.filtros ?? {}
    setFiltros(atual => ({
      ...atual,
      todos: f.todos ?? '',
      atalho: f.atalho ?? '',
      direcao: f.direcao ?? '',
      tipo: f.tipo ?? '',
      cliente: f.cliente ?? '',
      responsavel: f.responsavel ?? '',
      busca: f.busca ?? '',
      ordem: view.estado.sorting ? serializarOrdenacao(view.estado.sorting) : atual.ordem,
      colunas: view.estado.columnVisibility ? serializarColunasOcultas(view.estado.columnVisibility) : atual.colunas,
      view: view.id,
    }))
    setSelecionados(new Set())
  }

  async function definirPago(alvos: Lancamento[], pago: boolean, desfazendo = false) {
    if (!alvos.length || (operando && !desfazendo)) return
    setOperando(true)
    const feitos = new Set<string>()
    let falha = ''
    for (const l of alvos) {
      try {
        await enviarJson(cliente, `/lancamentos/${l.id}`, { pago }, 'PATCH')
        feitos.add(l.id)
      } catch (e) { falha = e instanceof ErroMCP ? e.message : 'Falha ao atualizar.' }
    }
    queryClient.setQueryData(['lancamentos', cliente?.token], (atual: Lancamento[] | undefined) => atual?.map(l => (feitos.has(l.id) ? { ...l, pago } : l)))
    setSelecionados(s => new Set([...s].filter(id => !feitos.has(id))))
    setOperando(false)
    if (falha) avisar({ tipo: 'erro', texto: falha })
    if (desfazendo || !feitos.size) return
    const feitosLista = alvos.filter(l => feitos.has(l.id))
    const unico = feitosLista.length === 1 ? feitosLista[0] : null
    const texto = unico
      ? `${partesDescricao(unico.descricao).texto}: ${pago ? (unico.direcao === 'RECEITA' ? 'marcado como recebido' : 'marcado como pago') : 'voltou para em aberto'}.`
      : `${feitosLista.length} lançamentos ${pago ? 'marcados como pagos/recebidos' : 'voltaram para em aberto'}.`
    avisar({ texto, desfazer: () => definirPago(feitosLista, !pago, true) })
  }
  async function gerarCobranca(l: Lancamento) {
    try {
      await enviarJson(cliente, `/lancamentos/${l.id}/cobranca`, {})
      avisar({ texto: 'Cobrança gerada no Asaas.' })
      await carregar()
    } catch (e) {
      avisar({ tipo: 'erro', texto: e instanceof ErroMCP ? e.message : 'Falha ao gerar cobrança.' })
    }
  }
  function exportar() {
    if (!visiveis.length) { avisar({ tipo: 'info', texto: 'Não há lançamentos neste período e filtros para exportar.' }); return }
    const rotuloSituacao = { aberto: 'Em aberto', vencido: 'Vencido', quitado: 'Quitado' }
    baixarCsv('lancamentos', [
      { titulo: 'Vencimento', valor: l => dataCurta(l.vencimento) },
      { titulo: 'Descrição', valor: l => partesDescricao(l.descricao).texto },
      { titulo: 'Parcela', valor: l => partesDescricao(l.descricao).parcela },
      { titulo: 'Categoria', valor: l => ROTULO_TIPO_LANCAMENTO[(l.tipo ?? 'HONORARIO') as TipoLancamento] },
      { titulo: 'Sentido', valor: l => (l.direcao === 'RECEITA' ? 'Receita' : 'Despesa') },
      { titulo: 'Valor', valor: l => l.valor },
      { titulo: 'Situação', valor: l => rotuloSituacao[situacaoDe(l, hoje)] },
      { titulo: 'Pago em', valor: l => (l.pago_em ? dataCurta(l.pago_em) : '') },
      { titulo: 'Cliente', valor: l => nomeCliente(l.cliente_id) },
      { titulo: 'Processo', valor: l => tituloCaso(l.caso_id) },
      { titulo: 'Responsável', valor: l => nomePessoa(l.responsavel) },
      { titulo: 'Repasse a', valor: l => l.favorecido },
    ], visiveis)
    avisar({ texto: `${visiveis.length} lançamento(s) exportado(s).` })
  }
  async function cobrarReembolso(l: Lancamento) {
    try {
      await enviarJson(cliente, `/lancamentos/${l.id}/reembolso`, {})
      avisar({ texto: 'Reembolso lançado como receita a receber (vence em 7 dias).' })
      await carregar()
    } catch (e) {
      avisar({ tipo: 'erro', texto: e instanceof ErroMCP ? e.message : 'Falha ao cobrar o reembolso.' })
    }
  }
  async function confirmarExclusao() {
    if (!paraExcluir) return
    setExcluindo(true)
    try {
      await enviarJson(cliente, `/lancamentos/${paraExcluir.id}`, {}, 'DELETE')
      avisar({ texto: `Lançamento "${partesDescricao(paraExcluir.descricao).texto}" excluído.` })
      setParaExcluir(null)
      await carregar()
    } catch (e) {
      avisar({ tipo: 'erro', texto: e instanceof ErroMCP ? e.message : 'Falha ao excluir.' })
    } finally {
      setExcluindo(false)
    }
  }

  function acaoPrincipal(l: Lancamento, grande = false) {
    const tamanho = grande ? '3' : '1'
    const estilo = grande ? { flex: 1 } : undefined
    if (l.pago) return <Button size={tamanho} variant="soft" color="gray" style={estilo} disabled={operando || lote} onClick={() => definirPago([l], false)}>Desfazer</Button>
    return <Button size={tamanho} variant="soft" style={estilo} disabled={operando || lote} onClick={() => definirPago([l], true)}>{l.direcao === 'RECEITA' ? 'Marcar recebido' : 'Marcar pago'}</Button>
  }
  function menu(l: Lancamento) {
    return <AcoesTabela rotulo={l.descricao} acoes={[
      ...(l.tipo === 'CUSTAS' && l.direcao === 'DESPESA' && l.reembolsavel && !reembolsadas.has(l.id)
        ? [{ texto: 'Cobrar reembolso do cliente', desabilitada: operando, executar: () => cobrarReembolso(l) }] : []),
      ...(l.direcao === 'RECEITA' && l.pago && l.tipo !== 'CUSTAS' && l.cliente_id && l.caso_id
        ? [{ texto: 'Registrar repasse', executar: () => { setPredefinido({ tipo: 'REPASSE', clienteId: l.cliente_id!, casoId: l.caso_id!, valor: l.valor, descricao: `Repasse: ${partesDescricao(l.descricao).texto}`, origemId: l.id }); setModalNovoAberto(true) } }] : []),
      ...(l.direcao === 'RECEITA' && !l.asaas_cobranca_id && !l.pago ? [{ texto: 'Gerar cobrança (boleto/Pix)', desabilitada: operando, executar: () => gerarCobranca(l) }] : []),
      ...(l.asaas_cobranca_id ? [{ texto: 'Ver cobrança em Pagamentos', executar: () => irPara('pagamentos') }] : []),
      ...(l.caso_id ? [{ texto: 'Abrir processo', executar: () => irPara('casos', { id: l.caso_id }) }] : []),
      { texto: 'Excluir', executar: () => setParaExcluir(l), perigo: true },
    ]} />
  }
  function seloSituacao(l: Lancamento) {
    const s = situacaoDe(l, hoje)
    if (s === 'quitado') return <Badge color="green" variant="soft" radius="full">{l.direcao === 'RECEITA' ? 'Recebido' : 'Pago'}</Badge>
    if (s === 'vencido') return <Badge color="red" variant="soft" radius="full">Vencido</Badge>
    return <Badge color="gray" variant="soft" radius="full">Em aberto</Badge>
  }
  function valor(l: Lancamento) {
    const receita = l.direcao === 'RECEITA'
    return (
      <>
        <span className={receita ? 'fin-valor fin-receita' : 'fin-valor fin-despesa'}>{receita ? '+' : '−'} {formatarMoeda(l.valor)}</span>
        <div className="fin-secundario">{receita ? 'receita' : 'despesa'}</div>
      </>
    )
  }
  function descricao(l: Lancamento) {
    const { texto, parcela } = partesDescricao(l.descricao)
    const processo = tituloCaso(l.caso_id)
    return (
      <>
        <Flex gap="2" align="center" wrap="wrap">
          <span className="fin-descricao">{texto}</span>
          {l.tipo && l.tipo !== 'HONORARIO' && l.tipo !== 'OUTRO' && <Badge color={l.tipo === 'REPASSE' ? 'violet' : l.tipo === 'CUSTAS' ? 'amber' : 'blue'} variant="soft">{l.tipo === 'EXITO' ? 'Êxito' : l.tipo === 'CUSTAS' ? (l.direcao === 'RECEITA' ? 'Reembolso' : 'Custas') : 'Repasse'}</Badge>}
          {l.reembolsavel && <Badge color="amber" variant="outline">{reembolsadas.has(l.id) ? 'Reembolso cobrado' : 'Reembolsável'}</Badge>}
          {parcela && <Badge color="gray" variant="soft">Parcela {parcela}</Badge>}
          {l.recorrente && <Badge color="gray" variant="soft">Mensal</Badge>}
          {l.contrato_id && <Badge size="1" color="iris" variant="soft">Contrato</Badge>}
        </Flex>
        {l.favorecido && <div className="fin-secundario">Repasse a {l.favorecido}</div>}
        {l.caso_id
          ? <button type="button" className="fin-link" onClick={() => irPara('casos', { id: l.caso_id! })}>{processo}</button>
          : <div className="fin-secundario">Sem processo</div>}
      </>
    )
  }
  const relativoClasse = (l: Lancamento) => situacaoDe(l, hoje) === 'vencido' ? 'fin-secundario fin-alerta' : 'fin-secundario'
  const sufixoMes = todosMeses ? '' : ' no mês'

  const viewsPadrao: ViewPadrao[] = [
    { id: 'aberto', rotulo: 'Em aberto', contagem: contagem.aberto },
    { id: 'vencido', rotulo: 'Vencidos', contagem: contagem.vencido, alerta: true },
    { id: 'quitado', rotulo: 'Pagos e recebidos', contagem: contagem.quitado },
    { id: 'todos', rotulo: 'Todos', contagem: filtrados.length },
  ]

  const colunasTabela: ColunaTabela<Lancamento>[] = [
    {
      id: 'vencimento',
      header: 'Vencimento',
      enableHiding: false,
      meta: { className: 'fin-col-venc', numerica: true } satisfies ColunaMeta,
      cell: ({ row }) => (
        <>
          <div className="fin-data">{dataCurta(row.original.vencimento)}</div>
          <div className={relativoClasse(row.original)}>{relativo(row.original, hoje)}</div>
        </>
      ),
    },
    {
      id: 'descricao',
      header: 'Descrição',
      enableHiding: false,
      cell: ({ row }) => descricao(row.original),
    },
    {
      id: 'cliente',
      header: 'Cliente',
      meta: { className: 'fin-col-cliente' } satisfies ColunaMeta,
      cell: ({ row }) => nomeCliente(row.original.cliente_id),
    },
    {
      id: 'valor',
      header: 'Valor',
      enableHiding: false,
      meta: { className: 'fin-col-valor', monetaria: true } satisfies ColunaMeta,
      cell: ({ row }) => valor(row.original),
    },
    {
      id: 'situacao',
      header: 'Situação',
      meta: { className: 'fin-col-situacao' } satisfies ColunaMeta,
      cell: ({ row }) => (
        <>
          {seloSituacao(row.original)}
          {row.original.asaas_cobranca_id && <div className="fin-secundario fin-cobranca">Cobrança gerada</div>}
        </>
      ),
    },
    {
      id: 'acoes',
      header: 'Ações',
      enableSorting: false,
      enableHiding: false,
      meta: { acoes: true, className: 'fin-col-acoes' } satisfies ColunaMeta,
      cell: ({ row }) => <Flex gap="1" justify="end" align="center">{acaoPrincipal(row.original)}{menu(row.original)}</Flex>,
    },
  ]

  function painelLateralLancamento(l: Lancamento) {
    return (
      <>
        <Flex direction="column" gap="2">
          <Flex align="center" gap="2" wrap="wrap">
            {seloSituacao(l)}
            <Badge variant="soft" color="gray">{ROTULO_TIPO_LANCAMENTO[(l.tipo ?? 'HONORARIO') as TipoLancamento]}</Badge>
          </Flex>
          <Text size="3" weight="bold">{partesDescricao(l.descricao).texto}</Text>
          <div>{valor(l)}</div>
        </Flex>

        <div className="td-painel-bloco">
          <div className="td-painel-grade">
            <div>
              <div className="td-painel-rotulo">Vencimento</div>
              <Text size="2" weight="medium">{dataCurta(l.vencimento)}</Text>
              <div className={relativoClasse(l)}>{relativo(l, hoje)}</div>
            </div>
            <div>
              <div className="td-painel-rotulo">Cliente</div>
              <Text size="2" weight="medium">{nomeCliente(l.cliente_id)}</Text>
            </div>
            <div>
              <div className="td-painel-rotulo">Processo</div>
              {l.caso_id
                ? <button type="button" className="fin-link" onClick={() => irPara('casos', { id: l.caso_id! })}>{tituloCaso(l.caso_id)}</button>
                : <Text size="2" color="gray">Sem processo</Text>}
            </div>
            <div>
              <div className="td-painel-rotulo">Responsável</div>
              <Text size="2">{l.responsavel ? nomePessoa(l.responsavel) : '—'}</Text>
            </div>
          </div>
          {l.pago_em && <Text size="1" color="gray">Quitado em {dataCurta(l.pago_em)}</Text>}
        </div>

        <div className="td-painel-bloco">
          <Text size="2" weight="bold">Ações rápidas</Text>
          <Flex gap="2" wrap="wrap">
            {acaoPrincipal(l)}
            {l.direcao === 'RECEITA' && !l.asaas_cobranca_id && !l.pago && (
              <Button size="1" variant="soft" color="gray" disabled={operando} onClick={() => void gerarCobranca(l)}>Gerar cobrança (Asaas)</Button>
            )}
            {l.asaas_cobranca_id && (
              <Button size="1" variant="soft" color="gray" onClick={() => irPara('pagamentos')}>Ver em Pagamentos</Button>
            )}
          </Flex>
        </div>
      </>
    )
  }

  return (
    <Flex direction="column" gap="5">
      <CabecalhoPagina
        titulo="Financeiro"
        abas={abas}
        descricao="Honorários, custas, repasses e demais valores do escritório, por cliente e processo."
        acoes={<>
          {!estreita && naPagina.length > 0 && (
            <Button size="2" variant="soft" color="gray" onClick={() => setAtivoId(ativoId ? null : naPagina[0].id)}>
              <PanelRight size={14} aria-hidden="true" />
              {ativoId ? 'Ocultar painel' : 'Painel lateral'}
            </Button>
          )}
          <Flex align="center" className="fin-mes" role="group" aria-label="Mês">
            <IconButton variant="ghost" color="gray" aria-label="Mês anterior" disabled={todosMeses} onClick={() => { setMes(m => mesSomado(m, -1)); setSelecionados(new Set()) }}><ChevronLeft size={16} /></IconButton>
            <Text size="2" weight="medium" className="fin-mes-rotulo" aria-live="polite">{todosMeses ? 'Todos os meses' : rotuloMes(mes)}</Text>
            <IconButton variant="ghost" color="gray" aria-label="Próximo mês" disabled={todosMeses} onClick={() => { setMes(m => mesSomado(m, 1)); setSelecionados(new Set()) }}><ChevronRight size={16} /></IconButton>
          </Flex>
          <Button size="2" variant={todosMeses ? 'soft' : 'outline'} color="gray" aria-pressed={todosMeses} onClick={() => { setTodosMeses(v => !v); setSelecionados(new Set()) }}>Todos os meses</Button>
          {!todosMeses && mes !== hoje.slice(0, 7) && <Button size="2" variant="soft" color="gray" onClick={() => setMes(hoje.slice(0, 7))}>Mês atual</Button>}
          <Button size="2" variant="soft" color="gray" onClick={exportar}><Download size={14} aria-hidden="true" />Exportar CSV</Button>
          <Button size="2" variant="soft" onClick={onNovoContrato}>Novo contrato</Button>
          <Button size="2" onClick={() => { setPredefinido(null); setModalNovoAberto(true) }}>Novo lançamento</Button>
        </>}
      />

      <dl className="fin-resumo">
        <div><dt>A receber{sufixoMes}</dt><dd className={kpis.receber.length ? 'fin-receita' : undefined}>{formatarMoeda(soma(kpis.receber))}</dd><p>{kpis.receber.length} em aberto</p></div>
        <div><dt>A pagar{sufixoMes}</dt><dd>{formatarMoeda(soma(kpis.pagar))}</dd><p>{kpis.pagar.length} em aberto</p></div>
        <div><dt>Vencidos a receber</dt><dd className={kpis.vencidos.length ? 'fin-despesa' : undefined}>{formatarMoeda(soma(kpis.vencidos))}</dd><p>{kpis.vencidos.length} lançamento(s), de qualquer mês</p></div>
        <div><dt>Recebido{sufixoMes}</dt><dd>{formatarMoeda(soma(kpis.recebido))}</dd><p>{kpis.recebido.length} quitado(s)</p></div>
      </dl>

      <BarraViews
        rotuloGrupo="Situação e views salvas do financeiro"
        viewsPadrao={viewsPadrao}
        viewsSalvas={viewsSalvas}
        ativaId={filtros.view ? `salva:${filtros.view}` : (atalho || 'todos')}
        onSelecionarPadrao={(id) => { setAtalho((id === 'todos' ? '' : id) as Atalho); mudar({ view: '' }); setSelecionados(new Set()) }}
        onSelecionarSalva={aplicarViewSalva}
        salvando={salvandoView}
        onSalvarAtual={async ({ nome, compartilhada }) => {
          const criada = await criarView({
            nome,
            compartilhada,
            estado: {
              filtros: { todos: filtros.todos, atalho, direcao, tipo: tipoFiltro, cliente: clienteFiltro, responsavel: responsavelFiltro, busca },
              sorting,
              columnVisibility,
            },
          })
          mudar({ view: criada.id })
        }}
        onExcluirSalva={async (v) => {
          await excluirView(v.id)
          if (filtros.view === v.id) mudar({ view: '' })
        }}
      />

      <LinhaFiltros ativos={[direcao, tipoFiltro, clienteFiltro, responsavelFiltro].filter(Boolean).length}>
        <div className="form-campo aj-filtros-busca">
          <label className="form-campo-label" htmlFor="fin-busca">Buscar</label>
          <TextField.Root id="fin-busca" type="search" placeholder="Descrição, cliente ou processo" autoComplete="off" value={busca} onChange={e => setBusca(e.target.value)} />
        </div>
        <div className="form-campo">
          <label className="form-campo-label" id="fin-direcao-rotulo">Tipo</label>
          <Select.Root value={direcao || '__todos__'} onValueChange={v => setDirecao(v === '__todos__' ? '' : v as 'RECEITA' | 'DESPESA')}>
            <Select.Trigger aria-labelledby="fin-direcao-rotulo" />
            <Select.Content>
              <Select.Item value="__todos__">Receitas e despesas</Select.Item>
              <Select.Item value="RECEITA">Só receitas</Select.Item>
              <Select.Item value="DESPESA">Só despesas</Select.Item>
            </Select.Content>
          </Select.Root>
        </div>
        <div className="form-campo">
          <label className="form-campo-label" id="fin-categoria-rotulo">Categoria</label>
          <Select.Root value={tipoFiltro || '__todos__'} onValueChange={v => setTipoFiltro(v === '__todos__' ? '' : v)}>
            <Select.Trigger aria-labelledby="fin-categoria-rotulo" />
            <Select.Content>
              <Select.Item value="__todos__">Todas as categorias</Select.Item>
              {(Object.keys(ROTULO_TIPO_LANCAMENTO) as TipoLancamento[]).map(t => <Select.Item key={t} value={t}>{ROTULO_TIPO_LANCAMENTO[t]}</Select.Item>)}
            </Select.Content>
          </Select.Root>
        </div>
        <div className="form-campo">
          <label className="form-campo-label" id="fin-cliente-rotulo">Cliente</label>
          <Select.Root value={clienteFiltro || '__todos__'} onValueChange={v => setClienteFiltro(v === '__todos__' ? '' : v)}>
            <Select.Trigger aria-labelledby="fin-cliente-rotulo" />
            <Select.Content>
              <Select.Item value="__todos__">Todos os clientes</Select.Item>
              {clientesComLancamento.map(c => <Select.Item key={c.id} value={c.id}>{formatarNomeExibicao(c.nome) || c.id}</Select.Item>)}
            </Select.Content>
          </Select.Root>
        </div>
        <div className="form-campo">
          <label className="form-campo-label" id="fin-resp-rotulo">Responsável</label>
          <Select.Root value={responsavelFiltro || '__todos__'} onValueChange={v => setResponsavelFiltro(v === '__todos__' ? '' : v)}>
            <Select.Trigger aria-labelledby="fin-resp-rotulo" />
            <Select.Content>
              <Select.Item value="__todos__">Todos os responsáveis</Select.Item>
              {responsaveis.map(r => <Select.Item key={r} value={r}>{nomePessoa(r)}</Select.Item>)}
            </Select.Content>
          </Select.Root>
        </div>
        {filtrosAtivos && <Button size="2" variant="soft" color="gray" onClick={() => { setDirecao(''); setTipoFiltro(''); setClienteFiltro(''); setResponsavelFiltro(''); setBusca('') }}>Limpar filtros</Button>}
      </LinhaFiltros>
      {!estreita && <Flex justify="end" mt="-3"><SeletorColunasTabela colunas={COLUNAS_OPCIONAIS_FIN} visibilidade={columnVisibility} onChange={setColumnVisibility} /></Flex>}

      {erro && <Callout.Root color="red" size="1" role="alert"><Callout.Icon><AlertTriangle size={14} /></Callout.Icon><Callout.Text>{erro}</Callout.Text></Callout.Root>}
      {carregando && <Carregamento tipo="tabela" descricao="Carregando…" />}
      {!carregando && lancamentos && !visiveis.length && (
        <Callout.Root color="blue" size="1">
          <Callout.Icon><Info size={14} /></Callout.Icon>
          <Callout.Text>{lancamentos.length ? 'Nenhum lançamento neste período com estes filtros.' : 'Nenhum lançamento cadastrado.'}</Callout.Text>
        </Callout.Root>
      )}

      {!carregando && visiveis.length > 0 && (estreita ? (
        <ul className="fin-cartoes">
          {naPagina.map(l => (
            <li key={l.id} className="fin-cartao">
              <Flex align="center" gap="2" wrap="wrap">
                <Checkbox aria-label={`Selecionar ${l.descricao}`} checked={selecionados.has(l.id)} disabled={operando}
                  onCheckedChange={() => setSelecionados(s => { const n = new Set(s); if (n.has(l.id)) n.delete(l.id); else n.add(l.id); return n })} />
                <Text size="2" weight="bold">{dataCurta(l.vencimento)}</Text>
                <span className={relativoClasse(l)}>{relativo(l, hoje)}</span>
                <span style={{ marginLeft: 'auto' }}>{seloSituacao(l)}</span>
              </Flex>
              <div>{descricao(l)}</div>
              <Flex justify="between" align="end" gap="3">
                <Text size="2">{nomeCliente(l.cliente_id)}</Text>
                <div style={{ textAlign: 'right' }}>{valor(l)}</div>
              </Flex>
              <Flex gap="2" className="fin-cartao-acoes">{acaoPrincipal(l, true)}{menu(l)}</Flex>
            </li>
          ))}
        </ul>
      ) : (
        <SplitViewTabela
          chave="financeiro"
          aberto={Boolean(lancamentoAtivo)}
          onFechar={() => setAtivoId(null)}
          posicao={indiceAtivo >= 0 ? indiceAtivo + 1 : undefined}
          total={naPagina.length}
          onAnterior={() => { if (indiceAtivo > 0) setAtivoId(naPagina[indiceAtivo - 1].id) }}
          onProximo={() => { if (indiceAtivo >= 0 && indiceAtivo < naPagina.length - 1) setAtivoId(naPagina[indiceAtivo + 1].id) }}
          onAbrirCompleto={lancamentoAtivo?.caso_id ? () => irPara('casos', { id: lancamentoAtivo.caso_id! }) : undefined}
          rotuloAbrirCompleto="Abrir processo"
          tituloPainel="Detalhes do lançamento"
          painel={lancamentoAtivo ? painelLateralLancamento(lancamentoAtivo) : null}
        >
          <TabelaDados
            dados={naPagina}
            colunas={colunasTabela}
            getRowId={l => l.id}
            ariaLabel={todosMeses ? 'Lançamentos de todos os meses' : `Lançamentos de ${rotuloMes(mes)}`}
            className="fin-tabela"
            sorting={sorting}
            ordenacaoManual
            onSortingChange={atualizador => setSorting(typeof atualizador === 'function' ? atualizador(sorting) : atualizador)}
            columnVisibility={columnVisibility}
            onColumnVisibilityChange={atualizador => setColumnVisibility(typeof atualizador === 'function' ? atualizador(columnVisibility) : atualizador)}
            rowSelection={rowSelection}
            onRowSelectionChange={atualizador => {
              if (operando) return
              const novo = typeof atualizador === 'function' ? atualizador(rowSelection) : atualizador
              setSelecionados(new Set(Object.keys(novo).filter(k => novo[k])))
            }}
            habilitarSelecao
            selecaoDesabilitada={operando}
            activeRowId={ativoId}
            onRowClick={(_, id) => setAtivoId(id)}
            onLimparSelecao={() => setSelecionados(new Set())}
            onFecharPainel={() => setAtivoId(null)}
          />
        </SplitViewTabela>
      ))}

      <BarraLoteFlutuante
        quantidade={selecionados.size}
        rotuloSingular="lançamento selecionado"
        rotuloPlural="lançamentos selecionados"
        ocupado={operando}
        onLimpar={() => setSelecionados(new Set())}
      >
        <Button size="1" disabled={operando} onClick={() => definirPago(visiveis.filter(l => selecionados.has(l.id) && !l.pago), true)}>Marcar como pagos/recebidos</Button>
        <Button size="1" variant="soft" color="gray" disabled={operando} onClick={() => definirPago(visiveis.filter(l => selecionados.has(l.id) && l.pago), false)}>Desfazer</Button>
      </BarraLoteFlutuante>

      {!carregando && (
        <Paginacao pagina={pagina} total={visiveis.length} nome="lançamentos"
          onPagina={n => { setEstadoPagina({ chave: chavePagina, pagina: n }); document.getElementById('main-content')?.scrollTo({ top: 0 }) }} />
      )}

      {!carregando && visiveis.length > 0 && (
        <dl className="fin-totais" aria-label="Totais da lista">
          <div><dt>{visiveis.length} lançamento(s)</dt></div>
          <div><dt>Receitas</dt><dd className="fin-receita">+ {formatarMoeda(totais.receitas)}</dd></div>
          <div><dt>Despesas</dt><dd className="fin-despesa">− {formatarMoeda(totais.despesas)}</dd></div>
          <div><dt>Saldo previsto</dt><dd>{formatarMoeda(totais.saldo)}</dd></div>
        </dl>
      )}

      <AlertDialog.Root open={paraExcluir !== null} onOpenChange={(open) => !open && setParaExcluir(null)}>
        <AlertDialog.Content maxWidth="400px">
          <AlertDialog.Title>Excluir lançamento</AlertDialog.Title>
          <AlertDialog.Description>
            Excluir o lançamento "{paraExcluir?.descricao}"? Essa ação não pode ser desfeita.
          </AlertDialog.Description>
          <Flex gap="3" mt="4" justify="end">
            <AlertDialog.Cancel>
              <Button variant="soft" color="gray">Cancelar</Button>
            </AlertDialog.Cancel>
            <AlertDialog.Action>
              <Button color="red" disabled={excluindo} onClick={confirmarExclusao}>Excluir</Button>
            </AlertDialog.Action>
          </Flex>
        </AlertDialog.Content>
      </AlertDialog.Root>
      <NovoLancamentoModal
        open={modalNovoAberto}
        predefinido={predefinido}
        onClose={() => { setModalNovoAberto(false); setPredefinido(null) }}
        onSalvo={() => {
          setModalNovoAberto(false)
          setPredefinido(null)
          avisar({ texto: predefinido?.tipo === 'REPASSE' ? 'Repasse registrado.' : 'Lançamento criado.' })
          void carregar()
        }}
      />
    </Flex>
  )
}
