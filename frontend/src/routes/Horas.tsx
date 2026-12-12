import { useEffect, useMemo, useState } from 'react'
import type { RowSelectionState, SortingState } from '@tanstack/react-table'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Badge, Button, Callout, Checkbox, Flex, IconButton, Select, Text, TextField } from '@radix-ui/themes'
import { AlertTriangle, DollarSign, Download, PanelRight, Pencil, Play, Plus, Square, Trash2 } from 'lucide-react'
import { useAvisos } from '../Avisos'
import CabecalhoPagina from '../CabecalhoPagina'
import Carregamento from '../Carregamento'
import LinhaFiltros from '../LinhaFiltros'
import { useCasos, useNomePessoa, useResponsaveis } from '../api/consultas'
import { useCliente } from '../api/ClienteContext'
import { useNavegacao } from '../api/NavegacaoContext'
import { useFiltrosUrl } from '../api/useFiltrosUrl'
import { usePerfil } from '../api/PerfilContext'
import { buscarJson, enviarJson } from '../api/rest'
import { formatarDataSimples, formatarMoeda, formatarNomeExibicao, tituloProcesso } from '../utils/formatadores'
import { baixarCsv } from '../utils/csv'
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
import { DialogoFaturar, DialogoIniciarCronometro, DialogoLancarHoras, DialogoTarifas } from './horas/DialogosHoras'
import {
  formatarDuracao, formatarRelogio, mesDe, motivoNaoFaturar, parametrosDeHoras, podeFaturar, situacaoDasHoras,
  type Horas, type StatusFiltro, type Totais,
} from './horas/dados'
import './home/home-radix.css'

const ORDEM_PADRAO_HORAS: SortingState = [{ id: 'data', desc: true }]
const SEM_HORAS: Horas[] = []

const TODOS = '__todos__'
const DATA = /^\d{4}-\d{2}-\d{2}$/
const STATUS: StatusFiltro[] = ['todos', 'a_faturar', 'faturadas', 'nao_faturaveis']
type Cronometro = { caso_id: string; caso_titulo: string | null; descricao: string | null; inicio: string }

/** Horas por processo: lançamento manual, cronômetro, valor por hora, relatório e faturamento. */
export default function HorasPagina() {
  const { cliente } = useCliente()
  const { irPara } = useNavegacao()
  const { podeEditar, nivel, login: eu } = usePerfil()
  const { avisar } = useAvisos()
  const queryClient = useQueryClient()
  const editavel = podeEditar('atividades')
  const podeFaturarNoFinanceiro = podeEditar('financeiro')
  const administrador = nivel === 'administrador'

  const [filtros, setFiltros] = useFiltrosUrl('horas',
    { ...mesDe(new Date()), usuario: '', casoId: '', status: 'todos' as StatusFiltro, ordem: serializarOrdenacao(ORDEM_PADRAO_HORAS), view: '' },
    {
      fixos: ['de', 'ate'],
      // O link pode ter sido montado à mão: data e situação fora do formato voltam ao padrão.
      normalizar: f => ({
        ...f,
        de: f.de === '' || DATA.test(f.de) ? f.de : mesDe(new Date()).de,
        ate: f.ate === '' || DATA.test(f.ate) ? f.ate : mesDe(new Date()).ate,
        status: STATUS.includes(f.status) ? f.status : 'todos',
      }),
    })
  const { views: viewsSalvas, criarView, criando: salvandoView, excluirView } = useViewsSalvas('horas')
  const [ativoId, setAtivoId] = useState<string | null>(null)
  const sorting = useMemo(() => lerOrdenacao(filtros.ordem, ORDEM_PADRAO_HORAS), [filtros.ordem])
  const setSorting = (nova: SortingState) => setFiltros(f => ({ ...f, ordem: serializarOrdenacao(nova.length ? nova : ORDEM_PADRAO_HORAS) }))
  const [selecionadas, setSelecionadas] = useState<Set<number>>(new Set())
  const [dialogo, setDialogo] = useState<null | 'lancar' | 'cronometro' | 'faturar' | 'tarifas'>(null)
  const [emEdicao, setEmEdicao] = useState<Horas | null>(null)
  const [agora, setAgora] = useState(() => Date.now())

  const consulta = useQuery({
    queryKey: ['horas', cliente?.token, filtros],
    enabled: Boolean(cliente),
    queryFn: ({ signal }) => buscarJson<{ horas: Horas[]; totais: Totais }>(cliente, `/horas?${parametrosDeHoras(filtros)}`, signal),
  })
  const cronometroQ = useQuery({
    queryKey: ['horas-cronometro', cliente?.token],
    enabled: Boolean(cliente),
    queryFn: ({ signal }) => buscarJson<{ cronometro: Cronometro | null }>(cliente, '/horas/cronometro', signal).then(r => r.cronometro),
  })
  const tarifasQ = useQuery({
    queryKey: ['horas-tarifas', cliente?.token],
    enabled: Boolean(cliente),
    queryFn: ({ signal }) => buscarJson<{ tarifas: Record<string, number> }>(cliente, '/horas/tarifas', signal).then(r => r.tarifas ?? {}),
  })
  const casosQ = useCasos<{ id: string; titulo?: string }>({ enabled: Boolean(cliente) })
  const pessoasQ = useResponsaveis()
  const nomePessoa = useNomePessoa()

  const casos = useMemo(() => [...(casosQ.data ?? [])].sort((a, b) => (a.titulo ?? '').localeCompare(b.titulo ?? '', 'pt-BR')), [casosQ.data])
  const horas = consulta.data?.horas ?? SEM_HORAS
  const totais = consulta.data?.totais
  const cronometro = cronometroQ.data ?? null
  const tarifaPropria = eu ? tarifasQ.data?.[eu] ?? null : null

  // O relógio só anda enquanto o cronômetro está ligado.
  useEffect(() => {
    if (!cronometro) return
    const id = window.setInterval(() => setAgora(Date.now()), 1000)
    return () => window.clearInterval(id)
  }, [cronometro])

  const recarregar = () => {
    void queryClient.invalidateQueries({ queryKey: ['horas'] })
    void queryClient.invalidateQueries({ queryKey: ['horas-cronometro'] })
    void queryClient.invalidateQueries({ queryKey: ['horas-tarifas'] })
  }
  const escolhidas = horas.filter(h => selecionadas.has(h.id))
  const motivo = motivoNaoFaturar(escolhidas)
  const selecionaveis = horas.filter(podeFaturar)
  const valorEscolhido = escolhidas.reduce((s, h) => s + Math.round((h.valor ?? 0) * 100), 0) / 100
  const mudarFiltro = (parcial: Partial<typeof filtros>) => { setFiltros(f => ({ ...f, ...parcial })); setSelecionadas(new Set()) }

  async function pararCronometro() {
    try {
      const r = await enviarJson<{ horas: Horas & { limitado?: boolean } }>(cliente, '/horas/cronometro/parar', {}, 'POST')
      avisar({ texto: `${formatarDuracao(r.horas.minutos)} lançadas em “${formatarNomeExibicao(r.horas.caso_titulo)}”.${r.horas.limitado ? ' O cronômetro ficou ligado por mais de 24 h; o tempo foi limitado a 24 h. Corrija se precisar.' : ''}` })
      recarregar()
    } catch (e) {
      avisar({ tipo: 'erro', texto: e instanceof Error ? e.message : 'Não foi possível parar o cronômetro.' })
    }
  }
  async function descartarCronometro() {
    if (!window.confirm('Descartar o cronômetro sem lançar o tempo?')) return
    try { await enviarJson(cliente, '/horas/cronometro', {}, 'DELETE'); recarregar() }
    catch (e) { avisar({ tipo: 'erro', texto: e instanceof Error ? e.message : 'Não foi possível descartar.' }) }
  }
  async function excluir(h: Horas) {
    if (!window.confirm(`Excluir ${formatarDuracao(h.minutos)} de ${formatarDataSimples(h.data)}?`)) return
    try { await enviarJson(cliente, `/horas/${h.id}`, {}, 'DELETE'); setSelecionadas(s => { const n = new Set(s); n.delete(h.id); return n }); recarregar() }
    catch (e) { avisar({ tipo: 'erro', texto: e instanceof Error ? e.message : 'Não foi possível excluir.' }) }
  }
  function exportar() {
    if (!horas.length) { avisar({ tipo: 'info', texto: 'Não há horas neste período e filtros para exportar.' }); return }
    baixarCsv('horas', [
      { titulo: 'Data', valor: h => formatarDataSimples(h.data) },
      { titulo: 'Pessoa', valor: h => nomePessoa(h.usuario) },
      { titulo: 'Processo', valor: h => formatarNomeExibicao(h.caso_titulo) },
      { titulo: 'Descrição', valor: h => h.descricao },
      { titulo: 'Tempo', valor: h => formatarDuracao(h.minutos) },
      { titulo: 'Horas (decimal)', valor: h => Math.round((h.minutos / 60) * 100) / 100 },
      { titulo: 'Faturável', valor: h => (h.faturavel ? 'Sim' : 'Não') },
      { titulo: 'Valor por hora', valor: h => h.valor_hora },
      { titulo: 'Valor', valor: h => h.valor },
      { titulo: 'Situação', valor: h => situacaoDasHoras(h).texto },
    ], horas)
  }

  const segundos = cronometro ? (agora - Date.parse(cronometro.inicio)) / 1000 : 0
  const filtrosAtivos = (filtros.usuario ? 1 : 0) + (filtros.casoId ? 1 : 0) + (filtros.status !== 'todos' ? 1 : 0)

  const horasOrdenadas = useMemo(() => {
    const regra = sorting[0] ?? ORDEM_PADRAO_HORAS[0]
    const fator = regra.desc ? -1 : 1
    return [...horas].sort((a, b) => {
      if (regra.id === 'minutos') return (a.minutos - b.minutos) * fator
      if (regra.id === 'valor') return ((a.valor ?? -1) - (b.valor ?? -1)) * fator
      if (regra.id === 'processo') return (a.caso_titulo ?? '').localeCompare(b.caso_titulo ?? '', 'pt-BR') * fator
      if (regra.id === 'situacao') return situacaoDasHoras(a).texto.localeCompare(situacaoDasHoras(b).texto, 'pt-BR') * fator
      return (a.data ?? '').localeCompare(b.data ?? '') * fator
    })
  }, [horas, sorting])

  const rowSelection = useMemo<RowSelectionState>(() => {
    const m: RowSelectionState = {}
    selecionadas.forEach(id => { m[String(id)] = true })
    return m
  }, [selecionadas])

  const indiceAtivo = ativoId ? horasOrdenadas.findIndex(h => String(h.id) === ativoId) : -1
  const horaAtiva = indiceAtivo >= 0 ? horasOrdenadas[indiceAtivo] : null

  function aplicarViewSalva(view: ViewSalva) {
    const f = view.estado.filtros ?? {}
    setFiltros(atual => ({
      ...atual,
      usuario: f.usuario ?? '',
      casoId: f.casoId ?? '',
      status: STATUS.includes(f.status as StatusFiltro) ? (f.status as StatusFiltro) : 'todos',
      ordem: view.estado.sorting ? serializarOrdenacao(view.estado.sorting) : atual.ordem,
      view: view.id,
    }))
    setSelecionadas(new Set())
  }

  const viewsPadrao: ViewPadrao[] = [
    { id: 'todos', rotulo: 'Todas' },
    { id: 'a_faturar', rotulo: 'A faturar' },
    { id: 'faturadas', rotulo: 'Faturadas' },
    { id: 'nao_faturaveis', rotulo: 'Não faturáveis' },
  ]

  const colunasTabela: ColunaTabela<Horas>[] = [
    {
      id: '__sel_horas__',
      enableSorting: false,
      meta: { controle: true } satisfies ColunaMeta,
      header: () => (
        <Checkbox
          aria-label="Selecionar todas as horas que podem ser faturadas"
          disabled={!selecionaveis.length}
          checked={selecionaveis.length > 0 && selecionaveis.every(h => selecionadas.has(h.id)) ? true : selecionadas.size ? 'indeterminate' : false}
          onCheckedChange={() => setSelecionadas(selecionaveis.every(h => selecionadas.has(h.id)) ? new Set() : new Set(selecionaveis.map(h => h.id)))}
        />
      ),
      cell: ({ row }) => {
        const h = row.original
        return (
          <Checkbox
            aria-label={`Selecionar ${formatarDuracao(h.minutos)} de ${formatarDataSimples(h.data)}`}
            disabled={!podeFaturar(h)}
            checked={selecionadas.has(h.id)}
            onCheckedChange={() => setSelecionadas(s => { const n = new Set(s); if (n.has(h.id)) n.delete(h.id); else n.add(h.id); return n })}
          />
        )
      },
    },
    {
      id: 'data',
      header: 'Data',
      meta: { numerica: true } satisfies ColunaMeta,
      cell: ({ row }) => (
        <>
          <div>{formatarDataSimples(row.original.data)}</div>
          <Text as="div" size="1" color="gray">{nomePessoa(row.original.usuario)}</Text>
        </>
      ),
    },
    {
      id: 'processo',
      header: 'Processo',
      cell: ({ row }) => (
        <>
          <Button variant="ghost" size="2" onClick={() => irPara('casos', { id: row.original.caso_id })}>{formatarNomeExibicao(row.original.caso_titulo) || '(sem título)'}</Button>
          {row.original.descricao && <Text as="div" size="1" color="gray">{row.original.descricao}</Text>}
        </>
      ),
    },
    {
      id: 'minutos',
      header: 'Tempo',
      meta: { numerica: true } satisfies ColunaMeta,
      cell: ({ row }) => formatarDuracao(row.original.minutos),
    },
    {
      id: 'valor',
      header: 'Valor',
      meta: { monetaria: true } satisfies ColunaMeta,
      cell: ({ row }) => row.original.valor === null ? '—' : formatarMoeda(row.original.valor),
    },
    {
      id: 'situacao',
      header: 'Situação',
      cell: ({ row }) => {
        const sit = situacaoDasHoras(row.original)
        return <Badge color={sit.cor} variant="soft">{sit.texto}</Badge>
      },
    },
    {
      id: 'acoes',
      header: 'Ações',
      enableSorting: false,
      meta: { acoes: true } satisfies ColunaMeta,
      cell: ({ row }) => {
        const h = row.original
        const meu = h.usuario === eu || administrador
        const travada = h.faturado
        return (
          <Flex gap="1" justify="end">
            <IconButton size="1" variant="soft" color="gray" aria-label="Editar horas" disabled={!editavel || travada || !meu} title={travada ? 'Horas faturadas não podem ser alteradas' : undefined} onClick={() => { setEmEdicao(h); setDialogo('lancar') }}><Pencil size={13} /></IconButton>
            <IconButton size="1" variant="soft" color="red" aria-label="Excluir horas" disabled={!editavel || travada || !meu} title={travada ? 'Horas faturadas não podem ser excluídas' : undefined} onClick={() => void excluir(h)}><Trash2 size={13} /></IconButton>
          </Flex>
        )
      },
    },
  ]

  function painelLateralHora(h: Horas) {
    const sit = situacaoDasHoras(h)
    const meu = h.usuario === eu || administrador
    const travada = h.faturado
    return (
      <>
        <Flex direction="column" gap="2">
          <Flex align="center" gap="2">
            <Badge color={sit.cor} variant="soft">{sit.texto}</Badge>
            <Text size="1" color="gray">{formatarDataSimples(h.data)}</Text>
          </Flex>
          <Text size="3" weight="bold">{formatarNomeExibicao(h.caso_titulo) || '(sem título)'}</Text>
          <Text size="2" color="gray">{nomePessoa(h.usuario)}</Text>
        </Flex>

        <div className="td-painel-bloco">
          <div className="td-painel-grade">
            <div>
              <div className="td-painel-rotulo">Tempo</div>
              <Text size="2" weight="bold" className="td-tabular">{formatarDuracao(h.minutos)}</Text>
            </div>
            <div>
              <div className="td-painel-rotulo">Valor</div>
              <Text size="2" weight="bold" className="td-tabular">{h.valor === null ? '—' : formatarMoeda(h.valor)}</Text>
            </div>
          </div>
        </div>

        {h.descricao && (
          <div className="td-painel-bloco">
            <Text size="2" weight="bold">Descrição</Text>
            <Text size="2" color="gray">{h.descricao}</Text>
          </div>
        )}

        <div className="td-painel-bloco">
          <Text size="2" weight="bold">Ações</Text>
          <Flex gap="2" wrap="wrap">
            <Button size="1" variant="soft" color="gray" disabled={!editavel || travada || !meu} onClick={() => { setEmEdicao(h); setDialogo('lancar') }}>
              <Pencil size={13} aria-hidden="true" /> Editar
            </Button>
            <Button size="1" variant="soft" color="red" disabled={!editavel || travada || !meu} onClick={() => void excluir(h)}>
              <Trash2 size={13} aria-hidden="true" /> Excluir
            </Button>
          </Flex>
        </div>
      </>
    )
  }

  return (
    <div className="home">
      <CabecalhoPagina
        titulo="Horas"
        descricao="Tempo por processo e cliente. O cronômetro só conta quando você o liga."
        acoes={(
          <Flex gap="2" wrap="wrap">
            {horasOrdenadas.length > 0 && (
              <Button size="2" variant="soft" color="gray" onClick={() => setAtivoId(ativoId ? null : String(horasOrdenadas[0].id))}>
                <PanelRight size={14} aria-hidden="true" />
                {ativoId ? 'Ocultar painel' : 'Painel lateral'}
              </Button>
            )}
            {administrador && <Button size="2" variant="soft" color="gray" disabled={!cliente} onClick={() => setDialogo('tarifas')}><DollarSign size={15} aria-hidden="true" />Valor por hora</Button>}
            <Button size="2" variant="soft" color="gray" disabled={!cliente} onClick={exportar}><Download size={15} aria-hidden="true" />Exportar CSV</Button>
            {!cronometro && <Button size="2" variant="soft" disabled={!cliente || !editavel} onClick={() => setDialogo('cronometro')}><Play size={15} aria-hidden="true" />Iniciar cronômetro</Button>}
            <Button size="2" disabled={!cliente || !editavel} onClick={() => { setEmEdicao(null); setDialogo('lancar') }}><Plus size={16} aria-hidden="true" />Lançar horas</Button>
          </Flex>
        )}
      />
      {!cliente && <Text as="p" size="2" color="gray">Conecte-se na aba Acesso para ver as horas.</Text>}

      {cronometro && (
        <Callout.Root color="blue" size="2" role="status" aria-label="Cronômetro em andamento">
          <Callout.Icon><Play size={16} /></Callout.Icon>
          <Callout.Text>
            <Flex gap="3" align="center" wrap="wrap">
              <strong style={{ fontVariantNumeric: 'tabular-nums', fontSize: '1.1rem' }}>{formatarRelogio(segundos)}</strong>
              <span>{formatarNomeExibicao(cronometro.caso_titulo) || '(processo)'}{cronometro.descricao ? ` · ${cronometro.descricao}` : ''}</span>
              <Button size="1" onClick={() => void pararCronometro()}><Square size={12} aria-hidden="true" />Parar e lançar</Button>
              <Button size="1" variant="soft" color="gray" onClick={() => void descartarCronometro()}>Descartar</Button>
            </Flex>
          </Callout.Text>
        </Callout.Root>
      )}

      {consulta.isError && (
        <Callout.Root color="red" role="alert"><Callout.Icon><AlertTriangle size={14} /></Callout.Icon>
          <Callout.Text>Não foi possível carregar as horas. <Button size="1" variant="ghost" onClick={() => void consulta.refetch()}>Tentar novamente</Button></Callout.Text>
        </Callout.Root>
      )}

      <div className="home-resumo" role="list" aria-label="Resumo das horas" aria-busy={consulta.isFetching}>
        {[
          { chave: 'tempo', titulo: 'Tempo total', valor: formatarDuracao(totais?.minutos ?? 0), legenda: `${horas.length} ${horas.length === 1 ? 'lançamento' : 'lançamentos'}` },
          { chave: 'fat', titulo: 'Tempo faturável', valor: formatarDuracao(totais?.minutos_faturaveis ?? 0), legenda: 'pode ser cobrado do cliente' },
          { chave: 'a', titulo: 'A faturar', valor: formatarMoeda(totais?.a_faturar ?? 0), legenda: 'faturável, ainda sem lançamento' },
          { chave: 'f', titulo: 'Faturado', valor: formatarMoeda(totais?.faturado ?? 0), legenda: 'já virou honorário' },
        ].map(c => (
          <div key={c.chave} role="listitem" className="home-metrica">
            <span className="home-metrica-titulo">{c.titulo}</span>
            <span className="home-metrica-num">{consulta.isPending ? '—' : c.valor}</span>
            <span className="home-metrica-desc">{c.legenda}</span>
          </div>
        ))}
      </div>
      {!!totais?.sem_valor_hora && (
        <Callout.Root color="amber" size="1" role="status"><Callout.Icon><AlertTriangle size={14} /></Callout.Icon>
          <Callout.Text>{totais.sem_valor_hora} {totais.sem_valor_hora === 1 ? 'lançamento faturável está' : 'lançamentos faturáveis estão'} sem valor por hora e não {totais.sem_valor_hora === 1 ? 'entra' : 'entram'} no valor a faturar. {administrador ? 'Defina o valor por hora de cada pessoa e corrija esses lançamentos.' : 'Peça ao administrador para definir o seu valor por hora, ou informe o valor ao editar o lançamento.'}</Callout.Text>
        </Callout.Root>
      )}

      <BarraViews
        rotuloGrupo="Situação e views salvas de horas"
        viewsPadrao={viewsPadrao}
        viewsSalvas={viewsSalvas}
        ativaId={filtros.view ? `salva:${filtros.view}` : filtros.status}
        onSelecionarPadrao={(id) => mudarFiltro({ status: id as StatusFiltro, view: '' })}
        onSelecionarSalva={aplicarViewSalva}
        salvando={salvandoView}
        onSalvarAtual={async ({ nome, compartilhada }) => {
          const criada = await criarView({
            nome,
            compartilhada,
            estado: {
              filtros: { usuario: filtros.usuario, casoId: filtros.casoId, status: filtros.status },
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

      <LinhaFiltros ativos={filtrosAtivos}>
        <Flex direction="column" gap="1"><Text as="label" size="1" color="gray" htmlFor="horas-de">De</Text>
          <TextField.Root id="horas-de" type="date" value={filtros.de} onChange={e => mudarFiltro({ de: e.target.value })} /></Flex>
        <Flex direction="column" gap="1"><Text as="label" size="1" color="gray" htmlFor="horas-ate">Até</Text>
          <TextField.Root id="horas-ate" type="date" value={filtros.ate} onChange={e => mudarFiltro({ ate: e.target.value })} /></Flex>
        <Flex direction="column" gap="1"><Text size="1" color="gray">Pessoa</Text>
          <Select.Root value={filtros.usuario || TODOS} onValueChange={v => mudarFiltro({ usuario: v === TODOS ? '' : v })}>
            <Select.Trigger aria-label="Filtrar por pessoa" />
            <Select.Content><Select.Item value={TODOS}>Todas as pessoas</Select.Item>{(pessoasQ.data ?? []).map(p => <Select.Item key={p} value={p}>{nomePessoa(p)}</Select.Item>)}</Select.Content>
          </Select.Root></Flex>
        <Flex direction="column" gap="1"><Text size="1" color="gray">Processo</Text>
          <Select.Root value={filtros.casoId || TODOS} onValueChange={v => mudarFiltro({ casoId: v === TODOS ? '' : v })}>
            <Select.Trigger aria-label="Filtrar por processo" />
            <Select.Content><Select.Item value={TODOS}>Todos os processos</Select.Item>{casos.map(c => <Select.Item key={c.id} value={c.id}>{tituloProcesso(c.titulo) || '(sem título)'}</Select.Item>)}</Select.Content>
          </Select.Root></Flex>
        <Flex direction="column" gap="1"><Text size="1" color="gray">Situação</Text>
          <Select.Root value={filtros.status} onValueChange={v => mudarFiltro({ status: v as StatusFiltro })}>
            <Select.Trigger aria-label="Filtrar por situação" />
            <Select.Content>
              <Select.Item value="todos">Todas</Select.Item><Select.Item value="a_faturar">A faturar</Select.Item>
              <Select.Item value="faturadas">Faturadas</Select.Item><Select.Item value="nao_faturaveis">Não faturáveis</Select.Item>
            </Select.Content>
          </Select.Root></Flex>
      </LinhaFiltros>

      {consulta.isPending && cliente && <Carregamento tipo="tabela" colunas={7} descricao="Carregando horas…" />}
      {consulta.data && horas.length === 0 && <Text as="p" size="2" color="gray" role="status">Nenhuma hora neste período e filtros. Use o cronômetro ou “Lançar horas”.</Text>}
      {horasOrdenadas.length > 0 && (
        <SplitViewTabela
          chave="horas"
          aberto={Boolean(horaAtiva)}
          onFechar={() => setAtivoId(null)}
          posicao={indiceAtivo >= 0 ? indiceAtivo + 1 : undefined}
          total={horasOrdenadas.length}
          onAnterior={() => { if (indiceAtivo > 0) setAtivoId(String(horasOrdenadas[indiceAtivo - 1].id)) }}
          onProximo={() => { if (indiceAtivo >= 0 && indiceAtivo < horasOrdenadas.length - 1) setAtivoId(String(horasOrdenadas[indiceAtivo + 1].id)) }}
          onAbrirCompleto={horaAtiva ? () => irPara('casos', { id: horaAtiva.caso_id }) : undefined}
          rotuloAbrirCompleto="Abrir processo"
          tituloPainel="Detalhes do lançamento de horas"
          painel={horaAtiva ? painelLateralHora(horaAtiva) : null}
        >
          <TabelaDados
            dados={horasOrdenadas}
            colunas={colunasTabela}
            getRowId={h => String(h.id)}
            ariaLabel="Horas lançadas"
            className="fin-tabela"
            sorting={sorting}
            ordenacaoManual
            onSortingChange={atualizador => setSorting(typeof atualizador === 'function' ? atualizador(sorting) : atualizador)}
            rowSelection={rowSelection}
            activeRowId={ativoId}
            onRowClick={(_, id) => setAtivoId(id)}
            onLimparSelecao={() => setSelecionadas(new Set())}
            onFecharPainel={() => setAtivoId(null)}
          />
        </SplitViewTabela>
      )}

      <BarraLoteFlutuante
        quantidade={escolhidas.length}
        rotuloSingular="hora selecionada"
        rotuloPlural="horas selecionadas"
        textoPersonalizado={`${escolhidas.length} ${escolhidas.length === 1 ? 'selecionada' : 'selecionadas'} · ${formatarDuracao(escolhidas.reduce((s, h) => s + h.minutos, 0))} · ${formatarMoeda(valorEscolhido)}`}
        onLimpar={() => setSelecionadas(new Set())}
      >
        <Button size="1" disabled={Boolean(motivo) || !podeFaturarNoFinanceiro} onClick={() => setDialogo('faturar')}>Faturar selecionadas</Button>
        {(motivo || !podeFaturarNoFinanceiro) && <Text size="1" color="amber">{!podeFaturarNoFinanceiro ? 'Seu perfil não pode criar lançamentos no Financeiro.' : motivo}</Text>}
      </BarraLoteFlutuante>

      {dialogo === 'lancar' && <DialogoLancarHoras inicial={emEdicao} casos={casos} tarifaPropria={tarifaPropria} onClose={() => setDialogo(null)}
        onSalvo={() => { setDialogo(null); recarregar(); avisar({ texto: emEdicao ? 'Horas atualizadas.' : 'Horas lançadas.' }) }} />}
      {dialogo === 'cronometro' && <DialogoIniciarCronometro casos={casos} onClose={() => setDialogo(null)} onIniciado={() => { setDialogo(null); recarregar() }} />}
      {dialogo === 'faturar' && <DialogoFaturar selecionadas={escolhidas} onClose={() => setDialogo(null)} irParaFinanceiro={() => irPara('financeiro')}
        onFaturado={() => { setSelecionadas(new Set()); recarregar(); void queryClient.invalidateQueries({ queryKey: ['lancamentos'] }) }} />}
      {dialogo === 'tarifas' && <DialogoTarifas pessoas={pessoasQ.data ?? []} tarifas={tarifasQ.data ?? {}} onClose={() => setDialogo(null)}
        onSalvo={() => { setDialogo(null); recarregar(); avisar({ texto: 'Valores por hora salvos.' }) }} />}
    </div>
  )
}
