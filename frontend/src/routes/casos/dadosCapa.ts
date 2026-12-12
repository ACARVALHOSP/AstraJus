import { formatarNomeExibicao } from '../../utils/formatadores.ts'

export type ParteCapa = { nome?: string; polo?: string; cliente_id?: string; cpf_cnpj?: string }
export type ClienteCapa = { id: string; nome?: string; cpf_cnpj?: string; perfil?: string }
export type ClientePoloCapa = { cliente_id: string; nome: string }

const normalizar = (nome?: string) => (nome ?? '').normalize('NFD').replace(/\p{M}/gu, '').trim().replace(/\s+/g, ' ').toLocaleLowerCase('pt-BR')
const digitos = (valor?: string) => (valor ?? '').replace(/\D/g, '')

// O vínculo ao processo é obrigatório. Nomes ambíguos e documentos divergentes não geram tag.
export function clienteDaParte(parte: ParteCapa, registros: ClienteCapa[], vinculados: string[]): ClienteCapa | undefined {
  const elegivel = (c: ClienteCapa) => vinculados.includes(c.id) && (!c.perfil || c.perfil === 'cliente')
  if (parte.cliente_id) return registros.find(c => c.id === parte.cliente_id && elegivel(c))
  const documento = digitos(parte.cpf_cnpj)
  if (documento) {
    const candidatos = registros.filter(c => digitos(c.cpf_cnpj) === documento)
    return candidatos.length === 1 && elegivel(candidatos[0]) ? candidatos[0] : undefined
  }
  const nome = normalizar(parte.nome)
  if (!nome) return undefined
  const candidatos = registros.filter(c => normalizar(c.nome) === nome)
  return candidatos.length === 1 && elegivel(candidatos[0]) ? candidatos[0] : undefined
}

export function poloDaParte(parte: ParteCapa): 'ativo' | 'passivo' | 'outro' {
  if (/^(A|AT|ATIVO)$/i.test((parte.polo ?? '').trim())) return 'ativo'
  if (/^(P|PA|PASSIVO)$/i.test((parte.polo ?? '').trim())) return 'passivo'
  return 'outro'
}

/** Associa clientes às partes do polo; só infere pelo polo quando há 1 cliente pendente e 1 parte sem registro. */
export function marcarClientes(
  grupo: ParteCapa[],
  registros: ClienteCapa[],
  vinculados: string[],
  clientesDoPolo: ClientePoloCapa[],
): { partes: Array<{ parte: ParteCapa; cliente?: string }>; semParte: string[] } {
  const identificacoes = grupo.map(parte => clienteDaParte(parte, registros, vinculados))
  const idsReconhecidos = new Set(identificacoes.map(r => r?.id).filter((id): id is string => Boolean(id)))
  const pendentes = clientesDoPolo.filter(c => !idsReconhecidos.has(c.cliente_id))
  const indicesSemRegistro = identificacoes.reduce<number[]>((acc, reg, i) => (reg ? acc : [...acc, i]), [])
  const indiceInferido = pendentes.length === 1 && indicesSemRegistro.length === 1 ? indicesSemRegistro[0] : -1

  const partes = grupo.map((parte, i) => ({
    parte,
    cliente: identificacoes[i]?.nome ?? (i === indiceInferido ? pendentes[0].nome : undefined),
  }))
  const semParte = indiceInferido >= 0 ? [] : pendentes.map(c => c.nome).filter(Boolean)
  return { partes, semParte }
}

/** Formata data vinda do DataJud/DJEN sem converter fuso (fatiamento direto). */
export function dataCapa(valor?: string | null): string {
  if (!valor) return ''
  const compacto = /^(\d{4})(\d{2})(\d{2})(?:\d{6})?$/.exec(valor)
  if (compacto) return `${compacto[3]}/${compacto[2]}/${compacto[1]}`
  const iso = /^(\d{4})-(\d{2})-(\d{2})/.exec(valor)
  return iso ? `${iso[3]}/${iso[2]}/${iso[1]}` : valor
}

/** Formata carimbos UTC gravados pelo servidor no horário local. */
export function dataHoraLocal(valor?: string | null, fuso?: string): string {
  if (!valor) return ''
  const data = new Date(valor)
  if (Number.isNaN(data.getTime())) return ''
  return data.toLocaleString('pt-BR', {
    day: '2-digit',
    month: '2-digit',
    year: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
    ...(fuso ? { timeZone: fuso } : {}),
  })
}

const GRAUS: Record<string, string> = {
  G1: '1º grau',
  G2: '2º grau',
  G3: 'Tribunal Superior',
  SUP: 'Tribunal Superior',
  JE: 'Juizado Especial',
  TR: 'Turma Recursal',
}

export function rotuloGrau(grau?: string | null): string {
  const chave = (grau ?? '').trim()
  if (!chave) return ''
  return GRAUS[chave.toUpperCase()] ?? chave
}

// O DJEN manda classes em caixa quebrada ("EXECUçãO DE TíTULO"); nomes já em caixa mista ficam como estão.
export function caixaDaClasse(valor?: string | null): string {
  const letras = [...(valor ?? '')].filter(c => c.toLocaleLowerCase() !== c.toLocaleUpperCase())
  const maiusculas = letras.filter(c => c === c.toLocaleUpperCase()).length
  return letras.length && maiusculas * 2 > letras.length ? formatarNomeExibicao(valor) : (valor ?? '')
}

export function abreviarNomeProcesso(nome?: string | null): { curto: string; completo: string } {
  const completo = (nome ?? '').trim()
  if (!completo) return { curto: '', completo: '' }
  const abreviarLado = (lado: string) => {
    const partes = lado.split(/\s+\/\s+/).map(p => p.trim()).filter(Boolean)
    return partes.length > 1 ? `${partes[0]} e outros` : lado.trim()
  }
  const sep = /\s+x\s+/i.exec(completo)
  if (!sep) return { curto: abreviarLado(completo), completo }
  const esq = completo.slice(0, sep.index)
  const dir = completo.slice(sep.index + sep[0].length)
  return { curto: `${abreviarLado(esq)} x ${abreviarLado(dir)}`, completo }
}

export const ROTULO_ORIGEM: Record<string, string> = {
  datajud: 'DataJud',
  djen: 'DJEN',
  manual: 'Manual',
  cnj: 'Número CNJ',
  cadastro: 'Cadastro',
  orgao: 'Órgão julgador',
}

export const FASES = ['Conhecimento', 'Recursal', 'Liquidação', 'Cumprimento de sentença', 'Execução'] as const
export const STATUS_PROCESSO = ['Ativo', 'Suspenso', 'Arquivado provisoriamente', 'Arquivado definitivamente', 'Baixado'] as const

export function textoValor(n?: number | null): string {
  if (n === null || n === undefined || !Number.isFinite(n)) return ''
  return n.toLocaleString('pt-BR', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
}

export function mascaraValor(texto: string): string {
  const limpo = texto.replace(/[^\d,]/g, '')
  if (!limpo) return ''
  const idx = limpo.indexOf(',')
  const temVirgula = idx >= 0
  const brutaInt = (temVirgula ? limpo.slice(0, idx) : limpo).replace(/\D/g, '')
  const decimais = temVirgula ? limpo.slice(idx + 1).replace(/\D/g, '').slice(0, 2) : ''
  const intNormalizada = brutaInt.replace(/^0+(?=\d)/, '') || '0'
  const intFormatada = intNormalizada.replace(/\B(?=(\d{3})+(?!\d))/g, '.')
  return temVirgula ? `${intFormatada},${decimais}` : intFormatada
}

export function lerValor(texto: string): number | null | undefined {
  const limpo = texto.trim()
  if (!limpo) return null
  if (!/^[\d.,]+$/.test(limpo) || !/\d/.test(limpo)) return undefined
  const numero = Number(limpo.replace(/\./g, '').replace(',', '.'))
  return Number.isFinite(numero) && numero >= 0 ? numero : undefined
}

const semAcentoFase = (t?: string | null) => (t ?? '').normalize('NFD').replace(/[̀-ͯ]/g, '').toLowerCase()

/** Fase sugerida pela classe, pelo grau e pelas movimentações da capa. Só sugere (o advogado confirma);
 *  sem pista clara, não sugere nada. */
export function sugerirFase(capa: { classe?: string | null; grau?: string | null; movimentos?: Array<{ nome?: string; dataHora?: string }> | null }): { fase: (typeof FASES)[number]; motivo: string } | null {
  const classe = semAcentoFase(capa.classe)
  if (/cumprimento de sentenca/.test(classe)) return { fase: 'Cumprimento de sentença', motivo: 'pela classe do processo' }
  if (/liquidacao/.test(classe)) return { fase: 'Liquidação', motivo: 'pela classe do processo' }
  if (/execucao/.test(classe)) return { fase: 'Execução', motivo: 'pela classe do processo' }
  const grau = (capa.grau ?? '').trim().toUpperCase()
  if ((grau && grau !== 'G1' && grau !== 'JE') || /recurso|apelacao|agravo/.test(classe)) return { fase: 'Recursal', motivo: 'pelo grau e pela classe' }
  const movs = [...(capa.movimentos ?? [])].sort((a, b) => (b.dataHora ?? '').localeCompare(a.dataHora ?? ''))
  const evolucao = movs.find(m => /evoluida a classe.*cumprimento|inicio da execucao|iniciada a execucao/.test(semAcentoFase(m.nome)))
  if (evolucao) return { fase: 'Cumprimento de sentença', motivo: `pela movimentação "${evolucao.nome}"` }
  const transito = movs.find(m => /transit/.test(semAcentoFase(m.nome)))
  if (transito) return { fase: 'Cumprimento de sentença', motivo: `trânsito em julgado${transito.dataHora ? ` em ${transito.dataHora.slice(8, 10)}/${transito.dataHora.slice(5, 7)}/${transito.dataHora.slice(0, 4)}` : ''}; confira se já há cumprimento` }
  if (classe && (grau === 'G1' || grau === 'JE' || !grau)) return { fase: 'Conhecimento', motivo: 'pela classe; as movimentações não mostram trânsito em julgado' }
  return null
}
