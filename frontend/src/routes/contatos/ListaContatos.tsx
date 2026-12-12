import LinhaFiltros from '../../LinhaFiltros'
import { ordenarLista } from '../../OrdenacaoColunas'
import CabecalhoPagina from '../../CabecalhoPagina'
import AcoesTabela from '../../AcoesTabela'
import Carregamento from '../../Carregamento'
import { useMemo, useState } from 'react'
import type { ColumnVisibilityState, RowSelectionState, SortingState } from '@tanstack/react-table'
import { useQueryClient } from '@tanstack/react-query'
import { useCasos, useClientes } from '../../api/consultas'
import { useFiltrosUrl } from '../../api/useFiltrosUrl'
import { AlertDialog, Avatar, Badge, Button, Callout, Checkbox, Flex, Select, Text, TextField } from '@radix-ui/themes'
import { AlertTriangle, Building2, Download, Info, Mail, PanelRight, Pencil, Phone, Tag, User } from 'lucide-react'
import { useCliente } from '../../api/ClienteContext'
import { ErroMCP } from '../../api/mcpClient'
import { enviarJson } from '../../api/rest'
import { formatarNomeExibicao } from '../../utils/formatadores'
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
import ClientesLoteModal from './ClientesLoteModal'
import { nomeDoFunil, useFunilCatalogo } from './funil'

const ORDEM_PADRAO_CONTATOS: SortingState = [{ id: 'nome', desc: false }]
const COLUNAS_OPCIONAIS_CONTATOS = [
  { id: 'contato', rotulo: 'Contato (telefone e e-mail)' },
  { id: 'etiquetas', rotulo: 'Etiquetas' },
  { id: 'funil', rotulo: 'Estágio e origem' },
  { id: 'processos', rotulo: 'Processos' },
]

export type ClienteItem = {
  id: string
  nome: string
  cpf_cnpj?: string | null
  tipo_pessoa?: string
  perfil?: string
  telefone?: string
  email?: string
  etiquetas?: string[]
  estagio?: string | null
  origem?: string | null
}
type CasoResumo = { id: string; cliente_id?: string; clientes_adicionais?: string[] }
const SEM_CASOS: CasoResumo[] = []
type Atalho = 'cliente' | 'contato' | ''

const POR_PAGINA = 20

function normalizar(valor: string): string {
  return valor.normalize('NFD').replace(/[̀-ͯ]/g, '').trim().toLowerCase()
}

function SeloTipoPessoa({ tipo }: { tipo?: string }) {
  if (tipo !== 'juridica' && tipo !== 'fisica') return <Text size="1" color="gray">Não informado</Text>
  const juridica = tipo === 'juridica'
  const rotulo = juridica ? 'Pessoa jurídica' : 'Pessoa física'
  // Só o ícone: o rótulo fica no tooltip e para leitores de tela.
  return (
    <Avatar size="1" radius="full" variant="soft" color={juridica ? 'orange' : 'blue'} role="img" aria-label={rotulo} title={rotulo}
      fallback={juridica ? <Building2 size={14} aria-hidden="true" /> : <User size={14} aria-hidden="true" />} />
  )
}

function csvCampo(valor: unknown) {
  const texto = String(valor ?? '')
  return /[";\n]/.test(texto) ? `"${texto.replace(/"/g, '""')}"` : texto
}

export default function ListaContatos({ onAbrir, onNovo }: { onAbrir: (id: string) => void; onNovo: () => void }) {
  const { cliente } = useCliente()
  const estreita = useEstreita()
  const queryClient = useQueryClient()
  const consulta = useClientes<ClienteItem>()
  // A contagem de processos é complementar: se falhar, a lista de contatos continua.
  const consultaCasos = useCasos<CasoResumo>()
  const carregando = consulta.isPending
  const clientes: ClienteItem[] | null = consulta.data ?? null
  const casos = consultaCasos.data ?? SEM_CASOS
  const [erroAcao, setErroAcao] = useState<string | null>(null)
  const erro = erroAcao ?? (consulta.error ? (consulta.error instanceof ErroMCP ? consulta.error.message : 'Falha ao carregar.') : null)
  const [filtros, setFiltros] = useFiltrosUrl('contatos',
    { busca: '', atalho: 'cliente', tipo: '', etiqueta: '', estagio: '', origem: '', pagina: '1', ordem: serializarOrdenacao(ORDEM_PADRAO_CONTATOS), colunas: '', view: '' },
    {
      normalizar: f => ({
        ...f,
        atalho: ['cliente', 'contato', ''].includes(f.atalho) ? f.atalho : 'cliente',
        pagina: /^[1-9]\d{0,4}$/.test(f.pagina) ? f.pagina : '1',
      }),
    })
  const busca = filtros.busca
  const atalho = filtros.atalho as Atalho
  const tipo = filtros.tipo
  const etiqueta = filtros.etiqueta
  const estagio = filtros.estagio
  const origem = filtros.origem
  const pagina = Number(filtros.pagina)
  const setBusca = (v: string) => setFiltros(f => ({ ...f, busca: v, pagina: '1', view: '' }))
  const setAtalho = (v: Atalho) => setFiltros(f => ({ ...f, atalho: v, pagina: '1', view: '' }))
  const setTipo = (v: string) => setFiltros(f => ({ ...f, tipo: v, pagina: '1', view: '' }))
  const setEtiqueta = (v: string) => setFiltros(f => ({ ...f, etiqueta: v, pagina: '1', view: '' }))
  const setEstagio = (v: string) => setFiltros(f => ({ ...f, estagio: v, pagina: '1', view: '' }))
  const setOrigem = (v: string) => setFiltros(f => ({ ...f, origem: v, pagina: '1', view: '' }))
  const setPagina = (v: number) => setFiltros(f => ({ ...f, pagina: String(v) }))
  const sorting = useMemo(() => lerOrdenacao(filtros.ordem, ORDEM_PADRAO_CONTATOS), [filtros.ordem])
  const columnVisibility = useMemo<ColumnVisibilityState>(() => lerColunasOcultas(filtros.colunas, []), [filtros.colunas])
  const setSorting = (nova: SortingState) => setFiltros(f => ({ ...f, ordem: serializarOrdenacao(nova.length ? nova : ORDEM_PADRAO_CONTATOS), pagina: '1' }))
  const setColumnVisibility = (nova: ColumnVisibilityState) => setFiltros(f => ({ ...f, colunas: serializarColunasOcultas(nova) }))
  const { views: viewsSalvas, criarView, criando: salvandoView, excluirView } = useViewsSalvas('contatos')
  const [ativoId, setAtivoId] = useState<string | null>(null)
  const funil = useFunilCatalogo()
  const [paraExcluir, setParaExcluir] = useState<ClienteItem | null>(null)
  const [excluindo, setExcluindo] = useState(false)
  const [selecionados, setSelecionados] = useState<Set<string>>(new Set())
  const [loteAberto, setLoteAberto] = useState<'etiquetas' | 'perfil' | null>(null)

  async function confirmarExclusao() {
    if (!paraExcluir) return
    setExcluindo(true)
    try {
      await enviarJson(cliente, `/clientes/${paraExcluir.id}`, {}, 'DELETE')
      queryClient.setQueryData(['clientes', cliente?.token], (atual: ClienteItem[] | undefined) => atual?.filter((c) => c.id !== paraExcluir.id))
      setErroAcao(null)
      setParaExcluir(null)
    } catch (e) {
      setErroAcao(e instanceof ErroMCP ? e.message : 'Falha ao excluir.')
    } finally {
      setExcluindo(false)
    }
  }

  const processosPorCliente = useMemo(() => {
    const mapa = new Map<string, number>()
    for (const c of casos) for (const id of new Set([c.cliente_id, ...(c.clientes_adicionais ?? [])])) {
      if (id) mapa.set(id, (mapa.get(id) ?? 0) + 1)
    }
    return mapa
  }, [casos])

  const ordemAtual = { campo: sorting[0]?.id ?? 'nome', direcao: (sorting[0]?.desc ? 'desc' : 'asc') as 'asc' | 'desc' }

  // Busca, tipo e etiqueta valem para todos os atalhos (e para seus contadores).
  const filtrados = useMemo(() => {
    const consulta = normalizar(busca)
    const digitos = consulta.replace(/\D/g, '')
    const soNumeros = digitos.length >= 3 && /^[+\d\s().\-/]+$/.test(consulta)
    return (clientes ?? []).filter((c) => {
      if (tipo && c.tipo_pessoa !== tipo) return false
      if (etiqueta && !(c.etiquetas ?? []).includes(etiqueta)) return false
      if (estagio && c.estagio !== estagio) return false
      if (origem && c.origem !== origem) return false
      if (!consulta) return true
      if (soNumeros) {
        return [c.telefone, c.cpf_cnpj].some(v => String(v || '').replace(/\D/g, '').includes(digitos))
      }
      return normalizar(`${c.nome || ''} ${c.email || ''} ${c.cpf_cnpj || ''}`).includes(consulta)
    }).sort((a, b) => normalizar(a.nome || '').localeCompare(normalizar(b.nome || ''), 'pt-BR'))
  }, [clientes, busca, tipo, etiqueta, estagio, origem])
  const doAtalho = (c: ClienteItem, a: Atalho) => !a || (a === 'contato' ? c.perfil === 'contato' : c.perfil !== 'contato')
  const lista = ordenarLista(filtrados.filter(c => doAtalho(c, atalho)), ordemAtual, {
    nome: c => normalizar(c.nome || ''),
    tipo: c => c.tipo_pessoa === 'juridica' ? 'Pessoa jurídica' : 'Pessoa física',
    processos: c => processosPorCliente.get(c.id) ?? 0,
  })
  const totalPaginas = Math.max(1, Math.ceil(lista.length / POR_PAGINA))
  const paginaAtual = Math.min(pagina, totalPaginas)
  const visiveis = lista.slice((paginaAtual - 1) * POR_PAGINA, paginaAtual * POR_PAGINA)

  const etiquetasExistentes = [...new Set((clientes ?? []).flatMap((c) => c.etiquetas ?? []))].sort((a, b) => a.localeCompare(b, 'pt-BR'))
  const idsLote = [...selecionados]
  const filtrosAtivos = Boolean(busca || tipo || etiqueta || estagio || origem)
  const rowSelection = useMemo<RowSelectionState>(() => {
    const m: RowSelectionState = {}
    selecionados.forEach(id => { m[id] = true })
    return m
  }, [selecionados])
  const indiceAtivo = ativoId ? visiveis.findIndex(c => c.id === ativoId) : -1
  const contatoAtivo = indiceAtivo >= 0 ? visiveis[indiceAtivo] : null

  function aplicarViewSalva(view: ViewSalva) {
    const f = view.estado.filtros ?? {}
    setFiltros(atual => ({
      ...atual,
      atalho: f.atalho ?? 'cliente',
      busca: f.busca ?? '',
      tipo: f.tipo ?? '',
      etiqueta: f.etiqueta ?? '',
      estagio: f.estagio ?? '',
      origem: f.origem ?? '',
      ordem: view.estado.sorting ? serializarOrdenacao(view.estado.sorting) : atual.ordem,
      colunas: view.estado.columnVisibility ? serializarColunasOcultas(view.estado.columnVisibility) : atual.colunas,
      pagina: '1',
      view: view.id,
    }))
    setSelecionados(new Set())
  }

  function mudarFiltro(acao: () => void) { acao() }
  function alternar(id: string) {
    setSelecionados((atual) => { const novo = new Set(atual); if (novo.has(id)) novo.delete(id); else novo.add(id); return novo })
  }
  function exportar() {
    const linhas = (clientes ?? []).filter(c => selecionados.has(c.id))
    const cabecalho = ['Nome', 'Tipo', 'Perfil', 'CPF/CNPJ', 'Telefone', 'E-mail', 'Etiquetas', 'Processos']
    const corpo = linhas.map(c => [
      formatarNomeExibicao(c.nome), c.tipo_pessoa === 'juridica' ? 'Pessoa jurídica' : c.tipo_pessoa === 'fisica' ? 'Pessoa física' : '',
      c.perfil === 'contato' ? 'Contato' : 'Cliente', c.cpf_cnpj, c.telefone, c.email, (c.etiquetas ?? []).join(', '), processosPorCliente.get(c.id) ?? 0,
    ].map(csvCampo).join(';'))
    // BOM para o Excel abrir acentos corretamente; ";" é o separador padrão em pt-BR.
    const blob = new Blob(['﻿' + [cabecalho.join(';'), ...corpo].join('\r\n')], { type: 'text/csv;charset=utf-8' })
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = `contatos-${new Date().toISOString().slice(0, 10)}.csv`
    link.click()
    URL.revokeObjectURL(url)
  }

  const contato = (c: ClienteItem) => (
    <div className="contatos-contato">
      {c.telefone ? <a href={`tel:${c.telefone.replace(/[^\d+]/g, '')}`}><Phone size={13} aria-hidden="true" /> {c.telefone}</a> : <Text size="1" color="gray">Sem telefone</Text>}
      {c.email ? <a href={`mailto:${c.email}`} title={c.email} className="contatos-email"><Mail size={13} aria-hidden="true" /> <span>{c.email}</span></a> : <Text size="1" color="gray">Sem e-mail</Text>}
    </div>
  )
  const etiquetas = (c: ClienteItem) => (c.etiquetas ?? []).length
    ? <Flex gap="1" wrap="wrap">{(c.etiquetas ?? []).map((et) => <Badge key={et} variant="soft">{et}</Badge>)}</Flex>
    : <Text size="1" color="gray">—</Text>
  const processos = (c: ClienteItem) => {
    const qtd = processosPorCliente.get(c.id) ?? 0
    return qtd
      ? <button type="button" className="contatos-link" onClick={() => onAbrir(c.id)}>{qtd} processo{qtd > 1 ? 's' : ''}</button>
      : <Text size="1" color="gray">Nenhum</Text>
  }
  const menu = (c: ClienteItem) => (
    <AcoesTabela rotulo={c.nome || 'contato'} acoes={[
      { texto: 'Abrir contato', executar: () => onAbrir(c.id) },
      { texto: 'Excluir', executar: () => setParaExcluir(c), perigo: true },
    ]} />
  )

  const viewsPadrao: ViewPadrao[] = [
    { id: 'cliente', rotulo: 'Clientes', contagem: filtrados.filter(c => doAtalho(c, 'cliente')).length },
    { id: 'contato', rotulo: 'Outros contatos', contagem: filtrados.filter(c => doAtalho(c, 'contato')).length },
    { id: 'todos', rotulo: 'Todos', contagem: filtrados.length },
  ]

  const colunasTabela: ColunaTabela<ClienteItem>[] = [
    {
      id: 'nome',
      header: 'Nome',
      enableHiding: false,
      meta: { className: 'contatos-col-nome' } satisfies ColunaMeta,
      cell: ({ row }) => (
        <button type="button" className="contatos-link contatos-nome" onClick={() => onAbrir(row.original.id)}>
          {formatarNomeExibicao(row.original.nome)}
        </button>
      ),
    },
    {
      id: 'tipo',
      header: 'Tipo',
      enableHiding: false,
      meta: { className: 'contatos-col-tipo' } satisfies ColunaMeta,
      cell: ({ row }) => <SeloTipoPessoa tipo={row.original.tipo_pessoa} />,
    },
    {
      id: 'contato',
      header: 'Contato',
      enableSorting: false,
      meta: { className: 'contatos-col-contato' } satisfies ColunaMeta,
      cell: ({ row }) => contato(row.original),
    },
    {
      id: 'etiquetas',
      header: 'Etiquetas',
      enableSorting: false,
      meta: { className: 'contatos-col-etiquetas' } satisfies ColunaMeta,
      cell: ({ row }) => etiquetas(row.original),
    },
    {
      id: 'funil',
      header: 'Estágio e origem',
      enableSorting: false,
      cell: ({ row }) => (
        <>
          {row.original.estagio ? <Badge variant="soft">{nomeDoFunil(funil.estagios, row.original.estagio)}</Badge> : null}
          {row.original.origem ? <Text size="1" color="gray" as="div">{nomeDoFunil(funil.origens, row.original.origem)}</Text> : null}
        </>
      ),
    },
    {
      id: 'processos',
      header: 'Processos',
      meta: { className: 'contatos-col-processos' } satisfies ColunaMeta,
      cell: ({ row }) => processos(row.original),
    },
    {
      id: 'acoes',
      header: 'Ações',
      enableSorting: false,
      enableHiding: false,
      meta: { acoes: true, className: 'contatos-col-acoes' } satisfies ColunaMeta,
      cell: ({ row }) => menu(row.original),
    },
  ]

  function painelLateralContato(c: ClienteItem) {
    return (
      <>
        <Flex direction="column" gap="2">
          <Flex align="center" gap="2">
            <SeloTipoPessoa tipo={c.tipo_pessoa} />
            <Badge variant="soft" color="gray">{c.perfil === 'contato' ? 'Contato' : 'Cliente'}</Badge>
          </Flex>
          <Text size="3" weight="bold">{formatarNomeExibicao(c.nome)}</Text>
          {c.cpf_cnpj && <Text size="2" color="gray">{c.cpf_cnpj}</Text>}
        </Flex>

        <div className="td-painel-bloco">
          <Text size="2" weight="bold">Contato</Text>
          {contato(c)}
        </div>

        <div className="td-painel-bloco">
          <div className="td-painel-grade">
            <div>
              <div className="td-painel-rotulo">Estágio</div>
              <Text size="2">{c.estagio ? nomeDoFunil(funil.estagios, c.estagio) : '—'}</Text>
            </div>
            <div>
              <div className="td-painel-rotulo">Origem</div>
              <Text size="2">{c.origem ? nomeDoFunil(funil.origens, c.origem) : '—'}</Text>
            </div>
          </div>
        </div>

        <div className="td-painel-bloco">
          <Text size="2" weight="bold">Etiquetas</Text>
          {etiquetas(c)}
        </div>

        <div className="td-painel-bloco">
          <Text size="2" weight="bold">Processos vinculados</Text>
          {processos(c)}
        </div>
      </>
    )
  }

  return (
    <Flex direction="column" gap="5">
      <CabecalhoPagina
        titulo="Contatos"
        descricao="Clientes e demais pessoas vinculadas aos processos do escritório."
        acoes={<>
          {!estreita && visiveis.length > 0 && (
            <Button size="2" variant="soft" color="gray" onClick={() => setAtivoId(ativoId ? null : visiveis[0].id)}>
              <PanelRight size={14} aria-hidden="true" />
              {ativoId ? 'Ocultar painel' : 'Painel lateral'}
            </Button>
          )}
          <Button size="2" onClick={onNovo}>Novo contato</Button>
        </>}
      />

      <BarraViews
        rotuloGrupo="Perfil e views salvas de contatos"
        viewsPadrao={viewsPadrao}
        viewsSalvas={viewsSalvas}
        ativaId={filtros.view ? `salva:${filtros.view}` : (atalho || 'todos')}
        onSelecionarPadrao={(id) => { setAtalho((id === 'todos' ? '' : id) as Atalho); setSelecionados(new Set()) }}
        onSelecionarSalva={aplicarViewSalva}
        salvando={salvandoView}
        onSalvarAtual={async ({ nome, compartilhada }) => {
          const criada = await criarView({
            nome,
            compartilhada,
            estado: {
              filtros: { atalho, busca, tipo, etiqueta, estagio, origem },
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

      <LinhaFiltros ativos={[tipo, etiqueta].filter(Boolean).length}>
        <div className="form-campo aj-filtros-busca">
          <label className="form-campo-label" htmlFor="contatos-busca">Buscar</label>
          <TextField.Root id="contatos-busca" type="search" placeholder="Nome, CPF/CNPJ, telefone ou e-mail" autoComplete="off"
            value={busca} onChange={(e) => mudarFiltro(() => setBusca(e.target.value))} />
        </div>
        <div className="form-campo">
          <label className="form-campo-label" id="contatos-tipo-rotulo">Tipo de pessoa</label>
          <Select.Root value={tipo || '__todos__'} onValueChange={v => mudarFiltro(() => setTipo(v === '__todos__' ? '' : v))}>
            <Select.Trigger aria-labelledby="contatos-tipo-rotulo" />
            <Select.Content>
              <Select.Item value="__todos__">Física e jurídica</Select.Item>
              <Select.Item value="fisica">Pessoa física</Select.Item>
              <Select.Item value="juridica">Pessoa jurídica</Select.Item>
            </Select.Content>
          </Select.Root>
        </div>
        <div className="form-campo">
          <label className="form-campo-label" id="contatos-etiqueta-rotulo">Etiqueta</label>
          <Select.Root value={etiqueta || '__todas__'} onValueChange={v => mudarFiltro(() => setEtiqueta(v === '__todas__' ? '' : v))}>
            <Select.Trigger aria-labelledby="contatos-etiqueta-rotulo" />
            <Select.Content>
              <Select.Item value="__todas__">Todas as etiquetas</Select.Item>
              {etiquetasExistentes.map(et => <Select.Item key={et} value={et}>{et}</Select.Item>)}
            </Select.Content>
          </Select.Root>
        </div>
        <div className="form-campo">
          <label className="form-campo-label" id="contatos-estagio-rotulo">Estágio</label>
          <Select.Root value={estagio || '__todos__'} onValueChange={v => mudarFiltro(() => setEstagio(v === '__todos__' ? '' : v))}>
            <Select.Trigger aria-labelledby="contatos-estagio-rotulo" />
            <Select.Content>
              <Select.Item value="__todos__">Todos os estágios</Select.Item>
              {funil.estagios.map(e => <Select.Item key={e.chave} value={e.chave!}>{e.nome}</Select.Item>)}
            </Select.Content>
          </Select.Root>
        </div>
        <div className="form-campo">
          <label className="form-campo-label" id="contatos-origem-rotulo">Origem</label>
          <Select.Root value={origem || '__todas__'} onValueChange={v => mudarFiltro(() => setOrigem(v === '__todas__' ? '' : v))}>
            <Select.Trigger aria-labelledby="contatos-origem-rotulo" />
            <Select.Content>
              <Select.Item value="__todas__">Todas as origens</Select.Item>
              {funil.origens.map(o => <Select.Item key={o.chave} value={o.chave!}>{o.nome}</Select.Item>)}
            </Select.Content>
          </Select.Root>
        </div>
        {filtrosAtivos && <Button size="2" variant="soft" color="gray" onClick={() => mudarFiltro(() => { setBusca(''); setTipo(''); setEtiqueta(''); setEstagio(''); setOrigem('') })}>Limpar filtros</Button>}
      </LinhaFiltros>
      {!estreita && <Flex justify="end" mt="-3"><SeletorColunasTabela colunas={COLUNAS_OPCIONAIS_CONTATOS} visibilidade={columnVisibility} onChange={setColumnVisibility} /></Flex>}

      <div aria-live="polite">
        {carregando && <Carregamento colunas={6} />}
        {erro && (
          <Callout.Root color="red" size="1">
            <Callout.Icon><AlertTriangle size={14} /></Callout.Icon>
            <Callout.Text>{erro}</Callout.Text>
          </Callout.Root>
        )}
        {!carregando && clientes && clientes.length === 0 && (
          <Callout.Root color="blue" size="1">
            <Callout.Icon><Info size={14} /></Callout.Icon>
            <Callout.Text>Nenhum contato cadastrado ainda.</Callout.Text>
          </Callout.Root>
        )}
        {!carregando && clientes && clientes.length > 0 && lista.length === 0 && (
          <Callout.Root color="blue" size="1">
            <Callout.Icon><Info size={14} /></Callout.Icon>
            <Callout.Text>Nenhum contato corresponde aos filtros.</Callout.Text>
          </Callout.Root>
        )}
      </div>

      {!carregando && visiveis.length > 0 && (estreita ? (
        <ul className="contatos-cartoes">
          {visiveis.map(c => (
            <li key={c.id} className="contatos-cartao">
              <Flex align="center" gap="2">
                <Checkbox checked={selecionados.has(c.id)} onCheckedChange={() => alternar(c.id)} aria-label={`Selecionar ${formatarNomeExibicao(c.nome)}`} />
                <button type="button" className="contatos-link contatos-nome" onClick={() => onAbrir(c.id)}>{formatarNomeExibicao(c.nome)}</button>
                <span style={{ marginLeft: 'auto' }}>{menu(c)}</span>
              </Flex>
              <Flex gap="2" align="center" wrap="wrap"><SeloTipoPessoa tipo={c.tipo_pessoa} />{processos(c)}</Flex>
              {contato(c)}
              {(c.etiquetas ?? []).length > 0 && etiquetas(c)}
            </li>
          ))}
        </ul>
      ) : (
        <SplitViewTabela
          chave="contatos"
          aberto={Boolean(contatoAtivo)}
          onFechar={() => setAtivoId(null)}
          posicao={indiceAtivo >= 0 ? indiceAtivo + 1 : undefined}
          total={visiveis.length}
          onAnterior={() => { if (indiceAtivo > 0) setAtivoId(visiveis[indiceAtivo - 1].id) }}
          onProximo={() => { if (indiceAtivo >= 0 && indiceAtivo < visiveis.length - 1) setAtivoId(visiveis[indiceAtivo + 1].id) }}
          onAbrirCompleto={contatoAtivo ? () => onAbrir(contatoAtivo.id) : undefined}
          rotuloAbrirCompleto="Abrir contato"
          tituloPainel="Resumo do contato"
          painel={contatoAtivo ? painelLateralContato(contatoAtivo) : null}
        >
          <TabelaDados
            dados={visiveis}
            colunas={colunasTabela}
            getRowId={c => c.id}
            ariaLabel="Contatos"
            className="contatos-tabela"
            sorting={sorting}
            ordenacaoManual
            onSortingChange={atualizador => setSorting(typeof atualizador === 'function' ? atualizador(sorting) : atualizador)}
            columnVisibility={columnVisibility}
            onColumnVisibilityChange={atualizador => setColumnVisibility(typeof atualizador === 'function' ? atualizador(columnVisibility) : atualizador)}
            rowSelection={rowSelection}
            onRowSelectionChange={atualizador => {
              const novo = typeof atualizador === 'function' ? atualizador(rowSelection) : atualizador
              setSelecionados(new Set(Object.keys(novo).filter(k => novo[k])))
            }}
            habilitarSelecao
            activeRowId={ativoId}
            onRowClick={(_, id) => setAtivoId(id)}
            onLimparSelecao={() => setSelecionados(new Set())}
            onFecharPainel={() => setAtivoId(null)}
          />
        </SplitViewTabela>
      ))}

      <BarraLoteFlutuante
        quantidade={idsLote.length}
        rotuloSingular="contato selecionado"
        rotuloPlural="contatos selecionados"
        onLimpar={() => setSelecionados(new Set())}
      >
        <Button variant="soft" color="gray" size="1" onClick={() => setLoteAberto('etiquetas')}><Tag size={14} /> Etiquetas</Button>
        <Button variant="soft" color="gray" size="1" onClick={() => setLoteAberto('perfil')}><Pencil size={14} /> Mudar perfil</Button>
        <Button variant="soft" color="gray" size="1" onClick={exportar}><Download size={14} /> Exportar</Button>
      </BarraLoteFlutuante>

      {!carregando && lista.length > 0 && (
        <nav aria-label="Páginas de contatos" className="aj-paginacao">
          <Text size="2" color="gray">
            Mostrando {(paginaAtual - 1) * POR_PAGINA + 1}–{Math.min(paginaAtual * POR_PAGINA, lista.length)} de {lista.length} contato(s)
          </Text>
          <span style={{ marginLeft: 'auto' }} />
          <Button variant="soft" color="gray" size="2" disabled={paginaAtual <= 1} onClick={() => setPagina(paginaAtual - 1)} aria-label="Página anterior">Anterior</Button>
          <Text size="2">Página {paginaAtual} de {totalPaginas}</Text>
          <Button variant="soft" color="gray" size="2" disabled={paginaAtual >= totalPaginas} onClick={() => setPagina(paginaAtual + 1)} aria-label="Próxima página">Próxima</Button>
        </nav>
      )}

      <AlertDialog.Root open={paraExcluir !== null} onOpenChange={(open) => !open && setParaExcluir(null)}>
        <AlertDialog.Content maxWidth="400px">
          <AlertDialog.Title>Excluir contato</AlertDialog.Title>
          <AlertDialog.Description>Excluir o contato "{paraExcluir?.nome}"? Essa ação não pode ser desfeita.</AlertDialog.Description>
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
      {loteAberto && (
        <ClientesLoteModal
          open
          tipo={loteAberto}
          ids={idsLote}
          etiquetasExistentes={etiquetasExistentes}
          onClose={() => setLoteAberto(null)}
          onConcluido={() => {
            setLoteAberto(null)
            setSelecionados(new Set())
            void consulta.refetch()
          }}
        />
      )}
    </Flex>
  )
}
