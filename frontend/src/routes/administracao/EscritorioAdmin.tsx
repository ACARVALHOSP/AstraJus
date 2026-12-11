import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { ImagePlus, Search, Trash2 } from 'lucide-react'
import { AlertDialog, Button, Callout, Flex, Heading, RadioGroup, Select, Text, TextField } from '@radix-ui/themes'
import { useAlteracoesPendentes } from '../../AlteracoesPendentes'
import { useAvisos } from '../../Avisos'
import Carregamento from '../../Carregamento'
import { useCliente } from '../../api/ClienteContext'
import { ErroMCP } from '../../api/mcpClient'
import { buscarJson, enviarJson, requisitar } from '../../api/rest'
import { usePerfil } from '../../api/PerfilContext'
import { UFS } from '../../api/ufs'
import { ACCENTS, ehHexMarca, textoSobre, visivelNosFundos } from '../../aparencia'
import { prepararLogo } from '../../utils/logo'
import { erroCpfCnpj, erroEmail, erroTelefone, mascaraCep, mascaraCpfCnpj, mascaraTelefone } from '../../utils/mascaras'
import {
  camposAlterados, corpoDoForm, formDoPerfil, iniciais, ultimaAlteracao,
  type FormEscritorio, type PerfilEscritorio,
} from './escritorio'

type Usuario = { login: string; nome_completo: string; status: string }
type DadosCnpj = {
  razao_social: string; nome_fantasia: string; telefones: string[]; email: string
  endereco: { cep: string; rua: string; numero: string; complemento: string; bairro: string; cidade: string; estado: string }
}
const NENHUM = '__nenhum'
const SEM_COR = '__sem-cor'
const MARCA = '__marca'
const HEX_INICIAL = '#2563eb'
const URL_PERFIL = '/admin/escritorio/api'
const URL_LOGO = '/admin/escritorio/logo'
const mensagemDe = (e: unknown, padrao: string) => e instanceof Error ? e.message : padrao

/** Dados do escritório: identificação, advogado responsável, endereço e logo. Só administradores chegam aqui. */
export default function EscritorioAdmin({ token, usuarios }: { token: string; usuarios: Usuario[] }) {
  const { cliente } = useCliente()
  const { avisar } = useAvisos()
  const { atualizarPerfil } = usePerfil()
  const [hexTexto, setHexTexto] = useState(HEX_INICIAL)
  const [perfil, setPerfil] = useState<PerfilEscritorio | null>(null)
  const [form, setForm] = useState<FormEscritorio | null>(null)
  const [carregando, setCarregando] = useState(true)
  const [falha, setFalha] = useState('')
  const [erro, setErro] = useState('')
  const [ocupado, setOcupado] = useState(false)
  const [buscandoCep, setBuscandoCep] = useState(false)
  const [buscandoCnpj, setBuscandoCnpj] = useState(false)
  const [logoUrl, setLogoUrl] = useState('')
  const [confirmarRemocao, setConfirmarRemocao] = useState(false)
  const entradaArquivo = useRef<HTMLInputElement>(null)
  const credencial = useMemo(() => ({ token }), [token])
  const nomeDe = (login: string) => usuarios.find(u => u.login === login)?.nome_completo ?? login

  const original = useMemo(() => perfil ? formDoPerfil(perfil) : null, [perfil])
  const alterados = form && original ? camposAlterados(form, original) : []
  const sujo = alterados.length > 0
  useAlteracoesPendentes(sujo)

  const carregarLogo = useCallback(async (existe: boolean) => {
    setLogoUrl(anterior => { if (anterior) URL.revokeObjectURL(anterior); return '' })
    if (!existe) return
    try {
      const resposta = await requisitar(credencial, URL_LOGO, { cache: 'no-store' })
      setLogoUrl(URL.createObjectURL(await resposta.blob()))
    } catch { /* sem a imagem, o cartão mostra as iniciais */ }
  }, [credencial])

  const aplicar = useCallback((novo: PerfilEscritorio, manterForm = false) => {
    setPerfil(novo)
    if (!manterForm) setForm(formDoPerfil(novo))
  }, [])

  const carregar = useCallback(async () => {
    setCarregando(true); setFalha('')
    try {
      const { escritorio } = await buscarJson<{ escritorio: PerfilEscritorio }>(credencial, URL_PERFIL, undefined, { cache: 'no-store' })
      aplicar(escritorio)
      await carregarLogo(escritorio.tem_logo)
    } catch (e) { setFalha(mensagemDe(e, 'Não foi possível carregar os dados do escritório.')) }
    finally { setCarregando(false) }
  }, [credencial, aplicar, carregarLogo])

  useEffect(() => { void carregar() }, [carregar])
  // O campo de hex acompanha o formulário quando ele muda por fora (carregar, descartar); digitar pela metade não o altera.
  const corForm = form?.cor_principal ?? ''
  useEffect(() => { if (ehHexMarca(corForm)) setHexTexto(atual => atual.toLowerCase() === corForm ? atual : corForm) }, [corForm])
  useEffect(() => () => { setLogoUrl(u => { if (u) URL.revokeObjectURL(u); return '' }) }, [])

  const mudar = <K extends keyof FormEscritorio>(campo: K, valor: FormEscritorio[K]) => { setForm(f => f && { ...f, [campo]: valor }); setErro('') }

  // Erros de preenchimento, mostrados embaixo de cada campo depois que a pessoa digita.
  const erros = useMemo<Partial<Record<keyof FormEscritorio, string>>>(() => {
    if (!form) return {}
    return {
      nome: form.nome.trim() ? '' : 'Informe o nome do escritório.',
      documento: erroCpfCnpj(form.documento), telefone: erroTelefone(form.telefone), email: erroEmail(form.email),
      cep: form.cep && form.cep.replace(/\D/g, '').length !== 8 ? 'O CEP tem 8 números.' : '',
    }
  }, [form])
  const emMarca = ehHexMarca(form?.cor_principal)
  const erroHex = emMarca && !ehHexMarca(hexTexto) ? 'Use o formato #rrggbb, por exemplo #1d4ed8.' : ''
  const temErro = Object.values(erros).some(Boolean) || Boolean(erroHex)

  async function salvar() {
    if (!form || temErro) return
    setOcupado(true); setErro('')
    try {
      const { escritorio } = await enviarJson<{ escritorio: PerfilEscritorio }>(credencial, URL_PERFIL, corpoDoForm(form), 'PUT', undefined, { cache: 'no-store' })
      aplicar(escritorio)
      atualizarPerfil({ corEscritorio: escritorio.cor_principal })  // a interface do administrador já muda
      avisar({ texto: 'Dados do escritório salvos.' })
    } catch (e) { setErro(mensagemDe(e, 'Não foi possível salvar.')) }
    finally { setOcupado(false) }
  }

  async function enviarLogo(arquivo: File | undefined) {
    if (!arquivo) return
    setOcupado(true); setErro('')
    try {
      const imagem = await prepararLogo(arquivo)
      const resposta = await requisitar(credencial, URL_LOGO, { metodo: 'PUT', corpo: imagem, cache: 'no-store' })
      const { escritorio } = await resposta.json() as { escritorio: PerfilEscritorio }
      aplicar(escritorio, true)  // só a logo mudou: não apaga o que está sendo digitado
      await carregarLogo(true)
      avisar({ texto: 'Logo atualizada.' })
    } catch (e) { setErro(mensagemDe(e, 'Não foi possível enviar a logo.')) }
    finally { setOcupado(false); if (entradaArquivo.current) entradaArquivo.current.value = '' }
  }

  async function removerLogo() {
    setOcupado(true); setErro('')
    try {
      const { escritorio } = await enviarJson<{ escritorio: PerfilEscritorio }>(credencial, URL_LOGO, undefined, 'DELETE', undefined, { cache: 'no-store' })
      aplicar(escritorio, true)
      await carregarLogo(false)
      avisar({ texto: 'Logo removida.' })
    } catch (e) { setErro(mensagemDe(e, 'Não foi possível remover a logo.')) }
    finally { setOcupado(false); setConfirmarRemocao(false) }
  }

  /** O ViaCEP passa pelo servidor (/cep/...). Preenche logradouro, bairro, cidade e UF; número e complemento ficam com a pessoa. */
  async function buscarCep() {
    if (!form) return
    const digitos = form.cep.replace(/\D/g, '')
    if (digitos.length !== 8) { setErro('Digite os 8 números do CEP para buscar.'); return }
    setBuscandoCep(true); setErro('')
    try {
      const resposta = await fetch(`/cep/${digitos}`)
      if (resposta.status === 404) { setErro('CEP não encontrado. Preencha o endereço à mão.'); return }
      if (!resposta.ok) { setErro('Não foi possível consultar o CEP agora. Preencha o endereço à mão.'); return }
      const d = await resposta.json() as { logradouro?: string; bairro?: string; localidade?: string; uf?: string; erro?: boolean }
      if (d.erro) { setErro('CEP não encontrado. Preencha o endereço à mão.'); return }
      setForm(f => f && {
        ...f, logradouro: d.logradouro || f.logradouro, bairro: d.bairro || f.bairro,
        cidade: d.localidade || f.cidade, uf: d.uf || f.uf,
      })
    } catch { setErro('Não foi possível consultar o CEP agora. Preencha o endereço à mão.') }
    finally { setBuscandoCep(false) }
  }

  /** Preenche só o que ainda está vazio, para não sobrescrever o que a pessoa já digitou. */
  async function preencherPorCnpj() {
    if (!form || !cliente) return
    const digitos = form.documento.replace(/\D/g, '')
    if (digitos.length !== 14 || erroCpfCnpj(form.documento)) return
    setBuscandoCnpj(true); setErro('')
    try {
      const d = await buscarJson<DadosCnpj>(cliente, `/clientes/consulta-cnpj/${digitos}`)
      const e = d.endereco
      setForm(f => f && {
        ...f,
        nome: f.nome.trim() || d.nome_fantasia || d.razao_social,
        telefone: f.telefone || mascaraTelefone(d.telefones[0] ?? ''),
        email: f.email || d.email,
        cep: f.cep || mascaraCep(e.cep), logradouro: f.logradouro || e.rua, numero: f.numero || e.numero,
        complemento: f.complemento || e.complemento, bairro: f.bairro || e.bairro, cidade: f.cidade || e.cidade,
        uf: f.uf || e.estado.toUpperCase(),
      })
      avisar({ texto: 'Campos vazios preenchidos pela Receita Federal. Confira antes de salvar.' })
    } catch (e) { setErro(e instanceof ErroMCP ? e.message : 'Não foi possível consultar o CNPJ agora.') }
    finally { setBuscandoCnpj(false) }
  }

  if (carregando) return <Carregamento />
  if (falha || !perfil || !form) {
    return (
      <Flex direction="column" gap="3" mt="4" align="start">
        <Callout.Root color="red" role="alert"><Callout.Text>{falha || 'Não foi possível carregar os dados do escritório.'}</Callout.Text></Callout.Root>
        <Button variant="soft" onClick={() => void carregar()}>Tentar de novo</Button>
      </Flex>
    )
  }

  const campo = (id: keyof FormEscritorio, rotulo: string, opcoes: {
    obrigatorio?: boolean; mascara?: (v: string) => string; tipo?: 'text' | 'email' | 'tel' | 'url'; maximo?: number; marcador?: string; extra?: ReactNode
  } = {}) => {
    const mensagem = erros[id]
    const mostrar = !!mensagem && form[id] !== original?.[id]  // só avisa depois que a pessoa mexe no campo
    return (
      <div className="form-campo" key={id}>
        <label className="form-campo-label" htmlFor={`esc-${id}`}>{rotulo}{opcoes.obrigatorio ? ' *' : ''}</label>
        <Flex gap="2" align="start">
          <TextField.Root
            id={`esc-${id}`} style={{ flex: 1 }} value={form[id]} type={opcoes.tipo ?? 'text'} maxLength={opcoes.maximo}
            placeholder={opcoes.marcador} disabled={ocupado} color={mostrar ? 'red' : undefined}
            aria-invalid={mostrar || undefined} aria-describedby={mostrar ? `esc-${id}-erro` : undefined}
            onChange={e => mudar(id, opcoes.mascara ? opcoes.mascara(e.target.value) : e.target.value)}
          />
          {opcoes.extra}
        </Flex>
        {mostrar && <Text id={`esc-${id}-erro`} size="1" color="red">{mensagem}</Text>}
      </div>
    )
  }

  const ativos = usuarios.filter(u => u.status === 'ativo')
  // O advogado salvo pode ter sido desativado depois: continua aparecendo, para não sumir sem aviso.
  const opcoesAdvogado = form.advogado_responsavel && !ativos.some(u => u.login === form.advogado_responsavel)
    ? [...ativos, { login: form.advogado_responsavel, nome_completo: `${nomeDe(form.advogado_responsavel)} (inativo)`, status: 'inativo' }] : ativos
  const documentoCnpj = form.documento.replace(/\D/g, '').length === 14 && !erros.documento

  return (
    <div className="escritorio">
      <section className="escritorio__cartao" aria-label="Identidade do escritório">
        {logoUrl
          ? <img className="escritorio__logo" src={logoUrl} alt={`Logo de ${perfil.nome || 'escritório'}`} />
          : <div className="escritorio__logo escritorio__logo--iniciais" aria-hidden="true">{iniciais(form.nome)}</div>}
        <div className="escritorio__identidade">
          <Heading as="h2" size="5">{form.nome.trim() || 'Escritório sem nome'}</Heading>
          {form.email && <Text size="2" color="gray">{form.email}</Text>}
          <Flex gap="2" mt="2" wrap="wrap">
            <Button size="1" variant="soft" disabled={ocupado} onClick={() => entradaArquivo.current?.click()}>
              <ImagePlus size={14} aria-hidden="true" />{perfil.tem_logo ? 'Trocar logo' : 'Enviar logo'}
            </Button>
            {perfil.tem_logo && (
              <Button size="1" variant="soft" color="red" disabled={ocupado} onClick={() => setConfirmarRemocao(true)}>
                <Trash2 size={14} aria-hidden="true" />Remover logo
              </Button>
            )}
          </Flex>
          <Text size="1" color="gray">PNG ou JPG, até 1 MB. A imagem é reduzida automaticamente.</Text>
          <input ref={entradaArquivo} type="file" accept="image/png,image/jpeg" hidden aria-label="Escolher arquivo da logo"
            onChange={e => void enviarLogo(e.target.files?.[0])} />
        </div>
        <Button className="escritorio__salvar" disabled={!sujo || temErro || ocupado} loading={ocupado} onClick={() => void salvar()}>Salvar</Button>
      </section>

      {erro && <Callout.Root color="red" role="alert"><Callout.Text>{erro}</Callout.Text></Callout.Root>}

      <div className="escritorio__secoes">
        <section className="escritorio__secao" aria-labelledby="esc-identificacao">
          <Heading as="h3" size="3" id="esc-identificacao">Identificação</Heading>
          {campo('nome', 'Nome do escritório', { obrigatorio: true, maximo: 120 })}
          {campo('documento', 'CNPJ/CPF', {
            mascara: mascaraCpfCnpj, marcador: '00.000.000/0000-00',
            extra: documentoCnpj && cliente ? (
              <Button type="button" variant="soft" loading={buscandoCnpj} disabled={ocupado} onClick={() => void preencherPorCnpj()}
                title="Preenche os campos vazios com os dados da Receita Federal">
                <Search size={14} aria-hidden="true" />Receita
              </Button>
            ) : undefined,
          })}
          {campo('telefone', 'Telefone', { mascara: mascaraTelefone, tipo: 'tel', marcador: '(51) 99999-9999' })}
          {campo('email', 'E-mail', { tipo: 'email', maximo: 254, marcador: 'contato@escritorio.com.br' })}
          {campo('site', 'Site', { tipo: 'url', maximo: 200, marcador: 'https://www.escritorio.com.br' })}
        </section>

        <section className="escritorio__secao" aria-labelledby="esc-responsavel">
          <Heading as="h3" size="3" id="esc-responsavel">Responsável</Heading>
          <div className="form-campo">
            <label className="form-campo-label" htmlFor="esc-advogado_responsavel">Advogado responsável</label>
            <Select.Root value={form.advogado_responsavel || NENHUM} disabled={ocupado}
              onValueChange={v => mudar('advogado_responsavel', v === NENHUM ? '' : v)}>
              <Select.Trigger id="esc-advogado_responsavel" style={{ width: '100%' }} placeholder="Selecione o advogado responsável" />
              <Select.Content>
                <Select.Item value={NENHUM}>Nenhum</Select.Item>
                {opcoesAdvogado.map(u => <Select.Item key={u.login} value={u.login}>{u.nome_completo || u.login}</Select.Item>)}
              </Select.Content>
            </Select.Root>
            <Text size="1" color="gray">Indicado como responsável do escritório. Por enquanto é só um cadastro: ainda não preenche petições nem contatos novos.</Text>
          </div>
        </section>

        <section className="escritorio__secao" aria-labelledby="esc-aparencia">
          <Heading as="h3" size="3" id="esc-aparencia">Aparência</Heading>
          <Text as="p" size="2" color="gray">Cor principal da interface. Vale para quem não escolheu a própria cor em Meu perfil.</Text>
          <RadioGroup.Root aria-label="Cor principal do escritório" disabled={ocupado}
            value={emMarca ? MARCA : form.cor_principal || SEM_COR}
            onValueChange={v => {
              if (v === MARCA) { const hex = ehHexMarca(hexTexto) ? hexTexto.toLowerCase() : HEX_INICIAL; setHexTexto(hex); mudar('cor_principal', hex) }
              else mudar('cor_principal', v === SEM_COR ? '' : v)
            }}>
            <Flex gap="3" wrap="wrap">
              <Text as="label" size="2"><Flex align="center" gap="2"><RadioGroup.Item value={SEM_COR} />Sem cor do escritório</Flex></Text>
              {ACCENTS.map(a => (
                <Text as="label" size="2" key={a.key}>
                  <Flex align="center" gap="2"><RadioGroup.Item value={a.key} /><span className="escritorio__amostra" aria-hidden="true" style={{ background: a.cor }} />{a.label}</Flex>
                </Text>
              ))}
              <Text as="label" size="2"><Flex align="center" gap="2"><RadioGroup.Item value={MARCA} />Cor da marca</Flex></Text>
            </Flex>
          </RadioGroup.Root>
          {emMarca && (
            <div className="form-campo">
              <label className="form-campo-label" htmlFor="esc-cor-hex">Cor da marca (hex)</label>
              <Flex gap="2" align="center">
                <input type="color" aria-label="Escolher a cor da marca" className="escritorio__seletor" disabled={ocupado}
                  value={ehHexMarca(hexTexto) ? hexTexto.toLowerCase() : HEX_INICIAL}
                  onChange={e => { setHexTexto(e.target.value); mudar('cor_principal', e.target.value.toLowerCase()) }} />
                <TextField.Root id="esc-cor-hex" value={hexTexto} maxLength={7} placeholder="#1d4ed8" disabled={ocupado} aria-invalid={Boolean(erroHex)}
                  onChange={e => { const v = e.target.value.trim(); setHexTexto(v); if (ehHexMarca(v)) mudar('cor_principal', v.toLowerCase()) }} />
                {ehHexMarca(hexTexto) && <span className="escritorio__previa" style={{ background: hexTexto, color: textoSobre(hexTexto) }}>Botão</span>}
              </Flex>
              {erroHex && <Text size="1" color="red" role="alert">{erroHex}</Text>}
              {!erroHex && ehHexMarca(hexTexto) && !visivelNosFundos(hexTexto) && <Text size="1" color="amber">Essa cor é clara ou escura demais e quase some no tema claro ou no escuro. Prefira um tom médio.</Text>}
            </div>
          )}
        </section>

        <section className="escritorio__secao" aria-labelledby="esc-endereco">
          <Heading as="h3" size="3" id="esc-endereco">Endereço</Heading>
          {campo('cep', 'CEP', {
            mascara: mascaraCep, marcador: '00000-000',
            extra: <Button type="button" variant="soft" loading={buscandoCep} disabled={ocupado} onClick={() => void buscarCep()}>Buscar CEP</Button>,
          })}
          {campo('logradouro', 'Logradouro', { maximo: 160, marcador: 'Rua, avenida…' })}
          {campo('numero', 'Número', { maximo: 20 })}
          {campo('complemento', 'Complemento', { maximo: 80, marcador: 'Sala, andar…' })}
          {campo('bairro', 'Bairro', { maximo: 80 })}
          {campo('cidade', 'Cidade', { maximo: 80 })}
          <div className="form-campo">
            <label className="form-campo-label" htmlFor="esc-uf">UF</label>
            <Select.Root value={form.uf || NENHUM} disabled={ocupado} onValueChange={v => mudar('uf', v === NENHUM ? '' : v)}>
              <Select.Trigger id="esc-uf" style={{ width: '100%' }} placeholder="UF" />
              <Select.Content>
                <Select.Item value={NENHUM}>—</Select.Item>
                {UFS.map(uf => <Select.Item key={uf} value={uf}>{uf}</Select.Item>)}
              </Select.Content>
            </Select.Root>
          </div>
        </section>
      </div>

      <Flex justify="between" align="center" wrap="wrap" gap="2">
        <Text size="1" color="gray">{ultimaAlteracao(perfil, nomeDe)}</Text>
        {sujo && (
          <Button variant="ghost" color="gray" disabled={ocupado} onClick={() => { setForm(original); setErro('') }}>
            Descartar alterações ({alterados.length})
          </Button>
        )}
      </Flex>

      <AlertDialog.Root open={confirmarRemocao} onOpenChange={setConfirmarRemocao}>
        <AlertDialog.Content maxWidth="28rem">
          <AlertDialog.Title>Remover a logo?</AlertDialog.Title>
          <AlertDialog.Description size="2">O escritório volta a mostrar as iniciais no lugar da imagem. Você pode enviar outra depois.</AlertDialog.Description>
          <Flex gap="3" mt="4" justify="end">
            <AlertDialog.Cancel><Button variant="soft" color="gray">Cancelar</Button></AlertDialog.Cancel>
            <Button color="red" loading={ocupado} onClick={() => void removerLogo()}>Remover</Button>
          </Flex>
        </AlertDialog.Content>
      </AlertDialog.Root>
    </div>
  )
}

