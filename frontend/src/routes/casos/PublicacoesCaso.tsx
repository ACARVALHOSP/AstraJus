import { useAvisos } from '../../Avisos'
import AcoesTabela from '../../AcoesTabela'
import Carregamento from '../../Carregamento'
import { useMemo, useState } from 'react'
import type { SortingState } from '@tanstack/react-table'
import { useQuery } from '@tanstack/react-query'
import { AlertDialog, Badge, Button, Callout, Flex, IconButton, Text } from '@radix-ui/themes'
import { AlertTriangle, ChevronDown, ChevronRight, Info } from 'lucide-react'
import { useCliente } from '../../api/ClienteContext'
import { ErroMCP } from '../../api/mcpClient'
import { enviarJson } from '../../api/rest'
import { formatarNomeExibicao } from '../../utils/formatadores'
import { useEstreita } from '../../utils/useEstreita'
import { TabelaDados, type ColunaMeta, type ColunaTabela } from '../../tabela'
import { consultaPublicacoes, type AtividadeResumo } from './consultasCaso'
import {
  advogadosPublicacao, COR_STATUS, corTipo, dataCaptura, dataDivulgacao, nomePublicacao, ROTULO_STATUS, urlPublicacao, type PublicacaoOab,
} from '../publicacoes-oab/dados'
import AtividadePublicacao from '../publicacoes-oab/AtividadePublicacao'
import TextoFormatado from '../../TextoFormatado'
import '../publicacoes-oab/publicacoes.scss'

type Status = PublicacaoOab['status']

function resumoTexto(p: PublicacaoOab) {
  const texto = String(p.dados?.texto || p.dados?.teor || p.dados?.conteudo || '').replace(/\s+/g, ' ').trim()
  return texto.length > 160 ? `${texto.slice(0, 160)}…` : texto || 'Inteiro teor não disponibilizado.'
}

const SEM_ATIVIDADES: AtividadeResumo[] = []

export default function PublicacoesCaso({ casoId, onAlterado }: { casoId: string; onAlterado?: () => void }) {
  const { cliente } = useCliente()
  const estreita = useEstreita()
  const [operando, setOperando] = useState(false)
  const { avisar } = useAvisos()
  const [filtro, setFiltro] = useState<'nao_tratada' | ''>('')
  const [expandidas, setExpandidas] = useState<Set<string>>(new Set())
  const [paraDesvincular, setParaDesvincular] = useState<PublicacaoOab | null>(null)
  const [criandoAtividade, setCriandoAtividade] = useState<PublicacaoOab | null>(null)

  const consulta = useQuery({ ...consultaPublicacoes(cliente, casoId), enabled: Boolean(cliente) })
  const publicacoes = consulta.data?.publicacoes ?? null
  const atividades = consulta.data?.atividades ?? SEM_ATIVIDADES
  const carregando = consulta.isLoading
  const erro = consulta.error ? (consulta.error instanceof ErroMCP ? consulta.error.message : 'Falha ao carregar.') : null
  const carregar = () => void consulta.refetch()

  const ordenadas = useMemo(() => [...(publicacoes ?? [])].sort((a, b) =>
    (b.dados?.data_disponibilizacao || b.criado_em || '').localeCompare(a.dados?.data_disponibilizacao || a.criado_em || '')), [publicacoes])
  const naoTratadas = ordenadas.filter(p => p.status === 'nao_tratada').length
  const visiveis = filtro ? ordenadas.filter(p => p.status === filtro) : ordenadas
  const atividadeDe = (p: PublicacaoOab) => atividades.find(a => a.origem_djen_hash === p.hash)

  async function mudarStatus(p: PublicacaoOab, status: Status, desfazendo = false) {
    if (operando && !desfazendo) return
    const anterior = p.status as Status
    setOperando(true)
    try {
      await enviarJson(cliente, '/publicacoes-oab/status', { hashes: [p.hash], status })
      if (!desfazendo) {
        avisar({
          texto: `Publicação marcada como ${ROTULO_STATUS[status].toLowerCase()}.`,
          desfazer: anterior && anterior !== status ? () => mudarStatus(p, anterior, true) : undefined,
        })
      }
      carregar()
      onAlterado?.()
    } catch (e) {
      avisar({ tipo: 'erro', texto: e instanceof ErroMCP ? e.message : 'Falha ao atualizar.' })
    } finally { setOperando(false) }
  }
  async function vincularDeNovo(hash: string) {
    try {
      await enviarJson(cliente, `/casos/${casoId}/publicacoes`, { hash })
      carregar()
      onAlterado?.()
    } catch (e) {
      avisar({ tipo: 'erro', texto: e instanceof ErroMCP ? e.message : 'Falha ao vincular de novo.' })
    }
  }
  async function confirmarDesvincular() {
    if (!paraDesvincular) return
    const hash = paraDesvincular.hash
    setOperando(true)
    try {
      await enviarJson(cliente, `/casos/${casoId}/publicacoes/${hash}`, {}, 'DELETE')
      setParaDesvincular(null)
      avisar({ texto: 'Publicação desvinculada do processo.', desfazer: () => vincularDeNovo(hash) })
      carregar()
      onAlterado?.()
    } catch (e) {
      avisar({ tipo: 'erro', texto: e instanceof ErroMCP ? e.message : 'Falha ao desvincular.' })
    } finally {
      setOperando(false)
    }
  }
  function alternar(hash: string) {
    setExpandidas(s => { const n = new Set(s); if (n.has(hash)) n.delete(hash); else n.add(hash); return n })
  }

  function acaoPrincipal(p: PublicacaoOab, grande = false) {
    const props = { size: (grande ? '3' : '1') as '1' | '3', style: grande ? { flex: 1 } : undefined, disabled: operando }
    return p.status === 'nao_tratada'
      ? <Button {...props} variant="soft" onClick={() => setCriandoAtividade({ ...p, caso_id: casoId })}>Criar atividade</Button>
      : <Button {...props} variant="soft" color="gray" onClick={() => mudarStatus(p, 'nao_tratada')}>Reabrir</Button>
  }
  function menu(p: PublicacaoOab) {
    const link = urlPublicacao(p)
    return <AcoesTabela rotulo={`publicação de ${dataDivulgacao(p)}`} acoes={[
      ...(link ? [{ texto: 'Abrir no DJEN', href: link }] : []),
      { texto: 'Marcar como tratada', desabilitada: operando || p.status === 'tratada', executar: () => mudarStatus(p, 'tratada') },
      { texto: 'Arquivar', desabilitada: operando || p.status === 'arquivada', executar: () => mudarStatus(p, 'arquivada') },
      { texto: 'Desvincular do processo', executar: () => setParaDesvincular(p), perigo: true },
    ]} />
  }
  const seloTipo = (p: PublicacaoOab) => p.dados?.tipoComunicacao
    ? <Badge color={corTipo(p.dados.tipoComunicacao)} variant="soft">{p.dados.tipoComunicacao}</Badge>
    : <Text size="1" color="gray">—</Text>
  function situacao(p: PublicacaoOab) {
    const atv = atividadeDe(p)
    return (
      <>
        <Badge color={COR_STATUS[p.status]} variant="soft" radius="full">{ROTULO_STATUS[p.status]}</Badge>
        {atv && <div className="oab-secundario">Atividade: {formatarNomeExibicao(atv.titulo)}</div>}
      </>
    )
  }
  function detalhes(p: PublicacaoOab) {
    const link = urlPublicacao(p)
    return (
      <div className="oab-detalhes">
        <dl className="oab-detalhes-grade">
          <div><dt>Partes</dt><dd>{nomePublicacao(p)}</dd></div>
          <div><dt>Advogados intimados</dt><dd>{advogadosPublicacao(p) || '—'}</dd></div>
          <div><dt>Capturado em</dt><dd>{dataCaptura(p)}</dd></div>
        </dl>
        <div>
          <Text as="p" size="1" weight="bold" color="gray" className="oab-rotulo">Inteiro teor</Text>
          <p className="oab-inteiro-teor">{p.dados?.texto ? <TextoFormatado texto={p.dados.texto} html={p.dados.texto_html} /> : 'Inteiro teor não disponibilizado.'}</p>
        </div>
        {link && <a href={link} target="_blank" rel="noopener noreferrer" className="oab-link">Abrir no DJEN</a>}
      </div>
    )
  }

  const [sorting, setSorting] = useState<SortingState>([{ id: 'divulgado', desc: true }])
  const visiveisOrdenadas = useMemo(() => {
    const regra = sorting[0]
    const fator = regra?.desc ? -1 : 1
    return [...visiveis].sort((a, b) => {
      if (regra?.id === 'situacao') return a.status.localeCompare(b.status, 'pt-BR') * fator
      if (regra?.id === 'resumo') return resumoTexto(a).localeCompare(resumoTexto(b), 'pt-BR') * fator
      return (a.dados?.data_disponibilizacao ?? '').localeCompare(b.dados?.data_disponibilizacao ?? '') * fator
    })
  }, [visiveis, sorting])

  const colunasTabela: ColunaTabela<PublicacaoOab>[] = [
    {
      id: '__exp__',
      enableSorting: false,
      header: () => <span className="aj-sr-only">Detalhes</span>,
      meta: { controle: true } satisfies ColunaMeta,
      cell: ({ row }) => {
        const p = row.original
        const aberta = expandidas.has(p.hash)
        return (
          <IconButton variant="ghost" size="1" aria-expanded={aberta} aria-label={`${aberta ? 'Recolher' : 'Expandir'} publicação de ${dataDivulgacao(p)}`} onClick={() => alternar(p.hash)}>
            {aberta ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
          </IconButton>
        )
      },
    },
    {
      id: 'divulgado',
      header: 'Divulgado',
      meta: { className: 'oab-col-data', numerica: true } satisfies ColunaMeta,
      cell: ({ row }) => (
        <>
          <div className="oab-data">{dataDivulgacao(row.original)}</div>
          <div className="oab-secundario">{row.original.dados?.nomeOrgao}</div>
          {row.original.dados?.tipoComunicacao && <div className="oab-tipo-linha">{seloTipo(row.original)}</div>}
        </>
      ),
    },
    {
      id: 'resumo',
      header: 'Resumo',
      cell: ({ row }) => resumoTexto(row.original),
    },
    {
      id: 'situacao',
      header: 'Situação',
      meta: { className: 'oab-col-situacao' } satisfies ColunaMeta,
      cell: ({ row }) => situacao(row.original),
    },
    {
      id: 'acoes',
      header: 'Ações',
      enableSorting: false,
      meta: { acoes: true, className: 'oab-col-acoes' } satisfies ColunaMeta,
      cell: ({ row }) => <Flex gap="1" justify="end" align="center">{acaoPrincipal(row.original)}{menu(row.original)}</Flex>,
    },
  ]

  return (
    <Flex direction="column" gap="4" className="oab-painel">
      <div className="oab-atalhos" role="group" aria-label="Situação das publicações">
        <Button size="2" radius="full" variant={filtro === 'nao_tratada' ? 'soft' : 'outline'} color={filtro === 'nao_tratada' ? undefined : 'gray'}
          aria-pressed={filtro === 'nao_tratada'} onClick={() => setFiltro('nao_tratada')}>
          Não tratadas {naoTratadas > 0 ? <Badge color="red" variant="solid" radius="full">{naoTratadas}</Badge> : <Text size="1" color="gray">0</Text>}
        </Button>
        <Button size="2" radius="full" variant={!filtro ? 'soft' : 'outline'} color={!filtro ? undefined : 'gray'}
          aria-pressed={!filtro} onClick={() => setFiltro('')}>
          Todas <Text size="1" color="gray">{ordenadas.length}</Text>
        </Button>
      </div>

      <div aria-live="polite">
        {carregando && <Carregamento tipo="tabela" descricao="Carregando…" />}
        {erro && (
          <Callout.Root color="red" size="1">
            <Callout.Icon><AlertTriangle size={14} /></Callout.Icon>
            <Callout.Text>{erro}</Callout.Text>
          </Callout.Root>
        )}
        {!carregando && publicacoes && !visiveis.length && (
          <Callout.Root color="blue" size="1">
            <Callout.Icon><Info size={14} /></Callout.Icon>
            <Callout.Text>{publicacoes.length ? 'Nenhuma publicação não tratada neste processo.' : 'Nenhuma publicação vinculada a este processo.'}</Callout.Text>
          </Callout.Root>
        )}
      </div>

      {!carregando && visiveis.length > 0 && (estreita ? (
        <ul className="oab-cartoes">
          {visiveis.map(p => {
            const aberta = expandidas.has(p.hash)
            return (
              <li key={p.hash} className="oab-cartao">
                <Flex align="center" gap="2" wrap="wrap">
                  <Text size="2" weight="bold">{dataDivulgacao(p)}</Text>
                  {seloTipo(p)}
                  <span style={{ marginLeft: 'auto' }}><Badge color={COR_STATUS[p.status]} variant="soft" radius="full">{ROTULO_STATUS[p.status]}</Badge></span>
                </Flex>
                <div className="oab-secundario">{p.dados?.nomeOrgao}</div>
                <Text as="p" size="2">{aberta ? null : resumoTexto(p)}</Text>
                {aberta && detalhes(p)}
                <Flex gap="2" align="center" className="oab-cartao-acoes">
                  {acaoPrincipal(p, true)}
                  <Button size="3" variant="soft" color="gray" aria-expanded={aberta} onClick={() => alternar(p.hash)}>{aberta ? 'Fechar' : 'Ler'}</Button>
                  {menu(p)}
                </Flex>
              </li>
            )
          })}
        </ul>
      ) : (
        <TabelaDados
          dados={visiveisOrdenadas}
          colunas={colunasTabela}
          getRowId={p => p.hash}
          ariaLabel="Publicações do processo"
          className="oab-tabela pubcaso-tabela"
          sorting={sorting}
          ordenacaoManual
          onSortingChange={atualizador => setSorting(typeof atualizador === 'function' ? atualizador(sorting) : atualizador)}
          atalhosTeclado={false}
          dicaAtalhos={false}
          renderLinhaExpandida={p => expandidas.has(p.hash) ? detalhes(p) : null}
        />
      ))}

      {criandoAtividade && (
        <AtividadePublicacao publicacao={criandoAtividade} onClose={() => setCriandoAtividade(null)}
          onConcluido={m => { avisar({ texto: m }); setCriandoAtividade(null); carregar(); onAlterado?.() }} />
      )}
      <AlertDialog.Root open={paraDesvincular !== null} onOpenChange={(open) => !open && setParaDesvincular(null)}>
        <AlertDialog.Content maxWidth="400px">
          <AlertDialog.Title>Desvincular publicação</AlertDialog.Title>
          <AlertDialog.Description>Desvincular esta publicação do processo? Ela continua em Publicações recebidas, sem processo vinculado.</AlertDialog.Description>
          <Flex gap="3" mt="4" justify="end">
            <AlertDialog.Cancel>
              <Button variant="soft" color="gray">Cancelar</Button>
            </AlertDialog.Cancel>
            <AlertDialog.Action>
              <Button color="red" disabled={operando} onClick={confirmarDesvincular}>Desvincular</Button>
            </AlertDialog.Action>
          </Flex>
        </AlertDialog.Content>
      </AlertDialog.Root>
    </Flex>
  )
}
