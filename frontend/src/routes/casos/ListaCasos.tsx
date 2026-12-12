import LinhaFiltros from '../../LinhaFiltros'
import CabecalhoPagina from '../../CabecalhoPagina'
import AcoesTabela from '../../AcoesTabela'
import Carregamento from '../../Carregamento'
import { AlertTriangle, Copy, Download, Info, PanelRight, Star, Trash2, UserCheck } from 'lucide-react'
import { useMemo, useRef, useState, useEffect } from 'react'
import type { ColumnVisibilityState, RowSelectionState, SortingState } from '@tanstack/react-table'
import { useFiltrosUrl } from '../../api/useFiltrosUrl'
import { AlertDialog, Badge, Button, Callout, DropdownMenu, Flex, HoverCard, IconButton, Select, Text, TextField } from '@radix-ui/themes'
import { useCliente } from '../../api/ClienteContext'
import { baixarCsv } from '../../utils/csv'
import type { PoloCliente } from '../../utils/polos'
import { useAvisos } from '../../Avisos'
import { ErroMCP } from '../../api/mcpClient'
import { useNavegacao } from '../../api/NavegacaoContext'
import { enviarJson } from '../../api/rest'
import { useQueryClient } from '@tanstack/react-query'
import { useCasos, useClientes, useNomePessoa } from '../../api/consultas'
import { diasEntreDatas, formatarNomeExibicao, formatarNumeroCNJ, hojeIso } from '../../utils/formatadores'
import { alternarCasoFavorito, ehCasoFavorito, EVENTO_PREFERENCIAS } from '../../utils/listasRapidas'
import { siglaTribunalPorNumero } from '../../utils/tribunalPorNumero'
import { useEstreita } from '../../utils/useEstreita'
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
} from '../../tabela'
import NovoProcessoModal from './NovoProcessoModal'
import ProcessosAConfirmar from './ProcessosAConfirmar'
import './lista-casos.scss'

export type Caso = {
  id: string
  responsavel_regra?: { motivo: string; aplicado_em?: string } | null
  titulo?: string
  status?: string
  processos?: string[]
  cliente_id?: string
  clientes_adicionais?: string[]
  acao?: string
  foro?: string
  responsavel?: string
  pasta?: string
  drive_pasta_id?: string | null
  pasta_drive?: 'criada' | 'falhou' | 'nao_configurado' | 'em_segundo_plano'
  acesso?: string
  ultima_movimentacao?: string
  monitorado?: boolean
  desfecho?: string
  proximo_compromisso?: { id: number | string; tipo: string; titulo: string; data: string; hora?: string | null } | null
  publicacoes_a_revisar?: number
  ultima_movimentacao_data?: string | null
  ultima_movimentacao_descricao?: string | null
  polos?: PoloCliente[]
  autor?: string | null
  reu?: string | null
}

type Cliente = { id: string; nome?: string }
type Atalho = 'andamento' | 'revisar' | 'atrasado' | 'parado' | 'encerrados' | 'favoritos'

const ROTULO_DESFECHO: Record<string, string> = {
  procedente: 'Procedente',
  procedente_parcial: 'Parc. procedente',
  improcedente: 'Improcedente',
  acordo: 'Acordo',
  extinto: 'Extinto s/ mérito',
  provido: 'Provido',
  desprovido: 'Desprovido',
}
const ROTULO_TIPO: Record<string, string> = { tarefa: 'Tarefa', prazo: 'Prazo', audiencia: 'Audiência', reuniao: 'Reunião', outro: 'Outro' }
const DIAS_PARADO = 90
const POR_PAGINA = 20
const ORDEM_PADRAO: SortingState = [{ id: 'proximo', desc: false }]
const COLUNAS_OCULTAS_PADRAO = ['responsavel', 'compromisso']
const COLUNAS_OPCIONAIS = [
  { id: 'cliente', rotulo: 'Cliente' },
  { id: 'responsavel', rotulo: 'Responsável' },
  { id: 'compromisso', rotulo: 'Próximo compromisso' },
  { id: 'movimentacao', rotulo: 'Última movimentação' },
]

function formatarClasse(valor?: string): string {
  const siglas = new Set(['CNJ', 'STF', 'STJ', 'TST', 'TRT', 'TRF', 'TJ', 'OAB', 'INSS', 'FGTS', 'ICMS', 'IPI', 'IPTU', 'ISS', 'IRPF', 'IRPJ', 'CPC', 'CPP', 'CLT', 'CDC', 'ECA', 'CTN', 'JEC', 'JEFAZ'])
  return String(valor || '')
    .split(' - ')
    .map((parte) => {
      const texto = parte
        .trim()
        .toLocaleLowerCase('pt-BR')
        .replace(/\p{L}+/gu, (palavra) => (siglas.has(palavra.toLocaleUpperCase('pt-BR')) ? palavra.toLocaleUpperCase('pt-BR') : palavra))
      return texto.replace(/^\p{L}/u, (letra) => letra.toLocaleUpperCase('pt-BR'))
    })
    .filter(Boolean)
    .join(' · ')
}
function dataCurta(iso?: string | null) {
  if (!iso) return ''
  const [, m, d] = iso.slice(0, 10).split('-')
  return `${d}/${m}`
}
function haQuanto(iso: string, hoje: string) {
  const dias = diasEntreDatas(iso, hoje)
  if (dias <= 0) return 'hoje'
  if (dias === 1) return 'ontem'
  return `há ${dias} dias`
}
const encerrado = (c: Caso) => Boolean(c.desfecho)
const atrasado = (c: Caso, hoje: string) => Boolean(c.proximo_compromisso?.data && c.proximo_compromisso.data.slice(0, 10) < hoje)
const parado = (c: Caso, hoje: string) => !encerrado(c) && Boolean(c.ultima_movimentacao_data) && diasEntreDatas(c.ultima_movimentacao_data!, hoje) > DIAS_PARADO

const SEM_CLIENTES: Cliente[] = []

export default function ListaCasos({ onAbrir }: { onAbrir: (id: string) => void }) {
  const { avisar } = useAvisos()
  const { cliente } = useCliente()
  const nomePessoa = useNomePessoa()
  const { irPara } = useNavegacao()
  const estreita = useEstreita()
  const [hoje] = useState(hojeIso)
  const queryClient = useQueryClient()
  const consultaCasos = useCasos<Caso>()
  const consultaClientes = useClientes<Cliente>()
  const carregando = consultaCasos.isPending || consultaClientes.isPending
  const casos: Caso[] | null = consultaCasos.data ?? null
  const clientes = consultaClientes.data ?? SEM_CLIENTES
  const [erroAcao, setErroAcao] = useState<string | null>(null)
  const erroConsulta = consultaCasos.error ?? consultaClientes.error
  const erro = erroAcao ?? (erroConsulta ? (erroConsulta instanceof ErroMCP ? erroConsulta.message : 'Falha ao carregar.') : null)

  // Estado da tabela sincronizado com URL via nuqs parsers + hash router
  const [filtros, setFiltros] = useFiltrosUrl('casos',
    {
      busca: '',
      atalho: 'andamento',
      responsavel: '',
      tribunal: '',
      pagina: '1',
      ordem: serializarOrdenacao(ORDEM_PADRAO),
      colunas: COLUNAS_OCULTAS_PADRAO.join(','),
      view: '',
    },
    {
      normalizar: f => ({
        ...f,
        atalho: ['andamento', 'revisar', 'atrasado', 'parado', 'encerrados', 'favoritos'].includes(f.atalho) ? f.atalho : 'andamento',
        pagina: /^[1-9]\d{0,4}$/.test(f.pagina) ? f.pagina : '1',
      }),
    })

  const busca = filtros.busca
  const atalho = filtros.atalho as Atalho
  const responsavel = filtros.responsavel
  const tribunal = filtros.tribunal
  const pagina = Number(filtros.pagina)

  const sorting = useMemo(() => lerOrdenacao(filtros.ordem, ORDEM_PADRAO), [filtros.ordem])
  const columnVisibility = useMemo<ColumnVisibilityState>(
    () => lerColunasOcultas(filtros.colunas, COLUNAS_OCULTAS_PADRAO),
    [filtros.colunas],
  )

  const setBusca = (v: string) => setFiltros(f => ({ ...f, busca: v, pagina: '1', view: '' }))
  const setAtalho = (v: Atalho) => setFiltros(f => ({ ...f, atalho: v, pagina: '1', view: '' }))
  const setResponsavel = (v: string) => setFiltros(f => ({ ...f, responsavel: v, pagina: '1', view: '' }))
  const setTribunal = (v: string) => setFiltros(f => ({ ...f, tribunal: v, pagina: '1', view: '' }))
  const setPagina = (v: number) => setFiltros(f => ({ ...f, pagina: String(v) }))
  const setSorting = (nova: SortingState) => setFiltros(f => ({ ...f, ordem: serializarOrdenacao(nova.length ? nova : ORDEM_PADRAO), pagina: '1' }))
  const setColumnVisibility = (nova: ColumnVisibilityState) => setFiltros(f => ({ ...f, colunas: serializarColunasOcultas(nova) }))

  const { views: viewsSalvas, criarView, criando: salvandoView, excluirView } = useViewsSalvas('casos')

  const [rowSelection, setRowSelection] = useState<RowSelectionState>({})
  const [ativoId, setAtivoId] = useState<string | null>(null)
  const [operandoLote, setOperandoLote] = useState(false)
  const [confirmarExcluirLote, setConfirmarExcluirLote] = useState(false)

  const [, setVersaoFavoritos] = useState(0)
  const [paraExcluir, setParaExcluir] = useState<Caso | null>(null)
  const [excluindo, setExcluindo] = useState(false)
  const [modalNovoAberto, setModalNovoAberto] = useState(false)
  const [casoCriado, setCasoCriado] = useState<Caso | null>(null)
  const botaoNovo = useRef<HTMLButtonElement>(null)

  const recarregando = consultaCasos.isFetching || consultaClientes.isFetching
  const carregar = () => { setErroAcao(null); void consultaCasos.refetch(); void consultaClientes.refetch() }

  useEffect(() => {
    const reler = () => setVersaoFavoritos(v => v + 1)
    window.addEventListener(EVENTO_PREFERENCIAS, reler)
    return () => window.removeEventListener(EVENTO_PREFERENCIAS, reler)
  }, [])

  function favoritar(casoId: string) {
    alternarCasoFavorito(casoId)
    setVersaoFavoritos(v => v + 1)
  }

  const nomeCliente = (id?: string) => clientes.find((c) => c.id === id)?.nome ?? ''

  async function confirmarExclusao() {
    if (!paraExcluir) return
    setExcluindo(true)
    try {
      await enviarJson(cliente, `/casos/${paraExcluir.id}`, {}, 'DELETE')
      queryClient.setQueryData(['casos', cliente?.token], (atual: Caso[] | undefined) => atual?.filter((c) => c.id !== paraExcluir.id))
      if (ativoId === paraExcluir.id) setAtivoId(null)
      setErroAcao(null)
      setParaExcluir(null)
    } catch (e) {
      setErroAcao(e instanceof ErroMCP ? e.message : 'Falha ao excluir.')
    } finally {
      setExcluindo(false)
    }
  }

  const normalizar = (texto: string) => texto.normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLocaleLowerCase('pt-BR').trim()
  const termo = normalizar(busca)
  const numeroFiltro = /^[\d.\-/\s]+$/.test(busca) ? busca.replace(/\D/g, '') : ''

  const filtrados = useMemo(() => (casos ?? []).filter((c) => {
    if (responsavel && (c.responsavel || '') !== responsavel) return false
    if (tribunal && !(c.processos ?? []).some(n => siglaTribunalPorNumero(n) === tribunal)) return false
    if (!termo) return true
    if (numeroFiltro.length >= 4 && c.processos?.some((n) => n.replace(/\D/g, '').includes(numeroFiltro))) return true
    const textos = [c.titulo, c.acao, c.foro, c.responsavel, c.pasta, nomeCliente(c.cliente_id), ...(c.clientes_adicionais ?? []).map(nomeCliente), ...(c.processos ?? [])]
    return textos.some((t) => normalizar(t || '').includes(termo))
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }), [casos, clientes, responsavel, tribunal, termo, numeroFiltro])

  const noAtalho = (c: Caso, a: Atalho) => {
    switch (a) {
      case 'andamento': return !encerrado(c)
      case 'revisar': return !encerrado(c) && (c.publicacoes_a_revisar ?? 0) > 0
      case 'atrasado': return !encerrado(c) && atrasado(c, hoje)
      case 'parado': return parado(c, hoje)
      case 'encerrados': return encerrado(c)
      case 'favoritos': return ehCasoFavorito(c.id)
    }
  }
  const contagem = (a: Atalho) => filtrados.filter(c => noAtalho(c, a)).length

  // Ordenação determinística compatível com o estado SortingState do TanStack Table
  const ordenados = useMemo(() => {
    const base = [...filtrados.filter(c => noAtalho(c, atalho))]
    const regra = sorting[0] ?? ORDEM_PADRAO[0]
    const fator = regra.desc ? -1 : 1
    const acessar = (c: Caso): string | null => {
      switch (regra.id) {
        case 'titulo': return normalizar(c.titulo || '')
        case 'numero': return c.processos?.[0] ?? ''
        case 'cliente': return normalizar(nomeCliente(c.cliente_id))
        case 'responsavel': return normalizar(c.responsavel || '')
        case 'compromisso':
        case 'proximo': return c.proximo_compromisso?.data ?? null
        case 'movimentacao': return c.ultima_movimentacao_data ?? null
        case 'recente': return c.ultima_movimentacao ?? null
        default: return normalizar(c.titulo || '')
      }
    }
    return base.sort((a, b) => {
      const va = acessar(a)
      const vb = acessar(b)
      const vazioA = !va
      const vazioB = !vb
      if (vazioA || vazioB) return vazioA === vazioB ? normalizar(a.titulo || '').localeCompare(normalizar(b.titulo || ''), 'pt-BR') : vazioA ? 1 : -1
      return va.localeCompare(vb, 'pt-BR', { sensitivity: 'base', numeric: true }) * fator
        || normalizar(a.titulo || '').localeCompare(normalizar(b.titulo || ''), 'pt-BR')
    })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [filtrados, atalho, sorting, hoje, clientes])

  const totalPaginas = Math.max(1, Math.ceil(ordenados.length / POR_PAGINA))
  const paginaAtual = Math.min(pagina, totalPaginas)
  const visiveis = useMemo(
    () => ordenados.slice((paginaAtual - 1) * POR_PAGINA, paginaAtual * POR_PAGINA),
    [ordenados, paginaAtual],
  )
  const responsaveis = useMemo(() => [...new Set((casos ?? []).map(c => c.responsavel).filter((r): r is string => Boolean(r)))].sort(), [casos])
  const tribunais = useMemo(() => [...new Set((casos ?? []).flatMap(c => (c.processos ?? []).map(n => siglaTribunalPorNumero(n))).filter((t): t is string => Boolean(t)))].sort(), [casos])
  const filtrosAtivos = Boolean(busca || responsavel || tribunal)

  const selecionadosIds = useMemo(() => Object.keys(rowSelection).filter(id => rowSelection[id]), [rowSelection])
  const selecionadosCasos = useMemo(() => {
    const mapa = new Map((casos ?? []).map(c => [c.id, c]))
    return selecionadosIds.map(id => mapa.get(id)).filter((c): c is Caso => Boolean(c))
  }, [casos, selecionadosIds])

  const indiceAtivo = visiveis.findIndex(c => c.id === ativoId)
  const casoAtivo = indiceAtivo >= 0 ? visiveis[indiceAtivo] : null

  const dataBr = (iso?: string | null) => (iso ? iso.slice(0, 10).split('-').reverse().join('/') : '')
  function exportarLista(alvo: Caso[]) {
    if (!alvo.length) { avisar({ tipo: 'info', texto: 'Não há processos nesta lista para exportar.' }); return }
    baixarCsv('processos', [
      { titulo: 'Processo', valor: c => c.titulo },
      { titulo: 'Cliente', valor: c => nomeCliente(c.cliente_id) },
      { titulo: 'Números', valor: c => (c.processos ?? []).map(formatarNumeroCNJ).join('; ') },
      { titulo: 'Ação', valor: c => c.acao },
      { titulo: 'Órgão / foro', valor: c => c.foro },
      { titulo: 'Responsável', valor: c => c.responsavel },
      { titulo: 'Situação', valor: c => (encerrado(c) ? 'Encerrado' : 'Em andamento') },
      { titulo: 'Última movimentação', valor: c => dataBr(c.ultima_movimentacao_data) },
      { titulo: 'Descrição da movimentação', valor: c => c.ultima_movimentacao_descricao },
      { titulo: 'Próximo compromisso', valor: c => (c.proximo_compromisso ? `${dataBr(c.proximo_compromisso.data)} - ${c.proximo_compromisso.titulo}` : '') },
      { titulo: 'Publicações a revisar', valor: c => c.publicacoes_a_revisar ?? 0 },
    ], alvo)
    avisar({ texto: `${alvo.length} processo(s) exportado(s).` })
  }

  async function atribuirResponsavelLote(novoResp: string) {
    if (!selecionadosCasos.length) return
    setOperandoLote(true)
    try {
      const resultados = await Promise.allSettled(
        selecionadosCasos.map(c => enviarJson(cliente, `/casos/${c.id}`, { responsavel: novoResp }, 'PATCH')),
      )
      const ok = resultados.filter(r => r.status === 'fulfilled').length
      queryClient.setQueryData(['casos', cliente?.token], (atual: Caso[] | undefined) =>
        atual?.map(c => selecionadosIds.includes(c.id) ? { ...c, responsavel: novoResp } : c),
      )
      setRowSelection({})
      avisar({ texto: `${ok} processo(s) atribuído(s) a ${novoResp ? nomePessoa(novoResp) : 'sem responsável'}.` })
    } finally {
      setOperandoLote(false)
    }
  }

  async function alterarDesfechoLote(novoDesfecho: string) {
    if (!selecionadosCasos.length) return
    setOperandoLote(true)
    try {
      const resultados = await Promise.allSettled(
        selecionadosCasos.map(c => enviarJson(cliente, `/casos/${c.id}`, { desfecho: novoDesfecho }, 'PATCH')),
      )
      const ok = resultados.filter(r => r.status === 'fulfilled').length
      queryClient.setQueryData(['casos', cliente?.token], (atual: Caso[] | undefined) =>
        atual?.map(c => selecionadosIds.includes(c.id) ? { ...c, desfecho: novoDesfecho || undefined } : c),
      )
      setRowSelection({})
      avisar({ texto: `Situação atualizada em ${ok} processo(s).` })
    } finally {
      setOperandoLote(false)
    }
  }

  async function excluirLote() {
    if (!selecionadosCasos.length) return
    setOperandoLote(true)
    try {
      const resultados = await Promise.allSettled(
        selecionadosCasos.map(c => enviarJson(cliente, `/casos/${c.id}`, {}, 'DELETE')),
      )
      const removidos = new Set<string>()
      resultados.forEach((r, i) => { if (r.status === 'fulfilled') removidos.add(selecionadosCasos[i].id) })
      queryClient.setQueryData(['casos', cliente?.token], (atual: Caso[] | undefined) =>
        atual?.filter(c => !removidos.has(c.id)),
      )
      if (ativoId && removidos.has(ativoId)) setAtivoId(null)
      setRowSelection({})
      setConfirmarExcluirLote(false)
      avisar({ texto: `${removidos.size} processo(s) excluído(s).` })
    } finally {
      setOperandoLote(false)
    }
  }

  function aplicarViewSalva(view: ViewSalva) {
    const f = view.estado.filtros ?? {}
    setFiltros(atual => ({
      ...atual,
      atalho: f.atalho ?? 'andamento',
      busca: f.busca ?? '',
      responsavel: f.responsavel ?? '',
      tribunal: f.tribunal ?? '',
      ordem: view.estado.sorting ? serializarOrdenacao(view.estado.sorting) : atual.ordem,
      colunas: view.estado.columnVisibility ? serializarColunasOcultas(view.estado.columnVisibility) : atual.colunas,
      pagina: '1',
      view: view.id,
    }))
    setRowSelection({})
  }

  const viewsPadrao: ViewPadrao[] = [
    { id: 'andamento', rotulo: 'Em andamento', contagem: contagem('andamento') },
    { id: 'revisar', rotulo: 'Com publicação a revisar', contagem: contagem('revisar'), alerta: true },
    { id: 'atrasado', rotulo: 'Prazo atrasado', contagem: contagem('atrasado'), alerta: true },
    { id: 'parado', rotulo: `Sem movimentação há ${DIAS_PARADO} dias`, contagem: contagem('parado') },
    { id: 'encerrados', rotulo: 'Encerrados', contagem: contagem('encerrados') },
    { id: 'favoritos', rotulo: 'Favoritos', contagem: contagem('favoritos'), icone: <Star size={14} aria-hidden="true" /> },
  ]

  function selosDe(c: Caso) {
    return (
      <>
        {c.monitorado && <Badge color="blue" variant="soft">Monitorado</Badge>}
        {c.acesso === 'privado' && <Badge color="gray" variant="soft">Privado</Badge>}
        {c.desfecho && ROTULO_DESFECHO[c.desfecho] && <Badge color="purple" variant="soft">{ROTULO_DESFECHO[c.desfecho]}</Badge>}
      </>
    )
  }
  function revisarBadge(c: Caso) {
    return (c.publicacoes_a_revisar ?? 0) > 0
      ? <Badge color="red" variant="soft">{c.publicacoes_a_revisar} publicaç{c.publicacoes_a_revisar === 1 ? 'ão' : 'ões'} a revisar</Badge>
      : null
  }
  function detalhesCard(c: Caso) {
    const p = c.proximo_compromisso
    const adicionais = (c.clientes_adicionais ?? []).map(id => formatarNomeExibicao(nomeCliente(id))).filter(Boolean)
    return (
      <Flex direction="column" gap="3">
        <Text as="p" size="2" weight="bold">{c.titulo ? formatarNomeExibicao(c.titulo) : '(sem título)'}</Text>
        <dl className="casos-card-lista">
          <dt>Ação</dt><dd>{c.acao ? formatarClasse(c.acao) : 'Não informada'}</dd>
          <dt>Órgão</dt><dd>{c.foro || 'Não informado'}</dd>
          <dt>Responsável</dt><dd>{c.responsavel ? nomePessoa(c.responsavel) : 'Sem responsável'}</dd>
          <dt>Próximo</dt>
          <dd>
            {p ? <>
              <span className={atrasado(c, hoje) ? 'casos-alerta' : undefined}>{dataCurta(p.data)}{atrasado(c, hoje) ? ' · atrasado' : p.hora ? ` · ${p.hora.slice(0, 5)}` : ''}</span>
              <div>{ROTULO_TIPO[p.tipo] ?? p.tipo}: {p.titulo}</div>
            </> : <>Nenhum compromisso <button type="button" className="casos-link casos-pequeno" onClick={() => onAbrir(c.id)}>Agendar</button></>}
          </dd>
          {adicionais.length > 0 && <><dt>Outros clientes</dt><dd>{adicionais.join('; ')}</dd></>}
          {c.pasta && <><dt>Pasta</dt><dd>{c.pasta}</dd></>}
        </dl>
        <Flex gap="2" align="center" wrap="wrap">
          <Button size="1" onClick={() => onAbrir(c.id)}>Abrir processo</Button>
          {selosDe(c)}
        </Flex>
      </Flex>
    )
  }
  function titulo(c: Caso, naTabela = false) {
    const botao = (
      <button type="button" className="casos-link casos-titulo" title={naTabela ? undefined : (c.titulo ? formatarNomeExibicao(c.titulo) : undefined)} onClick={() => onAbrir(c.id)}>
        {c.titulo ? formatarNomeExibicao(c.titulo) : '(sem título)'}
      </button>
    )
    return (
      <>
        {naTabela ? (
          <HoverCard.Root openDelay={500} closeDelay={100}>
            <HoverCard.Trigger>{botao}</HoverCard.Trigger>
            <HoverCard.Content className="casos-hovercard" side="bottom" align="start" sideOffset={6} maxWidth="400px">
              {detalhesCard(c)}
            </HoverCard.Content>
          </HoverCard.Root>
        ) : botao}
        <Flex gap="1" mt="1" wrap="wrap">
          {revisarBadge(c)}
          {naTabela
            ? (atrasado(c, hoje) && <Badge color="red" variant="soft">Prazo atrasado</Badge>)
            : selosDe(c)}
        </Flex>
      </>
    )
  }
  function numeros(c: Caso, naTabela = false) {
    const lista = c.processos ?? []
    return (
      <>
        {lista.length ? lista.map((numero) => (
          <div key={numero}>
            <button type="button" className="casos-link casos-numero" title="Consultar no DataJud"
              onClick={() => irPara('processo', { tribunal: siglaTribunalPorNumero(numero) ?? '', numero_processo: numero })}>
              {formatarNumeroCNJ(numero)}
            </button>
          </div>
        )) : <Text size="2" color="gray">Sem número</Text>}
        {!naTabela && c.acao && <div className="casos-secundario">{formatarClasse(c.acao)}</div>}
        {!naTabela && c.foro && <div className="casos-secundario">{c.foro}</div>}
      </>
    )
  }
  function clienteCelula(c: Caso) {
    const principal = formatarNomeExibicao(nomeCliente(c.cliente_id)) || 'Sem cliente vinculado'
    const extras = (c.clientes_adicionais ?? []).length
    return (
      <>
        <div>{principal}</div>
        {extras > 0 && <div className="casos-secundario">+ {extras} cliente{extras > 1 ? 's' : ''}</div>}
        {c.pasta && <div className="casos-secundario">Pasta {c.pasta}</div>}
      </>
    )
  }
  function compromisso(c: Caso) {
    const p = c.proximo_compromisso
    if (!p) return <><Text size="2" color="gray" aria-hidden="true">—</Text><span className="aj-sr-only">Nenhum compromisso</span><div><button type="button" className="casos-link casos-pequeno casos-agendar" onClick={() => onAbrir(c.id)}>Agendar</button></div></>
    const late = atrasado(c, hoje)
    return (
      <>
        <div className={late ? 'casos-data casos-alerta' : 'casos-data'}>
          {dataCurta(p.data)}{late ? ' · atrasado' : p.hora ? ` · ${p.hora.slice(0, 5)}` : ''}
        </div>
        <div className="casos-secundario">{ROTULO_TIPO[p.tipo] ?? p.tipo}: {p.titulo}</div>
      </>
    )
  }
  function movimentacao(c: Caso) {
    if (!c.ultima_movimentacao_data) return <Text size="1" color="gray">Sem movimentação registrada</Text>
    return (
      <>
        <div>{c.ultima_movimentacao_descricao || 'Movimentação'}</div>
        <div className={parado(c, hoje) ? 'casos-secundario casos-parado' : 'casos-secundario'}>
          {dataCurta(c.ultima_movimentacao_data)} · {haQuanto(c.ultima_movimentacao_data, hoje)}{parado(c, hoje) ? ' · parado' : ''}
        </div>
      </>
    )
  }
  function estrela(c: Caso, grande = false) {
    const fav = ehCasoFavorito(c.id)
    return (
      <IconButton variant="ghost" size={grande ? '3' : '1'} color={fav ? 'amber' : 'gray'} aria-pressed={fav}
        aria-label={fav ? `Remover ${formatarNomeExibicao(c.titulo) || 'processo'} dos favoritos` : `Adicionar ${formatarNomeExibicao(c.titulo) || 'processo'} aos favoritos`}
        onClick={() => favoritar(c.id)}>
        <Star size={16} fill={fav ? 'currentColor' : 'none'} />
      </IconButton>
    )
  }
  function menu(c: Caso) {
    const numero = c.processos?.[0]
    return <AcoesTabela rotulo={formatarNomeExibicao(c.titulo) || 'processo'} acoes={[
      { texto: 'Ver no painel lateral', executar: () => setAtivoId(c.id) },
      { texto: 'Abrir processo', executar: () => onAbrir(c.id) },
      ...(numero ? [{ texto: 'Consultar no DataJud', executar: () => irPara('processo', { tribunal: siglaTribunalPorNumero(numero) ?? '', numero_processo: numero }) }] : []),
      { texto: 'Excluir', executar: () => setParaExcluir(c), perigo: true },
    ]} />
  }

  const colunasTabela: ColunaTabela<Caso>[] = [
    {
      id: 'favorito',
      enableSorting: false,
      enableHiding: false,
      header: () => <span className="aj-sr-only">Favorito</span>,
      meta: { controle: true } satisfies ColunaMeta,
      cell: ({ row }) => estrela(row.original),
    },
    {
      id: 'titulo',
      header: 'Título',
      enableHiding: false,
      cell: ({ row }) => titulo(row.original, true),
    },
    {
      id: 'numero',
      header: 'Nº do processo',
      enableHiding: false,
      meta: { className: 'casos-col-numero' } satisfies ColunaMeta,
      cell: ({ row }) => numeros(row.original, true),
    },
    {
      id: 'cliente',
      header: 'Cliente',
      meta: { className: 'casos-col-cliente' } satisfies ColunaMeta,
      cell: ({ row }) => clienteCelula(row.original),
    },
    {
      id: 'responsavel',
      header: 'Responsável',
      meta: { className: 'casos-col-resp' } satisfies ColunaMeta,
      cell: ({ row }) => row.original.responsavel
        ? <span>{nomePessoa(row.original.responsavel)}</span>
        : <Text size="1" color="gray">Sem responsável</Text>,
    },
    {
      id: 'compromisso',
      header: 'Compromisso',
      meta: { className: 'casos-col-comp' } satisfies ColunaMeta,
      cell: ({ row }) => compromisso(row.original),
    },
    {
      id: 'movimentacao',
      header: 'Movimentação',
      meta: { className: 'casos-col-mov' } satisfies ColunaMeta,
      cell: ({ row }) => (
        <>
          {movimentacao(row.original)}
          {columnVisibility.compromisso === false && row.original.proximo_compromisso && atrasado(row.original, hoje) && (
            <div className="casos-secundario casos-alerta">Prazo {dataCurta(row.original.proximo_compromisso.data)} · atrasado</div>
          )}
        </>
      ),
    },
    {
      id: 'acoes',
      header: 'Ações',
      enableSorting: false,
      enableHiding: false,
      meta: { acoes: true, className: 'casos-col-acoes' } satisfies ColunaMeta,
      cell: ({ row }) => menu(row.original),
    },
  ]

  function painelLateralCaso(c: Caso) {
    const listaNums = c.processos ?? []
    const adicionais = (c.clientes_adicionais ?? []).map(id => formatarNomeExibicao(nomeCliente(id))).filter(Boolean)
    return (
      <>
        <Flex direction="column" gap="2">
          <Flex align="center" gap="1" wrap="wrap">
            {selosDe(c)}
            {revisarBadge(c)}
            {atrasado(c, hoje) && <Badge color="red" variant="soft">Prazo atrasado</Badge>}
          </Flex>
          <Flex align="start" justify="between" gap="2">
            <Text size="3" weight="bold">{c.titulo ? formatarNomeExibicao(c.titulo) : '(sem título)'}</Text>
            {estrela(c)}
          </Flex>
          {listaNums.map(n => (
            <Flex key={n} align="center" gap="2">
              <button
                type="button"
                className="casos-link casos-numero"
                onClick={() => irPara('processo', { tribunal: siglaTribunalPorNumero(n) ?? '', numero_processo: n })}
              >
                {formatarNumeroCNJ(n)}
              </button>
              <IconButton
                type="button"
                size="1"
                variant="ghost"
                color="gray"
                aria-label="Copiar número CNJ"
                onClick={() => void navigator.clipboard?.writeText(formatarNumeroCNJ(n)).then(() => avisar({ texto: 'Número copiado.' }))}
              >
                <Copy size={12} aria-hidden="true" />
              </IconButton>
            </Flex>
          ))}
        </Flex>

        <div className="td-painel-bloco">
          <div className="td-painel-grade">
            <div>
              <div className="td-painel-rotulo">Cliente</div>
              <Text size="2" weight="medium">{formatarNomeExibicao(nomeCliente(c.cliente_id)) || 'Sem cliente'}</Text>
              {adicionais.length > 0 && <Text as="div" size="1" color="gray">+ {adicionais.join('; ')}</Text>}
            </div>
            <div>
              <div className="td-painel-rotulo">Responsável</div>
              <Text size="2" weight="medium">{c.responsavel ? nomePessoa(c.responsavel) : 'Sem responsável'}</Text>
            </div>
            <div>
              <div className="td-painel-rotulo">Ação</div>
              <Text size="2">{c.acao ? formatarClasse(c.acao) : 'Não informada'}</Text>
            </div>
            <div>
              <div className="td-painel-rotulo">Órgão / Foro</div>
              <Text size="2">{c.foro || 'Não informado'}</Text>
            </div>
          </div>
          {c.pasta && <Text size="1" color="gray">Pasta: {c.pasta}</Text>}
        </div>

        <div className="td-painel-bloco">
          <Text size="2" weight="bold">Próximo compromisso</Text>
          <div>{compromisso(c)}</div>
        </div>

        <div className="td-painel-bloco">
          <Text size="2" weight="bold">Última movimentação</Text>
          <div>{movimentacao(c)}</div>
        </div>
      </>
    )
  }

  return (
    <div className="casos-lista">
      <Flex direction="column" gap="5">
        <ProcessosAConfirmar onAbrir={onAbrir} />
        <CabecalhoPagina
          titulo="Processos"
          focavel
          descricao="Cadastros, atividades e acompanhamento do escritório."
          acoes={<>
            {!estreita && visiveis.length > 0 && (
              <Button size="2" variant="soft" color="gray" onClick={() => setAtivoId(ativoId ? null : (visiveis[0]?.id ?? null))}>
                <PanelRight size={14} aria-hidden="true" />
                {ativoId ? 'Ocultar painel' : 'Painel lateral'}
              </Button>
            )}
            <Button size="2" variant="soft" color="gray" onClick={() => exportarLista(ordenados)}><Download size={14} aria-hidden="true" />Exportar CSV</Button>
            <Button ref={botaoNovo} size="2" onClick={() => setModalNovoAberto(true)}>Novo processo</Button>
          </>}
        />
        {casoCriado && (
          <Callout.Root color="green" size="1">
            <Callout.Icon><Info size={14} /></Callout.Icon>
            <Callout.Text>
              Processo "{casoCriado.titulo || 'sem título'}" cadastrado.{' '}
              <button type="button" className="contato-nome-link" onClick={() => onAbrir(casoCriado.id)}>Abrir processo criado</button>{' '}
              <button type="button" className="contato-nome-link" onClick={() => setCasoCriado(null)}>Fechar</button>
            </Callout.Text>
          </Callout.Root>
        )}

        <BarraViews
          rotuloGrupo="Situação e views salvas de processos"
          viewsPadrao={viewsPadrao}
          viewsSalvas={viewsSalvas}
          ativaId={filtros.view ? `salva:${filtros.view}` : atalho}
          onSelecionarPadrao={(id) => { setAtalho(id as Atalho); setRowSelection({}) }}
          onSelecionarSalva={aplicarViewSalva}
          salvando={salvandoView}
          onSalvarAtual={async ({ nome, compartilhada }) => {
            const criada = await criarView({
              nome,
              compartilhada,
              estado: {
                filtros: { atalho, busca, responsavel, tribunal },
                sorting,
                columnVisibility,
              },
            })
            setFiltros(f => ({ ...f, view: criada.id }))
          }}
          onExcluirSalva={async (v) => {
            await excluirView(v.id)
            if (filtros.view === v.id) setFiltros(f => ({ ...f, view: '' }))
          }}
        />

        <LinhaFiltros ativos={[responsavel, tribunal].filter(Boolean).length}>
          <div className="form-campo aj-filtros-busca">
            <label className="form-campo-label" htmlFor="casos-busca">Buscar</label>
            <TextField.Root id="casos-busca" type="search" placeholder="Título, cliente, parte, número ou pasta" autoComplete="off"
              value={busca} onChange={(e) => setBusca(e.target.value)} />
          </div>
          <div className="form-campo">
            <label className="form-campo-label" id="casos-resp-rotulo">Responsável</label>
            <Select.Root value={responsavel || '__todos__'} onValueChange={v => setResponsavel(v === '__todos__' ? '' : v)}>
              <Select.Trigger aria-labelledby="casos-resp-rotulo" />
              <Select.Content>
                <Select.Item value="__todos__">Todos os responsáveis</Select.Item>
                {responsaveis.map(r => <Select.Item key={r} value={r}>{nomePessoa(r)}</Select.Item>)}
              </Select.Content>
            </Select.Root>
          </div>
          <div className="form-campo">
            <label className="form-campo-label" id="casos-tribunal-rotulo">Tribunal</label>
            <Select.Root value={tribunal || '__todos__'} onValueChange={v => setTribunal(v === '__todos__' ? '' : v)}>
              <Select.Trigger aria-labelledby="casos-tribunal-rotulo" />
              <Select.Content>
                <Select.Item value="__todos__">Todos os tribunais</Select.Item>
                {tribunais.map(t => <Select.Item key={t} value={t}>{t.toUpperCase()}</Select.Item>)}
              </Select.Content>
            </Select.Root>
          </div>
          <div className="form-campo">
            <label className="form-campo-label" id="casos-ordem-rotulo">Ordenar por</label>
            <Select.Root
              value={sorting[0]?.id ?? 'proximo'}
              onValueChange={v => setSorting([{ id: v, desc: v === 'movimentacao' || v === 'recente' }])}
            >
              <Select.Trigger aria-labelledby="casos-ordem-rotulo" />
              <Select.Content>
                <Select.Item value="proximo">Próximo compromisso</Select.Item>
                <Select.Item value="movimentacao">Última movimentação</Select.Item>
                <Select.Item value="titulo">Título</Select.Item>
                <Select.Item value="recente">Atualização mais recente</Select.Item>
              </Select.Content>
            </Select.Root>
          </div>
          {filtrosAtivos && <Button size="2" variant="soft" color="gray" onClick={() => setFiltros(f => ({ ...f, busca: '', responsavel: '', tribunal: '', pagina: '1', view: '' }))}>Limpar filtros</Button>}
          {!estreita && (
            <div className="aj-filtros-botao">
              <SeletorColunasTabela colunas={COLUNAS_OPCIONAIS} visibilidade={columnVisibility} onChange={setColumnVisibility} />
            </div>
          )}
        </LinhaFiltros>

        <div aria-live="polite">
          {carregando && <Carregamento colunas={6} />}
          {erro && (
            <Flex direction="column" gap="3">
              <Callout.Root color="red" size="1">
                <Callout.Icon><AlertTriangle size={14} /></Callout.Icon>
                <Callout.Text>{erro}</Callout.Text>
              </Callout.Root>
              <Button variant="soft" size="1" onClick={carregar} disabled={recarregando} style={{ alignSelf: 'flex-start' }}>Tentar novamente</Button>
            </Flex>
          )}
          {!carregando && casos && casos.length === 0 && (
            <Callout.Root color="blue" size="1">
              <Callout.Icon><Info size={14} /></Callout.Icon>
              <Callout.Text>Nenhum processo cadastrado ainda.</Callout.Text>
            </Callout.Root>
          )}
          {!carregando && casos && casos.length > 0 && ordenados.length === 0 && (
            <Callout.Root color="blue" size="1">
              <Callout.Icon><Info size={14} /></Callout.Icon>
              <Callout.Text>Nenhum processo nesta situação com estes filtros.</Callout.Text>
            </Callout.Root>
          )}
        </div>

        {!carregando && visiveis.length > 0 && (
          <section aria-label="Processos">
            {estreita ? (
              <ul className="casos-cartoes">
                {visiveis.map(c => (
                  <li key={c.id} className="casos-cartao">
                    <Flex align="start" gap="2">
                      <div style={{ flex: 1, minWidth: 0 }}>{titulo(c)}</div>
                      {estrela(c, true)}
                    </Flex>
                    <div>{numeros(c)}</div>
                    <div className="casos-cartao-linha">
                      {formatarNomeExibicao(nomeCliente(c.cliente_id)) || 'Sem cliente vinculado'}
                      {c.responsavel && <Text color="gray"> · {nomePessoa(c.responsavel)}</Text>}
                    </div>
                    <div className="casos-cartao-resumo">
                      <div><div className="casos-rotulo">Próximo</div>{compromisso(c)}</div>
                      <div><div className="casos-rotulo">Movimentação</div>{movimentacao(c)}</div>
                    </div>
                  </li>
                ))}
              </ul>
            ) : (
              <SplitViewTabela
                chave="casos"
                aberto={Boolean(casoAtivo)}
                onFechar={() => setAtivoId(null)}
                posicao={indiceAtivo >= 0 ? indiceAtivo + 1 : undefined}
                total={visiveis.length}
                onAnterior={() => { if (indiceAtivo > 0) setAtivoId(visiveis[indiceAtivo - 1].id) }}
                onProximo={() => { if (indiceAtivo >= 0 && indiceAtivo < visiveis.length - 1) setAtivoId(visiveis[indiceAtivo + 1].id) }}
                onAbrirCompleto={casoAtivo ? () => onAbrir(casoAtivo.id) : undefined}
                rotuloAbrirCompleto="Abrir processo"
                tituloPainel="Resumo do processo"
                painel={casoAtivo ? painelLateralCaso(casoAtivo) : null}
              >
                <TabelaDados
                  dados={visiveis}
                  colunas={colunasTabela}
                  getRowId={c => c.id}
                  ariaLabel="Processos"
                  className="casos-tabela-nova"
                  sorting={sorting}
                  ordenacaoManual
                  onSortingChange={atualizador => setSorting(typeof atualizador === 'function' ? atualizador(sorting) : atualizador)}
                  columnVisibility={columnVisibility}
                  onColumnVisibilityChange={atualizador => setColumnVisibility(typeof atualizador === 'function' ? atualizador(columnVisibility) : atualizador)}
                  rowSelection={rowSelection}
                  onRowSelectionChange={setRowSelection}
                  habilitarSelecao
                  selecaoDesabilitada={operandoLote}
                  activeRowId={ativoId}
                  onRowClick={(_, id) => setAtivoId(id)}
                  onLimparSelecao={() => setRowSelection({})}
                  onFecharPainel={() => setAtivoId(null)}
                  atalhosExtras={[{ tecla: 'f', rotulo: 'favoritar', executar: id => favoritar(id) }]}
                />
              </SplitViewTabela>
            )}
          </section>
        )}

        {!carregando && ordenados.length > 0 && (
          <nav aria-label="Páginas de processos" className="aj-paginacao">
            <Text size="2" color="gray">
              Mostrando {(paginaAtual - 1) * POR_PAGINA + 1}–{Math.min(paginaAtual * POR_PAGINA, ordenados.length)} de {ordenados.length} processo(s)
            </Text>
            <span style={{ marginLeft: 'auto' }} />
            <Button variant="soft" color="gray" size="2" disabled={paginaAtual <= 1} onClick={() => setPagina(paginaAtual - 1)} aria-label="Página anterior">Anterior</Button>
            <Text size="2">Página {paginaAtual} de {totalPaginas}</Text>
            <Button variant="soft" color="gray" size="2" disabled={paginaAtual >= totalPaginas} onClick={() => setPagina(paginaAtual + 1)} aria-label="Próxima página">Próxima</Button>
          </nav>
        )}

        <BarraLoteFlutuante
          quantidade={selecionadosCasos.length}
          rotuloSingular="processo selecionado"
          rotuloPlural="processos selecionados"
          ocupado={operandoLote}
          onLimpar={() => setRowSelection({})}
        >
          <DropdownMenu.Root>
            <DropdownMenu.Trigger>
              <Button size="1" variant="soft" color="gray" disabled={operandoLote}>
                <UserCheck size={13} aria-hidden="true" />
                Atribuir responsável
              </Button>
            </DropdownMenu.Trigger>
            <DropdownMenu.Content>
              {responsaveis.map(r => (
                <DropdownMenu.Item key={r} onSelect={() => void atribuirResponsavelLote(r)}>
                  {nomePessoa(r)}
                </DropdownMenu.Item>
              ))}
              {responsaveis.length > 0 && <DropdownMenu.Separator />}
              <DropdownMenu.Item onSelect={() => void atribuirResponsavelLote('')}>
                Remover responsável
              </DropdownMenu.Item>
            </DropdownMenu.Content>
          </DropdownMenu.Root>

          <DropdownMenu.Root>
            <DropdownMenu.Trigger>
              <Button size="1" variant="soft" color="gray" disabled={operandoLote}>
                Alterar situação
              </Button>
            </DropdownMenu.Trigger>
            <DropdownMenu.Content>
              <DropdownMenu.Item onSelect={() => void alterarDesfechoLote('')}>Em andamento</DropdownMenu.Item>
              <DropdownMenu.Separator />
              {Object.entries(ROTULO_DESFECHO).map(([chave, rotulo]) => (
                <DropdownMenu.Item key={chave} onSelect={() => void alterarDesfechoLote(chave)}>
                  {rotulo}
                </DropdownMenu.Item>
              ))}
            </DropdownMenu.Content>
          </DropdownMenu.Root>

          <Button size="1" variant="soft" color="gray" disabled={operandoLote} onClick={() => exportarLista(selecionadosCasos)}>
            <Download size={13} aria-hidden="true" />
            Exportar
          </Button>

          <Button size="1" variant="soft" color="red" disabled={operandoLote} onClick={() => setConfirmarExcluirLote(true)}>
            <Trash2 size={13} aria-hidden="true" />
            Excluir
          </Button>
        </BarraLoteFlutuante>

        <AlertDialog.Root open={confirmarExcluirLote} onOpenChange={setConfirmarExcluirLote}>
          <AlertDialog.Content maxWidth="420px">
            <AlertDialog.Title>Excluir {selecionadosCasos.length} processo(s)</AlertDialog.Title>
            <AlertDialog.Description>
              Tem certeza que deseja excluir os {selecionadosCasos.length} processos selecionados? Essa ação não pode ser desfeita.
            </AlertDialog.Description>
            <Flex gap="3" mt="4" justify="end">
              <AlertDialog.Cancel>
                <Button variant="soft" color="gray">Cancelar</Button>
              </AlertDialog.Cancel>
              <AlertDialog.Action>
                <Button color="red" disabled={operandoLote} onClick={() => void excluirLote()}>Excluir selecionados</Button>
              </AlertDialog.Action>
            </Flex>
          </AlertDialog.Content>
        </AlertDialog.Root>

        <AlertDialog.Root open={paraExcluir !== null} onOpenChange={(open) => !open && setParaExcluir(null)}>
          <AlertDialog.Content maxWidth="400px">
            <AlertDialog.Title>Excluir processo</AlertDialog.Title>
            <AlertDialog.Description>
              Excluir o processo "{paraExcluir?.titulo || '(sem título)'}"? Essa ação não pode ser desfeita.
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
        <NovoProcessoModal
          open={modalNovoAberto}
          launcherButtonRef={botaoNovo}
          clientes={clientes.map((c) => ({ id: c.id, nome: c.nome ?? '' }))}
          onClose={() => setModalNovoAberto(false)}
          onCriado={(novoCaso) => {
            queryClient.setQueryData(['casos', cliente?.token], (atual: Caso[] | undefined) => [...(atual ?? []), novoCaso])
            setModalNovoAberto(false)
            setCasoCriado(novoCaso)
          }}
        />
      </Flex>
    </div>
  )
}
