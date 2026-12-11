// Perfil do escritório (Administração › Escritório): tipos, conversões entre o que a tela mostra
// (com máscara) e o que o servidor guarda (só dígitos), e regras puras que a tela e os testes usam.
import { mascaraCep, mascaraCpfCnpj, mascaraTelefone } from '../../utils/mascaras.ts'

/** O que o servidor devolve em GET /admin/escritorio/api. Documento, telefone e CEP vêm só com dígitos. */
export type PerfilEscritorio = {
  nome: string; documento: string; telefone: string; email: string; site: string
  advogado_responsavel: string
  /** Cor principal da interface: vazio (cada pessoa escolhe), nome da lista ou hex da marca. */
  cor_principal: string
  cep: string; logradouro: string; numero: string; complemento: string; bairro: string; cidade: string; uf: string
  atualizado_em: string | null; atualizado_por: string | null
  tem_logo: boolean; logo_versao: string | null
}

/** Estado do formulário: os mesmos campos, com máscara nos que têm. */
export type FormEscritorio = Omit<PerfilEscritorio, 'atualizado_em' | 'atualizado_por' | 'tem_logo' | 'logo_versao'>

export const CAMPOS_FORM = [
  'nome', 'documento', 'telefone', 'email', 'site', 'advogado_responsavel', 'cor_principal',
  'cep', 'logradouro', 'numero', 'complemento', 'bairro', 'cidade', 'uf',
] as const satisfies readonly (keyof FormEscritorio)[]

export const LOGO_MAX_BYTES = 1_000_000
/** Maior lado da logo enviada: a imagem é reduzida no navegador antes do envio. */
export const LOGO_LADO_MAX = 512

export function formDoPerfil(p: PerfilEscritorio): FormEscritorio {
  return {
    nome: p.nome, documento: mascaraCpfCnpj(p.documento), telefone: mascaraTelefone(p.telefone), email: p.email, site: p.site,
    advogado_responsavel: p.advogado_responsavel, cor_principal: p.cor_principal ?? '',
    cep: mascaraCep(p.cep), logradouro: p.logradouro, numero: p.numero, complemento: p.complemento,
    bairro: p.bairro, cidade: p.cidade, uf: p.uf,
  }
}

/** Corpo do PUT: textos aparados. O servidor tira as máscaras e valida de novo. */
export function corpoDoForm(f: FormEscritorio): Record<string, string> {
  return Object.fromEntries(CAMPOS_FORM.map(campo => [campo, f[campo].trim()]))
}

export const camposAlterados = (a: FormEscritorio, b: FormEscritorio) => CAMPOS_FORM.filter(campo => a[campo].trim() !== b[campo].trim())

/** Duas letras para o quadrado que faz as vezes da logo: "Guedes advogados" → "GA". */
export function iniciais(nome: string): string {
  const palavras = nome.trim().split(/\s+/).filter(Boolean).filter(p => !['de', 'da', 'do', 'e', '&'].includes(p.toLowerCase()))
  if (palavras.length === 0) return '?'
  if (palavras.length === 1) return palavras[0].slice(0, 2).toUpperCase()
  return (palavras[0][0] + palavras[1][0]).toUpperCase()
}

/** Tamanho da logo reduzida: mantém a proporção, só encolhe (nunca amplia) e nunca passa de `max` no maior lado. */
export function dimensoesLogo(largura: number, altura: number, max = LOGO_LADO_MAX): [number, number] {
  const maior = Math.max(largura, altura)
  if (maior <= max) return [largura, altura]
  const escala = max / maior
  return [Math.max(1, Math.round(largura * escala)), Math.max(1, Math.round(altura * escala))]
}

export const TIPOS_LOGO = ['image/png', 'image/jpeg']

export function erroArquivoLogo(arquivo: { type: string; size: number }): string | null {
  if (!TIPOS_LOGO.includes(arquivo.type)) return 'Use uma imagem PNG ou JPG.'
  if (arquivo.size > 15 * 1024 * 1024) return 'A imagem é grande demais. Escolha uma de até 15 MB.'
  return null
}

/** Frase do rodapé do formulário: quem salvou por último e quando. */
export function ultimaAlteracao(p: Pick<PerfilEscritorio, 'atualizado_em' | 'atualizado_por'>, nomeDe: (login: string) => string): string {
  if (!p.atualizado_em) return 'Ainda não salvo.'
  const quando = new Date(p.atualizado_em).toLocaleString('pt-BR')
  const quem = p.atualizado_por?.startsWith('usuario:') ? nomeDe(p.atualizado_por.slice('usuario:'.length)) : null
  return quem ? `Última alteração em ${quando}, por ${quem}.` : `Última alteração em ${quando}.`
}
