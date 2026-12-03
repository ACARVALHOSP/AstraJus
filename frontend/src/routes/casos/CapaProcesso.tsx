import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { Badge, Button, Callout, Flex, Heading, Switch, Text } from '@radix-ui/themes'
import { AlertTriangle } from 'lucide-react'
import { useAvisos } from '../../Avisos'
import Carregamento from '../../Carregamento'
import { useCliente } from '../../api/ClienteContext'
import { useClientes } from '../../api/consultas'
import { buscarJson, enviarJson } from '../../api/rest'
import { formatarNomeExibicao, formatarNumeroCNJ, formatarReais } from '../../utils/formatadores'
import { siglaTribunalPorNumero } from '../../utils/tribunalPorNumero'
import type { PoloCliente } from '../../utils/polos'
import { chaveCapa, opcoesCapa, urlCapa, type Capa } from './capaApi'
import {
  abreviarNomeProcesso,
  caixaDaClasse,
  dataCapa,
  dataHoraLocal,
  marcarClientes,
  poloDaParte,
  ROTULO_ORIGEM,
  rotuloGrau,
  type ClienteCapa,
} from './dadosCapa'
import type { Caso } from './ListaCasos'

// Níveis de sigilo da Tabela Processual Unificada do CNJ. 0 é processo público, não "sem informação".
const SIGILO = ['Público', 'Segredo de justiça', 'Sigilo mínimo', 'Sigilo médio', 'Sigilo máximo', 'Sigilo absoluto']
function rotuloSigilo(valor?: string | number | null) {
  if (valor === null || valor === undefined || valor === '') return ''
  const n = Number(valor)
  return Number.isInteger(n) && SIGILO[n] ? SIGILO[n] : String(valor)
}

const SEM_REGISTROS: ClienteCapa[] = []

type CampoIdent = {
  chave: string
  rotulo: string
  valor: string
  span: 1 | 2 | 3
  origem?: string
  titulo?: string
}

function seloOrigem(origem?: string) {
  if (!origem) return null
  const rotulo = ROTULO_ORIGEM[origem] ?? origem
  return <Badge size="1" variant="soft" color="gray">{rotulo}</Badge>
}

export default function CapaProcesso({
  caso,
  numero,
  multiplos,
  polos,
  edicaoPendente,
  onAtualizado,
}: {
  caso: Caso
  numero: string
  multiplos: boolean
  polos?: PoloCliente[]
  edicaoPendente: boolean
  onAtualizado: (caso: Caso) => void
}) {
  const { cliente } = useCliente()
  const { avisar } = useAvisos()
  const queryClient = useQueryClient()
  const chave = chaveCapa(cliente?.token, caso.id, numero)
  const url = urlCapa(caso.id, numero)

  const consultaCapa = useQuery(opcoesCapa(cliente, caso.id, numero))
  const capa = consultaCapa.data
  const carregando = consultaCapa.isLoading
  const erroCarga = consultaCapa.isError

  const consultaClientes = useClientes<ClienteCapa>({ enabled: Boolean(cliente) })
  const registros = consultaClientes.data ?? SEM_REGISTROS
  const erroClientes = consultaClientes.isError

  const [operacao, setOperacao] = useState<'atualizar' | 'monitorar' | null>(null)

  const bloqueado = carregando || operacao !== null
  const tribunal = capa?.tribunal?.toLowerCase() || siglaTribunalPorNumero(numero)

  async function atualizarCapa() {
    if (bloqueado || !tribunal || edicaoPendente) return
    setOperacao('atualizar')
    try {
      const nova = await enviarJson<Capa>(cliente, `${url}/atualizar`, { tribunal })
      queryClient.setQueryData<Capa>(chave, nova)
      try {
        const atualizado = await buscarJson<Caso>(cliente, `/casos/${encodeURIComponent(caso.id)}`)
        onAtualizado(atualizado)
      } catch {
        avisar({ tipo: 'info', texto: 'Capa atualizada, mas não foi possível recarregar a identificação do processo. Atualize a página.' })
        return
      }
      avisar({
        tipo: nova.aviso ? 'info' : 'sucesso',
        texto: nova.aviso ? `Atualização parcial: ${nova.aviso}` : 'Capa atualizada com DataJud e DJEN.',
      })
    } catch (erro) {
      avisar({ tipo: 'erro', texto: erro instanceof Error ? erro.message : 'Não foi possível atualizar a capa.' })
    } finally {
      setOperacao(null)
    }
  }

  async function alternarMonitoramento() {
    if (bloqueado || !capa) return
    setOperacao('monitorar')
    try {
      const resultado = await enviarJson<{ monitorando: boolean }>(
        cliente,
        `${url}/monitorar`,
        {},
        capa.monitorando ? 'DELETE' : 'POST',
      )
      queryClient.setQueryData<Capa>(chave, anterior => ({ ...(anterior ?? capa), monitorando: resultado.monitorando }))
      avisar({ tipo: 'sucesso', texto: 'Monitoramento atualizado.' })
    } catch (erro) {
      avisar({ tipo: 'erro', texto: erro instanceof Error ? erro.message : 'Não foi possível atualizar o monitoramento.' })
    } finally {
      setOperacao(null)
    }
  }

  const consultada = Boolean(capa?.consultado_em || capa?.tribunal)
  const vazioTexto = consultada ? 'Não informado pelas fontes' : 'Ainda não consultado'

  const vinculados = [caso.cliente_id, ...(caso.clientes_adicionais ?? [])].filter((id): id is string => Boolean(id))
  const partes = (capa?.partes ?? []).filter(p => p.nome?.trim())

  function renderParticipantes(polo: 'ativo' | 'passivo' | 'outro') {
    const grupo = partes.filter(p => poloDaParte(p) === polo)
    const clientesDoPolo = polo === 'outro' ? [] : (polos ?? []).filter(p => p.polo === polo)
    const { partes: marcadas, semParte } = marcarClientes(grupo, registros, vinculados, clientesDoPolo)
    return (
      <>
        {marcadas.length ? (
          <dd>
            {marcadas.map(({ parte, cliente: nomeCliente }, i) => (
              <span className="capa-parte" key={`${parte.nome}-${i}`}>
                {formatarNomeExibicao(parte.nome)}
                {nomeCliente !== undefined && (
                  <Badge color="blue" size="1" ml="1" title={`Cliente vinculado ao processo: ${nomeCliente}`}>Cliente</Badge>
                )}
              </span>
            ))}
          </dd>
        ) : (
          <dd className="capa-vazio">{vazioTexto}</dd>
        )}
        {semParte.length > 0 && (
          <Text as="p" size="1" color="gray" mt="1">
            Cliente do escritório neste polo: {semParte.map(n => formatarNomeExibicao(n)).join(', ')}
          </Text>
        )}
      </>
    )
  }

  const advogadosLista = (() => {
    const vistos = new Set<string>()
    const itens: Array<{ texto: string; polo: 'ativo' | 'passivo' | 'outro' | null }> = []
    for (const item of capa?.advogados ?? []) {
      const a = item.advogado ?? item
      if (!a.nome?.trim()) continue
      const texto = `${formatarNomeExibicao(a.nome)}${a.numero_oab ? ` — OAB ${a.numero_oab}${a.uf_oab ? `/${a.uf_oab.toUpperCase()}` : ''}` : ''}`
      const poloBruto = (a as { polo?: string }).polo ?? item.polo
      const polo = poloBruto ? poloDaParte({ polo: poloBruto }) : null
      const chaveItem = `${polo ?? ''}|${texto}`
      if (vistos.has(chaveItem)) continue
      vistos.add(chaveItem)
      itens.push({ texto, polo })
    }
    return itens
  })()

  const temPoloAdvogado = advogadosLista.some(a => a.polo === 'ativo' || a.polo === 'passivo')

  const nomeBruto = capa?.nome_processo || caso.titulo
  const nomeFormatado = nomeBruto ? formatarNomeExibicao(nomeBruto) : ''
  const nomeAbreviado = abreviarNomeProcesso(nomeFormatado)

  const identificacao: CampoIdent[] = capa ? [
    { chave: 'tipo_justica', rotulo: 'Tipo de justiça', valor: capa.tipo_justica || '', span: 1, origem: capa.origens?.tipo_justica },
    { chave: 'tribunal', rotulo: 'Tribunal', valor: capa.tribunal || '', span: 1, origem: capa.origens?.tribunal },
    { chave: 'data_distribuicao', rotulo: 'Distribuição', valor: dataCapa(capa.data_distribuicao), span: 1, origem: capa.origens?.data_distribuicao },
    {
      chave: 'nome_processo',
      rotulo: 'Nome do processo',
      valor: nomeAbreviado.curto,
      titulo: nomeAbreviado.completo && nomeAbreviado.completo !== nomeAbreviado.curto ? nomeAbreviado.completo : undefined,
      span: 2,
      origem: capa.nome_processo ? capa.origens?.nome_processo : (caso.titulo ? 'cadastro' : undefined),
    },
    {
      chave: 'classe',
      rotulo: 'Classe / ação',
      valor: caixaDaClasse(capa.classe || caso.acao),
      span: 1,
      origem: capa.classe ? capa.origens?.classe : (caso.acao ? 'cadastro' : undefined),
    },
    {
      chave: 'orgao_julgador',
      rotulo: 'Órgão julgador',
      valor: capa.orgao_julgador || caso.foro || '',
      span: 3,
      origem: capa.orgao_julgador ? capa.origens?.orgao_julgador : (caso.foro ? 'cadastro' : undefined),
    },
    { chave: 'assuntos', rotulo: 'Assuntos', valor: capa.assuntos?.join('; ') || '', span: 3, origem: capa.origens?.assuntos },
    {
      chave: 'localidade',
      rotulo: 'Município / UF',
      valor: [capa.cidade, capa.uf].filter(Boolean).join(' / '),
      span: 1,
      origem: capa.origens?.cidade ?? capa.origens?.uf,
    },
    { chave: 'grau', rotulo: 'Grau', valor: rotuloGrau(capa.grau), span: 1, origem: capa.origens?.grau },
    { chave: 'nivel_sigilo', rotulo: 'Nível de sigilo', valor: rotuloSigilo(capa.nivel_sigilo), span: 1, origem: capa.origens?.nivel_sigilo },
    {
      chave: 'valor_causa',
      rotulo: 'Valor da causa',
      valor: capa.valor_causa !== null && capa.valor_causa !== undefined ? formatarReais(capa.valor_causa) : '',
      span: 1,
      origem: capa.origens?.valor_causa,
    },
  ] : []

  const consultadoEm = dataHoraLocal(capa?.consultado_em ?? (capa?.tribunal ? capa?.atualizado_em : null))
  const editadoEm = dataHoraLocal(capa?.editado_em)

  return (
    <section className="casos-resumo capa-processo" aria-label={`Capa do processo ${formatarNumeroCNJ(numero)}`} aria-busy={bloqueado}>
      <div className="casos-titulo-linha">
        <Flex align="center" gap="3" wrap="wrap">
          <Heading as="h2" size="4">Capa do processo</Heading>
          {multiplos && <span className="casos-cnj">{formatarNumeroCNJ(numero)}</span>}
        </Flex>
        <Flex align="center" gap="3" wrap="wrap" className="capa-cabecalho-acoes">
          {capa && (
            <Text as="label" size="2">
              <Flex gap="2" align="center">
                <Switch
                  checked={Boolean(capa.monitorando)}
                  disabled={bloqueado}
                  onCheckedChange={() => void alternarMonitoramento()}
                />
                Avisos de publicações
              </Flex>
            </Text>
          )}
          <Button
            variant="soft"
            size="1"
            disabled={bloqueado || !capa || !tribunal || edicaoPendente}
            onClick={() => void atualizarCapa()}
          >
            {operacao === 'atualizar' ? 'Atualizando capa…' : 'Atualizar capa (DataJud + DJEN)'}
          </Button>
        </Flex>
      </div>

      {carregando && <Carregamento tipo="detalhe" descricao="Carregando capa…" />}

      {erroCarga && !carregando && (
        <Flex direction="column" align="start" gap="2" mt="3">
          <Callout.Root color="red" size="1">
            <Callout.Icon><AlertTriangle size={14} /></Callout.Icon>
            <Callout.Text>Falha ao carregar a capa.</Callout.Text>
          </Callout.Root>
          <Button variant="soft" size="1" onClick={() => void consultaCapa.refetch()}>
            Tentar novamente
          </Button>
        </Flex>
      )}

      {capa && !carregando && !erroCarga && (
        <>
          <div className="capa-secao">
            <p className="capa-secao-titulo">Identificação</p>
            <div className="capa-grade">
              {identificacao.map(campo => (
                <dl key={campo.chave} className={campo.span > 1 ? `capa-campo capa-campo--span${campo.span}` : 'capa-campo'}>
                  <dt>
                    <span>{campo.rotulo}</span>
                    {campo.valor && seloOrigem(campo.origem)}
                  </dt>
                  <dd className={campo.valor ? undefined : 'capa-vazio'} title={campo.titulo}>
                    {campo.valor || vazioTexto}
                  </dd>
                </dl>
              ))}
            </div>
          </div>

          <div className="capa-secao">
            <p className="capa-secao-titulo">Partes e advogados</p>
            <div className="capa-grade capa-grade--2">
              <dl className="capa-campo">
                <dt>
                  <span>Polo ativo</span>
                  {partes.some(p => poloDaParte(p) === 'ativo') && seloOrigem(capa.origens?.partes)}
                </dt>
                {renderParticipantes('ativo')}
              </dl>
              <dl className="capa-campo">
                <dt>
                  <span>Polo passivo</span>
                  {partes.some(p => poloDaParte(p) === 'passivo') && seloOrigem(capa.origens?.partes)}
                </dt>
                {renderParticipantes('passivo')}
              </dl>
              {partes.some(p => poloDaParte(p) === 'outro') && (
                <dl className="capa-campo">
                  <dt>
                    <span>Partes sem polo informado</span>
                    {seloOrigem(capa.origens?.partes)}
                  </dt>
                  {renderParticipantes('outro')}
                </dl>
              )}
              <dl className="capa-campo capa-campo--span2">
                <dt>
                  <span>Advogados</span>
                  {advogadosLista.length > 0 && seloOrigem(capa.origens?.advogados)}
                </dt>
                {advogadosLista.length === 0 ? (
                  <dd className="capa-vazio">{vazioTexto}</dd>
                ) : temPoloAdvogado ? (
                  <dd>
                    <Flex direction="column" gap="2">
                      {([
                        ['ativo', 'Polo ativo'],
                        ['passivo', 'Polo passivo'],
                        ['outro', 'Outros'],
                      ] as const).map(([poloChave, tituloPolo]) => {
                        const grupo = advogadosLista.filter(a => (a.polo ?? 'outro') === poloChave)
                        if (!grupo.length) return null
                        return (
                          <div key={poloChave}>
                            <Text as="p" size="1" weight="medium" color="gray" mb="1">{tituloPolo}</Text>
                            <ul className="capa-lista">
                              {grupo.map(item => <li key={`${poloChave}-${item.texto}`}>{item.texto}</li>)}
                            </ul>
                          </div>
                        )
                      })}
                    </Flex>
                  </dd>
                ) : (
                  <dd>
                    <ul className="capa-lista">
                      {advogadosLista.map(item => <li key={item.texto}>{item.texto}</li>)}
                    </ul>
                  </dd>
                )}
              </dl>
            </div>
            {erroClientes && (
              <p className="casos-ajuda">Não foi possível identificar os clientes vinculados. As tags de cliente estão indisponíveis.</p>
            )}
          </div>

          <div className="capa-secao">
            {edicaoPendente && (
              <p className="casos-ajuda" style={{ marginTop: 0 }}>
                Há alterações não salvas em Dados do escritório. Salve antes de atualizar os dados externos.
              </p>
            )}
            {!tribunal && (
              <p className="casos-ajuda" style={{ marginTop: 0 }}>
                Não foi possível determinar o tribunal pelo número CNJ.
              </p>
            )}
            <p className="casos-ajuda" style={{ marginTop: 0 }}>
              {consultadoEm ? `Consultado no DataJud/DJEN em ${consultadoEm}.` : 'Ainda não consultado no DataJud/DJEN.'}
              {editadoEm ? ` Editado pelo escritório em ${editadoEm}.` : ''}
            </p>
            <p className="casos-ajuda">
              Avisos de publicações valem só para o seu usuário; a capa é atualizada diariamente de qualquer forma.
            </p>
          </div>
        </>
      )}
    </section>
  )
}
