import LinhaFiltros from '../LinhaFiltros'
import CabecalhoPagina from '../CabecalhoPagina'
import AcoesTabela from '../AcoesTabela'
import Carregamento from '../Carregamento'
import CampoData from '../CampoData'
import { useEffect, useMemo, useRef, useState } from 'react'
import type { RowSelectionState, SortingState } from '@tanstack/react-table'
import { useInfiniteQuery, useQueryClient } from '@tanstack/react-query'
import { AlertTriangle, Download, Info, PanelRight } from 'lucide-react'
import { AlertDialog, Badge, Button, Callout, Flex, Select, Text, TextField } from '@radix-ui/themes'
import { useCliente } from '../api/ClienteContext'
import { useFiltrosUrl } from '../api/useFiltrosUrl'
import { ErroMCP } from '../api/mcpClient'
import { useClientes } from '../api/consultas'
import { buscarJson, enviarJson } from '../api/rest'
import { baixarCsv } from '../utils/csv'
import { dataCurta, diasEntreDatas, isoLocal, formatarMoeda, formatarNomeExibicao } from '../utils/formatadores'
import { useEstreita } from '../utils/useEstreita'
import { useAvisos } from '../Avisos'
import {
  BarraLoteFlutuante,
  BarraViews,
  lerOrdenacao,
  serializarOrdenacao,
  SplitViewTabela,
  TabelaDados,
  useViewsSalvas,
  type ColunaMeta,
  type ColunaTabela,
  type ViewPadrao,
  type ViewSalva,
} from '../tabela'
import NovaCobrancaModal from './pagamentos/NovaCobrancaModal'
import './financeiro/financeiro.scss'
import './pagamentos/pagamentos.scss'

const ORDEM_PADRAO_PAG: SortingState = [{ id: 'vencimento', desc: false }]
const SEM_COBRANCAS: Cobranca[] = []

type Cobranca = {
  id: string
  cliente_nome?: string | null
  description?: string
  value?: number
  dueDate?: string
  paymentDate?: string
  clientPaymentDate?: string
  billingType?: string
  status?: string
  bankSlipUrl?: string
  invoiceUrl?: string
  transactionReceiptUrl?: string
  installment?: string
  installmentNumber?: number
  parcelas_total?: number
}
type Cliente = { id: string; nome?: string; cpf_cnpj?: string }
type Situacao = 'a_receber' | 'vencidas' | 'recebidas' | 'todas'
type Resumo = {
  a_receber: { total: number; quantidade: number; proximo_vencimento: string | null }
  vencidas: { total: number; quantidade: number; mais_antigo: string | null }
  recebidas_mes: { total: number; quantidade: number; mes: string }
}
type Painel = {
  resumo: Resumo
  contagens: Record<Situacao, number>
  cobrancas: Cobranca[]
  totalCount: number
  hasMore: boolean
  truncado?: boolean
  atualizado_em?: string | null
  aviso?: string | null
}

const ROTULOS_STATUS: Record<string, [string, 'gray' | 'red' | 'green' | 'amber']> = {
  PENDING: ['Pendente', 'gray'],
  OVERDUE: ['Vencida', 'red'],
  RECEIVED: ['Recebida', 'green'],
  CONFIRMED: ['Confirmada', 'green'],
  RECEIVED_IN_CASH: ['Recebida em dinheiro', 'green'],
  REFUNDED: ['Estornada', 'gray'],
  REFUND_REQUESTED: ['Estorno solicitado', 'amber'],
  REFUND_IN_PROGRESS: ['Estorno em andamento', 'amber'],
}
const ROTULOS_FORMA: Record<string, string> = { BOLETO: 'Boleto', PIX: 'Pix', CREDIT_CARD: 'Cartão', UNDEFINED: 'A definir' }
const STATUS_FINALIZADOS = new Set(['RECEIVED', 'CONFIRMED', 'RECEIVED_IN_CASH', 'REFUNDED', 'REFUND_REQUESTED', 'REFUND_IN_PROGRESS'])
const MESES = ['janeiro', 'fevereiro', 'março', 'abril', 'maio', 'junho', 'julho', 'agosto', 'setembro', 'outubro', 'novembro', 'dezembro']

function prazo(c: Cobranca, hoje: string) {
  if (!c.dueDate || STATUS_FINALIZADOS.has(c.status ?? '')) return ''
  const dias = diasEntreDatas(hoje, c.dueDate)
  if (dias < -1) return `venceu há ${-dias} dias`
  if (dias === -1) return 'venceu ontem'
  if (dias === 0) return 'vence hoje'
  if (dias === 1) return 'vence amanhã'
  return `em ${dias} dias`
}
function dataPagamento(c: Cobranca) {
  return c.paymentDate || c.clientPaymentDate || ''
}
function parcela(c: Cobranca) {
  if (!c.installment) return ''
  if (c.installmentNumber && c.parcelas_total) return `parcela ${c.installmentNumber} de ${c.parcelas_total}`
  return c.installmentNumber ? `parcela ${c.installmentNumber}` : 'parcelada'
}
function haQuantoTempo(iso: string) {
  const minutos = Math.max(0, Math.round((Date.now() - new Date(iso).getTime()) / 60000))
  if (Number.isNaN(minutos)) return ''
  if (minutos < 1) return 'agora há pouco'
  if (minutos < 60) return `há ${minutos} min`
  const horas = Math.round(minutos / 60)
  return horas < 24 ? `há ${horas} h` : `em ${new Date(iso).toLocaleDateString('pt-BR')}`
}
function quantas(n: number, singular: string, plural: string) {
  return `${n} ${n === 1 ? singular : plural}`
}

export default function Pagamentos() {
  const { cliente } = useCliente()
  const estreita = useEstreita()
  const [hoje] = useState(() => isoLocal(new Date()))
  const [filtros, setFiltros] = useFiltrosUrl('pagamentos',
    { situacao: 'a_receber', forma: '', vencDe: '', vencAte: '', busca: '', ordem: serializarOrdenacao(ORDEM_PADRAO_PAG), view: '' },
    {
      normalizar: f => ({
        ...f,
        situacao: ['a_receber', 'vencidas', 'recebidas', 'todas'].includes(f.situacao) ? f.situacao : 'a_receber',
      }),
    })
  const situacao = filtros.situacao as Situacao
  const forma = filtros.forma
  const vencDe = filtros.vencDe
  const vencAte = filtros.vencAte
  const busca = filtros.busca
  const setSituacao = (v: Situacao) => setFiltros(f => ({ ...f, situacao: v, view: '' }))
  const setForma = (v: string) => setFiltros(f => ({ ...f, forma: v, view: '' }))
  const setVencDe = (v: string) => setFiltros(f => ({ ...f, vencDe: v, view: '' }))
  const setVencAte = (v: string) => setFiltros(f => ({ ...f, vencAte: v, view: '' }))
  const setBusca = (v: string) => setFiltros(f => ({ ...f, busca: v, view: '' }))
  const sorting = useMemo(() => lerOrdenacao(filtros.ordem, ORDEM_PADRAO_PAG), [filtros.ordem])
  const setSorting = (nova: SortingState) => setFiltros(f => ({ ...f, ordem: serializarOrdenacao(nova.length ? nova : ORDEM_PADRAO_PAG) }))
  const { views: viewsSalvas, criarView, criando: salvandoView, excluirView } = useViewsSalvas('pagamentos')
  const [rowSelection, setRowSelection] = useState<RowSelectionState>({})
  const [ativoId, setAtivoId] = useState<string | null>(null)
  const [buscaAtiva, setBuscaAtiva] = useState(busca)
  const { avisar } = useAvisos()
  const [paraCancelar, setParaCancelar] = useState<Cobranca | null>(null)
  const [cancelando, setCancelando] = useState(false)
  const [modalNovaAberto, setModalNovaAberto] = useState(false)

  // A busca só vai ao servidor depois de uma pausa na digitação.
  useEffect(() => {
    const t = setTimeout(() => setBuscaAtiva(busca.trim()), 350)
    return () => clearTimeout(t)
  }, [busca])

  const queryClient = useQueryClient()
  const { data: clientes = [] } = useClientes<Cliente>({ enabled: Boolean(cliente) })
  // "Atualizar" pede ao servidor que releia o Asaas; vale só para a primeira página.
  const forcar = useRef(false)
  const consulta = useInfiniteQuery({
    queryKey: ['pagamentos', cliente?.token, { situacao, forma, vencDe, vencAte, buscaAtiva }],
    enabled: Boolean(cliente),
    initialPageParam: 0,
    queryFn: ({ pageParam, signal }) => {
      const params = new URLSearchParams({ situacao, offset: String(pageParam) })
      if (pageParam === 0 && forcar.current) { params.set('atualizar', '1'); forcar.current = false }
      if (forma) params.set('forma', forma)
      if (vencDe) params.set('vencimento_de', vencDe)
      if (vencAte) params.set('vencimento_ate', vencAte)
      if (buscaAtiva) params.set('busca', buscaAtiva)
      return buscarJson<Painel>(cliente, `/pagamentos?${params}`, signal)
    },
    getNextPageParam: (ultima, todas) => ultima.hasMore ? todas.reduce((n, pg) => n + pg.cobrancas.length, 0) : undefined,
  })
  const avisoIntegracao = consulta.error instanceof ErroMCP && consulta.error.status === 404 ? consulta.error.message : null
  const erro = consulta.error && !avisoIntegracao
    ? (consulta.error instanceof ErroMCP ? consulta.error.message : 'Não foi possível carregar os dados. Tente de novo.')
    : null
  const paginas = consulta.data?.pages
  const painel: Painel | null = avisoIntegracao || !paginas?.length
    ? null
    : { ...paginas[paginas.length - 1], cobrancas: paginas.flatMap(pg => pg.cobrancas) }
  const carregando = consulta.isLoading
  const carregandoMais = consulta.isFetchingNextPage
  const atualizar = () => { forcar.current = true; void consulta.refetch() }
  const recarregar = () => queryClient.invalidateQueries({ queryKey: ['pagamentos'] })

  async function copiarLink(c: Cobranca) {
    const link = c.invoiceUrl || c.bankSlipUrl
    if (!link) return
    try {
      await navigator.clipboard.writeText(link)
      avisar({ texto: `Link da cobrança de ${formatarNomeExibicao(c.cliente_nome ?? '') || 'cliente'} copiado.` })
    } catch {
      window.open(link, '_blank', 'noopener')
    }
  }

  async function confirmarCancelamento() {
    if (!paraCancelar) return
    setCancelando(true)
    try {
      await enviarJson(cliente, `/pagamentos/${paraCancelar.id}`, {}, 'DELETE')
      setParaCancelar(null)
      avisar({ texto: 'Cobrança cancelada no Asaas.' })
      await recarregar()
    } catch (e) {
      avisar({ tipo: 'erro', texto: e instanceof ErroMCP ? e.message : 'Falha ao cancelar.' })
    } finally {
      setCancelando(false)
    }
  }

  const resumo = painel?.resumo
  const contagens = painel?.contagens
  const cobrancas = painel?.cobrancas ?? SEM_COBRANCAS
  const cobrancasOrdenadas = useMemo(() => {
    const regra = sorting[0] ?? ORDEM_PADRAO_PAG[0]
    const fator = regra.desc ? -1 : 1
    return [...cobrancas].sort((a, b) => {
      if (regra.id === 'valor') return ((a.value ?? 0) - (b.value ?? 0)) * fator
      if (regra.id === 'cliente') return (a.cliente_nome ?? '').localeCompare(b.cliente_nome ?? '', 'pt-BR') * fator
      if (regra.id === 'forma') return (a.billingType ?? '').localeCompare(b.billingType ?? '', 'pt-BR') * fator
      if (regra.id === 'situacao') return (a.status ?? '').localeCompare(b.status ?? '', 'pt-BR') * fator
      return (a.dueDate ?? '').localeCompare(b.dueDate ?? '') * fator
    })
  }, [cobrancas, sorting])
  const selecionadas = useMemo(() => cobrancasOrdenadas.filter(c => rowSelection[c.id]), [cobrancasOrdenadas, rowSelection])
  const indiceAtivo = ativoId ? cobrancasOrdenadas.findIndex(c => c.id === ativoId) : -1
  const cobrancaAtiva = indiceAtivo >= 0 ? cobrancasOrdenadas[indiceAtivo] : null
  const filtrosAtivos = Boolean(forma || vencDe || vencAte || busca)
  const mesRecebido = resumo ? MESES[Number(resumo.recebidas_mes.mes.slice(5, 7)) - 1] : ''

  function aplicarViewSalva(view: ViewSalva) {
    const f = view.estado.filtros ?? {}
    setFiltros(atual => ({
      ...atual,
      situacao: f.situacao ?? 'a_receber',
      forma: f.forma ?? '',
      vencDe: f.vencDe ?? '',
      vencAte: f.vencAte ?? '',
      busca: f.busca ?? '',
      ordem: view.estado.sorting ? serializarOrdenacao(view.estado.sorting) : atual.ordem,
      view: view.id,
    }))
    setRowSelection({})
  }

  function exportarSelecionadas() {
    if (!selecionadas.length) return
    baixarCsv('cobrancas', [
      { titulo: 'Vencimento', valor: c => dataCurta(c.dueDate) },
      { titulo: 'Cliente', valor: c => nomeCliente(c) },
      { titulo: 'Descrição', valor: c => c.description ?? '' },
      { titulo: 'Valor', valor: c => c.value ?? 0 },
      { titulo: 'Forma', valor: c => ROTULOS_FORMA[c.billingType ?? ''] ?? c.billingType ?? '' },
      { titulo: 'Situação', valor: c => (ROTULOS_STATUS[c.status ?? ''] ?? [c.status ?? ''])[0] },
      { titulo: 'Link', valor: c => c.invoiceUrl || c.bankSlipUrl || '' },
    ], selecionadas)
    avisar({ texto: `${selecionadas.length} cobrança(s) exportada(s).` })
  }

  const viewsPadrao: ViewPadrao[] = [
    { id: 'a_receber', rotulo: 'A receber', contagem: contagens?.a_receber },
    { id: 'vencidas', rotulo: 'Vencidas', contagem: contagens?.vencidas, alerta: true },
    { id: 'recebidas', rotulo: 'Recebidas', contagem: contagens?.recebidas },
    { id: 'todas', rotulo: 'Todas', contagem: contagens?.todas },
  ]

  function seloSituacao(c: Cobranca) {
    const [rotulo, cor] = ROTULOS_STATUS[c.status ?? ''] || [c.status ?? '?', 'gray']
    const pago = dataPagamento(c)
    return (
      <>
        <Badge color={cor} variant="soft" radius="full">{rotulo}</Badge>
        {pago && <div className="fin-secundario">paga em {dataCurta(pago)}</div>}
      </>
    )
  }
  function acaoPrincipal(c: Cobranca, grande = false) {
    const tamanho = grande ? '3' : '1'
    const estilo = grande ? { flex: 1 } : undefined
    if (!STATUS_FINALIZADOS.has(c.status ?? '') && (c.invoiceUrl || c.bankSlipUrl)) {
      return <Button size={tamanho} variant="soft" color="gray" style={estilo} onClick={() => copiarLink(c)}>Copiar link</Button>
    }
    const link = c.transactionReceiptUrl || c.invoiceUrl
    if (!link) return null
    return (
      <Button size={tamanho} variant="soft" color="gray" style={estilo} asChild>
        <a href={link} target="_blank" rel="noopener noreferrer">{c.transactionReceiptUrl ? 'Ver comprovante' : 'Ver cobrança'}</a>
      </Button>
    )
  }
  function menu(c: Cobranca) {
    return <AcoesTabela rotulo={`cobrança de ${c.cliente_nome ?? c.id}`} acoes={[
      ...(c.invoiceUrl ? [{ texto: 'Abrir cobrança', href: c.invoiceUrl }] : []),
      ...(c.bankSlipUrl ? [{ texto: 'Abrir boleto', href: c.bankSlipUrl }] : []),
      ...(!STATUS_FINALIZADOS.has(c.status ?? '') ? [{ texto: 'Cancelar cobrança', executar: () => setParaCancelar(c), perigo: true }] : []),
    ]} />
  }
  const nomeCliente = (c: Cobranca) => formatarNomeExibicao(c.cliente_nome ?? '') || 'Cliente sem cadastro local'
  const classePrazo = (c: Cobranca) => c.status === 'OVERDUE' ? 'fin-secundario fin-alerta' : 'fin-secundario'

  const colunasTabela: ColunaTabela<Cobranca>[] = [
    {
      id: 'vencimento',
      header: 'Vencimento',
      meta: { className: 'pag-col-venc', numerica: true } satisfies ColunaMeta,
      cell: ({ row }) => (
        <>
          <div className="fin-data">{dataCurta(row.original.dueDate)}</div>
          <div className={classePrazo(row.original)}>{prazo(row.original, hoje)}</div>
        </>
      ),
    },
    {
      id: 'cliente',
      header: 'Cliente',
      cell: ({ row }) => (
        <>
          <div className="fin-descricao">{nomeCliente(row.original)}</div>
          {row.original.description && <div className="fin-secundario pag-descricao" title={row.original.description}>{row.original.description}</div>}
        </>
      ),
    },
    {
      id: 'valor',
      header: 'Valor',
      meta: { className: 'pag-col-valor', monetaria: true } satisfies ColunaMeta,
      cell: ({ row }) => (
        <>
          <span className="fin-valor">{formatarMoeda(row.original.value)}</span>
          {parcela(row.original) && <div className="fin-secundario">{parcela(row.original)}</div>}
        </>
      ),
    },
    {
      id: 'forma',
      header: 'Forma',
      meta: { className: 'pag-col-forma' } satisfies ColunaMeta,
      cell: ({ row }) => ROTULOS_FORMA[row.original.billingType ?? ''] ?? row.original.billingType ?? '—',
    },
    {
      id: 'situacao',
      header: 'Situação',
      meta: { className: 'pag-col-situacao' } satisfies ColunaMeta,
      cell: ({ row }) => seloSituacao(row.original),
    },
    {
      id: 'acoes',
      header: 'Ações',
      enableSorting: false,
      meta: { acoes: true, className: 'pag-col-acoes' } satisfies ColunaMeta,
      cell: ({ row }) => <Flex gap="1" justify="end" align="center">{acaoPrincipal(row.original)}{menu(row.original)}</Flex>,
    },
  ]

  function painelLateralCobranca(c: Cobranca) {
    return (
      <>
        <Flex direction="column" gap="2">
          <Flex align="center" gap="2" wrap="wrap">
            {seloSituacao(c)}
            <Badge variant="soft" color="gray">{ROTULOS_FORMA[c.billingType ?? ''] ?? c.billingType ?? '—'}</Badge>
          </Flex>
          <Text size="3" weight="bold">{nomeCliente(c)}</Text>
          <Text size="4" weight="bold" className="td-tabular">{formatarMoeda(c.value)}</Text>
        </Flex>

        <div className="td-painel-bloco">
          <div className="td-painel-grade">
            <div>
              <div className="td-painel-rotulo">Vencimento</div>
              <Text size="2" weight="medium">{dataCurta(c.dueDate)}</Text>
              <div className={classePrazo(c)}>{prazo(c, hoje)}</div>
            </div>
            <div>
              <div className="td-painel-rotulo">Parcela</div>
              <Text size="2">{parcela(c) || 'Única'}</Text>
            </div>
          </div>
          {c.description && (
            <div>
              <div className="td-painel-rotulo">Descrição</div>
              <Text size="2">{c.description}</Text>
            </div>
          )}
        </div>

        <div className="td-painel-bloco">
          <Text size="2" weight="bold">Ações</Text>
          <Flex gap="2" wrap="wrap">
            {acaoPrincipal(c)}
            {c.invoiceUrl && (
              <Button size="1" variant="soft" color="gray" asChild>
                <a href={c.invoiceUrl} target="_blank" rel="noopener noreferrer">Abrir cobrança</a>
              </Button>
            )}
            {!STATUS_FINALIZADOS.has(c.status ?? '') && (
              <Button size="1" variant="soft" color="red" onClick={() => setParaCancelar(c)}>Cancelar cobrança</Button>
            )}
          </Flex>
        </div>
      </>
    )
  }

  return (
    <Flex direction="column" gap="5">
      <CabecalhoPagina
        titulo="Pagamentos"
        descricao="Cobranças por boleto ou Pix emitidas pelo Asaas para os seus clientes."
        acoes={<>
          {!estreita && cobrancasOrdenadas.length > 0 && (
            <Button size="2" variant="soft" color="gray" onClick={() => setAtivoId(ativoId ? null : cobrancasOrdenadas[0].id)}>
              <PanelRight size={14} aria-hidden="true" />
              {ativoId ? 'Ocultar painel' : 'Painel lateral'}
            </Button>
          )}
          <Button size="2" variant="soft" color="gray" disabled={consulta.isFetching} onClick={atualizar}>Atualizar</Button>
          <Button size="2" onClick={() => setModalNovaAberto(true)}>Nova cobrança</Button>
        </>}
      />
      {avisoIntegracao && (
        <Callout.Root color="blue" size="1">
          <Callout.Icon><Info size={14} /></Callout.Icon>
          <Callout.Text>Integração Asaas não configurada — {avisoIntegracao}</Callout.Text>
        </Callout.Root>
      )}

      {resumo && (
        <dl className="fin-resumo pag-resumo">
          <div>
            <dt>A receber</dt>
            <dd>{formatarMoeda(resumo.a_receber.total)}</dd>
            <p>
              {quantas(resumo.a_receber.quantidade, 'cobrança', 'cobranças')}
              {resumo.a_receber.proximo_vencimento && ` · próxima vence em ${dataCurta(resumo.a_receber.proximo_vencimento)}`}
            </p>
          </div>
          <div className={resumo.vencidas.quantidade ? 'pag-resumo-alerta' : undefined}>
            <dt>Vencidas</dt>
            <dd className={resumo.vencidas.quantidade ? 'fin-despesa' : undefined}>{formatarMoeda(resumo.vencidas.total)}</dd>
            <p>
              {quantas(resumo.vencidas.quantidade, 'cobrança', 'cobranças')}
              {resumo.vencidas.mais_antigo && ` · a mais antiga venceu em ${dataCurta(resumo.vencidas.mais_antigo)}`}
            </p>
          </div>
          <div>
            <dt>Recebidas em {mesRecebido}</dt>
            <dd className="fin-receita">{formatarMoeda(resumo.recebidas_mes.total)}</dd>
            <p>{quantas(resumo.recebidas_mes.quantidade, 'cobrança', 'cobranças')}</p>
          </div>
        </dl>
      )}

      {!avisoIntegracao && (
        <>
          <BarraViews
            rotuloGrupo="Situação e views salvas de cobranças"
            viewsPadrao={viewsPadrao}
            viewsSalvas={viewsSalvas}
            ativaId={filtros.view ? `salva:${filtros.view}` : situacao}
            onSelecionarPadrao={(id) => { setSituacao(id as Situacao); setRowSelection({}) }}
            onSelecionarSalva={aplicarViewSalva}
            salvando={salvandoView}
            onSalvarAtual={async ({ nome, compartilhada }) => {
              const criada = await criarView({
                nome,
                compartilhada,
                estado: {
                  filtros: { situacao, forma, vencDe, vencAte, busca },
                  sorting,
                },
              })
              setFiltros(f => ({ ...f, view: criada.id }))
            }}
            onExcluirSalva={async (v) => {
              await excluirView(v.id)
              if (filtros.view === v.id) setFiltros(f => ({ ...f, view: '' }))
            }}
          />

          <LinhaFiltros ativos={[forma, vencDe || vencAte].filter(Boolean).length}>
            <div className="form-campo aj-filtros-busca">
              <label className="form-campo-label" htmlFor="pag-busca">Buscar</label>
              <TextField.Root id="pag-busca" type="search" placeholder="Cliente, CPF/CNPJ ou descrição" autoComplete="off" value={busca} onChange={e => setBusca(e.target.value)} />
            </div>
            <div className="form-campo">
              <label className="form-campo-label" id="pag-forma-rotulo">Forma</label>
              <Select.Root value={forma || '__todas__'} onValueChange={v => setForma(v === '__todas__' ? '' : v)}>
                <Select.Trigger aria-labelledby="pag-forma-rotulo" />
                <Select.Content>
                  <Select.Item value="__todas__">Boleto e Pix</Select.Item>
                  <Select.Item value="BOLETO">Boleto</Select.Item>
                  <Select.Item value="PIX">Pix</Select.Item>
                </Select.Content>
              </Select.Root>
            </div>
            <div className="form-campo">
              <label className="form-campo-label" htmlFor="pag-venc-de">Vencimento de</label>
              <CampoData id="pag-venc-de" value={vencDe} onChange={setVencDe} />
            </div>
            <div className="form-campo">
              <label className="form-campo-label" htmlFor="pag-venc-ate">até</label>
              <CampoData id="pag-venc-ate" value={vencAte} onChange={setVencAte} />
            </div>
            {filtrosAtivos && <Button size="2" variant="soft" color="gray" onClick={() => { setForma(''); setVencDe(''); setVencAte(''); setBusca('') }}>Limpar filtros</Button>}
          </LinhaFiltros>
        </>
      )}

      {erro && <Callout.Root color="red" size="1" role="alert"><Callout.Icon><AlertTriangle size={14} /></Callout.Icon><Callout.Text>{erro}</Callout.Text></Callout.Root>}
      {carregando && <Carregamento tipo="tabela" descricao="Carregando cobranças…" />}
      {!carregando && painel && cobrancas.length === 0 && (
        <Callout.Root color="blue" size="1">
          <Callout.Icon><Info size={14} /></Callout.Icon>
          <Callout.Text>{filtrosAtivos ? 'Nenhuma cobrança com estes filtros.' : 'Nenhuma cobrança nesta situação.'}</Callout.Text>
        </Callout.Root>
      )}

      {!carregando && cobrancas.length > 0 && (estreita ? (
        <ul className="fin-cartoes">
          {cobrancas.map(c => (
            <li key={c.id} className="fin-cartao">
              <Flex align="center" gap="2" wrap="wrap">
                <Text size="2" weight="bold">{dataCurta(c.dueDate)}</Text>
                <span className={classePrazo(c)}>{prazo(c, hoje)}</span>
                <span style={{ marginLeft: 'auto' }}><Badge color={(ROTULOS_STATUS[c.status ?? ''] ?? ['', 'gray'])[1]} variant="soft" radius="full">{(ROTULOS_STATUS[c.status ?? ''] ?? [c.status ?? '?'])[0]}</Badge></span>
              </Flex>
              <div>
                <div className="fin-descricao">{nomeCliente(c)}</div>
                {c.description && <div className="fin-secundario">{c.description}</div>}
              </div>
              <Flex justify="between" align="end" gap="3">
                <Text size="2" color="gray">{ROTULOS_FORMA[c.billingType ?? ''] ?? c.billingType ?? '—'}{dataPagamento(c) && ` · paga em ${dataCurta(dataPagamento(c))}`}</Text>
                <div style={{ textAlign: 'right' }}>
                  <span className="fin-valor">{formatarMoeda(c.value)}</span>
                  {parcela(c) && <div className="fin-secundario">{parcela(c)}</div>}
                </div>
              </Flex>
              <Flex gap="2" className="fin-cartao-acoes">{acaoPrincipal(c, true)}{menu(c)}</Flex>
            </li>
          ))}
        </ul>
      ) : (
        <SplitViewTabela
          chave="pagamentos"
          aberto={Boolean(cobrancaAtiva)}
          onFechar={() => setAtivoId(null)}
          posicao={indiceAtivo >= 0 ? indiceAtivo + 1 : undefined}
          total={cobrancasOrdenadas.length}
          onAnterior={() => { if (indiceAtivo > 0) setAtivoId(cobrancasOrdenadas[indiceAtivo - 1].id) }}
          onProximo={() => { if (indiceAtivo >= 0 && indiceAtivo < cobrancasOrdenadas.length - 1) setAtivoId(cobrancasOrdenadas[indiceAtivo + 1].id) }}
          tituloPainel="Detalhes da cobrança"
          painel={cobrancaAtiva ? painelLateralCobranca(cobrancaAtiva) : null}
        >
          <TabelaDados
            dados={cobrancasOrdenadas}
            colunas={colunasTabela}
            getRowId={c => c.id}
            ariaLabel="Cobranças"
            className="pag-tabela"
            sorting={sorting}
            ordenacaoManual
            onSortingChange={atualizador => setSorting(typeof atualizador === 'function' ? atualizador(sorting) : atualizador)}
            rowSelection={rowSelection}
            onRowSelectionChange={setRowSelection}
            habilitarSelecao
            activeRowId={ativoId}
            onRowClick={(_, id) => setAtivoId(id)}
            onLimparSelecao={() => setRowSelection({})}
            onFecharPainel={() => setAtivoId(null)}
          />
        </SplitViewTabela>
      ))}

      <BarraLoteFlutuante
        quantidade={selecionadas.length}
        rotuloSingular="cobrança selecionada"
        rotuloPlural="cobranças selecionadas"
        onLimpar={() => setRowSelection({})}
      >
        <Button size="1" variant="soft" color="gray" onClick={exportarSelecionadas}>
          <Download size={13} aria-hidden="true" /> Exportar CSV
        </Button>
      </BarraLoteFlutuante>

      {!carregando && painel && cobrancas.length > 0 && (
        <Flex justify="between" align="center" gap="3" wrap="wrap">
          <Text size="2" color="gray">Mostrando {cobrancas.length} de {quantas(painel.totalCount, 'cobrança', 'cobranças')}</Text>
          {painel.hasMore && <Button size="2" variant="soft" color="gray" disabled={carregandoMais} onClick={() => void consulta.fetchNextPage()}>{carregandoMais ? 'Carregando…' : 'Carregar mais'}</Button>}
        </Flex>
      )}
      {painel?.atualizado_em && (
        <Text size="1" color="gray">Dados do Asaas atualizados {haQuantoTempo(painel.atualizado_em)}.</Text>
      )}
      {painel?.aviso && (
        <Callout.Root color="amber" size="1"><Callout.Icon><Info size={14} /></Callout.Icon><Callout.Text>{painel.aviso}</Callout.Text></Callout.Root>
      )}
      {painel?.truncado && (
        <Text size="1" color="gray">Os totais consideram as 1.000 cobranças mais recentes do Asaas.</Text>
      )}


      <AlertDialog.Root open={paraCancelar !== null} onOpenChange={(open) => !open && setParaCancelar(null)}>
        <AlertDialog.Content maxWidth="400px">
          <AlertDialog.Title>Cancelar cobrança</AlertDialog.Title>
          <AlertDialog.Description>
            Cancelar a cobrança de {formatarMoeda(paraCancelar?.value)} para {paraCancelar ? nomeCliente(paraCancelar) : ''} no Asaas? Essa ação não pode ser desfeita.
          </AlertDialog.Description>
          <Flex gap="3" mt="4" justify="end">
            <AlertDialog.Cancel>
              <Button variant="soft" color="gray">Voltar</Button>
            </AlertDialog.Cancel>
            <AlertDialog.Action>
              <Button color="red" disabled={cancelando} onClick={confirmarCancelamento}>Cancelar cobrança</Button>
            </AlertDialog.Action>
          </Flex>
        </AlertDialog.Content>
      </AlertDialog.Root>
      <NovaCobrancaModal
        open={modalNovaAberto}
        clientes={clientes}
        onClose={() => setModalNovaAberto(false)}
        onCriada={() => {
          setModalNovaAberto(false)
          avisar({ texto: 'Cobrança criada.' })
          void recarregar()
        }}
      />
    </Flex>
  )
}
