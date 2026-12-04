import { useCallback, useEffect, useMemo, useState } from 'react'
import type { SortingState } from '@tanstack/react-table'
import { TabelaDados, type ColunaMeta, type ColunaTabela } from '../../tabela'
import {
  AlertDialog,
  Badge,
  Box,
  Button,
  Callout,
  Card,
  Checkbox,
  Dialog,
  Flex,
  Grid,
  Heading,
  IconButton,
  Select,
  Table,
  Text,
  TextArea,
  TextField,
} from '@radix-ui/themes'
import {
  AlertTriangle,
  ArrowLeft,
  CheckCircle2,
  Clock,
  Download,
  FilePlus2,
  Plus,
  RefreshCw,
  Search,
  Trash2,
  type LucideIcon,
} from 'lucide-react'
import CabecalhoPagina from '../../CabecalhoPagina'
import CampoData from '../../CampoData'
import Carregamento from '../../Carregamento'
import { useAvisos } from '../../Avisos'
import { useCliente } from '../../api/ClienteContext'
import { useCasos, useClientes, useNomePessoa } from '../../api/consultas'
import { ErroMCP } from '../../api/mcpClient'
import { buscarJson, enviarJson, requisitar } from '../../api/rest'
import { formatarReais, isoParaDdMmAaaa } from '../../utils/formatadores'

// -- tipos da API ---------------------------------------------------------------------------------------------
type Pergunta = { id: string; texto: string }
type Prova = { id: string; rotulo: string; obrigatoria: boolean }
type Tipo = { rotulo: string; perguntas: Pergunta[]; provas: Prova[] }

type ResumoDossie = {
  id: string
  cliente_id: string
  cliente_nome: string
  tipo: string
  reu: string
  comarca: string
  caso_id: string | null
  pronto: boolean
  pendencias: number
  atualizado_em: string
}

type ListaResposta = { dossies: ResumoDossie[]; tipos: Record<string, Tipo>; canais: string[]; validade_dias: number }

type SituacaoItem = 'ok' | 'pendente' | 'alerta'
type ItemAvaliacao = { id: string; rotulo: string; situacao: SituacaoItem; detalhe: string }
type Avaliacao = { itens: ItemAvaliacao[]; pronto: boolean; pendencias: number }

type Entrevista = { respostas: Record<string, string>; registrada_em: string | null; registrada_por: string | null }
type DocumentosDossie = {
  procuracao_data: string | null
  procuracao_especifica: boolean
  identidade: boolean
  residencia_data: string | null
  residencia_em_nome: boolean
  residencia_declaracao: boolean
  provas: string[]
}
type Tentativa = { canal: string; protocolo: string; data: string | null }
type Justificativas = { foro: string; repeticao: string }
type DanoMaterial = { descricao: string; valor: number }
type DanoDossie = { materiais: DanoMaterial[]; moral_pedido: number | null }

type CitacaoSituacao = 'confirmada' | 'nao_encontrada' | 'invalida' | 'nao_verificavel' | 'conferir'
type CitacaoRegistro = { grau?: string | null; classe?: string | null; orgao?: string | null }
type Citacao = {
  chave: string
  tipo: 'processo' | 'julgado_superior' | 'sumula' | 'tema'
  texto: string
  tribunal?: string | null
  situacao: CitacaoSituacao
  detalhe: string
  registros?: CitacaoRegistro[]
}
type Citacoes = { itens: Citacao[]; contagem: Record<string, number>; verificado_em: string; aviso: string }

type Dossie = {
  id: string
  tipo: string
  cliente_id: string
  caso_id: string | null
  reu: string
  comarca: string
  entrevista: Entrevista
  documentos: DocumentosDossie
  tentativa: Tentativa
  justificativas: Justificativas
  dano: DanoDossie
  citacoes: Citacoes | null
  criado_por: string | null
  criado_em: string
  atualizado_em: string
}

type ClienteDossie = {
  id: string
  nome: string
  cpf_cnpj?: string | null
  endereco_cidade?: string | null
  endereco_estado?: string | null
}

type AmostraFaixa = {
  valor: number
  classe?: string | null
  relator?: string | null
  orgao_julgador?: string | null
  data_julgamento?: string | null
  pdf_url?: string | null
}
type Faixa = {
  n: number
  minimo?: number
  p25?: number
  mediana?: number
  p75?: number
  maximo?: number
  analisados?: number
  termo: string
  fonte: string
  atualizado_em: string
  amostras: AmostraFaixa[]
}

type DanoResumo = { total_materiais: number; faixa_tjsp: Faixa | null; avisos: string[] }
type Completo = { dossie: Dossie; cliente: ClienteDossie; avaliacao: Avaliacao; dano: DanoResumo }

type ContatoLista = { id: string; nome?: string }
type CasoLista = { id: string; titulo?: string; cliente_id?: string }

// -- constantes e utilitários ---------------------------------------------------------------------------------
const NENHUM = '__nenhum__'

const SITUACAO_ITEM: Record<SituacaoItem, { rotulo: string; cor: 'green' | 'amber' | 'red'; icone: LucideIcon }> = {
  ok: { rotulo: 'OK', cor: 'green', icone: CheckCircle2 },
  pendente: { rotulo: 'Pendente', cor: 'amber', icone: Clock },
  alerta: { rotulo: 'Alerta', cor: 'red', icone: AlertTriangle },
}

const SITUACAO_CITACAO: Record<CitacaoSituacao, { rotulo: string; cor: 'green' | 'red' | 'gray' | 'amber' }> = {
  confirmada: { rotulo: 'Confirmada', cor: 'green' },
  nao_encontrada: { rotulo: 'Não encontrada', cor: 'red' },
  invalida: { rotulo: 'Número inválido', cor: 'red' },
  nao_verificavel: { rotulo: 'Não verificável', cor: 'gray' },
  conferir: { rotulo: 'Conferir manualmente', cor: 'amber' },
}

const mensagem = (e: unknown, padrao: string) => (e instanceof ErroMCP ? e.message : padrao)

function doisDigitos(n: number): string {
  return String(n).padStart(2, '0')
}

/** Data e hora no fuso do navegador: "dd/mm/aaaa hh:mm". */
function dataHora(iso: string | null): string {
  if (!iso) return ''
  const data = new Date(iso)
  if (Number.isNaN(data.getTime())) return ''
  return `${doisDigitos(data.getDate())}/${doisDigitos(data.getMonth() + 1)}/${data.getFullYear()} ${doisDigitos(data.getHours())}:${doisDigitos(data.getMinutes())}`
}

/** Nome seguro para o arquivo DOCX baixado. */
function nomeArquivo(texto: string): string {
  return texto
    .normalize('NFD')
    .replace(/[\u0300-\u036f]/g, '')
    .replace(/[^a-zA-Z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '')
    .toLowerCase() || 'cliente'
}

function reaisParaTexto(valor: number | null | undefined): string {
  return valor == null ? '' : valor.toLocaleString('pt-BR', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
}

/** Aceita "1.234,56", "1234,56" e "1234.56"; devolve 0 quando não há número válido. */
function valorDoTexto(texto: string): number {
  const limpo = texto.replace(/[^\d,.-]/g, '').trim()
  if (!limpo) return 0
  const normalizado = limpo.includes(',') ? limpo.replace(/\./g, '').replace(',', '.') : limpo
  const numero = Number(normalizado)
  return Number.isFinite(numero) && numero > 0 ? numero : 0
}

function CampoMarcado({ id, rotulo, marcado, onChange }: {
  id: string
  rotulo: string
  marcado: boolean
  onChange: (marcado: boolean) => void
}) {
  return (
    <Flex gap="2" align="center">
      <Checkbox id={id} checked={marcado} onCheckedChange={(v) => onChange(v === true)} />
      <Text as="label" size="2" htmlFor={id}>{rotulo}</Text>
    </Flex>
  )
}

function ErroCallout({ texto }: { texto: string }) {
  if (!texto) return null
  return (
    <Callout.Root color="red" role="alert">
      <Callout.Icon><AlertTriangle size={16} aria-hidden="true" /></Callout.Icon>
      <Callout.Text>{texto}</Callout.Text>
    </Callout.Root>
  )
}

// -- tela -----------------------------------------------------------------------------------------------------
export default function DossieAntiabusivo() {
  const { cliente } = useCliente()
  const [lista, setLista] = useState<ListaResposta | null>(null)
  const [erro, setErro] = useState('')
  const [dossieId, setDossieId] = useState<string | null>(null)
  const [novoAberto, setNovoAberto] = useState(false)

  const carregar = useCallback(async () => {
    try {
      setLista(await buscarJson<ListaResposta>(cliente, '/dossie-antiabusivo'))
      setErro('')
    } catch (e) {
      setErro(mensagem(e, 'Não foi possível carregar os dossiês.'))
    }
  }, [cliente])

  useEffect(() => { void carregar() }, [carregar])

  if (dossieId && lista) {
    return (
      <Editor
        key={dossieId}
        id={dossieId}
        catalogo={lista}
        onVoltar={() => { setDossieId(null); void carregar() }}
        onExcluido={() => { setDossieId(null); void carregar() }}
      />
    )
  }

  return (
    <Flex direction="column" gap="4">
      <CabecalhoPagina
        titulo="Dossiê antiabusivo"
        descricao="Antes de distribuir ações de massa (consumo, bancário, saúde, aéreo, telefonia), reúna a prova de interesse de agir e de autenticidade que o juiz pode exigir (Tema 1198 do STJ). O anexo da inicial só é gerado com o checklist completo."
        acoes={(
          <Button size="2" disabled={!lista} onClick={() => setNovoAberto(true)}>
            <FilePlus2 size={16} aria-hidden="true" />Novo dossiê
          </Button>
        )}
      />
      <ErroCallout texto={erro} />

      {novoAberto && lista && (
        <DialogoNovo
          catalogo={lista}
          onFechar={() => setNovoAberto(false)}
          onCriado={(novoId) => { setNovoAberto(false); setDossieId(novoId) }}
        />
      )}

      {!lista && !erro ? (
        <Carregamento tipo="tabela" descricao="Carregando dossiês…" />
      ) : lista && lista.dossies.length === 0 ? (
        <Card>
          <Flex direction="column" gap="2" align="start">
            <Heading size="4">Nenhum dossiê ainda</Heading>
            <Text size="2" color="gray">
              Antes de distribuir uma ação de massa, monte o dossiê: a entrevista registrada com o cliente, a procuração
              específica, os documentos do fato, a tentativa prévia de solução, o foro, a checagem de ação repetida e a
              quantificação do pedido. O checklist mostra o que falta e libera o anexo da inicial quando tudo estiver pronto.
            </Text>
            <Button size="2" mt="2" onClick={() => setNovoAberto(true)}>
              <Plus size={16} aria-hidden="true" />Novo dossiê
            </Button>
          </Flex>
        </Card>
      ) : lista && (
        <TabelaDossies lista={lista} onAbrir={setDossieId} />
      )}
    </Flex>
  )
}

function TabelaDossies({ lista, onAbrir }: { lista: ListaResposta; onAbrir: (id: string) => void }) {
  const [sorting, setSorting] = useState<SortingState>([{ id: 'atualizado', desc: true }])
  const ordenados = useMemo(() => {
    const regra = sorting[0]
    if (!regra) return lista.dossies
    const fator = regra.desc ? -1 : 1
    return [...lista.dossies].sort((a, b) => {
      if (regra.id === 'cliente') return a.cliente_nome.localeCompare(b.cliente_nome, 'pt-BR') * fator
      if (regra.id === 'tipo') return (lista.tipos[a.tipo]?.rotulo ?? a.tipo).localeCompare(lista.tipos[b.tipo]?.rotulo ?? b.tipo, 'pt-BR') * fator
      if (regra.id === 'reu') return (a.reu || '').localeCompare(b.reu || '', 'pt-BR') * fator
      if (regra.id === 'comarca') return (a.comarca || '').localeCompare(b.comarca || '', 'pt-BR') * fator
      if (regra.id === 'situacao') return ((a.pronto ? 0 : a.pendencias) - (b.pronto ? 0 : b.pendencias)) * fator
      return a.atualizado_em.localeCompare(b.atualizado_em) * fator
    })
  }, [lista, sorting])

  const colunas: ColunaTabela<ListaResposta['dossies'][number]>[] = [
    { id: 'cliente', header: 'Cliente', cell: ({ row }) => <Text weight="medium">{row.original.cliente_nome}</Text> },
    { id: 'tipo', header: 'Tipo', cell: ({ row }) => lista.tipos[row.original.tipo]?.rotulo ?? row.original.tipo },
    { id: 'reu', header: 'Réu', cell: ({ row }) => row.original.reu || '—' },
    { id: 'comarca', header: 'Comarca', cell: ({ row }) => row.original.comarca || '—' },
    {
      id: 'situacao',
      header: 'Situação',
      cell: ({ row }) => row.original.pronto
        ? <Badge color="green">Pronto</Badge>
        : <Badge color="amber">{row.original.pendencias} {row.original.pendencias === 1 ? 'pendência' : 'pendências'}</Badge>,
    },
    { id: 'atualizado', header: 'Atualizado', meta: { numerica: true } satisfies ColunaMeta, cell: ({ row }) => isoParaDdMmAaaa(row.original.atualizado_em.slice(0, 10)) ?? '—' },
    {
      id: 'acoes',
      header: '',
      enableSorting: false,
      meta: { acoes: true } satisfies ColunaMeta,
      cell: ({ row }) => (
        <Button size="1" variant="soft" aria-label={`Abrir dossiê de ${row.original.cliente_nome}`} onClick={() => onAbrir(row.original.id)}>
          Abrir
        </Button>
      ),
    },
  ]

  return (
    <TabelaDados
      dados={ordenados}
      colunas={colunas}
      getRowId={d => d.id}
      ariaLabel="Dossiês antiabusivo"
      sorting={sorting}
      ordenacaoManual
      onSortingChange={atualizador => setSorting(typeof atualizador === 'function' ? atualizador(sorting) : atualizador)}
      onRowClick={(_, id) => onAbrir(id)}
      atalhosTeclado={false}
      dicaAtalhos={false}
    />
  )
}

// -- novo dossiê ----------------------------------------------------------------------------------------------
function DialogoNovo({ catalogo, onFechar, onCriado }: {
  catalogo: ListaResposta
  onFechar: () => void
  onCriado: (id: string) => void
}) {
  const { cliente } = useCliente()
  const clientes = useClientes<ContatoLista>()
  const casos = useCasos<CasoLista>()
  const [clienteId, setClienteId] = useState('')
  const [tipo, setTipo] = useState(() => Object.keys(catalogo.tipos)[0] ?? '')
  const [reu, setReu] = useState('')
  const [comarca, setComarca] = useState('')
  const [casoId, setCasoId] = useState(NENHUM)
  const [erro, setErro] = useState('')
  const [criando, setCriando] = useState(false)

  const casosDoCliente = (casos.data ?? []).filter((c) => c.cliente_id === clienteId)
  const podeCriar = Boolean(clienteId && tipo && reu.trim())

  async function criar() {
    if (!podeCriar) return
    setCriando(true)
    setErro('')
    try {
      const novo = await enviarJson<Completo>(cliente, '/dossie-antiabusivo', {
        cliente_id: clienteId,
        tipo,
        reu: reu.trim(),
        comarca: comarca.trim(),
        caso_id: casoId === NENHUM ? null : casoId,
      })
      onCriado(novo.dossie.id)
    } catch (e) {
      setErro(mensagem(e, 'Não foi possível criar o dossiê.'))
    } finally {
      setCriando(false)
    }
  }

  return (
    <Dialog.Root open onOpenChange={(aberto) => { if (!aberto) onFechar() }}>
      <Dialog.Content maxWidth="560px">
        <Dialog.Title>Novo dossiê</Dialog.Title>
        <Dialog.Description size="2" color="gray" mb="3">
          Escolha o cliente e o tipo de ação. O restante é preenchido no editor, com o checklist ao lado.
        </Dialog.Description>
        <Flex direction="column" gap="3">
          <Flex direction="column" gap="1">
            <Text as="label" size="2" htmlFor="novo-dossie-cliente">Cliente</Text>
            <Select.Root value={clienteId || undefined} onValueChange={(v) => { setClienteId(v); setCasoId(NENHUM) }}>
              <Select.Trigger id="novo-dossie-cliente" placeholder={clientes.isLoading ? 'Carregando clientes…' : 'Selecione o cliente'} />
              <Select.Content>
                {(clientes.data ?? []).map((c) => (
                  <Select.Item key={c.id} value={c.id}>{c.nome ?? c.id}</Select.Item>
                ))}
              </Select.Content>
            </Select.Root>
          </Flex>

          <Flex direction="column" gap="1">
            <Text as="label" size="2" htmlFor="novo-dossie-tipo">Tipo de ação</Text>
            <Select.Root value={tipo} onValueChange={setTipo}>
              <Select.Trigger id="novo-dossie-tipo" />
              <Select.Content>
                {Object.entries(catalogo.tipos).map(([chave, t]) => (
                  <Select.Item key={chave} value={chave}>{t.rotulo}</Select.Item>
                ))}
              </Select.Content>
            </Select.Root>
          </Flex>

          <Flex direction="column" gap="1">
            <Text as="label" size="2" htmlFor="novo-dossie-reu">Réu</Text>
            <TextField.Root id="novo-dossie-reu" placeholder="Ex.: Banco Bradesco S.A." value={reu} onChange={(e) => setReu(e.target.value)} />
          </Flex>

          <Flex direction="column" gap="1">
            <Text as="label" size="2" htmlFor="novo-dossie-comarca">Comarca</Text>
            <TextField.Root id="novo-dossie-comarca" placeholder="Ex.: São Paulo" value={comarca} onChange={(e) => setComarca(e.target.value)} />
          </Flex>

          <Flex direction="column" gap="1">
            <Text as="label" size="2" htmlFor="novo-dossie-processo">Processo vinculado (opcional)</Text>
            <Select.Root value={casoId} onValueChange={setCasoId} disabled={!clienteId || casosDoCliente.length === 0}>
              <Select.Trigger id="novo-dossie-processo" placeholder={clienteId ? 'Nenhum' : 'Escolha o cliente primeiro'} />
              <Select.Content>
                <Select.Item value={NENHUM}>Nenhum</Select.Item>
                {casosDoCliente.map((c) => (
                  <Select.Item key={c.id} value={c.id}>{c.titulo || c.id}</Select.Item>
                ))}
              </Select.Content>
            </Select.Root>
          </Flex>

          <ErroCallout texto={erro} />
        </Flex>
        <Flex gap="3" justify="end" mt="4">
          <Button size="2" variant="soft" color="gray" onClick={onFechar}>Cancelar</Button>
          <Button size="2" loading={criando} disabled={!podeCriar} onClick={() => void criar()}>Criar dossiê</Button>
        </Flex>
      </Dialog.Content>
    </Dialog.Root>
  )
}

// -- editor ---------------------------------------------------------------------------------------------------
function Editor({ id, catalogo, onVoltar, onExcluido }: {
  id: string
  catalogo: ListaResposta
  onVoltar: () => void
  onExcluido: () => void
}) {
  const { cliente } = useCliente()
  const { avisar } = useAvisos()
  const [completo, setCompleto] = useState<Completo | null>(null)
  const [erro, setErro] = useState('')

  const carregar = useCallback(async () => {
    try {
      setCompleto(await buscarJson<Completo>(cliente, `/dossie-antiabusivo/${id}`))
      setErro('')
    } catch (e) {
      setErro(mensagem(e, 'Não foi possível carregar o dossiê.'))
    }
  }, [cliente, id])

  useEffect(() => { void carregar() }, [carregar])

  function aplicar(novo: Completo, texto: string) {
    setCompleto(novo)
    avisar({ tipo: 'sucesso', texto })
  }

  const dossie = completo?.dossie
  const tipo = dossie ? catalogo.tipos[dossie.tipo] : undefined
  const descricao = dossie
    ? [tipo?.rotulo, dossie.reu ? `Réu: ${dossie.reu}` : '', dossie.comarca ? `Comarca: ${dossie.comarca}` : '']
        .filter(Boolean)
        .join(' · ')
    : undefined

  return (
    <Flex direction="column" gap="4">
      <CabecalhoPagina
        sobretitulo="Dossiê antiabusivo"
        titulo={completo?.cliente.nome ?? 'Dossiê'}
        descricao={descricao}
        acoes={(
          <Flex gap="2" align="center" wrap="wrap">
            {completo && (completo.avaliacao.pronto
              ? <Badge color="green">Pronto</Badge>
              : <Badge color="amber">{completo.avaliacao.pendencias} {completo.avaliacao.pendencias === 1 ? 'pendência' : 'pendências'}</Badge>)}
            <Button size="2" variant="soft" color="gray" onClick={onVoltar}>
              <ArrowLeft size={16} aria-hidden="true" />Voltar à lista
            </Button>
          </Flex>
        )}
      />
      <ErroCallout texto={erro} />

      {!completo && !erro && <Carregamento tipo="detalhe" descricao="Carregando dossiê…" />}

      {completo && !tipo && (
        <Callout.Root color="red" role="alert">
          <Callout.Icon><AlertTriangle size={16} aria-hidden="true" /></Callout.Icon>
          <Callout.Text>Tipo de ação desconhecido no servidor. Atualize a página ou escolha outro tipo em Dados.</Callout.Text>
        </Callout.Root>
      )}

      {completo && tipo && (
        <Grid columns={{ initial: '1', md: '3' }} gap="4">
          <Flex direction="column" gap="4" style={{ gridColumn: 'span 2', minWidth: 0 }}>
            <CartaoDados key={completo.dossie.id} completo={completo} catalogo={catalogo} onSalvo={aplicar} onExcluido={onExcluido} />
            <CartaoEntrevista key={`${completo.dossie.id}:${completo.dossie.tipo}`} completo={completo} tipo={tipo} onSalvo={aplicar} />
            <CartaoDocumentos key={`${completo.dossie.id}:${completo.dossie.tipo}`} completo={completo} tipo={tipo} validadeDias={catalogo.validade_dias} onSalvo={aplicar} />
            <CartaoTentativa key={completo.dossie.id} completo={completo} canais={catalogo.canais} onSalvo={aplicar} />
            <CartaoForoRepeticao key={completo.dossie.id} completo={completo} onSalvo={aplicar} />
            <CartaoDano key={`${completo.dossie.id}:${completo.dossie.tipo}`} completo={completo} onSalvo={aplicar} />
            <CartaoCitacoes key={completo.dossie.id} completo={completo} onSalvo={aplicar} />
          </Flex>
          <Flex direction="column" gap="4">
            <CartaoChecklist key={completo.dossie.id} id={completo.dossie.id} clienteNome={completo.cliente.nome} avaliacao={completo.avaliacao} />
          </Flex>
        </Grid>
      )}
    </Flex>
  )
}

// -- checklist ------------------------------------------------------------------------------------------------
function CartaoChecklist({ id, clienteNome, avaliacao }: {
  id: string
  clienteNome: string
  avaliacao: Avaliacao
}) {
  const { cliente } = useCliente()
  const { avisar } = useAvisos()
  const [baixando, setBaixando] = useState<'anexo' | 'notificacao' | null>(null)

  async function baixar(arquivo: 'anexo.docx' | 'notificacao.docx', prefixo: string) {
    setBaixando(arquivo === 'anexo.docx' ? 'anexo' : 'notificacao')
    try {
      const resposta = await requisitar(cliente, `/dossie-antiabusivo/${id}/${arquivo}`)
      const url = URL.createObjectURL(await resposta.blob())
      const link = document.createElement('a')
      link.href = url
      link.download = `${prefixo}-${nomeArquivo(clienteNome)}.docx`
      link.click()
      setTimeout(() => URL.revokeObjectURL(url), 1000)
    } catch (e) {
      avisar({ tipo: 'erro', texto: mensagem(e, 'Não foi possível baixar o arquivo.') })
    } finally {
      setBaixando(null)
    }
  }

  return (
    <Card>
      <Flex direction="column" gap="3">
        <Flex justify="between" align="center" gap="2" wrap="wrap">
          <Heading size="4">Checklist</Heading>
          {avaliacao.pronto
            ? <Badge color="green">Pronto</Badge>
            : <Badge color="amber">{avaliacao.pendencias} {avaliacao.pendencias === 1 ? 'pendência' : 'pendências'}</Badge>}
        </Flex>

        <Flex direction="column" gap="3">
          {avaliacao.itens.map((item) => {
            const situacao = SITUACAO_ITEM[item.situacao]
            const Icone = situacao.icone
            return (
              <Flex key={item.id} direction="column" gap="1">
                <Flex gap="2" align="center" wrap="wrap">
                  <Text size="2" weight="medium">{item.rotulo}</Text>
                  <Badge color={situacao.cor} size="1">
                    <Icone size={12} aria-hidden="true" />{situacao.rotulo}
                  </Badge>
                </Flex>
                <Text size="1" color="gray">{item.detalhe}</Text>
              </Flex>
            )
          })}
        </Flex>

        <Flex direction="column" gap="2" mt="1">
          <Button size="2" variant="soft" loading={baixando === 'notificacao'} onClick={() => void baixar('notificacao.docx', 'notificacao')}>
            <Download size={16} aria-hidden="true" />Baixar notificação ao réu
          </Button>
          <Button size="2" disabled={!avaliacao.pronto} loading={baixando === 'anexo'} onClick={() => void baixar('anexo.docx', 'anexo-dossie')}>
            <Download size={16} aria-hidden="true" />Baixar anexo da inicial
          </Button>
          {!avaliacao.pronto && (
            <Text size="1" color="gray">
              O anexo da inicial só é gerado com o checklist completo. Resolva as pendências acima para liberá-lo.
            </Text>
          )}
        </Flex>
      </Flex>
    </Card>
  )
}

// -- dados ----------------------------------------------------------------------------------------------------
function CartaoDados({ completo, catalogo, onSalvo, onExcluido }: {
  completo: Completo
  catalogo: ListaResposta
  onSalvo: (novo: Completo, mensagem: string) => void
  onExcluido: () => void
}) {
  const { cliente } = useCliente()
  const { avisar } = useAvisos()
  const casos = useCasos<CasoLista>()
  const [tipo, setTipo] = useState(completo.dossie.tipo)
  const [reu, setReu] = useState(completo.dossie.reu)
  const [comarca, setComarca] = useState(completo.dossie.comarca)
  const [casoId, setCasoId] = useState(completo.dossie.caso_id ?? NENHUM)
  const [erro, setErro] = useState('')
  const [salvando, setSalvando] = useState(false)
  const [excluindo, setExcluindo] = useState(false)
  const [confirmarExclusao, setConfirmarExclusao] = useState(false)

  const casosDoCliente = (casos.data ?? []).filter((c) => c.cliente_id === completo.cliente.id)
  const casoAtualAusente = casoId !== NENHUM && !casosDoCliente.some((c) => c.id === casoId)

  async function salvar() {
    if (!reu.trim()) { setErro('Informe o réu.'); return }
    setSalvando(true)
    setErro('')
    try {
      const novo = await enviarJson<Completo>(cliente, `/dossie-antiabusivo/${completo.dossie.id}`, {
        tipo,
        reu: reu.trim(),
        comarca: comarca.trim(),
        caso_id: casoId === NENHUM ? null : casoId,
      }, 'PUT')
      onSalvo(novo, 'Dados do dossiê salvos.')
    } catch (e) {
      setErro(mensagem(e, 'Não foi possível salvar os dados do dossiê.'))
    } finally {
      setSalvando(false)
    }
  }

  async function excluir() {
    setExcluindo(true)
    setErro('')
    try {
      await enviarJson<{ excluido: boolean }>(cliente, `/dossie-antiabusivo/${completo.dossie.id}`, undefined, 'DELETE')
      avisar({ tipo: 'sucesso', texto: 'Dossiê excluído.' })
      onExcluido()
    } catch (e) {
      setErro(mensagem(e, 'Não foi possível excluir o dossiê.'))
    } finally {
      setExcluindo(false)
    }
  }

  return (
    <Card>
      <Flex direction="column" gap="3">
        <Heading size="4">Dados</Heading>

        <Flex direction="column" gap="1">
          <Text as="label" size="2" htmlFor="dossie-dados-cliente">Cliente</Text>
          <TextField.Root id="dossie-dados-cliente" value={completo.cliente.nome} readOnly />
        </Flex>

        <Flex direction="column" gap="1">
          <Text as="label" size="2" htmlFor="dossie-dados-tipo">Tipo de ação</Text>
          <Select.Root value={tipo} onValueChange={setTipo}>
            <Select.Trigger id="dossie-dados-tipo" />
            <Select.Content>
              {Object.entries(catalogo.tipos).map(([chave, t]) => (
                <Select.Item key={chave} value={chave}>{t.rotulo}</Select.Item>
              ))}
            </Select.Content>
          </Select.Root>
        </Flex>

        <Flex direction="column" gap="1">
          <Text as="label" size="2" htmlFor="dossie-dados-reu">Réu</Text>
          <TextField.Root id="dossie-dados-reu" value={reu} onChange={(e) => setReu(e.target.value)} />
        </Flex>

        <Flex direction="column" gap="1">
          <Text as="label" size="2" htmlFor="dossie-dados-comarca">Comarca</Text>
          <TextField.Root id="dossie-dados-comarca" value={comarca} onChange={(e) => setComarca(e.target.value)} />
        </Flex>

        <Flex direction="column" gap="1">
          <Text as="label" size="2" htmlFor="dossie-dados-processo">Processo vinculado (opcional)</Text>
          <Select.Root value={casoId} onValueChange={setCasoId}>
            <Select.Trigger id="dossie-dados-processo" placeholder="Nenhum" />
            <Select.Content>
              <Select.Item value={NENHUM}>Nenhum</Select.Item>
              {casoAtualAusente && <Select.Item value={casoId}>Processo vinculado</Select.Item>}
              {casosDoCliente.map((c) => (
                <Select.Item key={c.id} value={c.id}>{c.titulo || c.id}</Select.Item>
              ))}
            </Select.Content>
          </Select.Root>
        </Flex>

        <ErroCallout texto={erro} />

        <Flex justify="between" align="center" gap="3" wrap="wrap">
          <Button size="2" color="red" variant="soft" onClick={() => setConfirmarExclusao(true)}>
            <Trash2 size={16} aria-hidden="true" />Excluir dossiê
          </Button>
          <Button size="2" loading={salvando} onClick={() => void salvar()}>Salvar</Button>
        </Flex>
      </Flex>

      <AlertDialog.Root open={confirmarExclusao} onOpenChange={setConfirmarExclusao}>
        <AlertDialog.Content maxWidth="480px">
          <AlertDialog.Title>Excluir dossiê</AlertDialog.Title>
          <AlertDialog.Description size="2">
            Excluir o dossiê de {completo.cliente.nome} contra {completo.dossie.reu || 'o réu informado'}? O checklist, as
            respostas da entrevista e as citações conferidas serão apagados. Esta ação não pode ser desfeita.
          </AlertDialog.Description>
          <Flex gap="3" justify="end" mt="4">
            <AlertDialog.Cancel>
              <Button size="2" variant="soft" color="gray" disabled={excluindo}>Cancelar</Button>
            </AlertDialog.Cancel>
            <AlertDialog.Action>
              <Button size="2" color="red" loading={excluindo} onClick={() => void excluir()}>Excluir</Button>
            </AlertDialog.Action>
          </Flex>
        </AlertDialog.Content>
      </AlertDialog.Root>
    </Card>
  )
}

// -- entrevista -----------------------------------------------------------------------------------------------
function CartaoEntrevista({ completo, tipo, onSalvo }: {
  completo: Completo
  tipo: Tipo
  onSalvo: (novo: Completo, mensagem: string) => void
}) {
  const { cliente } = useCliente()
  const nomePessoa = useNomePessoa()
  const [respostas, setRespostas] = useState<Record<string, string>>(() => ({ ...completo.dossie.entrevista.respostas }))
  const [erro, setErro] = useState('')
  const [salvando, setSalvando] = useState(false)

  async function salvar() {
    setSalvando(true)
    setErro('')
    try {
      const novo = await enviarJson<Completo>(cliente, `/dossie-antiabusivo/${completo.dossie.id}`, {
        entrevista: { respostas },
      }, 'PUT')
      onSalvo(novo, 'Entrevista salva.')
    } catch (e) {
      setErro(mensagem(e, 'Não foi possível salvar a entrevista.'))
    } finally {
      setSalvando(false)
    }
  }

  const registrada = completo.dossie.entrevista

  return (
    <Card>
      <Flex direction="column" gap="3">
        <Heading size="4">Entrevista com o cliente</Heading>

        {tipo.perguntas.map((pergunta) => (
          <Flex key={pergunta.id} direction="column" gap="1">
            <Text as="label" size="2" weight="medium" htmlFor={`dossie-pergunta-${pergunta.id}`}>{pergunta.texto}</Text>
            <TextArea
              id={`dossie-pergunta-${pergunta.id}`}
              rows={3}
              value={respostas[pergunta.id] ?? ''}
              onChange={(e) => setRespostas((atuais) => ({ ...atuais, [pergunta.id]: e.target.value }))}
            />
          </Flex>
        ))}

        {registrada.registrada_em && (
          <Text size="1" color="gray">
            Registrada em {dataHora(registrada.registrada_em)} por {nomePessoa(registrada.registrada_por) || '—'}
          </Text>
        )}

        <Text size="1" color="gray">
          As respostas ficam só no escritório (sigilo profissional). O anexo informa apenas a data e quem registrou.
        </Text>

        <ErroCallout texto={erro} />

        <Flex justify="end">
          <Button size="2" loading={salvando} onClick={() => void salvar()}>Salvar entrevista</Button>
        </Flex>
      </Flex>
    </Card>
  )
}

// -- documentos -----------------------------------------------------------------------------------------------
function CartaoDocumentos({ completo, tipo, validadeDias, onSalvo }: {
  completo: Completo
  tipo: Tipo
  validadeDias: number
  onSalvo: (novo: Completo, mensagem: string) => void
}) {
  const { cliente } = useCliente()
  const docs = completo.dossie.documentos
  const [procuracaoData, setProcuracaoData] = useState(docs.procuracao_data ?? '')
  const [procuracaoEspecifica, setProcuracaoEspecifica] = useState(docs.procuracao_especifica)
  const [identidade, setIdentidade] = useState(docs.identidade)
  const [residenciaData, setResidenciaData] = useState(docs.residencia_data ?? '')
  const [residenciaEmNome, setResidenciaEmNome] = useState(docs.residencia_em_nome)
  const [residenciaDeclaracao, setResidenciaDeclaracao] = useState(docs.residencia_declaracao)
  const [provas, setProvas] = useState<string[]>(docs.provas)
  const [erro, setErro] = useState('')
  const [salvando, setSalvando] = useState(false)

  function alternarProva(id: string, marcado: boolean) {
    setProvas((atuais) => (marcado ? Array.from(new Set([...atuais, id])) : atuais.filter((p) => p !== id)))
  }

  async function salvar() {
    setSalvando(true)
    setErro('')
    try {
      const novo = await enviarJson<Completo>(cliente, `/dossie-antiabusivo/${completo.dossie.id}`, {
        documentos: {
          procuracao_data: procuracaoData || null,
          procuracao_especifica: procuracaoEspecifica,
          identidade,
          residencia_data: residenciaData || null,
          residencia_em_nome: residenciaEmNome,
          residencia_declaracao: residenciaDeclaracao,
          provas,
        },
      }, 'PUT')
      onSalvo(novo, 'Documentos salvos.')
    } catch (e) {
      setErro(mensagem(e, 'Não foi possível salvar os documentos.'))
    } finally {
      setSalvando(false)
    }
  }

  return (
    <Card>
      <Flex direction="column" gap="3">
        <Heading size="4">Documentos</Heading>

        <Flex gap="4" wrap="wrap" align="end">
          <Flex direction="column" gap="1">
            <Text as="label" size="2" htmlFor="dossie-procuracao-data">Data da procuração</Text>
            <CampoData id="dossie-procuracao-data" value={procuracaoData} onChange={setProcuracaoData} />
          </Flex>
        </Flex>
        <CampoMarcado
          id="dossie-procuracao-especifica"
          rotulo="Poderes específicos para esta ação contra este réu"
          marcado={procuracaoEspecifica}
          onChange={setProcuracaoEspecifica}
        />
        <CampoMarcado id="dossie-identidade" rotulo="Documento de identidade anexado" marcado={identidade} onChange={setIdentidade} />

        <Flex gap="4" wrap="wrap" align="end" mt="1">
          <Flex direction="column" gap="1">
            <Text as="label" size="2" htmlFor="dossie-residencia-data">Data do comprovante de residência</Text>
            <CampoData id="dossie-residencia-data" value={residenciaData} onChange={setResidenciaData} />
          </Flex>
        </Flex>
        <CampoMarcado id="dossie-residencia-nome" rotulo="Em nome do cliente" marcado={residenciaEmNome} onChange={setResidenciaEmNome} />
        <CampoMarcado
          id="dossie-residencia-declaracao"
          rotulo="Com declaração de residência (comprovante em nome de terceiro)"
          marcado={residenciaDeclaracao}
          onChange={setResidenciaDeclaracao}
        />

        <Flex direction="column" gap="2" mt="1" role="group" aria-label="Provas do fato">
          <Text size="2" weight="bold">Provas do fato</Text>
          {tipo.provas.map((prova) => (
            <CampoMarcado
              key={prova.id}
              id={`dossie-prova-${prova.id}`}
              rotulo={`${prova.rotulo}${prova.obrigatoria ? ' (obrigatória)' : ''}`}
              marcado={provas.includes(prova.id)}
              onChange={(marcado) => alternarProva(prova.id, marcado)}
            />
          ))}
        </Flex>

        <Text size="1" color="gray">Procuração e comprovante devem ter até {validadeDias} dias.</Text>

        <ErroCallout texto={erro} />

        <Flex justify="end">
          <Button size="2" loading={salvando} onClick={() => void salvar()}>Salvar documentos</Button>
        </Flex>
      </Flex>
    </Card>
  )
}

// -- tentativa prévia -----------------------------------------------------------------------------------------
function CartaoTentativa({ completo, canais, onSalvo }: {
  completo: Completo
  canais: string[]
  onSalvo: (novo: Completo, mensagem: string) => void
}) {
  const { cliente } = useCliente()
  const tentativa = completo.dossie.tentativa
  const [canal, setCanal] = useState(tentativa.canal)
  const [protocolo, setProtocolo] = useState(tentativa.protocolo)
  const [data, setData] = useState(tentativa.data ?? '')
  const [erro, setErro] = useState('')
  const [salvando, setSalvando] = useState(false)

  async function salvar() {
    setSalvando(true)
    setErro('')
    try {
      const novo = await enviarJson<Completo>(cliente, `/dossie-antiabusivo/${completo.dossie.id}`, {
        tentativa: { canal, protocolo: protocolo.trim(), data: data || null },
      }, 'PUT')
      onSalvo(novo, 'Tentativa prévia salva.')
    } catch (e) {
      setErro(mensagem(e, 'Não foi possível salvar a tentativa prévia.'))
    } finally {
      setSalvando(false)
    }
  }

  return (
    <Card>
      <Flex direction="column" gap="3">
        <Heading size="4">Tentativa prévia de solução</Heading>

        <Flex direction="column" gap="1">
          <Text as="label" size="2" htmlFor="dossie-tentativa-canal">Canal</Text>
          <Select.Root value={canal || undefined} onValueChange={setCanal}>
            <Select.Trigger id="dossie-tentativa-canal" placeholder="Selecione o canal" />
            <Select.Content>
              {canais.map((c) => <Select.Item key={c} value={c}>{c}</Select.Item>)}
            </Select.Content>
          </Select.Root>
        </Flex>

        <Flex direction="column" gap="1">
          <Text as="label" size="2" htmlFor="dossie-tentativa-protocolo">Protocolo</Text>
          <TextField.Root id="dossie-tentativa-protocolo" value={protocolo} onChange={(e) => setProtocolo(e.target.value)} />
        </Flex>

        <Flex direction="column" gap="1">
          <Text as="label" size="2" htmlFor="dossie-tentativa-data">Data</Text>
          <CampoData id="dossie-tentativa-data" value={data} onChange={setData} />
        </Flex>

        <ErroCallout texto={erro} />

        <Flex justify="end">
          <Button size="2" loading={salvando} onClick={() => void salvar()}>Salvar</Button>
        </Flex>
      </Flex>
    </Card>
  )
}

// -- foro e repetição -----------------------------------------------------------------------------------------
function CartaoForoRepeticao({ completo, onSalvo }: {
  completo: Completo
  onSalvo: (novo: Completo, mensagem: string) => void
}) {
  const { cliente } = useCliente()
  const [foro, setForo] = useState(completo.dossie.justificativas.foro)
  const [repeticao, setRepeticao] = useState(completo.dossie.justificativas.repeticao)
  const [erro, setErro] = useState('')
  const [salvando, setSalvando] = useState(false)

  const itemForo = completo.avaliacao.itens.find((i) => i.id === 'foro')
  const itemRepeticao = completo.avaliacao.itens.find((i) => i.id === 'repeticao')
  // justificar só resolve o alerta; a pendência (falta comarca ou cidade do cliente) se resolve nos dados
  const mostrarForo = itemForo?.situacao === 'alerta' || Boolean(completo.dossie.justificativas.foro.trim())
  const mostrarRepeticao = itemRepeticao?.situacao !== 'ok' || Boolean(completo.dossie.justificativas.repeticao.trim())

  async function salvar() {
    setSalvando(true)
    setErro('')
    try {
      const novo = await enviarJson<Completo>(cliente, `/dossie-antiabusivo/${completo.dossie.id}`, {
        justificativas: { foro, repeticao },
      }, 'PUT')
      onSalvo(novo, 'Justificativas salvas.')
    } catch (e) {
      setErro(mensagem(e, 'Não foi possível salvar as justificativas.'))
    } finally {
      setSalvando(false)
    }
  }

  return (
    <Card>
      <Flex direction="column" gap="3">
        <Heading size="4">Foro e ação repetida</Heading>

        {!mostrarForo && !mostrarRepeticao ? (
          <Text size="2" color="gray">{itemForo?.situacao === 'pendente' ? itemForo.detalhe : 'Foro e repetição conferidos.'}</Text>
        ) : (
          <>
            {mostrarForo && (
              <Flex direction="column" gap="1">
                <Text as="label" size="2" weight="medium" htmlFor="dossie-justificativa-foro">Justificativa do foro</Text>
                {itemForo?.detalhe && <Text size="1" color="gray">{itemForo.detalhe}</Text>}
                <TextArea id="dossie-justificativa-foro" rows={3} value={foro} onChange={(e) => setForo(e.target.value)} />
              </Flex>
            )}

            {mostrarRepeticao && (
              <Flex direction="column" gap="1">
                <Text as="label" size="2" weight="medium" htmlFor="dossie-justificativa-repeticao">Justificativa de ação repetida</Text>
                {itemRepeticao?.detalhe && <Text size="1" color="gray">{itemRepeticao.detalhe}</Text>}
                <TextArea id="dossie-justificativa-repeticao" rows={3} value={repeticao} onChange={(e) => setRepeticao(e.target.value)} />
              </Flex>
            )}

            <ErroCallout texto={erro} />

            <Flex justify="end">
              <Button size="2" loading={salvando} onClick={() => void salvar()}>Salvar justificativas</Button>
            </Flex>
          </>
        )}
      </Flex>
    </Card>
  )
}

// -- dano -----------------------------------------------------------------------------------------------------
type MaterialForm = { descricao: string; valor: string }

function ValorFaixa({ rotulo, valor }: { rotulo: string; valor?: number }) {
  return (
    <Box>
      <Text as="div" size="1" color="gray">{rotulo}</Text>
      <Text as="div" size="2" weight="bold">{formatarReais(valor)}</Text>
    </Box>
  )
}

function CartaoDano({ completo, onSalvo }: {
  completo: Completo
  onSalvo: (novo: Completo, mensagem: string) => void
}) {
  const { cliente } = useCliente()
  const [materiais, setMateriais] = useState<MaterialForm[]>(() => completo.dossie.dano.materiais.map((m) => ({
    descricao: m.descricao,
    valor: reaisParaTexto(m.valor),
  })))
  const [moral, setMoral] = useState(() => reaisParaTexto(completo.dossie.dano.moral_pedido))
  const [erro, setErro] = useState('')
  const [salvando, setSalvando] = useState(false)
  const [faixa, setFaixa] = useState<Faixa | null>(completo.dano.faixa_tjsp)
  const [consultando, setConsultando] = useState(false)
  const [erroFaixa, setErroFaixa] = useState('')

  async function salvar() {
    setSalvando(true)
    setErro('')
    try {
      const novo = await enviarJson<Completo>(cliente, `/dossie-antiabusivo/${completo.dossie.id}`, {
        dano: {
          materiais: materiais.map((m) => ({ descricao: m.descricao.trim(), valor: valorDoTexto(m.valor) })),
          moral_pedido: moral.trim() ? valorDoTexto(moral) : null,
        },
      }, 'PUT')
      onSalvo(novo, 'Quantificação do dano salva.')
    } catch (e) {
      setErro(mensagem(e, 'Não foi possível salvar a quantificação do dano.'))
    } finally {
      setSalvando(false)
    }
  }

  async function consultarFaixa(atualizar: boolean) {
    setConsultando(true)
    setErroFaixa('')
    try {
      setFaixa(await buscarJson<Faixa>(cliente, `/dossie-antiabusivo/${completo.dossie.id}/faixa-dano${atualizar ? '?atualizar=1' : ''}`))
    } catch (e) {
      setErroFaixa(mensagem(e, 'Não foi possível consultar a faixa do TJSP.'))
    } finally {
      setConsultando(false)
    }
  }

  return (
    <Card>
      <Flex direction="column" gap="3">
        <Heading size="4">Quantificação do dano</Heading>

        <Table.Root variant="surface" size="1">
          <Table.Header>
            <Table.Row>
              <Table.ColumnHeaderCell>Descrição</Table.ColumnHeaderCell>
              <Table.ColumnHeaderCell>Valor (R$)</Table.ColumnHeaderCell>
              <Table.ColumnHeaderCell />
            </Table.Row>
          </Table.Header>
          <Table.Body>
            {materiais.map((material, indice) => (
              <Table.Row key={indice}>
                <Table.Cell>
                  <TextField.Root
                    aria-label={`Descrição do dano material ${indice + 1}`}
                    placeholder="Ex.: valor pago indevidamente"
                    value={material.descricao}
                    onChange={(e) => setMateriais((atuais) => atuais.map((m, i) => (i === indice ? { ...m, descricao: e.target.value } : m)))}
                  />
                </Table.Cell>
                <Table.Cell>
                  <TextField.Root
                    aria-label={`Valor do dano material ${indice + 1}`}
                    inputMode="decimal"
                    placeholder="0,00"
                    value={material.valor}
                    onChange={(e) => setMateriais((atuais) => atuais.map((m, i) => (i === indice ? { ...m, valor: e.target.value } : m)))}
                  />
                </Table.Cell>
                <Table.Cell justify="end">
                  <IconButton
                    size="1"
                    variant="ghost"
                    color="red"
                    aria-label={`Remover dano material ${indice + 1}`}
                    onClick={() => setMateriais((atuais) => atuais.filter((_, i) => i !== indice))}
                  >
                    <Trash2 size={14} aria-hidden="true" />
                  </IconButton>
                </Table.Cell>
              </Table.Row>
            ))}
            {materiais.length === 0 && (
              <Table.Row>
                <Table.Cell colSpan={3}>
                  <Text size="1" color="gray">Nenhum dano material informado.</Text>
                </Table.Cell>
              </Table.Row>
            )}
          </Table.Body>
        </Table.Root>

        <Flex gap="2" wrap="wrap" align="center">
          <Button size="1" variant="soft" onClick={() => setMateriais((atuais) => [...atuais, { descricao: '', valor: '' }])}>
            <Plus size={14} aria-hidden="true" />Adicionar dano material
          </Button>
          <Text size="1" color="gray">Total salvo: <Text weight="bold">{formatarReais(completo.dano.total_materiais)}</Text></Text>
        </Flex>

        <Flex direction="column" gap="1">
          <Text as="label" size="2" htmlFor="dossie-dano-moral">Dano moral pedido (R$)</Text>
          <TextField.Root
            id="dossie-dano-moral"
            inputMode="decimal"
            placeholder="0,00"
            value={moral}
            onChange={(e) => setMoral(e.target.value)}
          />
        </Flex>

        {completo.dano.avisos.map((aviso, indice) => (
          <Callout.Root key={indice} color="amber" size="1">
            <Callout.Icon><AlertTriangle size={14} aria-hidden="true" /></Callout.Icon>
            <Callout.Text>{aviso}</Callout.Text>
          </Callout.Root>
        ))}

        <ErroCallout texto={erro} />

        <Flex justify="end">
          <Button size="2" loading={salvando} onClick={() => void salvar()}>Salvar dano</Button>
        </Flex>

        <Flex direction="column" gap="2" mt="2">
          <Heading size="3">Referência do TJSP (uso interno)</Heading>
          <Text size="1" color="gray">Faixa extraída das ementas: é referência para o pedido, nunca promessa ao cliente.</Text>

          {faixa ? (
            <>
              {faixa.n > 0 ? (
                <Grid columns={{ initial: '2', sm: '3' }} gap="2">
                  <ValorFaixa rotulo="Mínimo" valor={faixa.minimo} />
                  <ValorFaixa rotulo="25%" valor={faixa.p25} />
                  <ValorFaixa rotulo="Mediana" valor={faixa.mediana} />
                  <ValorFaixa rotulo="75%" valor={faixa.p75} />
                  <ValorFaixa rotulo="Máximo" valor={faixa.maximo} />
                </Grid>
              ) : (
                <Text size="2" color="gray">
                  Não foi possível extrair valores de dano moral das ementas consultadas para este tipo de ação.
                </Text>
              )}

              <Text size="1" color="gray">
                {faixa.n} acórdão(s) com valor extraído{faixa.analisados ? ` de ${faixa.analisados} analisados` : ''}.
                {' '}{faixa.fonte}{faixa.atualizado_em ? ` · ${isoParaDdMmAaaa(faixa.atualizado_em.slice(0, 10)) ?? ''}` : ''}
              </Text>

              {faixa.amostras.length > 0 && (
                <details>
                  <summary><Text size="2" weight="bold">Amostras ({faixa.amostras.length})</Text></summary>
                  <Flex direction="column" gap="2" mt="2">
                    {faixa.amostras.map((amostra, indice) => (
                      <Flex key={indice} direction="column" gap="1">
                        <Flex gap="2" align="center" wrap="wrap">
                          <Text size="2" weight="medium">{formatarReais(amostra.valor)}</Text>
                          {amostra.orgao_julgador && <Text size="1" color="gray">{amostra.orgao_julgador}</Text>}
                          {amostra.relator && <Text size="1" color="gray">Rel. {amostra.relator}</Text>}
                          {amostra.data_julgamento && (
                            <Text size="1" color="gray">{isoParaDdMmAaaa(amostra.data_julgamento.slice(0, 10)) ?? ''}</Text>
                          )}
                          {amostra.pdf_url && (
                            <Button asChild size="1" variant="ghost">
                              <a href={amostra.pdf_url} target="_blank" rel="noreferrer">Acórdão (PDF)</a>
                            </Button>
                          )}
                        </Flex>
                      </Flex>
                    ))}
                  </Flex>
                </details>
              )}

              <Flex align="center" gap="2" wrap="wrap">
                <Button size="1" variant="soft" loading={consultando} onClick={() => void consultarFaixa(true)}>
                  <RefreshCw size={14} aria-hidden="true" />Atualizar
                </Button>
                {consultando && <Text size="1" color="gray">Consultando o TJSP… pode levar até 30 segundos.</Text>}
              </Flex>
            </>
          ) : (
            <Flex direction="column" gap="2" align="start">
              <Button size="2" variant="soft" loading={consultando} onClick={() => void consultarFaixa(false)}>
                <Search size={16} aria-hidden="true" />Consultar faixa do TJSP
              </Button>
              {consultando && <Text size="1" color="gray">Consultando o TJSP… pode levar até 30 segundos.</Text>}
            </Flex>
          )}

          <ErroCallout texto={erroFaixa} />
        </Flex>
      </Flex>
    </Card>
  )
}

// -- citações -------------------------------------------------------------------------------------------------
function CartaoCitacoes({ completo, onSalvo }: {
  completo: Completo
  onSalvo: (novo: Completo, mensagem: string) => void
}) {
  const { cliente } = useCliente()
  const [texto, setTexto] = useState('')
  const [erro, setErro] = useState('')
  const [conferindo, setConferindo] = useState(false)
  const citacoes = completo.dossie.citacoes

  async function conferir() {
    if (!texto.trim()) {
      setErro('Cole o texto da petição para conferir as citações.')
      return
    }
    setConferindo(true)
    setErro('')
    try {
      const novo = await enviarJson<Completo>(cliente, `/dossie-antiabusivo/${completo.dossie.id}/citacoes`, { texto })
      onSalvo(novo, 'Citações conferidas.')
    } catch (e) {
      setErro(mensagem(e, 'Não foi possível conferir as citações.'))
    } finally {
      setConferindo(false)
    }
  }

  return (
    <Card>
      <Flex direction="column" gap="3">
        <Heading size="4">Citações da peça</Heading>

        <Flex direction="column" gap="1">
          <Text as="label" size="2" weight="medium" htmlFor="dossie-citacoes-texto">Cole o texto da petição</Text>
          <TextArea
            id="dossie-citacoes-texto"
            rows={10}
            value={texto}
            onChange={(e) => setTexto(e.target.value)}
            placeholder="Cole aqui a minuta ou a petição para conferir os números de processo, julgados, súmulas e temas citados."
          />
        </Flex>

        <Flex gap="3" align="center" wrap="wrap">
          <Button size="2" loading={conferindo} onClick={() => void conferir()}>
            <Search size={16} aria-hidden="true" />Conferir citações
          </Button>
          {conferindo && <Text size="1" color="gray">Conferindo no DataJud… pode levar até 2 minutos.</Text>}
        </Flex>

        <ErroCallout texto={erro} />

        {citacoes && (
          <Flex direction="column" gap="3">
            <Flex gap="2" wrap="wrap">
              {(Object.keys(SITUACAO_CITACAO) as CitacaoSituacao[]).map((situacao) => {
                const quantidade = citacoes.contagem[situacao]
                if (!quantidade) return null
                return (
                  <Badge key={situacao} color={SITUACAO_CITACAO[situacao].cor}>
                    {SITUACAO_CITACAO[situacao].rotulo} · {quantidade}
                  </Badge>
                )
              })}
            </Flex>

            <Text size="1" color="gray">{citacoes.aviso}</Text>
            <Text size="1" color="gray">Conferido em {dataHora(citacoes.verificado_em)}</Text>

            {citacoes.itens.length === 0 ? (
              <Text size="2" color="gray">Nenhuma citação de jurisprudência encontrada no texto.</Text>
            ) : (
              <Flex direction="column" gap="3">
                {citacoes.itens.map((citacao) => (
                  <Flex key={citacao.chave} direction="column" gap="1">
                    <Flex gap="2" align="center" wrap="wrap">
                      <Badge color={SITUACAO_CITACAO[citacao.situacao].cor}>{SITUACAO_CITACAO[citacao.situacao].rotulo}</Badge>
                      <Text size="2" weight="medium">{citacao.texto}</Text>
                      {citacao.tribunal && <Text size="1" color="gray">{citacao.tribunal}</Text>}
                    </Flex>
                    <Text size="1" color="gray">{citacao.detalhe}</Text>
                    {citacao.registros?.map((registro, indice) => (
                      <Text key={indice} size="1" color="gray">
                        {[registro.grau, registro.classe, registro.orgao].filter(Boolean).join(' · ')}
                      </Text>
                    ))}
                  </Flex>
                ))}
              </Flex>
            )}
          </Flex>
        )}
      </Flex>
    </Card>
  )
}
