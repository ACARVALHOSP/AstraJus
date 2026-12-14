import LinhaFiltros from '../LinhaFiltros'
import CabecalhoPagina from '../CabecalhoPagina'
import Paginacao, { paginaPara, POR_PAGINA } from '../Paginacao'
import { ordenarLista } from '../OrdenacaoColunas'
import { useAvisos } from '../Avisos'
import CampoData from '../CampoData'
import Carregamento from '../Carregamento'
import BuscaProcesso from '../BuscaProcesso'
import AcoesTabela from '../AcoesTabela'
import { useEffect, useMemo, useState } from 'react'
import type { ColumnVisibilityState, RowSelectionState, SortingState } from '@tanstack/react-table'
import { useQuery } from '@tanstack/react-query'
import { useCasos, useNomePessoa, useResponsaveis } from '../api/consultas'
import { SeloContraprova } from './atividades/contraprova'
import { gerarDossie } from './atividades/dossie'
import { useContraprovas } from './atividades/useContraprovas'
import BlocoMemoriaPrazo from './atividades/BlocoMemoriaPrazo'
import { Badge, Button, Callout, Checkbox, Dialog, Flex, Select, Text, TextField } from '@radix-ui/themes'
import { AlertTriangle, CalendarCheck, Info, PanelRight } from 'lucide-react'
import { useCliente } from '../api/ClienteContext'
import { useNavegacao } from '../api/NavegacaoContext'
import { useFiltrosUrl } from '../api/useFiltrosUrl'
import { ErroMCP } from '../api/mcpClient'
import { buscarJson, enviarJson } from '../api/rest'
import { formatarNomeExibicao, formatarNumeroCNJ, tituloProcesso } from '../utils/formatadores'
import { useEstreita } from '../utils/useEstreita'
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
import AtividadeModal, { SEM_PROCESSO } from './casos/AtividadeModal'
import type { Atividade as AtividadeCaso } from './casos/AtividadesCaso'
import './atividades/atividades.scss'
import {
  COR_STATUS, COR_TIPO, dataCurta, grupoDe, isoLocal, ORDEM_GRUPOS, quandoRelativo, ROTULO_STATUS, ROTULO_TIPO, TITULO_GRUPO, type Atalho, type Grupo,
} from './atividades/dados'

const ORDEM_PADRAO_ATIV: SortingState = [{ id: 'quando', desc: false }]
const COLUNAS_OPCIONAIS_ATIV = [
  { id: 'processo', rotulo: 'Processo' },
  { id: 'responsavel', rotulo: 'Responsável' },
  { id: 'situacao', rotulo: 'Situação' },
]

type CasoResumo = { id: string; titulo?: string | null; responsavel?: string | null; processos?: string[] }
type Atividade = {
  id: number | string; caso_id: string; titulo: string; tipo: string; status: string
  responsavel?: string | null; data?: string | null; hora?: string | null; observacoes?: string | null
  caso: CasoResumo; agenda?: unknown
}
const chave = (a: Atividade) => `${a.caso_id}:${a.id}`
const SEM_ATIVIDADES: Atividade[] = []
const SEM_TEXTOS: string[] = []
const SEM_PROCESSOS: CasoResumo[] = []

export default function Atividades() {
  const { cliente } = useCliente()
  const nomePessoa = useNomePessoa()
  const { irPara } = useNavegacao()
  const estreita = useEstreita()
  const [hoje, setHoje] = useState(() => isoLocal(new Date()))
  // Filtros na URL ("#/atividades?atalho=atrasadas&responsavel=ana"): recarregar ou compartilhar mantém a lista.
  const [filtros, setFiltros] = useFiltrosUrl('atividades',
    { situacao: 'abertas', atalho: '', tipo: '', responsavel: '', rp: '', busca: '', ordem: serializarOrdenacao(ORDEM_PADRAO_ATIV), colunas: '', view: '' },
    {
      normalizar: f => ({
        ...f,
        situacao: f.situacao === 'concluidas' ? 'concluidas' : 'abertas',
        atalho: ['atrasadas', 'hoje', 'semana', 'sem_data'].includes(f.atalho) ? f.atalho : '',
      }),
    })
  const { views: viewsSalvas, criarView, criando: salvandoView, excluirView } = useViewsSalvas('atividades')
  const [ativaChave, setAtivaChave] = useState<string | null>(null)
  const sorting = useMemo(() => lerOrdenacao(filtros.ordem, ORDEM_PADRAO_ATIV), [filtros.ordem])
  const columnVisibility = useMemo<ColumnVisibilityState>(() => lerColunasOcultas(filtros.colunas, []), [filtros.colunas])
  const setSorting = (nova: SortingState) => setFiltros(f => ({ ...f, ordem: serializarOrdenacao(nova.length ? nova : ORDEM_PADRAO_ATIV) }))
  const setColumnVisibility = (nova: ColumnVisibilityState) => setFiltros(f => ({ ...f, colunas: serializarColunasOcultas(nova) }))
  const situacao = filtros.situacao as 'abertas' | 'concluidas', atalho = filtros.atalho as Atalho
  const tipo = filtros.tipo, responsavel = filtros.responsavel, responsavelProcesso = filtros.rp, busca = filtros.busca
  const mudar = (parcial: Partial<typeof filtros>) => setFiltros(f => ({ ...f, ...parcial }))
  const setSituacao = (v: 'abertas' | 'concluidas') => mudar({ situacao: v })
  const setAtalho = (v: Atalho) => mudar({ atalho: v })
  const setTipo = (v: string) => mudar({ tipo: v })
  const setResponsavel = (v: string) => mudar({ responsavel: v })
  const setResponsavelProcesso = (v: string) => mudar({ rp: v })
  const setBusca = (v: string) => mudar({ busca: v })
  const [textoBusca, setTextoBusca] = useState(busca) // o que está sendo digitado; vira filtro depois de uma pausa
  const [operando, setOperando] = useState(false)
  const [erroAcao, setErroAcao] = useState('')
  const { avisar } = useAvisos()
  const [selecionadasBrutas, setSelecionadas] = useState<Set<string>>(new Set())
  const [dialogo, setDialogo] = useState<'' | 'reatribuir' | 'data' | 'nova'>('')
  const [novoResponsavel, setNovoResponsavel] = useState(''), [novaData, setNovaData] = useState('')
  const [processoNovo, setProcessoNovo] = useState('')
  const [editando, setEditando] = useState<{ casoId: string; atividade: AtividadeCaso | null } | null>(null)
  useEffect(() => {
    if (textoBusca.trim() === busca) return
    const espera = window.setTimeout(() => setFiltros(f => ({ ...f, busca: textoBusca.trim() })), 400)
    return () => window.clearTimeout(espera)
  }, [textoBusca, busca, setFiltros])
  // Voltar/avançar do navegador troca a busca na URL: o campo acompanha.
  useEffect(() => { setTextoBusca(atual => (atual.trim() === busca ? atual : busca)) }, [busca]) // eslint-disable-line react-hooks/set-state-in-effect
  useEffect(() => {
    // Vira o dia sem recarregar a página: reagrupa as atividades à meia-noite.
    const relogio = window.setInterval(() => setHoje(isoLocal(new Date())), 60_000)
    return () => window.clearInterval(relogio)
  }, [])

  // A chave inclui os filtros: cada combinação tem o seu cache e a troca de filtro busca só o que falta.
  const consulta = useQuery({
    queryKey: ['atividades', cliente?.token, { situacao, tipo, responsavel, responsavelProcesso, busca }],
    enabled: Boolean(cliente),
    queryFn: ({ signal }) => {
      const query = new URLSearchParams({
        situacao, ...(tipo ? { tipo } : {}), ...(responsavel ? { responsavel } : {}),
        ...(responsavelProcesso ? { responsavel_processo: responsavelProcesso } : {}), ...(busca ? { busca } : {}),
      })
      return buscarJson<{ atividades: Atividade[] }>(cliente, `/atividades?${query}`, signal).then(d => d.atividades ?? [])
    },
  })
  const carregando = Boolean(cliente) && consulta.isPending
  const atividades = consulta.data ?? SEM_ATIVIDADES
  // O cadastro de responsáveis é complementar: se falhar, os filtros só ficam sem opções.
  const responsaveis = useResponsaveis().data ?? SEM_TEXTOS
  // Os processos só são buscados quando a janela de nova atividade abre.
  const consultaProcessos = useCasos<CasoResumo>({ enabled: dialogo === 'nova' })
  const processos = consultaProcessos.data ?? SEM_PROCESSOS
  const erro = erroAcao
    || (consulta.error ? (consulta.error instanceof ErroMCP ? consulta.error.message : 'Não foi possível carregar as atividades. Tente de novo.') : '')
    || (consultaProcessos.error ? (consultaProcessos.error instanceof ErroMCP ? consultaProcessos.error.message : 'Não foi possível carregar os processos.') : '')
  const carregar = async () => { setErroAcao(''); await consulta.refetch() }
  // A seleção só vale para o que continua na lista (ex.: depois de concluir ou trocar de filtro).
  const selecionadas = useMemo(() => {
    const visiveis = new Set(atividades.map(chave))
    return new Set([...selecionadasBrutas].filter(k => visiveis.has(k)))
  }, [selecionadasBrutas, atividades])

  const contagem = useMemo(() => {
    const c: Record<Grupo, number> = { atrasadas: 0, hoje: 0, semana: 0, depois: 0, sem_data: 0 }
    for (const a of atividades) c[grupoDe(a, hoje)]++
    return c
  }, [atividades, hoje])
  // Padrão: por data, agrupado (Atrasadas, Hoje…). Ordenar por outra coluna mostra a lista corrida.
  const ordemAtual = { campo: sorting[0]?.id ?? 'quando', direcao: (sorting[0]?.desc ? 'desc' : 'asc') as 'asc' | 'desc' }
  const porData = ordemAtual.campo === 'quando' && ordemAtual.direcao === 'asc'
  const filtradasAtalho = situacao === 'concluidas' || !atalho ? atividades : atividades.filter(a => grupoDe(a, hoje) === atalho)
  const visiveis = porData ? filtradasAtalho : ordenarLista(filtradasAtalho, ordemAtual, {
    quando: a => a.data ? `${a.data}${a.hora ?? ''}` : null,
    atividade: a => a.titulo,
    processo: a => a.caso?.titulo ?? '',
    responsavel: a => a.responsavel ?? '',
    situacao: a => a.status,
  })
  // 20 por página; volta para a 1ª página quando os filtros mudam. Os grupos (Atrasadas, Hoje…)
  // são montados com os itens da página, que já vêm em ordem de data.
  const chavePagina = [situacao, atalho, tipo, responsavel, responsavelProcesso, busca, ordemAtual.campo, ordemAtual.direcao].join('|')
  const [estadoPagina, setEstadoPagina] = useState({ chave: chavePagina, pagina: 1 })
  const pagina = paginaPara(estadoPagina, chavePagina)
  const naPagina = useMemo(() => visiveis.slice((pagina - 1) * POR_PAGINA, pagina * POR_PAGINA), [visiveis, pagina])
  const grupos = useMemo(() => {
    if (situacao === 'concluidas' || !porData) return [{ grupo: null as Grupo | null, itens: naPagina }]
    return ORDEM_GRUPOS.map(g => ({ grupo: g as Grupo | null, itens: naPagina.filter(a => grupoDe(a, hoje) === g) })).filter(g => g.itens.length)
  }, [naPagina, situacao, hoje, porData])
  const responsaveisProcesso = useMemo(() => [...new Set(atividades.map(a => a.caso.responsavel).filter((r): r is string => Boolean(r)))].sort(), [atividades])
  const filtrosAtivos = Boolean(tipo || responsavel || responsavelProcesso || busca)
  const lote = selecionadas.size > 0
  const ocupado = carregando || consulta.isFetching || operando
  const rowSelection = useMemo<RowSelectionState>(() => {
    const m: RowSelectionState = {}
    selecionadas.forEach(k => { m[k] = true })
    return m
  }, [selecionadas])
  const linhasOrdenadas = useMemo(() => grupos.flatMap(g => g.itens), [grupos])
  const indiceAtivo = ativaChave ? linhasOrdenadas.findIndex(a => chave(a) === ativaChave) : -1
  const atividadeAtiva = indiceAtivo >= 0 ? linhasOrdenadas[indiceAtivo] : null

  function aplicarViewSalva(view: ViewSalva) {
    const f = view.estado.filtros ?? {}
    setFiltros(atual => ({
      ...atual,
      situacao: f.situacao === 'concluidas' ? 'concluidas' : 'abertas',
      atalho: f.atalho ?? '',
      tipo: f.tipo ?? '',
      responsavel: f.responsavel ?? '',
      rp: f.rp ?? '',
      busca: f.busca ?? '',
      ordem: view.estado.sorting ? serializarOrdenacao(view.estado.sorting) : atual.ordem,
      colunas: view.estado.columnVisibility ? serializarColunasOcultas(view.estado.columnVisibility) : atual.colunas,
      view: view.id,
    }))
    setSelecionadas(new Set())
  }

  function alternar(a: Atividade) {
    setSelecionadas(s => { const n = new Set(s); const k = chave(a); if (n.has(k)) n.delete(k); else n.add(k); return n })
  }
  type Par = [Atividade, Record<string, unknown>]
  async function aplicar(pares: Par[]) {
    const feitas: Atividade[] = []
    const falhas: string[] = []
    for (const [a, campos] of pares) {
      try {
        await enviarJson(cliente, `/casos/${a.caso_id}/atividades/${a.id}`, campos, 'PATCH')
        feitas.push(a)
      } catch (e) { falhas.push(`${a.titulo}: ${e instanceof ErroMCP ? e.message : 'falha inesperada'}`) }
    }
    if (falhas.length) avisar({ tipo: 'erro', texto: `Não foi possível atualizar ${falhas.length}: ${falhas.join('; ')}` })
    return feitas
  }
  async function atualizar(alvos: Atividade[], campos: Record<string, unknown>, descricao: string) {
    if (!alvos.length || operando) return
    setOperando(true)
    const feitas = await aplicar(alvos.map(a => [a, campos] as Par))
    // Falhas continuam selecionadas para nova tentativa.
    const chavesFeitas = new Set(feitas.map(chave))
    setSelecionadas(s => new Set([...s].filter(k => !chavesFeitas.has(k))))
    setOperando(false)
    await carregar()
    if (!feitas.length) return
    // Guarda os valores anteriores de cada atividade para o "Desfazer".
    const anteriores: Par[] = feitas.map(a => [a, Object.fromEntries(Object.keys(campos).map(k => [k, (a as Record<string, unknown>)[k] ?? null]))])
    avisar({
      texto: feitas.length === 1 ? `“${feitas[0].titulo}” ${descricao.slice(0, -1)}.` : `${feitas.length} atividades ${descricao}.`,
      desfazer: async () => { await aplicar(anteriores); await carregar() },
    })
  }
  const selecionadasLista = () => atividades.filter(a => selecionadas.has(chave(a)))
  function abrirProcesso(a: Atividade) { if (a.caso_id === SEM_PROCESSO) { editar(a); return } irPara('casos', { id: a.caso_id, aba: 'atividades', atividadeId: a.id }) }
  function editar(a: Atividade) {
    setEditando({ casoId: a.caso_id, atividade: { ...a, id: String(a.id) } as unknown as AtividadeCaso })
  }
  function abrirNova() {
    setProcessoNovo(''); setDialogo('nova')
  }

  function acaoPrincipal(a: Atividade, grande = false) {
    const tamanho = grande ? '3' : '1'
    return a.status === 'concluida'
      ? <Button size={tamanho} variant="soft" color="gray" style={grande ? { flex: 1 } : undefined} disabled={ocupado || lote} onClick={() => atualizar([a], { status: 'pendente' }, 'reabertas')}>Reabrir</Button>
      : <Button size={tamanho} variant="soft" style={grande ? { flex: 1 } : undefined} disabled={ocupado || lote} onClick={() => atualizar([a], { status: 'concluida' }, 'concluídas')}>Concluir</Button>
  }
  function menu(a: Atividade) {
    const bloqueado = ocupado || lote
    const mudar = (status: string) => ({ texto: `Marcar como “${ROTULO_STATUS[status].toLowerCase()}”`, desabilitada: bloqueado || a.status === status, executar: () => atualizar([a], { status }, 'atualizadas') })
    return <AcoesTabela rotulo={a.titulo} acoes={[
      ...(a.caso_id === SEM_PROCESSO ? [] : [{ texto: 'Abrir processo', executar: () => abrirProcesso(a) }]),
      { texto: 'Editar atividade', desabilitada: bloqueado, executar: () => editar(a) },
      ...(a.tipo === 'prazo' ? [{ texto: 'Gerar dossiê do prazo', desabilitada: bloqueado, executar: () => { void gerarDossie(cliente, a.id, avisar) } }] : []),
      ...(a.status === 'concluida' ? [] : [mudar('pendente'), mudar('em_andamento'), mudar('aguardando')]),
    ]} />
  }
  const contraprova = useContraprovas(naPagina)
  const seloTipo = (a: Atividade) => <><Badge color={COR_TIPO[a.tipo] ?? 'gray'} variant="soft">{ROTULO_TIPO[a.tipo] ?? a.tipo}</Badge><SeloContraprova c={contraprova[String(a.id)]} /></>
  const seloStatus = (a: Atividade) => <Badge color={COR_STATUS[a.status] ?? 'gray'} variant="soft" radius="full">{ROTULO_STATUS[a.status] ?? a.status}</Badge>
  const atrasada = (a: Atividade) => a.status !== 'concluida' && grupoDe(a, hoje) === 'atrasadas'
  const processoNumero = (a: Atividade) => formatarNumeroCNJ(a.caso.processos?.[0] ?? '')
  const processoDaAtividade = (a: Atividade) => a.caso_id === SEM_PROCESSO ? 'Sem processo' : tituloProcesso(a.caso.titulo) || 'Processo sem título'

  const viewsPadrao: ViewPadrao[] = [
    { id: 'atrasadas', rotulo: 'Atrasadas', contagem: situacao === 'abertas' ? contagem.atrasadas : undefined, alerta: true },
    { id: 'hoje', rotulo: 'Hoje', contagem: situacao === 'abertas' ? contagem.hoje : undefined },
    { id: 'semana', rotulo: 'Próximos 7 dias', contagem: situacao === 'abertas' ? contagem.semana : undefined },
    { id: 'sem_data', rotulo: 'Sem data', contagem: situacao === 'abertas' ? contagem.sem_data : undefined },
    { id: 'todas', rotulo: 'Todas abertas', contagem: situacao === 'abertas' ? atividades.length : undefined },
    { id: 'concluidas', rotulo: 'Concluídas', icone: <CalendarCheck size={14} aria-hidden="true" /> },
  ]

  const colunasTabela: ColunaTabela<Atividade>[] = [
    {
      id: 'quando',
      header: 'Quando',
      enableHiding: false,
      meta: { className: 'atividades-col-quando', numerica: true } satisfies ColunaMeta,
      cell: ({ row }) => (
        <>
          <div className="atividades-data">{dataCurta(row.original.data)}</div>
          <div className={atrasada(row.original) ? 'atividades-relativo atividades-alerta' : 'atividades-relativo'}>{quandoRelativo(row.original, hoje)}</div>
        </>
      ),
    },
    {
      id: 'atividade',
      header: 'Atividade',
      enableHiding: false,
      cell: ({ row }) => (
        <>
          <div className="atividades-titulo">{formatarNomeExibicao(row.original.titulo)}</div>
          <Flex gap="2" align="center" mt="1" wrap="wrap">
            {seloTipo(row.original)}
            {Boolean(row.original.agenda) && <Text size="1" color="gray">na agenda Google</Text>}
          </Flex>
        </>
      ),
    },
    {
      id: 'processo',
      header: 'Processo',
      meta: { className: 'atividades-col-processo' } satisfies ColunaMeta,
      cell: ({ row }) => (
        <>
          <button type="button" className="atividades-link" title={processoDaAtividade(row.original)} onClick={() => abrirProcesso(row.original)}>{processoDaAtividade(row.original)}</button>
          {processoNumero(row.original) && <div className="atividades-secundario td-mono">{processoNumero(row.original)}</div>}
        </>
      ),
    },
    {
      id: 'responsavel',
      header: 'Responsável',
      meta: { className: 'atividades-col-resp' } satisfies ColunaMeta,
      cell: ({ row }) => <span>{row.original.responsavel ? nomePessoa(row.original.responsavel) : <Text color="gray">Sem responsável</Text>}</span>,
    },
    {
      id: 'situacao',
      header: 'Situação',
      meta: { className: 'atividades-col-situacao' } satisfies ColunaMeta,
      cell: ({ row }) => seloStatus(row.original),
    },
    {
      id: 'acoes',
      header: 'Ações',
      enableSorting: false,
      enableHiding: false,
      meta: { acoes: true, className: 'atividades-col-acoes' } satisfies ColunaMeta,
      cell: ({ row }) => <Flex gap="1" justify="end" align="center">{acaoPrincipal(row.original)}{menu(row.original)}</Flex>,
    },
  ]

  function painelLateralAtividade(a: Atividade) {
    return (
      <>
        <Flex direction="column" gap="2">
          <Flex align="center" gap="2" wrap="wrap">
            {seloTipo(a)}
            {seloStatus(a)}
          </Flex>
          <Text size="3" weight="bold">{formatarNomeExibicao(a.titulo)}</Text>
          <div className={atrasada(a) ? 'atividades-alerta' : undefined}>
            <Text size="2" weight="medium">{dataCurta(a.data)}{a.hora ? ` · ${a.hora.slice(0, 5)}` : ''} · {quandoRelativo(a, hoje)}</Text>
          </div>
        </Flex>

        <div className="td-painel-bloco">
          <div className="td-painel-grade">
            <div>
              <div className="td-painel-rotulo">Processo</div>
              <button type="button" className="atividades-link" onClick={() => abrirProcesso(a)}>{processoDaAtividade(a)}</button>
              {processoNumero(a) && <div className="atividades-secundario td-mono">{processoNumero(a)}</div>}
            </div>
            <div>
              <div className="td-painel-rotulo">Responsável</div>
              <Text size="2" weight="medium">{a.responsavel ? nomePessoa(a.responsavel) : 'Sem responsável'}</Text>
            </div>
          </div>
        </div>

        {a.observacoes && (
          <div className="td-painel-bloco">
            <BlocoMemoriaPrazo observacoes={a.observacoes} />
          </div>
        )}

        <div className="td-painel-bloco">
          <Text size="2" weight="bold">Ações rápidas</Text>
          <Flex gap="2" wrap="wrap">
            {acaoPrincipal(a)}
            <Button size="1" variant="soft" color="gray" disabled={ocupado || lote} onClick={() => editar(a)}>Editar atividade</Button>
            {a.tipo === 'prazo' && (
              <Button size="1" variant="soft" color="gray" disabled={ocupado || lote} onClick={() => { void gerarDossie(cliente, a.id, avisar) }}>
                Gerar dossiê do prazo
              </Button>
            )}
          </Flex>
        </div>
      </>
    )
  }

  return (
    <Flex direction="column" gap="5" className="atividades-tela">
      <CabecalhoPagina
        titulo="Atividades"
        descricao="Prazos, audiências e tarefas de todos os processos, em ordem de data. As datas são as cadastradas, sem cálculo de prazo."
        acoes={<>
          {!estreita && linhasOrdenadas.length > 0 && (
            <Button variant="soft" color="gray" size="2" onClick={() => setAtivaChave(ativaChave ? null : chave(linhasOrdenadas[0]))}>
              <PanelRight size={14} aria-hidden="true" />
              {ativaChave ? 'Ocultar painel' : 'Painel lateral'}
            </Button>
          )}
          <Button variant="soft" color="gray" size="2" onClick={carregar} disabled={ocupado}>Atualizar</Button>
          <Button size="2" disabled={!cliente} onClick={abrirNova}>Nova atividade</Button>
        </>}
      />

      <BarraViews
        rotuloGrupo="Período e views salvas de atividades"
        viewsPadrao={viewsPadrao}
        viewsSalvas={viewsSalvas}
        ativaId={filtros.view ? `salva:${filtros.view}` : (situacao === 'concluidas' ? 'concluidas' : (atalho || 'todas'))}
        onSelecionarPadrao={(id) => {
          if (id === 'concluidas') { setSituacao('concluidas'); setAtalho(''); mudar({ view: '' }) }
          else { setSituacao('abertas'); setAtalho((id === 'todas' ? '' : id) as Atalho); mudar({ view: '' }) }
          setSelecionadas(new Set())
        }}
        onSelecionarSalva={aplicarViewSalva}
        salvando={salvandoView}
        onSalvarAtual={async ({ nome, compartilhada }) => {
          const criada = await criarView({
            nome,
            compartilhada,
            estado: {
              filtros: { situacao, atalho, tipo, responsavel, rp: responsavelProcesso, busca },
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

      <LinhaFiltros ativos={[tipo, responsavel, responsavelProcesso].filter(Boolean).length}>
        <div className="form-campo aj-filtros-busca">
          <label className="form-campo-label" htmlFor="atividades-busca">Buscar</label>
          <TextField.Root id="atividades-busca" type="search" placeholder="Atividade, processo ou número" autoComplete="off"
            value={textoBusca} onChange={e => setTextoBusca(e.target.value)} />
        </div>
        <div className="form-campo">
          <label className="form-campo-label" id="atividades-resp-rotulo">Responsável pela atividade</label>
          <Select.Root value={responsavel || '__todos__'} onValueChange={v => setResponsavel(v === '__todos__' ? '' : v)}>
            <Select.Trigger aria-labelledby="atividades-resp-rotulo" />
            <Select.Content>
              <Select.Item value="__todos__">Todos os responsáveis</Select.Item>
              {responsaveis.map(r => <Select.Item key={r} value={r}>{nomePessoa(r)}</Select.Item>)}
              <Select.Item value="__sem__">Sem responsável</Select.Item>
            </Select.Content>
          </Select.Root>
        </div>
        <div className="form-campo">
          <label className="form-campo-label" id="atividades-tipo-rotulo">Tipo</label>
          <Select.Root value={tipo || '__todos__'} onValueChange={v => setTipo(v === '__todos__' ? '' : v)}>
            <Select.Trigger aria-labelledby="atividades-tipo-rotulo" />
            <Select.Content>
              <Select.Item value="__todos__">Todos os tipos</Select.Item>
              {Object.entries(ROTULO_TIPO).map(([v, r]) => <Select.Item key={v} value={v}>{r}</Select.Item>)}
            </Select.Content>
          </Select.Root>
        </div>
        <div className="form-campo">
          <label className="form-campo-label" id="atividades-proc-rotulo">Responsável pelo processo</label>
          <Select.Root value={responsavelProcesso || '__todos__'} onValueChange={v => setResponsavelProcesso(v === '__todos__' ? '' : v)}>
            <Select.Trigger aria-labelledby="atividades-proc-rotulo" />
            <Select.Content>
              <Select.Item value="__todos__">Todos os responsáveis</Select.Item>
              {[...new Set([...responsaveisProcesso, ...(responsavelProcesso ? [responsavelProcesso] : [])])].map(r =>
                <Select.Item key={r} value={r}>{nomePessoa(r)}</Select.Item>)}
            </Select.Content>
          </Select.Root>
        </div>
        {filtrosAtivos && (
          <Button variant="soft" color="gray" size="2" onClick={() => { setTipo(''); setResponsavel(''); setResponsavelProcesso(''); setTextoBusca(''); setBusca('') }}>
            Limpar filtros
          </Button>
        )}
      </LinhaFiltros>
      {!estreita && <Flex justify="end" mt="-3" gap="3" align="center">
        {!porData && <Button size="2" variant="ghost" color="gray" onClick={() => setSorting(ORDEM_PADRAO_ATIV)}>Voltar à ordem por data</Button>}
        <SeletorColunasTabela colunas={COLUNAS_OPCIONAIS_ATIV} visibilidade={columnVisibility} onChange={setColumnVisibility} />
      </Flex>}

      <section aria-label="Lista de atividades" aria-busy={ocupado}>
        {estreita ? (
          <div className="atividades-cartoes">
            {grupos.map(({ grupo, itens }) => (
              <section key={grupo ?? 'todas'} aria-label={grupo ? TITULO_GRUPO[grupo] : 'Concluídas'}>
                {grupo && <h2 className={`atividades-grupo-titulo${grupo === 'atrasadas' ? ' atividades-alerta' : ''}`}>{TITULO_GRUPO[grupo]} · {itens.length}</h2>}
                <ul>
                  {itens.map(a => {
                    const [, m, d] = (a.data ?? '').slice(0, 10).split('-')
                    return (
                      <li key={chave(a)} className="atividades-cartao">
                        <div className={`atividades-cartao-data${atrasada(a) ? ' atividades-alerta' : ''}`}>
                          <span className="atividades-cartao-dia">{a.data ? d : '—'}</span>
                          <span className="atividades-cartao-mes">{a.data ? ['jan', 'fev', 'mar', 'abr', 'mai', 'jun', 'jul', 'ago', 'set', 'out', 'nov', 'dez'][Number(m) - 1] : 'sem data'}</span>
                          <span className="atividades-cartao-hora">{quandoRelativo(a, hoje)}</span>
                        </div>
                        <div className="atividades-cartao-corpo">
                          <Flex gap="2" align="center" wrap="wrap">
                            <Checkbox aria-label={`Selecionar ${a.titulo}`} checked={selecionadas.has(chave(a))} disabled={ocupado} onCheckedChange={() => alternar(a)} />
                            {seloTipo(a)}
                            <Text size="1" color="gray">{a.responsavel ? nomePessoa(a.responsavel) : 'Sem responsável'}</Text>
                          </Flex>
                          <Text as="p" size="3" weight="bold">{formatarNomeExibicao(a.titulo)}</Text>
                          <button type="button" className="atividades-link" title={processoDaAtividade(a)} onClick={() => abrirProcesso(a)}>{processoDaAtividade(a)}</button>
                          <Flex gap="2" mt="1">{acaoPrincipal(a, true)}{menu(a)}</Flex>
                        </div>
                      </li>
                    )
                  })}
                </ul>
              </section>
            ))}
          </div>
        ) : (
          <SplitViewTabela
            chave="atividades"
            aberto={Boolean(atividadeAtiva)}
            onFechar={() => setAtivaChave(null)}
            posicao={indiceAtivo >= 0 ? indiceAtivo + 1 : undefined}
            total={linhasOrdenadas.length}
            onAnterior={() => { if (indiceAtivo > 0) setAtivaChave(chave(linhasOrdenadas[indiceAtivo - 1])) }}
            onProximo={() => { if (indiceAtivo >= 0 && indiceAtivo < linhasOrdenadas.length - 1) setAtivaChave(chave(linhasOrdenadas[indiceAtivo + 1])) }}
            onAbrirCompleto={atividadeAtiva ? () => abrirProcesso(atividadeAtiva) : undefined}
            rotuloAbrirCompleto="Abrir processo"
            tituloPainel="Resumo da atividade"
            painel={atividadeAtiva ? painelLateralAtividade(atividadeAtiva) : null}
          >
            <TabelaDados
              dados={linhasOrdenadas}
              colunas={colunasTabela}
              getRowId={chave}
              ariaLabel={situacao === 'concluidas' ? 'Atividades concluídas' : 'Atividades abertas'}
              className="atividades-tabela"
              sorting={sorting}
              ordenacaoManual
              onSortingChange={atualizador => setSorting(typeof atualizador === 'function' ? atualizador(sorting) : atualizador)}
              columnVisibility={columnVisibility}
              onColumnVisibilityChange={atualizador => setColumnVisibility(typeof atualizador === 'function' ? atualizador(columnVisibility) : atualizador)}
              rowSelection={rowSelection}
              onRowSelectionChange={atualizador => {
                if (ocupado) return
                const novo = typeof atualizador === 'function' ? atualizador(rowSelection) : atualizador
                setSelecionadas(new Set(Object.keys(novo).filter(k => novo[k])))
              }}
              habilitarSelecao
              selecaoDesabilitada={ocupado}
              activeRowId={ativaChave}
              onRowClick={(_, id) => setAtivaChave(id)}
              onLimparSelecao={() => setSelecionadas(new Set())}
              onFecharPainel={() => setAtivaChave(null)}
              grupoDe={situacao === 'concluidas' || !porData ? undefined : (a => grupoDe(a, hoje))}
              renderCabecalhoGrupo={(grupo, qtd) => (
                <>
                  <span className={grupo === 'atrasadas' ? 'atividades-alerta' : undefined}>{TITULO_GRUPO[grupo as Grupo]}</span>
                  <span className="atividades-grupo-qtd">{qtd}</span>
                </>
              )}
            />
          </SplitViewTabela>
        )}
      </section>

      <BarraLoteFlutuante
        quantidade={selecionadas.size}
        rotuloSingular="atividade selecionada"
        rotuloPlural="atividades selecionadas"
        ocupado={ocupado}
        onLimpar={() => setSelecionadas(new Set())}
      >
        {situacao === 'abertas'
          ? <Button size="1" disabled={ocupado} onClick={() => atualizar(selecionadasLista(), { status: 'concluida' }, 'concluídas')}>Concluir</Button>
          : <Button size="1" disabled={ocupado} onClick={() => atualizar(selecionadasLista(), { status: 'pendente' }, 'reabertas')}>Reabrir</Button>}
        <Button size="1" variant="soft" color="gray" disabled={ocupado} onClick={() => { setNovoResponsavel(''); setDialogo('reatribuir') }}>Reatribuir</Button>
        <Button size="1" variant="soft" color="gray" disabled={ocupado} onClick={() => { setNovaData(''); setDialogo('data') }}>Mudar data</Button>
      </BarraLoteFlutuante>

      {erro && <Callout.Root color="red" size="1" role="alert"><Callout.Icon><AlertTriangle size={14} /></Callout.Icon><Callout.Text>{erro}</Callout.Text></Callout.Root>}
      {carregando && <Carregamento tipo="tabela" descricao="Carregando atividades…" />}
      {!carregando && !erro && !visiveis.length && (
        <Callout.Root color="blue" size="1">
          <Callout.Icon><Info size={14} /></Callout.Icon>
          <Callout.Text>
            {!cliente ? 'Conecte-se na tela Acesso para ver as atividades.'
              : situacao === 'concluidas' ? 'Nenhuma atividade concluída com estes filtros.'
                : atalho || filtrosAtivos ? 'Nenhuma atividade aberta com estes filtros.' : 'Nenhuma atividade aberta. Tudo em dia.'}
          </Callout.Text>
        </Callout.Root>
      )}
      {!carregando && visiveis.length > POR_PAGINA && (
        <Paginacao pagina={pagina} total={visiveis.length} nome="atividades"
          onPagina={n => { setEstadoPagina({ chave: chavePagina, pagina: n }); document.getElementById('main-content')?.scrollTo({ top: 0 }) }} />
      )}
      {!carregando && visiveis.length > 0 && visiveis.length <= POR_PAGINA && (
        <Text size="2" color="gray">
          {situacao === 'concluidas' ? `${visiveis.length} atividade(s) concluída(s)` : `${visiveis.length} de ${atividades.length} atividade(s) abertas`}
        </Text>
      )}


      <Dialog.Root open={dialogo === 'reatribuir'} onOpenChange={v => { if (!v) setDialogo('') }}>
        <Dialog.Content maxWidth="420px">
          <Dialog.Title>Reatribuir {selecionadas.size} atividade(s)</Dialog.Title>
          <div className="form-campo">
            <label className="form-campo-label" id="reatribuir-rotulo">Novo responsável</label>
            <Select.Root value={novoResponsavel || undefined} onValueChange={setNovoResponsavel}>
              <Select.Trigger aria-labelledby="reatribuir-rotulo" placeholder="Selecione o responsável" />
              <Select.Content>{responsaveis.map(r => <Select.Item key={r} value={r}>{nomePessoa(r)}</Select.Item>)}</Select.Content>
            </Select.Root>
          </div>
          <Flex gap="3" mt="4" justify="end">
            <Dialog.Close><Button variant="soft" color="gray">Cancelar</Button></Dialog.Close>
            <Button disabled={!novoResponsavel || operando} onClick={() => { setDialogo(''); void atualizar(selecionadasLista(), { responsavel: novoResponsavel }, 'reatribuídas') }}>Reatribuir</Button>
          </Flex>
        </Dialog.Content>
      </Dialog.Root>

      <Dialog.Root open={dialogo === 'data'} onOpenChange={v => { if (!v) setDialogo('') }}>
        <Dialog.Content maxWidth="420px">
          <Dialog.Title>Mudar a data de {selecionadas.size} atividade(s)</Dialog.Title>
          <div className="form-campo">
            <label className="form-campo-label" htmlFor="atividades-nova-data">Nova data</label>
            <CampoData id="atividades-nova-data" value={novaData} onChange={setNovaData} />
          </div>
          <Flex gap="3" mt="4" justify="end">
            <Dialog.Close><Button variant="soft" color="gray">Cancelar</Button></Dialog.Close>
            <Button disabled={!novaData || operando} onClick={() => { setDialogo(''); void atualizar(selecionadasLista(), { data: novaData }, 'remarcadas') }}>Mudar data</Button>
          </Flex>
        </Dialog.Content>
      </Dialog.Root>

      <Dialog.Root open={dialogo === 'nova'} onOpenChange={v => { if (!v) setDialogo('') }}>
        <Dialog.Content maxWidth="480px">
          <Dialog.Title>Nova atividade: selecionar processo</Dialog.Title>
          <Dialog.Description size="2" color="gray" mb="3">Escolha o processo ou crie uma atividade sem processo (ex.: reunião com novo cliente).</Dialog.Description>
          {processos.length ? (
            <div className="form-campo">
              <label className="form-campo-label" htmlFor="nova-processo">Processo</label>
              <BuscaProcesso id="nova-processo" casos={processos} valor={processoNovo} onChange={setProcessoNovo} />
            </div>
          ) : <Carregamento tipo="texto" descricao="Carregando processos…" />}
          <Flex gap="3" mt="4" justify="end">
            <Dialog.Close><Button variant="soft" color="gray">Cancelar</Button></Dialog.Close>
            <Button variant="soft" onClick={() => { setDialogo(''); setEditando({ casoId: SEM_PROCESSO, atividade: null }) }}>Sem processo</Button>
            <Button disabled={!processoNovo} onClick={() => { setDialogo(''); setEditando({ casoId: processoNovo, atividade: null }) }}>Continuar</Button>
          </Flex>
        </Dialog.Content>
      </Dialog.Root>

      {editando && (
        <AtividadeModal open casoId={editando.casoId} atividade={editando.atividade}
          onClose={() => setEditando(null)} onSalva={() => { setEditando(null); void carregar() }} />
      )}
    </Flex>
  )
}
