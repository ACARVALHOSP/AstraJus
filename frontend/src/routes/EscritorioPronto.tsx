import { useRef, useState } from 'react'
import { AlertTriangle, CheckCircle2, Rocket } from 'lucide-react'
import { Badge, Button, Callout, Card, Flex, Heading, Progress, Select, Table, Text, TextField } from '@radix-ui/themes'
import CabecalhoPagina from '../CabecalhoPagina'
import { useCliente } from '../api/ClienteContext'
import { useNavegacao } from '../api/NavegacaoContext'
import { buscarJson, enviarJson } from '../api/rest'
import { UFS } from '../api/ufs'
import { CriarProcessosLote } from './publicacoes-oab/PainelPublicacoes'
import { nomePublicacao, type PublicacaoOab } from './publicacoes-oab/dados'
import { janelasMensais, processosDaOab, type ProcessoDaOab } from './montagemOab'
import { formatarNumeroCNJ } from '../utils/formatadores'

// Monta a carteira a partir da OAB: cria o monitoramento (que também faz o cliente "Pendente" virar a parte
// representada), captura o DJEN mês a mês no período escolhido e cria os processos que ainda não existem.
// Só junta rotas que já existem; nada aqui fala com fonte externa fora do servidor.

type Etapa = 'formulario' | 'capturando' | 'revisao' | 'concluido'
type Processo = ProcessoDaOab<PublicacaoOab>
type Captura = { encontradas: number; novas: number; falhas: string[] }

const PERIODOS = [{ meses: 3, rotulo: 'Últimos 3 meses' }, { meses: 6, rotulo: 'Últimos 6 meses' }, { meses: 12, rotulo: 'Últimos 12 meses' }]
const dataBr = (iso: string) => iso.split('-').reverse().join('/')

export default function EscritorioPronto() {
  const { cliente } = useCliente()
  const { irPara } = useNavegacao()
  const [etapa, setEtapa] = useState<Etapa>('formulario')
  const [numeroOab, setNumeroOab] = useState('')
  const [uf, setUf] = useState('SP')
  const [nome, setNome] = useState('')
  const [meses, setMeses] = useState(6)
  const [progresso, setProgresso] = useState({ feito: 0, total: 0, texto: '' })
  const [captura, setCaptura] = useState<Captura>({ encontradas: 0, novas: 0, falhas: [] })
  const [avisoMonitoramento, setAvisoMonitoramento] = useState('')
  const [processos, setProcessos] = useState<Processo[]>([])
  const [erro, setErro] = useState('')
  const [criando, setCriando] = useState(false)
  const [resultado, setResultado] = useState('')
  const trava = useRef(false)

  async function montar() {
    const oab = numeroOab.replace(/\D/g, '')
    if (!cliente || trava.current) return
    if (!oab) { setErro('Informe o número da sua OAB.'); return }
    trava.current = true
    setErro(''); setAvisoMonitoramento(''); setEtapa('capturando')
    const referencia = nome.trim() || `OAB ${oab}/${uf}`
    const janelas = janelasMensais(meses)
    setProgresso({ feito: 0, total: janelas.length + 2, texto: 'Ativando o monitoramento diário da sua OAB…' })
    try {
      // O monitoramento faz a captura diária daqui em diante e identifica a parte que você representa.
      const r = await cliente.chamarFerramenta('monitorar_publicacoes', { numero_oab: oab, uf_oab: uf, nome: referencia }) as { erro?: boolean; mensagem?: string }
      if (r?.erro) setAvisoMonitoramento(`O monitoramento diário não foi criado: ${r.mensagem ?? 'erro desconhecido'}. A carteira será montada mesmo assim.`)
    } catch (e) {
      setAvisoMonitoramento(`O monitoramento diário não foi criado: ${(e as Error).message}. A carteira será montada mesmo assim.`)
    }
    const total: Captura = { encontradas: 0, novas: 0, falhas: [] }
    for (const [i, janela] of janelas.entries()) {
      setProgresso({ feito: i + 1, total: janelas.length + 2, texto: `Buscando publicações de ${dataBr(janela.inicio)} a ${dataBr(janela.fim)}…` })
      try {
        const c = await enviarJson<{ encontradas?: number; novas?: number }>(cliente, '/publicacoes-oab/capturar-manual', {
          numero_oab: oab, uf_oab: uf, nome: referencia, data_inicio: janela.inicio, data_fim: janela.fim,
        })
        total.encontradas += c.encontradas ?? 0
        total.novas += c.novas ?? 0
      } catch (e) {
        total.falhas.push(`${janela.inicio} a ${janela.fim}: ${(e as Error).message}`)
      }
    }
    setCaptura(total)
    setProgresso({ feito: janelas.length + 1, total: janelas.length + 2, texto: 'Separando os processos que ainda não estão cadastrados…' })
    try {
      const todas: PublicacaoOab[] = []
      for (let pagina = 1; ; pagina++) {
        const q = new URLSearchParams({ pagina: String(pagina), tamanho: '300', ordem: 'divulgado_desc', desde: janelas[0].inicio })
        const r = await buscarJson<{ publicacoes: PublicacaoOab[]; total: number }>(cliente, `/publicacoes-oab?${q}`)
        todas.push(...r.publicacoes)
        if (!r.publicacoes.length || todas.length >= r.total) break
      }
      setProcessos(processosDaOab(todas, oab, uf))
      setEtapa('revisao')
    } catch (e) {
      setErro((e as Error).message)
      setEtapa('formulario')
    } finally {
      trava.current = false
    }
  }

  const totalPublicacoes = processos.reduce((t, p) => t + p.publicacoes.length, 0)

  return (
    <Flex direction="column" gap="4">
      <CabecalhoPagina
        titulo="Montar escritório pela OAB"
        descricao="Informe sua OAB e o AstraJus busca suas publicações no Diário de Justiça Eletrônico Nacional (DJEN), ativa o monitoramento diário e cria os processos que ainda não estão cadastrados. Só a sua própria OAB."
      />

      {erro && <Callout.Root color="red" role="alert"><Callout.Icon><AlertTriangle size={16} aria-hidden="true" /></Callout.Icon><Callout.Text>{erro}</Callout.Text></Callout.Root>}
      {avisoMonitoramento && <Callout.Root color="amber"><Callout.Icon><AlertTriangle size={16} aria-hidden="true" /></Callout.Icon><Callout.Text>{avisoMonitoramento}</Callout.Text></Callout.Root>}

      {etapa === 'formulario' && (
        <Card>
          <form onSubmit={e => { e.preventDefault(); void montar() }}>
            <Flex direction="column" gap="3" maxWidth="520px">
              <Flex gap="3" wrap="wrap">
                <Flex direction="column" gap="1" flexGrow="1">
                  <Text as="label" size="2" weight="medium" htmlFor="ep-oab">Número da OAB</Text>
                  <TextField.Root id="ep-oab" inputMode="numeric" required value={numeroOab} onChange={e => setNumeroOab(e.target.value)} placeholder="Ex.: 123456" />
                </Flex>
                <Flex direction="column" gap="1">
                  <Text as="label" size="2" weight="medium" id="ep-uf-rotulo">UF</Text>
                  <Select.Root value={uf} onValueChange={setUf}>
                    <Select.Trigger aria-labelledby="ep-uf-rotulo" />
                    <Select.Content>{UFS.map(u => <Select.Item key={u} value={u}>{u}</Select.Item>)}</Select.Content>
                  </Select.Root>
                </Flex>
              </Flex>
              <Flex direction="column" gap="1">
                <Text as="label" size="2" weight="medium" htmlFor="ep-nome">Seu nome (opcional)</Text>
                <TextField.Root id="ep-nome" value={nome} onChange={e => setNome(e.target.value)} placeholder="Como aparece nas publicações" />
              </Flex>
              <Flex direction="column" gap="1">
                <Text as="label" size="2" weight="medium" id="ep-periodo-rotulo">Período</Text>
                <Select.Root value={String(meses)} onValueChange={v => setMeses(Number(v))}>
                  <Select.Trigger aria-labelledby="ep-periodo-rotulo" />
                  <Select.Content>{PERIODOS.map(p => <Select.Item key={p.meses} value={String(p.meses)}>{p.rotulo}</Select.Item>)}</Select.Content>
                </Select.Root>
                <Text size="1" color="gray">Quanto maior o período, mais processos antigos entram e mais demora (cerca de 1 mês por vez).</Text>
              </Flex>
              <Flex justify="end">
                <Button size="2" type="submit" disabled={!cliente}><Rocket size={16} aria-hidden="true" />Montar meu escritório</Button>
              </Flex>
            </Flex>
          </form>
        </Card>
      )}

      {etapa === 'capturando' && (
        <Card>
          <Flex direction="column" gap="3" role="status" aria-live="polite">
            <Heading size="4">Montando sua carteira</Heading>
            <Progress value={progresso.total ? Math.round((progresso.feito / progresso.total) * 100) : 0} />
            <Text size="2" color="gray">{progresso.texto}</Text>
          </Flex>
        </Card>
      )}

      {etapa === 'revisao' && (
        <Card>
          <Flex direction="column" gap="3">
            <Heading size="4">Encontramos {processos.length} processo(s) para cadastrar</Heading>
            <Text size="2">
              {captura.encontradas} publicação(ões) consultadas no período ({captura.novas} novas no AstraJus).{' '}
              {processos.length
                ? `${totalPublicacoes} delas são de processos em que sua OAB aparece e que ainda não estão cadastrados.`
                : 'Todos os processos da sua OAB no período já estão cadastrados.'}
            </Text>
            {captura.falhas.length > 0 && (
              <Callout.Root color="amber">
                <Callout.Icon><AlertTriangle size={16} aria-hidden="true" /></Callout.Icon>
                <Callout.Text>
                  {captura.falhas.length} mês(es) não foram buscados (o DJEN não respondeu). Rode de novo mais tarde para completar: o que já foi capturado não se repete.
                </Callout.Text>
              </Callout.Root>
            )}
            {processos.length > 0 && (
              <>
                <Table.Root variant="surface" size="1">
                  <Table.Header>
                    <Table.Row>
                      <Table.ColumnHeaderCell>Processo</Table.ColumnHeaderCell>
                      <Table.ColumnHeaderCell>Partes</Table.ColumnHeaderCell>
                      <Table.ColumnHeaderCell>Tribunal</Table.ColumnHeaderCell>
                      <Table.ColumnHeaderCell justify="end">Publicações</Table.ColumnHeaderCell>
                    </Table.Row>
                  </Table.Header>
                  <Table.Body>
                    {processos.slice(0, 50).map(p => (
                      <Table.Row key={p.numero}>
                        <Table.Cell><Text size="1" style={{ whiteSpace: 'nowrap' }}>{formatarNumeroCNJ(p.numero)}</Text></Table.Cell>
                        <Table.Cell><Text size="1">{nomePublicacao(p.publicacoes[0])}</Text></Table.Cell>
                        <Table.Cell><Badge color="gray">{p.tribunal || '—'}</Badge></Table.Cell>
                        <Table.Cell justify="end">{p.publicacoes.length}</Table.Cell>
                      </Table.Row>
                    ))}
                  </Table.Body>
                </Table.Root>
                {processos.length > 50 && <Text size="1" color="gray">Mostrando 50 de {processos.length}. Todos serão criados.</Text>}
                <Text size="1" color="gray">
                  O cliente de cada processo será a parte que você representa quando a publicação permitir identificá-la; nos demais, fica "Pendente" para você escolher o polo no processo. Nenhum contato é feito com as partes.
                </Text>
              </>
            )}
            <Flex gap="2" justify="end" wrap="wrap">
              <Button size="2" variant="soft" color="gray" onClick={() => setEtapa('formulario')}>Voltar</Button>
              {processos.length > 0
                ? <Button size="2" onClick={() => setCriando(true)}>Criar {processos.length} processo(s)</Button>
                : <Button size="2" onClick={() => irPara('casos')}>Ver processos</Button>}
            </Flex>
          </Flex>
        </Card>
      )}

      {etapa === 'concluido' && (
        <Card>
          <Flex direction="column" gap="3">
            <Flex gap="2" align="center"><CheckCircle2 size={20} color="var(--green-9)" aria-hidden="true" /><Heading size="4">Escritório montado</Heading></Flex>
            <Text size="2">{resultado}</Text>
            <Text size="2" color="gray">Próximo passo: trate as publicações recebidas e confira o cliente dos processos marcados como "Pendente".</Text>
            <Flex gap="2" wrap="wrap">
              <Button size="2" onClick={() => irPara('publicacoes-oab', { status: 'nao_tratada' })}>Tratar publicações</Button>
              <Button size="2" variant="soft" onClick={() => irPara('casos')}>Ver processos</Button>
            </Flex>
          </Flex>
        </Card>
      )}

      {criando && (
        <CriarProcessosLote
          publicacoes={processos.flatMap(p => p.publicacoes)}
          onClose={() => setCriando(false)}
          onConcluido={m => { setCriando(false); setResultado(m); setEtapa('concluido') }}
        />
      )}
    </Flex>
  )
}
