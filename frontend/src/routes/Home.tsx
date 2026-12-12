import { useAvisos } from '../Avisos'
import CabecalhoPagina from '../CabecalhoPagina'
import { useEffect, useRef, useState, type PointerEvent as EventoPonteiro, type ReactNode } from 'react'
import {
  Box, Button, Callout, Dialog, Flex, Heading,
  Select, Skeleton, Tabs, Text,
} from '@radix-ui/themes'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { AlertTriangle, Info, Plus, RefreshCw, Rocket } from 'lucide-react'
import { useCliente } from '../api/ClienteContext'
import { useNavegacao } from '../api/NavegacaoContext'
import { usePerfil } from '../api/PerfilContext'
import { buscarJson, enviarJson } from '../api/rest'
import { ErroMCP } from '../api/mcpClient'
import AtividadeModal, { SEM_PROCESSO } from './casos/AtividadeModal'
import { useCasos, useNomePessoa, useRascunhos } from '../api/consultas'
import { formatarDataSimples, formatarNomeExibicao } from '../utils/formatadores'
import {
  COLUNAS, TIPOS, chaveItem, colunaAtividade, diaLocal, noPeriodo, ordenarItens,
  type AtividadeHome, type ItemHome, type Periodo, type ProcessoHome, type StatusAtividade,
} from './home/dados'
import Escritorio from './home/Escritorio'
import FaixaAtencao from './home/FaixaAtencao'
import { SeloContraprova } from './atividades/contraprova'
import { useContraprovas } from './atividades/useContraprovas'
import type { ResumoInadimplencia } from './financeiro/dadosResumo'
import './home/home-radix.css'

const SEM_RESPONSAVEL = '__sem_responsavel__'
const SEM_ITENS: ItemHome[] = []
const SEM_PROCESSOS: ProcessoHome[] = []
type DadosDia = {
  publicacoes: number | null; deClientes: number; vencido: ResumoInadimplencia | null
  processos: ProcessoHome[]; itens: ItemHome[]; erro: string; aviso: string
}

// Início tem duas visões: o dia de quem está logado e o resumo do escritório inteiro.
export default function Home() {
  const { cliente } = useCliente()
  const [aba, setAba] = useState<'meu-dia' | 'escritorio'>('meu-dia')
  const abas = (
    <Tabs.Root value={aba} onValueChange={(v) => setAba(v as typeof aba)}>
      <Tabs.List aria-label="Início">
        <Tabs.Trigger value="meu-dia">Meu dia</Tabs.Trigger>
        <Tabs.Trigger value="escritorio">Escritório</Tabs.Trigger>
      </Tabs.List>
    </Tabs.Root>
  )
  return aba === 'escritorio'
    ? <Escritorio key={cliente?.token ?? 'sem-conexao'} abas={abas} />
    : <PainelHome key={cliente?.token ?? 'sem-conexao'} abas={abas} />
}

function PainelHome({ abas }: { abas: ReactNode }) {
  const { cliente, status } = useCliente()
  const nomePessoa = useNomePessoa()
  const { irPara } = useNavegacao()
  const rascunhos = useRascunhos().data ?? []
  const casos = useCasos()
  const verFinanceiro = usePerfil().abaPermitida('financeiro')
  const { avisar } = useAvisos()
  const [executor, setExecutor] = useState('')
  const [responsavel, setResponsavel] = useState('')
  const [tipo, setTipo] = useState('')
  const [periodo, setPeriodo] = useState<Periodo>('')
  const [colunaMobile, setColunaMobile] = useState<StatusAtividade>('pendente')
  const [todasConcluidas, setTodasConcluidas] = useState(false)
  // Escolha por navegador: a coluna Concluídas continua como destino do arraste, mas sem mostrar os cards.
  const [ocultarConcluidas, setOcultarConcluidas] = useState(() => {
    try { return localStorage.getItem('astrajus.home.ocultarConcluidas') === '1' } catch { return false }
  })
  function alternarConcluidas() {
    const novo = !ocultarConcluidas
    setOcultarConcluidas(novo)
    try { localStorage.setItem('astrajus.home.ocultarConcluidas', novo ? '1' : '0') } catch { /* sem armazenamento: vale só nesta visita */ }
  }
  const [salvando, setSalvando] = useState<Set<string>>(new Set())
  const [arrastando, setArrastando] = useState<string | null>(null)
  const [destinoArraste, setDestinoArraste] = useState<StatusAtividade | null>(null)
  const [escolhendoProcesso, setEscolhendoProcesso] = useState(false)
  const [processoNovo, setProcessoNovo] = useState('')
  const [criando, setCriando] = useState(false)
  const [agora, setAgora] = useState(() => new Date())
  const montado = useRef(true)
  const trava = useRef(new Set<string>())

  const queryClient = useQueryClient()
  const chaveDia = ['home-dia', cliente?.token, verFinanceiro]
  // Três fontes independentes: se publicações ou valores vencidos falham, o quadro segue com aviso.
  const consulta = useQuery({
    queryKey: chaveDia,
    enabled: Boolean(cliente),
    queryFn: async ({ signal }): Promise<DadosDia> => {
      const avisos: string[] = []
      const carregarPublicacoes = async () => {
        try {
          const dados = await buscarJson<{ total: number; destinadas_a_clientes?: number }>(cliente, '/publicacoes-oab?status=nao_tratada&pagina=1&tamanho=5', signal)
          if (!Number.isInteger(dados.total) || dados.total < 0) throw new Error('Total inválido')
          return { publicacoes: dados.total, deClientes: Number(dados.destinadas_a_clientes) || 0 }
        } catch {
          avisos.push('Não foi possível consultar as publicações para revisar.')
          return { publicacoes: null, deClientes: 0 }
        }
      }
      // Só para quem acessa o financeiro. Se falhar, avisa (a faixa não afirma "tudo em ordem").
      const carregarVencidos = async () => {
        if (!verFinanceiro) return null
        try {
          const dados = await buscarJson<{ inadimplencia: ResumoInadimplencia }>(cliente, `/lancamentos/resumo?hoje=${diaLocal(new Date())}`, signal)
          if (!dados.inadimplencia || !Number.isFinite(dados.inadimplencia.total_vencido)) throw new Error('Resposta inválida')
          return dados.inadimplencia
        } catch {
          avisos.push('Não foi possível consultar os valores vencidos.')
          return null
        }
      }
      // Duas chamadas fixas, independentes da quantidade de processos: a lista de processos
      // (para criar atividade e filtrar) e todas as atividades, já com o resumo do checklist.
      const carregarAtividades = async () => {
        try {
          type Resposta = { atividades: (AtividadeHome & { caso: ProcessoHome; checklist?: ItemHome['checklist'] })[] }
          const buscarAtividades = async (): Promise<Resposta> => {
            try {
              return await buscarJson<Resposta>(cliente, '/atividades?situacao=todas', signal)
            } catch (e) {
              // Servidor anterior a "situacao=todas": busca abertas e concluídas separadamente.
              if (!(e instanceof ErroMCP) || e.status !== 400) throw e
              const [abertas, concluidas] = await Promise.all([
                buscarJson<Resposta>(cliente, '/atividades?situacao=abertas', signal),
                buscarJson<Resposta>(cliente, '/atividades?situacao=concluidas', signal),
              ])
              return { atividades: [...(abertas.atividades ?? []), ...(concluidas.atividades ?? [])] }
            }
          }
          const [respProcessos, respAtividades] = await Promise.all([
            buscarJson<{ casos: ProcessoHome[] }>(cliente, '/casos', signal),
            buscarAtividades(),
          ])
          if (!Array.isArray(respProcessos.casos) || !Array.isArray(respAtividades.atividades)) throw new Error('Resposta inválida do servidor.')
          const porId = new Map(respProcessos.casos.map(c => [c.id, c]))
          return {
            processos: respProcessos.casos,
            itens: respAtividades.atividades.map(({ caso, checklist, ...atividade }) => ({
              processo: porId.get(caso.id) ?? caso,
              atividade,
              checklist: checklist ?? null,
            })),
            erro: '',
          }
        } catch (e) {
          if (signal.aborted) throw e
          return { processos: [] as ProcessoHome[], itens: [] as ItemHome[], erro: e instanceof Error ? e.message : 'Não foi possível carregar as atividades.' }
        }
      }
      const [pubs, vencido, ativ] = await Promise.all([carregarPublicacoes(), carregarVencidos(), carregarAtividades()])
      return { ...pubs, vencido, ...ativ, aviso: avisos.join(' ') }
    },
  })
  const dia = consulta.data
  const itens = dia?.itens ?? SEM_ITENS
  const contraprova = useContraprovas(itens.map(i => i.atividade))
  const processos = dia?.processos ?? SEM_PROCESSOS
  const publicacoes = dia?.publicacoes ?? null
  const deClientes = dia?.deClientes ?? 0
  const vencido = dia?.vencido ?? null
  const erro = dia?.erro ?? ''
  const aviso = dia?.aviso ?? ''
  const carregando = consulta.isLoading
  const carregar = () => consulta.refetch()

  useEffect(() => {
    montado.current = true
    const relogio = window.setInterval(() => setAgora(new Date()), 60_000)
    return () => { montado.current = false; window.clearInterval(relogio) }
  }, [])

  async function mover(item: ItemHome, novoStatus: StatusAtividade, desfazendo = false) {
    const chave = chaveItem(item)
    if (carregando || trava.current.has(chave) || item.atividade.status === novoStatus) return
    const anterior = colunaAtividade(item.atividade.status)
    trava.current.add(chave); setSalvando(new Set(trava.current))
    const trocar = (atividade: AtividadeHome) => queryClient.setQueryData<DadosDia>(chaveDia, antigo => antigo && { ...antigo, itens: antigo.itens.map(i => chaveItem(i) === chave ? { ...i, atividade } : i) })
    trocar({ ...item.atividade, status: novoStatus }) // o cartão muda de coluna (ou some, se Concluídas está oculta) já ao soltar
    try {
      const atualizada = await enviarJson<AtividadeHome>(cliente, `/casos/${item.processo.id}/atividades/${item.atividade.id}`, { status: novoStatus }, 'PATCH')
      if (!montado.current) return
      queryClient.setQueryData<DadosDia>(chaveDia, antigo => antigo && { ...antigo, itens: antigo.itens.map(i => chaveItem(i) === chave ? { ...i, atividade: atualizada } : i) })
      if (!desfazendo) {
        avisar({
          texto: `“${item.atividade.titulo}” movida para ${COLUNAS.find(c => c.id === novoStatus)?.titulo}.`,
          desfazer: () => mover({ ...item, atividade: atualizada }, anterior, true),
        })
      }
    } catch (e) {
      trocar(item.atividade) // falhou: devolve o cartão à coluna de origem
      if (montado.current) avisar({ tipo: 'erro', texto: e instanceof Error ? e.message : 'Não foi possível alterar o status. Tente novamente.' })
    } finally {
      trava.current.delete(chave)
      if (montado.current) setSalvando(new Set(trava.current))
    }
  }

  function encerrarArraste() {
    setArrastando(null); setDestinoArraste(null)
  }

  // Arraste próprio (mouse e caneta): o card segue o cursor opaco — a imagem do arraste nativo do
  // navegador é sempre translúcida. No lugar do card fica um espaço reservado (.home-arrastando).
  function colunaSob(x: number, y: number) {
    const alvo = document.elementFromPoint(x, y)?.closest<HTMLElement>('[data-coluna]')
    return (alvo?.dataset.coluna as StatusAtividade | undefined) ?? null
  }
  function iniciarArraste(e: EventoPonteiro<HTMLElement>, item: ItemHome) {
    const chave = chaveItem(item)
    if (e.button !== 0 || e.pointerType === 'touch' || salvando.has(chave)) return
    if (e.target instanceof HTMLElement && e.target.closest('button, a, input, select, textarea, [role="combobox"]')) return
    e.preventDefault()
    const cartao = e.currentTarget
    const caixa = cartao.getBoundingClientRect()
    const inicio = { x: e.clientX, y: e.clientY, dx: e.clientX - caixa.left, dy: e.clientY - caixa.top }
    let flutuante: HTMLElement | null = null

    const mover_ = (ev: PointerEvent) => {
      if (!flutuante) {
        if (Math.hypot(ev.clientX - inicio.x, ev.clientY - inicio.y) < 5) return
        flutuante = cartao.cloneNode(true) as HTMLElement
        flutuante.classList.add('home-cartao-flutuante')
        flutuante.setAttribute('aria-hidden', 'true')
        flutuante.style.width = `${cartao.offsetWidth}px`
        ;(cartao.closest('.radix-themes') ?? document.body).appendChild(flutuante)
        document.body.classList.add('home-arrastando-cursor')
        setArrastando(chave)
      }
      flutuante.style.transform = `translate(${ev.clientX - inicio.dx}px, ${ev.clientY - inicio.dy}px)`
      setDestinoArraste(colunaSob(ev.clientX, ev.clientY))
    }
    const terminar = (destino: StatusAtividade | null) => {
      window.removeEventListener('pointermove', mover_)
      window.removeEventListener('pointerup', soltar)
      window.removeEventListener('pointercancel', cancelar)
      window.removeEventListener('keydown', tecla)
      document.body.classList.remove('home-arrastando-cursor')
      const arrastou = flutuante !== null
      flutuante?.remove()
      encerrarArraste()
      if (arrastou && destino) void mover(item, destino)
    }
    const soltar = (ev: PointerEvent) => terminar(flutuante ? colunaSob(ev.clientX, ev.clientY) : null)
    const cancelar = () => terminar(null)
    const tecla = (ev: KeyboardEvent) => { if (ev.key === 'Escape') terminar(null) }
    window.addEventListener('pointermove', mover_)
    window.addEventListener('pointerup', soltar)
    window.addEventListener('pointercancel', cancelar)
    window.addEventListener('keydown', tecla)
  }
  function limparFiltros() { setExecutor(''); setResponsavel(''); setTipo(''); setPeriodo('') }

  const opcoesExecutor = [...new Set(itens.map(i => i.atividade.responsavel || SEM_RESPONSAVEL))].sort()
  const opcoesResponsavel = [...new Set(processos.map(p => p.responsavel || SEM_RESPONSAVEL))].sort()
  const base = itens.filter(({ processo, atividade }) =>
    (!executor || (atividade.responsavel || SEM_RESPONSAVEL) === executor) &&
    (!responsavel || (processo.responsavel || SEM_RESPONSAVEL) === responsavel) &&
    (!tipo || atividade.tipo === tipo)
  )
  const filtrados = base.filter(i => noPeriodo(i.atividade, periodo, agora)).sort(ordenarItens)
  const totais = (p: Periodo) => base.filter(i => noPeriodo(i.atividade, p, agora)).length
  const resumo = [
    { id: 'atrasadas' as const, titulo: 'Atrasadas', descricao: 'Requerem atenção', vazio: 'Nada atrasado' },
    { id: 'hoje' as const, titulo: 'Vencem hoje', descricao: 'Atividades para hoje', vazio: 'Nada para hoje' },
    { id: 'semana' as const, titulo: 'Próximos 7 dias', descricao: 'A partir de amanhã', vazio: 'Nada nos próximos dias' },
  ]
  const filtrosAtivos = Boolean(executor || responsavel || tipo || periodo)
  const semDados = carregando || Boolean(erro && !itens.length)

  return (
    <div className="home">
      {/* Cabeçalho */}
      <CabecalhoPagina
        sobretitulo={agora.toLocaleDateString('pt-BR', { weekday: 'long', day: 'numeric', month: 'long' })}
        titulo="Meu dia"
        abas={abas}
        descricao="Organize as atividades e acompanhe os próximos vencimentos."
        acoes={<Button
          size="2"
          disabled={!cliente || carregando || salvando.size > 0}
          onClick={() => { setProcessoNovo(''); setEscolhendoProcesso(true) }}
        >
          <Plus size={16} />
          Nova atividade
        </Button>}
      />

      {!cliente ? (
        <Box>
          <Callout.Root color={status === 'verificando' ? 'blue' : 'gray'} mb="3">
            <Callout.Icon><Info size={16} /></Callout.Icon>
            <Callout.Text>
              {status === 'verificando' ? 'Verificando acesso…' : 'Conecte-se para ver seu dia'}{' '}
              As atividades e publicações do escritório aparecem aqui após a conexão.
            </Callout.Text>
          </Callout.Root>
          <Button variant="soft" size="2" onClick={() => irPara('acesso')}>Ir para Acesso</Button>
        </Box>
      ) : (
        <>
          {/* Faixa única de atenção */}
          <FaixaAtencao
            carregando={carregando}
            incompleto={Boolean(aviso || erro) || publicacoes === null}
            atrasadas={itens.filter(i => noPeriodo(i.atividade, 'atrasadas', agora)).length}
            hoje={itens.filter(i => noPeriodo(i.atividade, 'hoje', agora)).length}
            publicacoes={publicacoes}
            deClientes={deClientes}
            vencido={vencido}
            onPeriodo={p => { setExecutor(''); setResponsavel(''); setTipo(''); setPeriodo(p); setColunaMobile('pendente') }}
            onPublicacoes={() => irPara('publicacoes-oab', { status: 'nao_tratada' })}
            onFinanceiro={() => irPara('financeiro', { aba: 'inadimplencia' })}
          />

          {casos.isSuccess && casos.data.length === 0 && (
            <Callout.Root color="blue" mb="3">
              <Callout.Icon><Rocket size={16} aria-hidden="true" /></Callout.Icon>
              <Callout.Text>
                Seu escritório ainda não tem processos. Informe sua OAB e o AstraJus monta a carteira com as suas publicações do DJEN.{' '}
                <Button size="1" variant="soft" onClick={() => irPara('escritorio-pronto')}>Montar pela OAB</Button>
              </Callout.Text>
            </Callout.Root>
          )}

          {/* Métricas */}
          <div className="home-resumo">
            {resumo.map(r => (
              <button
                key={r.id}
                // Zero em cor neutra: o vermelho de "Atrasadas" só aparece quando há atraso.
                className={`home-metrica home-metrica-${r.id}${!semDados && totais(r.id) === 0 ? ' home-metrica--zero' : ''}`}
                aria-pressed={periodo === r.id}
                disabled={semDados}
                onClick={() => { setPeriodo(periodo === r.id ? '' : r.id); setColunaMobile('pendente') }}
              >
                <span className="home-metrica-titulo">{r.titulo}</span>
                <strong className="home-metrica-num">
                  {semDados ? '—' : totais(r.id)}
                </strong>
                <small className="home-metrica-desc">{!semDados && totais(r.id) === 0 ? r.vazio : r.descricao}</small>
              </button>
            ))}
            {rascunhos.length > 0 && (
              <button className="home-metrica home-metrica-publicacoes" onClick={() => irPara('casos')}>
                <span className="home-metrica-titulo">Processos a confirmar</span>
                <strong className="home-metrica-num">{rascunhos.length}</strong>
                <small className="home-metrica-desc">Criados sozinhos a partir de publicações</small>
              </button>
            )}
            <button
              className={`home-metrica home-metrica-publicacoes${publicacoes === 0 ? ' home-metrica--zero' : ''}`}
              onClick={() => irPara('publicacoes-oab', { status: 'nao_tratada' })}
            >
              <span className="home-metrica-titulo">Publicações para revisar</span>
              <strong className="home-metrica-num">{publicacoes ?? '—'}</strong>
              <small className="home-metrica-desc">
                {publicacoes === null && !carregando ? 'Contagem indisponível · acessar triagem' : publicacoes === 0 ? 'Nenhuma para revisar' : 'Acessar triagem'}
              </small>
            </button>
          </div>

          {/* Título do quadro + Atualizar */}
          <Flex justify="between" align="center" gap="3" wrap="wrap">
            <Heading size="4" as="h2">Quadro de atividades</Heading>
            <Flex align="center" gap="3">
              <Text size="1" color="gray">{filtrados.length} atividade(s) no quadro</Text>
              <Button
                variant="soft"
                color="gray"
                size="2"
                disabled={consulta.isFetching || salvando.size > 0}
                onClick={() => void carregar()}
              >
                <RefreshCw size={14} />
                Atualizar
              </Button>
            </Flex>
          </Flex>
          <Text as="p" size="1" color="gray" mt="-3">
            Arraste os cartões ou use "Alterar status". Datas conforme cadastro, sem cálculo de prazo.
          </Text>

          {/* Filtros */}
          <div className="home-filtros">
            <FiltroSelect
              label="Executor"
              value={executor}
              onValueChange={setExecutor}
              disabled={carregando}
              placeholder="Todos os executores"
              opcoes={opcoesExecutor.map(o => ({
                value: o,
                label: o === SEM_RESPONSAVEL ? 'Sem responsável' : nomePessoa(o),
              }))}
            />
            <FiltroSelect
              label="Responsável pelo processo"
              value={responsavel}
              onValueChange={setResponsavel}
              disabled={carregando}
              placeholder="Todos os responsáveis"
              opcoes={opcoesResponsavel.map(o => ({
                value: o,
                label: o === SEM_RESPONSAVEL ? 'Sem responsável' : nomePessoa(o),
              }))}
            />
            <FiltroSelect
              label="Tipo"
              value={tipo}
              onValueChange={setTipo}
              disabled={carregando}
              placeholder="Todos os tipos"
              opcoes={Object.entries(TIPOS).map(([id, titulo]) => ({ value: id, label: titulo }))}
            />
            <FiltroSelect
              label="Período"
              value={periodo}
              onValueChange={v => setPeriodo(v as Periodo)}
              disabled={carregando}
              placeholder="Todos os períodos"
              opcoes={resumo.map(r => ({ value: r.id, label: r.titulo }))}
            />
            {filtrosAtivos && (
              <Flex align="end">
                <Button variant="soft" color="gray" size="2" onClick={limparFiltros}>Limpar filtros</Button>
              </Flex>
            )}
          </div>

          {/* Notificações */}
          {erro && (
            <Callout.Root color="red">
              <Callout.Icon><AlertTriangle size={16} /></Callout.Icon>
              <Callout.Text>
                <strong>Não foi possível concluir a operação.</strong>{' '}
                {erro} Use Atualizar para consultar novamente.
              </Callout.Text>
            </Callout.Root>
          )}
          {aviso && (
            <Callout.Root color="yellow">
              <Callout.Icon><AlertTriangle size={16} /></Callout.Icon>
              <Callout.Text>
                <strong>Painel parcialmente carregado.</strong>{' '}
                {aviso} Os números consideram apenas os dados disponíveis. Use Atualizar para tentar novamente.
              </Callout.Text>
            </Callout.Root>
          )}

          {/* Seletor de coluna (mobile) */}
          <Box className="home-seletor-mobile">
            <Flex direction="column" gap="1">
              <Text as="label" size="1" weight="medium" color="gray">Coluna do quadro</Text>
              <Select.Root value={colunaMobile} onValueChange={v => setColunaMobile(v as StatusAtividade)}>
                <Select.Trigger />
                <Select.Content>
                  {COLUNAS.map(c => (
                    <Select.Item key={c.id} value={c.id}>
                      {`${c.titulo} (${filtrados.filter(i => colunaAtividade(i.atividade.status) === c.id).length})`}
                    </Select.Item>
                  ))}
                </Select.Content>
              </Select.Root>
            </Flex>
          </Box>

          {/* Skeleton */}
          {carregando && (
            <div className="home-skeleton-grid">
              {COLUNAS.map(c => (
                <div key={c.id} className="home-skeleton-col">
                  <Skeleton height="12px" width="60%" mb="2" />
                  {[0, 1, 2].map(i => <Skeleton key={i} height="90px" mb="2" />)}
                </div>
              ))}
            </div>
          )}

          {/* Quadro kanban */}
          {!carregando && (
            <div className="home-quadro">
              {COLUNAS.map(coluna => {
                const todos = filtrados.filter(i => colunaAtividade(i.atividade.status) === coluna.id)
                const ocultas = coluna.id === 'concluida' && ocultarConcluidas
                const visiveis = ocultas ? [] : coluna.id === 'concluida' && !todasConcluidas ? todos.slice(0, 10) : todos
                return (
                  <section
                    key={coluna.id}
                    aria-labelledby={`home-coluna-${coluna.id}`}
                    className={[
                      'home-coluna',
                      `home-coluna-${coluna.id}`,
                      destinoArraste === coluna.id ? 'home-destino' : '',
                      colunaMobile === coluna.id ? 'home-coluna-ativa' : '',
                    ].filter(Boolean).join(' ')}
                    data-coluna={coluna.id}
                  >
                    <div className="home-coluna-titulo">
                      <Heading as="h3" size="2" id={`home-coluna-${coluna.id}`}>{coluna.titulo}</Heading>
                      <span className="home-coluna-titulo-count">{todos.length}</span>
                      {coluna.id === 'concluida' && (
                        <Button variant="ghost" size="1" style={{ marginLeft: 8 }} aria-pressed={ocultarConcluidas} onClick={alternarConcluidas}>
                          {ocultarConcluidas ? 'Mostrar' : 'Ocultar'}
                        </Button>
                      )}
                    </div>

                    {visiveis.map(item => {
                      const { atividade, processo, checklist } = item
                      const chave = chaveItem(item)
                      const atrasada = noPeriodo(atividade, 'atrasadas', agora)
                      return (
                        <article
                          key={chave}
                          className={`home-cartao${arrastando === chave ? ' home-arrastando' : ''}`}
                          aria-busy={salvando.has(chave)}
                          onPointerDown={e => iniciarArraste(e, item)}
                        >
                          <p className="home-tipo">{TIPOS[atividade.tipo] || atividade.tipo} <SeloContraprova c={contraprova[String(atividade.id)]} /></p>
                          <h4>
                            <button
                              className="home-abrir-atividade"
                              title={atividade.titulo}
                              onClick={() => irPara('casos', { id: processo.id, aba: 'atividades', atividadeId: atividade.id })}
                            >
                              {atividade.titulo}
                            </button>
                          </h4>
                          <button
                            className="home-processo-btn"
                            title={processo.titulo || undefined}
                            onClick={() => irPara('casos', { id: processo.id })}
                          >
                            {formatarNomeExibicao(processo.titulo) || 'Processo sem título'}
                          </button>
                          <p className="home-executor-text">
                            {atividade.responsavel ? nomePessoa(atividade.responsavel) : 'Sem responsável'}
                          </p>
                          <div className="home-cartao-meta">
                            <span className={atrasada ? 'home-atrasada' : ''}>
                              {atrasada ? 'Atrasada · ' : atividade.data === diaLocal(agora) ? 'Hoje · ' : ''}
                              {atividade.data ? formatarDataSimples(atividade.data) : 'Sem data'}
                              {atividade.hora ? ` · ${atividade.hora}` : ''}
                            </span>
                            {checklist && <span>Checklist {checklist.concluidos}/{checklist.total}</span>}
                          </div>
                          <Select.Root
                            size="1"
                            value={COLUNAS.some(c => c.id === atividade.status) ? atividade.status : COLUNAS[0].id}
                            disabled={salvando.has(chave)}
                            onValueChange={v => void mover(item, v as StatusAtividade)}
                          >
                            <Select.Trigger aria-label={`Alterar status: ${atividade.titulo}`} />
                            <Select.Content>
                              {COLUNAS.map(c => (
                                <Select.Item key={c.id} value={c.id}>{c.titulo}</Select.Item>
                              ))}
                            </Select.Content>
                          </Select.Root>
                          {salvando.has(chave) && (
                            <Text as="p" size="1" color="gray" role="status">Salvando…</Text>
                          )}
                        </article>
                      )
                    })}

                    {ocultas && todos.length > 0 && (
                      <div className="home-coluna-vazia">
                        <p>{todos.length === 1 ? '1 concluída oculta.' : `${todos.length} concluídas ocultas.`} Solte aqui para concluir.</p>
                      </div>
                    )}
                    {!todos.length && (
                      <div className="home-coluna-vazia">
                        {erro && !itens.length ? (
                          <p>Não foi possível carregar as atividades.</p>
                        ) : filtrosAtivos ? (
                          <>
                            <p>Nenhuma atividade com estes filtros.</p>
                            <Button variant="ghost" size="1" onClick={limparFiltros}>Limpar filtros</Button>
                          </>
                        ) : coluna.id === 'pendente' ? (
                          <>
                            <p>Nenhuma atividade a fazer.</p>
                            <Button variant="ghost" size="1" disabled={!cliente || salvando.size > 0}
                              onClick={() => { setProcessoNovo(''); setEscolhendoProcesso(true) }}>Nova atividade</Button>
                          </>
                        ) : (
                          <p>Nenhuma atividade aqui.</p>
                        )}
                      </div>
                    )}
                    {coluna.id === 'concluida' && !ocultas && todos.length > 10 && (
                      <Button variant="ghost" size="1" onClick={() => setTodasConcluidas(!todasConcluidas)}>
                        {todasConcluidas ? 'Exibir até 10' : `Ver todas (${todos.length})`}
                      </Button>
                    )}
                  </section>
                )
              })}
            </div>
          )}

          {/* Rodapé publicações */}
          <div className="home-publicacoes">
            <Text size="2">
              {publicacoes === null
                ? 'Consulte as publicações para revisar na triagem.'
                : `${publicacoes} publicação(ões) aguardam revisão.`}{' '}
              A vinculação ao processo não conclui a triagem.
            </Text>
            <Button variant="ghost" size="2" onClick={() => irPara('publicacoes-oab', { status: 'nao_tratada' })}>
              Revisar publicações
            </Button>
          </div>
        </>
      )}

      {/* Dialog: selecionar processo para nova atividade */}
      <Dialog.Root open={escolhendoProcesso} onOpenChange={v => { if (!v) setEscolhendoProcesso(false) }}>
        <Dialog.Content maxWidth="480px">
          <Dialog.Title>Nova atividade: selecionar processo</Dialog.Title>
          {processos.length ? (
            <Box mt="3">
              <FiltroSelect
                label="Processo"
                value={processoNovo}
                onValueChange={setProcessoNovo}
                disabled={false}
                placeholder="Selecione um processo"
                opcoes={processos.map(p => ({ value: p.id, label: formatarNomeExibicao(p.titulo) || 'Processo sem título' }))}
              />
            </Box>
          ) : (
            <Box mt="3">
              <Text as="p" size="2" color="gray" mb="3">
                Cadastre um processo para associar a nova atividade.
              </Text>
              <Button variant="soft" size="2" onClick={() => { setEscolhendoProcesso(false); irPara('casos') }}>
                Ir para processos
              </Button>
            </Box>
          )}
          <Flex gap="3" mt="4" justify="end">
            <Dialog.Close>
              <Button variant="soft" color="gray">Cancelar</Button>
            </Dialog.Close>
            <Button variant="soft" onClick={() => { setProcessoNovo(SEM_PROCESSO); setEscolhendoProcesso(false); setCriando(true) }}>
              Sem processo
            </Button>
            <Button
              disabled={!processoNovo}
              onClick={() => { if (processoNovo) { setEscolhendoProcesso(false); setCriando(true) } }}
            >
              Continuar
            </Button>
          </Flex>
        </Dialog.Content>
      </Dialog.Root>

      {criando && processoNovo && (
        <AtividadeModal
          open
          casoId={processoNovo}
          atividade={null}
          onClose={() => setCriando(false)}
          onSalva={() => { setCriando(false); void carregar() }}
        />
      )}
    </div>
  )
}

function FiltroSelect({
  label,
  value,
  onValueChange,
  disabled,
  placeholder,
  opcoes,
}: {
  label: string
  value: string
  onValueChange: (v: string) => void
  disabled: boolean
  placeholder: string
  opcoes: { value: string; label: string }[]
}) {
  const ALL = '__all__'
  return (
    <Flex direction="column" gap="1">
      <Text as="label" size="1" weight="medium" color="gray">{label}</Text>
      <Select.Root
        value={value || ALL}
        onValueChange={v => onValueChange(v === ALL ? '' : v)}
        disabled={disabled}
      >
        <Select.Trigger />
        <Select.Content>
          <Select.Item value={ALL}>{placeholder}</Select.Item>
          {opcoes.map(o => (
            <Select.Item key={o.value} value={o.value}>{o.label}</Select.Item>
          ))}
        </Select.Content>
      </Select.Root>
    </Flex>
  )
}
