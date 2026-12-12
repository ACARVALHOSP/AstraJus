import { useEffect, useState } from 'react'
import { Button, Callout, Checkbox, Flex, Link, Text, TextArea } from '@radix-ui/themes'
import { AlertTriangle } from 'lucide-react'
import { useCliente } from '../../api/ClienteContext'
import { buscarJson, enviarJson } from '../../api/rest'
import { formatarDataSimples, formatarNomeExibicao, formatarNumeroCNJ } from '../../utils/formatadores'
import type { Atividade } from './AtividadesCaso'

type ClienteAviso = { id: string; nome: string; email: string; telefone: string }
type DadosAviso = { clientes: ClienteAviso[]; email_disponivel: boolean; processo?: string | null }

/** Telefone brasileiro para o wa.me: só dígitos, com DDI 55 quando vier só DDD + número. */
export function telefoneWhatsApp(telefone: string): string {
  const d = telefone.replace(/\D/g, '')
  return d.length === 10 || d.length === 11 ? `55${d}` : d
}

export function mensagemPadrao(a: Pick<Atividade, 'tipo' | 'titulo' | 'data' | 'hora'>, meetUrl: string | null, processo?: string | null): string {
  const quando = [a.data ? formatarDataSimples(a.data) : '', a.hora ? `às ${a.hora.slice(0, 5)}` : ''].filter(Boolean).join(' ')
  const linhas = a.tipo === 'reuniao'
    ? [`Olá! Confirmamos nossa reunião "${a.titulo}"${quando ? ` em ${quando}` : ''}.`, meetUrl ? `Link do Google Meet: ${meetUrl}` : '']
    : [`Olá! Informamos que a audiência "${a.titulo}"${processo ? ` do processo ${formatarNumeroCNJ(processo)}` : ''} está marcada${quando ? ` para ${quando}` : ''}.`,
       meetUrl ? `Link da sala virtual: ${meetUrl}` : 'Em breve passaremos as orientações.']
  return [...linhas.filter(Boolean), 'Qualquer dúvida, estamos à disposição.'].join('\n\n')
}

/** Reunião/audiência: link do Meet (reunião) e mensagem ao cliente por WhatsApp (wa.me) e/ou e-mail do escritório. */
export default function AvisoClienteAtividade({ casoId, atividade }: { casoId: string; atividade: Atividade }) {
  const { cliente } = useCliente()
  const [dados, setDados] = useState<DadosAviso | null>(null)
  const [meetUrl, setMeetUrl] = useState(atividade.meet_url ?? null)
  const [mensagem, setMensagem] = useState('')
  const [editou, setEditou] = useState(false)
  const [escolhidos, setEscolhidos] = useState<Set<string>>(new Set())
  const [ocupado, setOcupado] = useState(false)
  const [erro, setErro] = useState('')
  const [ok, setOk] = useState('')
  const base = `/casos/${encodeURIComponent(casoId)}/atividades/${atividade.id}`

  useEffect(() => {
    let ativo = true
    buscarJson<DadosAviso>(cliente, `${base}/aviso`).then(d => {
      if (!ativo) return
      setDados(d); setEscolhidos(new Set(d.email_disponivel ? d.clientes.filter(c => c.email).map(c => c.id) : []))
    }).catch(e => { if (ativo) setErro((e as Error).message) })
    return () => { ativo = false }
  }, [cliente, base])

  // O texto acompanha o Meet e o processo até a pessoa editar.
  useEffect(() => {
    if (!editou) setMensagem(mensagemPadrao(atividade, meetUrl, dados?.processo))
  }, [atividade, meetUrl, dados?.processo, editou])

  async function criarMeet() {
    setOcupado(true); setErro('')
    try {
      const r = await enviarJson<{ meet_url: string }>(cliente, `${base}/meet`, {})
      setMeetUrl(r.meet_url)
    } catch (e) { setErro((e as Error).message) } finally { setOcupado(false) }
  }

  async function enviarEmail() {
    setOcupado(true); setErro(''); setOk('')
    try {
      const r = await enviarJson<{ enviados: string[]; falhas: string[] }>(cliente, `${base}/aviso`, {
        assunto: atividade.titulo, mensagem, clientes: [...escolhidos],
      })
      setOk(`E-mail enviado para ${r.enviados.map(formatarNomeExibicao).join(', ')}.${r.falhas.length ? ` Falhou para ${r.falhas.map(formatarNomeExibicao).join(', ')}.` : ''}`)
    } catch (e) { setErro((e as Error).message) } finally { setOcupado(false) }
  }

  const comEmail = dados?.clientes.filter(c => c.email) ?? []
  const texto = encodeURIComponent(mensagem)
  return (
    <Flex direction="column" gap="3" className="form-campo" aria-label="Avisar cliente">
      <Text size="2" weight="bold">Avisar cliente</Text>
      {atividade.tipo === 'reuniao' && (meetUrl
        ? <Link size="2" href={meetUrl} target="_blank" rel="noopener">Entrar no Google Meet</Link>
        : <div>
            <Button size="2" variant="soft" disabled={ocupado || !atividade.data || !atividade.hora} onClick={() => void criarMeet()}>Criar link do Meet</Button>
            {(!atividade.data || !atividade.hora) && <Text as="p" size="1" color="gray">Salve a reunião com data e hora para criar o link.</Text>}
          </div>)}
      <TextArea aria-label="Mensagem ao cliente" rows={6} resize="vertical" value={mensagem}
        onChange={e => { setEditou(true); setMensagem(e.target.value) }} />
      {dados && (
        <Flex direction="column" gap="2">
          {dados.clientes.length === 0 && (
            <Flex gap="2" align="center" wrap="wrap">
              <Text size="2" color="gray">Sem cliente vinculado: escolha o contato no WhatsApp.</Text>
              <Button size="2" variant="soft" asChild><a href={`https://wa.me/?text=${texto}`} target="_blank" rel="noopener">WhatsApp</a></Button>
            </Flex>
          )}
          {dados.clientes.map(c => (
            <Flex key={c.id} gap="3" align="center" wrap="wrap">
              <Text as="label" size="2">
                <Flex gap="2" align="center">
                  <Checkbox disabled={!c.email || !dados.email_disponivel} checked={escolhidos.has(c.id)} onCheckedChange={v => setEscolhidos(s => {
                    const n = new Set(s); if (v) n.add(c.id); else n.delete(c.id); return n
                  })} />
                  {formatarNomeExibicao(c.nome)} {c.email ? `· ${c.email}` : '· sem e-mail'}
                </Flex>
              </Text>
              {c.telefone
                ? <Button size="2" variant="soft" asChild><a href={`https://wa.me/${telefoneWhatsApp(c.telefone)}?text=${texto}`} target="_blank" rel="noopener">WhatsApp</a></Button>
                : <Text size="1" color="gray">sem telefone</Text>}
            </Flex>
          ))}
          {comEmail.length > 0 && (dados.email_disponivel
            ? <div><Button size="2" disabled={ocupado || escolhidos.size === 0 || !mensagem.trim()} onClick={() => void enviarEmail()}>Enviar e-mail</Button></div>
            : <Text size="1" color="gray">E-mail do escritório não configurado (Integrações › Brevo ou SMTP).</Text>)}
        </Flex>
      )}
      {ok && <Text size="2" color="green" role="status">{ok}</Text>}
      {erro && (
        <Callout.Root color="red" size="1">
          <Callout.Icon><AlertTriangle size={14} /></Callout.Icon>
          <Callout.Text>{erro}</Callout.Text>
        </Callout.Root>
      )}
    </Flex>
  )
}
