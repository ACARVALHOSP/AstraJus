import PastaDrive from '../../PastaDrive'
import { useAvisos } from '../../Avisos'
import { useAlteracoesPendentes } from '../../AlteracoesPendentes'
import Carregamento from '../../Carregamento'
import { useQueries, useQueryClient } from '@tanstack/react-query'
import { useEffect, useState } from 'react'
import { AlertDialog, Button, Callout, Flex, Heading, Select, Text, TextField } from '@radix-ui/themes'
import { AlertTriangle } from 'lucide-react'
import { useCliente } from '../../api/ClienteContext'
import { ErroMCP } from '../../api/mcpClient'
import { useNomePessoa, useResponsaveis } from '../../api/consultas'
import { buscarJson, enviarJson } from '../../api/rest'
import { formatarNomeExibicao, formatarNumeroCNJ, formatarReais } from '../../utils/formatadores'
import type { Caso } from './ListaCasos'
import CapaProcesso from './CapaProcesso'
import type { PoloCliente } from '../../utils/polos'
import AvisoProcessoParadoOpcao from './AvisoProcessoParado.tsx'
import {
  CAMPOS_MANUAIS,
  chaveCapa,
  opcoesCapa,
  urlCapa,
  type CampoManual,
  type Capa,
  type EdicaoCapa,
} from './capaApi'
import {
  caixaDaClasse,
  dataCapa,
  FASES,
  lerValor,
  mascaraValor,
  ROTULO_ORIGEM,
  STATUS_PROCESSO,
  sugerirFase,
  textoValor,
} from './dadosCapa'

const SEM_RESPONSAVEIS: string[] = []

function baseCapa(capa?: Capa | null): EdicaoCapa {
  return {
    area_direito: String(capa?.area_direito ?? ''),
    magistrado: String(capa?.magistrado ?? ''),
    valor_causa: textoValor(capa?.valor_causa),
    fase: String(capa?.fase ?? ''),
    status_processo: String(capa?.status_processo ?? ''),
  }
}

export default function CadastroCaso({
  casoId,
  polos,
  onCarregado,
  onSalvo,
  onExcluido,
  onMovimentacoes,
}: {
  casoId: string
  polos?: PoloCliente[]
  onCarregado: (caso: Caso) => void
  onSalvo: (caso: Caso) => void
  onExcluido: () => void
  onMovimentacoes: () => void
}) {
  const { cliente } = useCliente()
  const nomePessoa = useNomePessoa()
  const { avisar } = useAvisos()
  const queryClient = useQueryClient()
  const [caso, setCaso] = useState<Caso | null>(null)
  const [carregando, setCarregando] = useState(true)
  const [erroCarregar, setErroCarregar] = useState<string | null>(null)
  const { data: responsaveis = SEM_RESPONSAVEIS } = useResponsaveis()

  const [responsavel, setResponsavel] = useState('')
  const [pasta, setPasta] = useState('')
  const [acesso, setAcesso] = useState('equipe')
  const [edicoes, setEdicoes] = useState<Record<string, EdicaoCapa>>({})

  const [salvando, setSalvando] = useState(false)
  const [paraExcluir, setParaExcluir] = useState(false)
  const [excluindo, setExcluindo] = useState(false)

  useEffect(() => {
    let atual = true
    setCarregando(true)
    setErroCarregar(null)
    setEdicoes({})
    buscarJson<Caso>(cliente, `/casos/${casoId}`)
      .then((dados) => {
        if (!atual) return
        setCaso(dados)
        setResponsavel(dados.responsavel ?? '')
        setPasta(dados.pasta ?? '')
        setAcesso(dados.acesso ?? 'equipe')
        onCarregado(dados)
      })
      .catch((e) => { if (atual) setErroCarregar(e instanceof ErroMCP ? e.message : 'Falha ao carregar processo.') })
      .finally(() => { if (atual) setCarregando(false) })
    return () => { atual = false }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [cliente, casoId])

  const numeros = caso?.processos ?? []
  const consultasCapas = useQueries({
    queries: numeros.map(numero => opcoesCapa(cliente, casoId, numero)),
  })

  function alterarCampoCapa(numero: string, capa: Capa, campo: CampoManual, valor: string) {
    setEdicoes(anterior => {
      const atual = anterior[numero] ?? baseCapa(capa)
      return { ...anterior, [numero]: { ...atual, [campo]: valor } }
    })
  }

  function pendenteCapa(numero: string): boolean {
    const idx = numeros.indexOf(numero)
    const capa = idx >= 0 ? consultasCapas[idx]?.data : undefined
    const ed = edicoes[numero]
    if (!capa || !ed) return false
    const base = baseCapa(capa)
    return CAMPOS_MANUAIS.some(([chave]) => ed[chave] !== base[chave])
  }

  function valorInvalido(numero: string): boolean {
    const ed = edicoes[numero]
    if (!ed) return false
    return lerValor(ed.valor_causa) === undefined
  }

  const pendenteCaso = Boolean(caso) && (
    responsavel !== (caso?.responsavel ?? '') ||
    pasta !== (caso?.pasta ?? '') ||
    acesso !== (caso?.acesso ?? 'equipe')
  )
  const pendente = pendenteCaso || numeros.some(pendenteCapa)
  const algumValorInvalido = numeros.some(valorInvalido)
  useAlteracoesPendentes(pendente)

  async function salvar() {
    if (!pendente || algumValorInvalido || salvando) return
    setSalvando(true)
    const erros: string[] = []
    let salvouAlgo = false
    try {
      if (pendenteCaso) {
        try {
          const atualizado = await enviarJson<Caso>(
            cliente,
            `/casos/${casoId}`,
            { responsavel: responsavel.trim(), pasta: pasta.trim(), acesso },
            'PATCH',
          )
          setCaso(atualizado)
          onSalvo(atualizado)
          salvouAlgo = true
        } catch (e) {
          erros.push(e instanceof ErroMCP ? e.message : 'Não foi possível salvar os dados do processo.')
        }
      }

      for (let idx = 0; idx < numeros.length; idx++) {
        const numero = numeros[idx]
        if (!pendenteCapa(numero)) continue
        const capa = consultasCapas[idx]?.data
        const ed = edicoes[numero]
        if (!capa || !ed) continue
        const base = baseCapa(capa)
        const corpo: Record<string, string | number | null> = {}
        for (const [chave] of CAMPOS_MANUAIS) {
          if (ed[chave] === base[chave]) continue
          corpo[chave] = chave === 'valor_causa'
            ? (lerValor(ed[chave]) ?? null)
            : (ed[chave].trim() || null)
        }
        try {
          const salva = await enviarJson<Capa>(cliente, urlCapa(casoId, numero), corpo, 'PATCH')
          queryClient.setQueryData<Capa>(chaveCapa(cliente?.token, casoId, numero), anterior => ({
            ...(anterior ?? capa),
            ...salva,
          }))
          setEdicoes(anterior => {
            const copia = { ...anterior }
            delete copia[numero]
            return copia
          })
          salvouAlgo = true
        } catch (e) {
          erros.push(e instanceof ErroMCP ? e.message : `Falha ao salvar capa de ${formatarNumeroCNJ(numero)}.`)
        }
      }

      if (erros.length) {
        avisar({ tipo: 'erro', texto: erros.join(' ') })
      } else if (salvouAlgo) {
        avisar({ texto: 'Alterações do processo salvas.' })
      }
    } finally {
      setSalvando(false)
    }
  }

  async function confirmarExclusao() {
    setExcluindo(true)
    try {
      await enviarJson(cliente, `/casos/${casoId}`, {}, 'DELETE')
      onExcluido()
    } catch (e) {
      avisar({ tipo: 'erro', texto: e instanceof ErroMCP ? e.message : 'Não foi possível excluir. Tente de novo.' })
      setParaExcluir(false)
    } finally {
      setExcluindo(false)
    }
  }

  if (carregando) return <Carregamento tipo="detalhe" />
  if (erroCarregar) return (
    <Callout.Root color="red" size="1">
      <Callout.Icon><AlertTriangle size={14} /></Callout.Icon>
      <Callout.Text>Erro ao carregar processo: {erroCarregar}</Callout.Text>
    </Callout.Root>
  )

  const opcoesResponsavel = [...new Set([...responsaveis, caso?.responsavel].filter((v): v is string => Boolean(v)))]

  return (
    <Flex direction="column" gap="6">
      {numeros.length ? (
        numeros.map(numero => (
          <CapaProcesso
            key={`${casoId}-${numero}`}
            caso={caso!}
            numero={numero}
            multiplos={numeros.length > 1}
            polos={polos}
            edicaoPendente={pendenteCapa(numero)}
            onAtualizado={atualizado => { setCaso(atualizado); onSalvo(atualizado) }}
          />
        ))
      ) : (
        <>
          <section className="casos-resumo" aria-label="Dados do processo">
            <Heading as="h2" size="4">Identificação do processo</Heading>
            <div className="casos-formulario-grade">
              <dl><dt>Número CNJ</dt><dd>Ainda não informado</dd></dl>
              <dl><dt>Classe / ação</dt><dd>{caixaDaClasse(caso?.acao) || 'Não informada'}</dd></dl>
              <dl style={{ gridColumn: '1 / -1' }}><dt>Foro</dt><dd>{caso?.foro || 'Não informado'}</dd></dl>
            </div>
          </section>
          <Callout.Root color="blue" size="1">
            <Callout.Icon><AlertTriangle size={14} /></Callout.Icon>
            <Callout.Text>Este processo ainda não tem número CNJ para consultar a capa.</Callout.Text>
          </Callout.Root>
        </>
      )}

      <section className="casos-resumo" aria-label="Movimentação">
        <div className="casos-titulo-linha">
          <Heading as="h2" size="4">Movimentação</Heading>
          <Button variant="ghost" size="1" type="button" onClick={onMovimentacoes}>
            Ver movimentações
          </Button>
        </div>
        <dl className="capa-campo" style={{ marginTop: '0.75rem' }}>
          <dt>Última movimentação</dt>
          <dd className={caso?.ultima_movimentacao_data ? undefined : 'capa-vazio'}>
            {caso?.ultima_movimentacao_data
              ? `${dataCapa(caso.ultima_movimentacao_data)} · ${caso.ultima_movimentacao_descricao || 'Sem descrição'}`
              : 'Nenhuma movimentação registrada.'}
          </dd>
        </dl>
      </section>

      <form onSubmit={e => { e.preventDefault(); void salvar() }}>
        <Flex direction="column" gap="4">
          <Heading as="h2" size="4">Dados do escritório</Heading>
          <div className="casos-formulario-grade">
            <div className="form-campo">
              <label className="form-campo-label" htmlFor="editar-caso-responsavel">Responsável</label>
              <Select.Root value={responsavel || '__none__'} onValueChange={(v) => setResponsavel(v === '__none__' ? '' : v)}>
                <Select.Trigger id="editar-caso-responsavel" style={{ width: '100%' }} />
                <Select.Content>
                  <Select.Item value="__none__">Selecione um responsável</Select.Item>
                  {opcoesResponsavel.map((nome) => (
                    <Select.Item key={nome} value={nome}>{nomePessoa(nome)}</Select.Item>
                  ))}
                </Select.Content>
              </Select.Root>
              {caso?.responsavel_regra && responsavel === (caso.responsavel ?? '') && (
                <Text as="p" size="1" color="gray">Definido pela regra: {caso.responsavel_regra.motivo}.</Text>
              )}
            </div>
            <div className="form-campo">
              <label className="form-campo-label" htmlFor="editar-caso-pasta">Pasta</label>
              <TextField.Root id="editar-caso-pasta" autoComplete="off" value={pasta} onChange={(e) => setPasta(e.target.value)} />
            </div>
            {caso && <PastaDrive tipo="casos" id={caso.id} pastaId={caso.drive_pasta_id} onCriada={(pastaId) => setCaso({ ...caso, drive_pasta_id: pastaId })} />}
            <div className="form-campo">
              <label className="form-campo-label" htmlFor="editar-caso-acesso">Acesso</label>
              <Select.Root value={acesso} onValueChange={setAcesso}>
                <Select.Trigger id="editar-caso-acesso" style={{ width: '100%' }} />
                <Select.Content>
                  <Select.Item value="equipe">Equipe</Select.Item>
                  <Select.Item value="publico">Público</Select.Item>
                  <Select.Item value="privado">Privado</Select.Item>
                </Select.Content>
              </Select.Root>
              <Text size="1" color="gray">Classificação interna; não altera as permissões do sistema.</Text>
            </div>
            {caso && <AvisoProcessoParadoOpcao casoId={caso.id} />}
          </div>

          {numeros.map((numero, idx) => {
            const capa = consultasCapas[idx]?.data
            if (!capa) return null
            const atual = edicoes[numero] ?? baseCapa(capa)
            const invalido = valorInvalido(numero)
            return (
              <fieldset key={numero} className="capa-escritorio">
                <legend>
                  {numeros.length > 1 ? `Dados do processo · ${formatarNumeroCNJ(numero)}` : 'Dados do processo'}
                </legend>
                <div className="capa-grade">
                  {CAMPOS_MANUAIS.map(([chave, rotulo]) => {
                    const idCampo = `capa-${numero}-${chave}`
                    const vf = capa.valores_fonte?.[chave]
                    const vfValor = vf
                      ? (chave === 'valor_causa' && typeof vf.valor === 'number'
                        ? formatarReais(vf.valor)
                        : String(vf.valor ?? ''))
                      : ''

                    let controle
                    if (chave === 'fase' || chave === 'status_processo') {
                      const opcoes = chave === 'fase' ? FASES : STATUS_PROCESSO
                      const valorAtual = atual[chave]
                      const valorLegado = valorAtual && !(opcoes as readonly string[]).includes(valorAtual) ? valorAtual : null
                      controle = (
                        <Select.Root
                          value={valorAtual || '__none__'}
                          disabled={salvando}
                          onValueChange={v => alterarCampoCapa(numero, capa, chave, v === '__none__' ? '' : v)}
                        >
                          <Select.Trigger id={idCampo} style={{ width: '100%' }} />
                          <Select.Content>
                            <Select.Item value="__none__">Não definido</Select.Item>
                            {opcoes.map(op => <Select.Item key={op} value={op}>{op}</Select.Item>)}
                            {valorLegado && <Select.Item value={valorLegado}>{valorLegado} (valor antigo)</Select.Item>}
                          </Select.Content>
                        </Select.Root>
                      )
                    } else if (chave === 'valor_causa') {
                      controle = (
                        <TextField.Root
                          id={idCampo}
                          type="text"
                          inputMode="decimal"
                          value={atual.valor_causa}
                          disabled={salvando}
                          onChange={e => alterarCampoCapa(numero, capa, chave, mascaraValor(e.target.value))}
                        >
                          <TextField.Slot>R$</TextField.Slot>
                        </TextField.Root>
                      )
                    } else {
                      controle = (
                        <TextField.Root
                          id={idCampo}
                          type="text"
                          value={atual[chave]}
                          disabled={salvando}
                          onChange={e => alterarCampoCapa(numero, capa, chave, e.target.value)}
                        />
                      )
                    }

                    return (
                      <div key={chave} className="form-campo">
                        <label className="form-campo-label" htmlFor={idCampo}>{rotulo}</label>
                        {controle}
                        {chave === 'fase' && !atual.fase && (() => {
                          const sugestao = sugerirFase(capa)
                          return sugestao && (
                            <Flex align="center" gap="2" wrap="wrap" mt="1">
                              <Text size="1" color="gray">Sugestão: {sugestao.fase} ({sugestao.motivo}).</Text>
                              <Button type="button" variant="ghost" size="1" disabled={salvando} onClick={() => alterarCampoCapa(numero, capa, 'fase', sugestao.fase)}>Usar</Button>
                            </Flex>
                          )
                        })()}
                        {chave === 'valor_causa' && invalido && (
                          <Text size="1" color="red">Valor inválido.</Text>
                        )}
                        {vf && vfValor && (
                          <Flex align="center" gap="2" wrap="wrap" mt="1">
                            <Text size="1" color="gray">
                              {ROTULO_ORIGEM[vf.origem ?? ''] ?? 'Fonte oficial'} informa: {vfValor}
                              {atual[chave] === '' ? ' (será restaurado ao salvar)' : ''}
                            </Text>
                            {atual[chave] !== '' && (
                              <Button
                                type="button"
                                variant="ghost"
                                size="1"
                                disabled={salvando}
                                onClick={() => alterarCampoCapa(numero, capa, chave, '')}
                              >
                                Usar este valor
                              </Button>
                            )}
                          </Flex>
                        )}
                      </div>
                    )
                  })}
                </div>
              </fieldset>
            )
          })}

          <div className="casos-acoes-cadastro">
            <Button size="2" type="submit" loading={salvando} disabled={!pendente || algumValorInvalido || salvando}>
              Salvar alterações
            </Button>
            <Button variant="ghost" color="red" size="2" type="button" onClick={() => setParaExcluir(true)}>
              Excluir processo
            </Button>
          </div>
        </Flex>
      </form>

      <AlertDialog.Root open={paraExcluir} onOpenChange={(open) => !open && setParaExcluir(false)}>
        <AlertDialog.Content maxWidth="400px">
          <AlertDialog.Title>Excluir processo</AlertDialog.Title>
          <AlertDialog.Description>
            Excluir o processo "{formatarNomeExibicao(caso?.titulo) || '(sem título)'}"? Essa ação não pode ser desfeita.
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
    </Flex>
  )
}
