import { confirmarSaida } from '../AlteracoesPendentes'
import { ChevronLeft } from 'lucide-react'
import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Badge, Button, Flex, Heading, Skeleton, Tabs, Text } from '@radix-ui/themes'
import { useCliente } from '../api/ClienteContext'
import { useNavegacao } from '../api/NavegacaoContext'
import { useModulos } from '../api/ModulosContext'
import { usePerfil } from '../api/PerfilContext'
import { buscarJson } from '../api/rest'
import { formatarNomeExibicao, formatarNumeroCNJ } from '../utils/formatadores'
import ListaCasos, { type Caso } from './casos/ListaCasos'
import CadastroCaso from './casos/CadastroCaso'
import AtividadesCaso from './casos/AtividadesCaso'
import PublicacoesCaso from './casos/PublicacoesCaso'
import MovimentacoesCaso from './casos/MovimentacoesCaso'
import PoloClientes from './casos/PoloClientes'
import type { PoloCliente } from '../utils/polos'
import VinculosCaso from './casos/VinculosCaso'
import LinhaDoTempoCaso from './casos/LinhaDoTempoCaso'
import JurimetriaCaso from './casos/JurimetriaCaso.tsx'
import SugestaoPrazos from './casos/SugestaoPrazos'
import './casos/processos-radix.css'

const ABAS = ['cadastro', 'atividades', 'publicacoes', 'movimentacoes', 'vinculos', 'linha-do-tempo', 'jurimetria'] as const
type AbaId = typeof ABAS[number]

export default function Casos() {
  const { consumirPayload, versaoNavegacao, sincronizarUrl } = useNavegacao()
  const { cliente } = useCliente()
  const { podeEditar, abaPermitida } = usePerfil()
  const { modulos } = useModulos()
  // A aba só aparece com o módulo ligado e acesso à Pesquisa; um link direto cai na explicação dentro da aba.
  const jurimetriaDisponivel = abaPermitida('jurimetria') && modulos.some(m => m.id === 'jurimetria' && m.ativo)
  const [casoId, setCasoId] = useState<string | null>(null)

  // Números das abas; recarregados quando uma aba altera atividades ou publicações.
  // A chave inclui o processo: nunca mostra os números de outro durante a troca.
  const consultaContagens = useQuery({
    queryKey: ['caso-contagens', cliente?.token, casoId],
    enabled: Boolean(cliente && casoId),
    queryFn: ({ signal }) => buscarJson<{ contagens?: { atividades_abertas: number; publicacoes_a_revisar: number } }>(cliente, `/casos/${casoId}`, signal)
      .then(r => r.contagens ?? null),
  })
  const contagens = consultaContagens.data ?? null
  const atualizarContagens = () => void consultaContagens.refetch()
  const [destinoAtividade, setDestinoAtividade] = useState<{ id?: string | number; versao: number }>({ versao: 0 })
  const [versaoAtividades, setVersaoAtividades] = useState(0) // muda quando um modelo cria atividades: recarrega a aba
  const [resumo, setResumo] = useState<Caso | null>(null)
  const [abaSelecionada, setAbaSelecionada] = useState<AbaId>('cadastro')
  const [titulo, setTitulo] = useState<string | null>(null)
  // Polos corrigidos no cabeçalho: a capa os usa para marcar o cliente (ex.: "Pendente") na parte certa.
  const queryClient = useQueryClient()
  const [versaoCadastro, setVersaoCadastro] = useState(0) // muda quando os clientes do processo são trocados: recarrega cadastro e capa
  const [polosEditados, setPolosEditados] = useState<{ id: string; polos: PoloCliente[] } | null>(null)
  const polosAtuais = polosEditados?.id === casoId ? polosEditados.polos : resumo?.polos
  // Após trocar clientes, o cadastro recarregado traz os polos novos; o valor editado fica obsoleto.
  const aoCarregarCaso = (caso: Caso) => { setPolosEditados(null); setResumo(caso); setTitulo(caso.titulo ? formatarNomeExibicao(caso.titulo) : '(sem título)') }
  const faixaAbas = useRef<HTMLDivElement>(null)

  const versaoLida = useRef(-1)
  const deUrl = useRef(false) // a mudança veio da URL (link, voltar): não empilha outro passo no histórico
  useEffect(() => {
    if (versaoLida.current === versaoNavegacao) return // evita reler no StrictMode
    versaoLida.current = versaoNavegacao
    deUrl.current = true
    const destino = consumirPayload<{ id: string; aba?: 'atividades' | 'publicacoes' | 'movimentacoes' | 'linha-do-tempo' | 'jurimetria'; atividadeId?: string | number }>('casos')
    if (!destino?.id) { setCasoId(null); return } // menu ou "voltar" do navegador: lista de processos
    setCasoId(destino.id)
    setResumo(null)
    setTitulo(null)
    setAbaSelecionada(destino.aba === 'atividades' ? 'atividades' : destino.aba === 'publicacoes' ? 'publicacoes' : destino.aba === 'movimentacoes' ? 'movimentacoes' : destino.aba === 'linha-do-tempo' ? 'linha-do-tempo' : destino.aba === 'jurimetria' ? 'jurimetria' : 'cadastro')
    setDestinoAtividade({ id: destino.atividadeId, versao: versaoNavegacao })
  }, [consumirPayload, versaoNavegacao])

  // A URL acompanha o processo e a aba abertos: recarregar ou compartilhar reabre no mesmo lugar.
  const casoNaUrl = useRef<string | null>(null)
  // Layout effect: roda antes do effect da lista, que grava os filtros dela na mesma URL.
  useLayoutEffect(() => {
    const mudou = casoNaUrl.current !== casoId
    if (!casoId && !mudou) return // lista aberta: quem grava a URL é ela (filtros)
    sincronizarUrl('casos', casoId ? { id: casoId, aba: abaSelecionada === 'cadastro' ? undefined : abaSelecionada } : {}, mudou && !deUrl.current)
    if (mudou) deUrl.current = false
    casoNaUrl.current = casoId
  }, [casoId, abaSelecionada, sincronizarUrl])

  useEffect(() => {
    const faixa = faixaAbas.current
    if (!faixa) return
    let largura = -1
    let quadro = 0
    const observador = new ResizeObserver(([entrada]) => {
      if (entrada.contentRect.width === largura) return
      largura = entrada.contentRect.width
      cancelAnimationFrame(quadro)
      quadro = requestAnimationFrame(() => {
        faixa.querySelector<HTMLElement>('[role="tab"][aria-selected="true"]')?.scrollIntoView({ block: 'nearest', inline: 'nearest' })
      })
    })
    observador.observe(faixa)
    return () => { observador.disconnect(); cancelAnimationFrame(quadro) }
  }, [casoId])

  useEffect(() => {
    const cabecalho = document.querySelector<HTMLHeadingElement>('.casos-lista h1, .casos-detalhe h1')
    cabecalho?.focus({ preventScroll: true })
    window.scrollTo(0, 0)
  }, [casoId])

  function abrir(id: string) {
    setDestinoAtividade({ versao: versaoNavegacao })
    setAbaSelecionada('cadastro')
    setResumo(null)
    setTitulo(null)
    setCasoId(id)
  }

  if (!casoId) {
    return <ListaCasos onAbrir={abrir} />
  }

  return (
    <div className="casos-detalhe">
      <Flex direction="column" gap="6">
        <div className="casos-detalhe-cabecalho">
          <Button variant="ghost" size="1" onClick={() => confirmarSaida(() => setCasoId(null))}>
            <ChevronLeft size={16} />
            Voltar para processos
          </Button>
          <Heading as="h1" size="6" tabIndex={-1}>{titulo ?? <Skeleton width="16rem" height="1.75rem" aria-label="Carregando…" />}</Heading>
          {resumo?.processos?.map((numero, i) => (
            <p key={numero} className="casos-cnj">
              {formatarNumeroCNJ(numero)}{i === 0 && resumo.foro ? ` · ${resumo.foro}` : ''}
            </p>
          ))}
          {resumo && <PoloClientes key={`${casoId}-${versaoCadastro}`} casoId={casoId} polos={polosAtuais} podeEditar={podeEditar('casos')} partes={{ ativo: resumo.autor, passivo: resumo.reu }} onAlterado={(polos, trocou) => {
            setPolosEditados({ id: casoId, polos })
            if (trocou) { setVersaoCadastro(v => v + 1); void queryClient.invalidateQueries({ queryKey: ['clientes'] }) }
          }} />}
        </div>
        <SugestaoPrazos key={casoId} casoId={casoId} onAplicado={() => { atualizarContagens(); setVersaoAtividades(v => v + 1) }} />
        <Tabs.Root key={casoId} value={abaSelecionada} onValueChange={(v) => confirmarSaida(() => setAbaSelecionada(v as AbaId))}>
          <div ref={faixaAbas}>
            <Tabs.List className="casos-abas" aria-label="Detalhes do processo">
              <Tabs.Trigger value="cadastro">Cadastro</Tabs.Trigger>
              <Tabs.Trigger value="atividades">
                Atividades{contagens ? <Text size="1" color="gray" ml="1">{contagens.atividades_abertas}</Text> : null}
              </Tabs.Trigger>
              <Tabs.Trigger value="publicacoes">
                Publicações{contagens?.publicacoes_a_revisar
                  ? <Badge color="red" variant="solid" radius="full" ml="1" aria-label={`${contagens.publicacoes_a_revisar} a revisar`}>{contagens.publicacoes_a_revisar}</Badge>
                  : null}
              </Tabs.Trigger>
              <Tabs.Trigger value="movimentacoes">Movimentações</Tabs.Trigger>
              <Tabs.Trigger value="vinculos">Vínculos</Tabs.Trigger>
              <Tabs.Trigger value="linha-do-tempo">Linha do tempo</Tabs.Trigger>
              {jurimetriaDisponivel && <Tabs.Trigger value="jurimetria">Jurimetria</Tabs.Trigger>}
            </Tabs.List>
          </div>
          <Tabs.Content value="cadastro">
            <CadastroCaso
              key={versaoCadastro}
              casoId={casoId}
              polos={polosAtuais}
              onCarregado={aoCarregarCaso}
              onSalvo={(caso) => { setResumo(caso); setTitulo(caso.titulo ? formatarNomeExibicao(caso.titulo) : '(sem título)') }}
              onExcluido={() => setCasoId(null)}
              onMovimentacoes={() => setAbaSelecionada('movimentacoes')}
            />
          </Tabs.Content>
          <Tabs.Content value="atividades">
            <AtividadesCaso key={`${casoId}:${destinoAtividade.versao}:${versaoAtividades}`} casoId={casoId} atividadeInicialId={destinoAtividade.id} onAlterado={atualizarContagens} />
          </Tabs.Content>
          <Tabs.Content value="publicacoes">
            <PublicacoesCaso casoId={casoId} onAlterado={atualizarContagens} />
          </Tabs.Content>
          <Tabs.Content value="movimentacoes">
            <MovimentacoesCaso casoId={casoId} />
          </Tabs.Content>
          <Tabs.Content value="vinculos">
            <VinculosCaso casoId={casoId} onAbrirCaso={abrir} />
          </Tabs.Content>
          <Tabs.Content value="linha-do-tempo">
            <LinhaDoTempoCaso casoId={casoId} />
          </Tabs.Content>
          <Tabs.Content value="jurimetria">
            <JurimetriaCaso casoId={casoId} />
          </Tabs.Content>
        </Tabs.Root>
      </Flex>
    </div>
  )
}
