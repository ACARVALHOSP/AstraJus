// Cores de destaque do tema: a pessoa escolhe a sua em Meu perfil e o administrador define a do escritório
// (uma cor da lista ou o hex da marca), que vale para quem não escolheu a própria.
export type AccentColor = 'indigo' | 'violet' | 'teal' | 'crimson' | 'blue' | 'green' | 'orange' | 'tomato'

export const ACCENTS: { key: AccentColor; label: string; cor: string }[] = [
  { key: 'indigo',  label: 'Índigo',   cor: 'var(--indigo-9)' },
  { key: 'violet',  label: 'Violeta',  cor: 'var(--violet-9)' },
  { key: 'teal',    label: 'Verde-azulado', cor: 'var(--teal-9)' },
  { key: 'crimson', label: 'Carmesim', cor: 'var(--crimson-9)' },
  { key: 'blue',    label: 'Azul',     cor: 'var(--blue-9)' },
  { key: 'green',   label: 'Verde',    cor: 'var(--green-9)' },
  { key: 'orange',  label: 'Laranja',  cor: 'var(--orange-9)' },
  { key: 'tomato',  label: 'Tomate',   cor: 'var(--tomato-9)' },
]

export const ACCENT_PADRAO: AccentColor = 'indigo'

export const ehAccent = (v: unknown): v is AccentColor => typeof v === 'string' && ACCENTS.some(a => a.key === v)
export const ehHexMarca = (v: unknown): v is string => typeof v === 'string' && /^#[0-9a-f]{6}$/i.test(v)

/** Cor do escritório que o servidor devolve: vazio, nome da lista ou hex. Qualquer outra coisa vira "sem cor". */
export function corDoEscritorio(v: unknown): AccentColor | string {
  if (ehAccent(v)) return v
  if (ehHexMarca(v)) return v.toLowerCase()
  return ''
}

// ---- cor da marca (hex) → escala de 12 passos no estilo do Radix -------------------------------------

type Rgb = [number, number, number]
const hexParaRgb = (hex: string): Rgb => [1, 3, 5].map(i => parseInt(hex.slice(i, i + 2), 16)) as Rgb

function rgbParaHsl([r, g, b]: Rgb): [number, number, number] {
  const [rn, gn, bn] = [r / 255, g / 255, b / 255]
  const max = Math.max(rn, gn, bn), min = Math.min(rn, gn, bn), l = (max + min) / 2, d = max - min
  if (d === 0) return [0, 0, l * 100]
  const s = d / (1 - Math.abs(2 * l - 1))
  const h = max === rn ? ((gn - bn) / d) % 6 : max === gn ? (bn - rn) / d + 2 : (rn - gn) / d + 4
  return [(h * 60 + 360) % 360, s * 100, l * 100]
}

const hsl = (h: number, s: number, l: number) => `hsl(${Math.round(h)} ${Math.round(Math.min(100, Math.max(0, s)))}% ${Math.round(Math.min(100, Math.max(0, l)))}%)`

function luminancia([r, g, b]: Rgb): number {
  const c = [r, g, b].map(v => { const x = v / 255; return x <= 0.03928 ? x / 12.92 : ((x + 0.055) / 1.055) ** 2.4 })
  return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]
}

/** Razão de contraste WCAG entre duas cores #rrggbb (1 a 21). */
export function razaoContraste(a: string, b: string): number {
  const [x, y] = [luminancia(hexParaRgb(a)), luminancia(hexParaRgb(b))]
  return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05)
}

/** Texto sobre a cor da marca: branco ou quase preto, o que tiver mais contraste. */
export const textoSobre = (hex: string) => razaoContraste(hex, '#ffffff') >= razaoContraste(hex, '#111111') ? '#ffffff' : '#111111'

/** A marca precisa se destacar dos fundos do tema claro (branco) e do escuro (quase preto); abaixo de 1,6:1 some num deles. */
export const visivelNosFundos = (hex: string) => razaoContraste(hex, '#ffffff') >= 1.6 && razaoContraste(hex, '#111111') >= 1.6

// Luminosidade (%) dos passos 1 a 8 e 12, e opacidade (%) dos passos alfa 1 a 8; o 9 é a própria cor da marca.
const LUZ_CLARO = [99, 97, 94, 91, 88, 84, 78, 70]
const LUZ_ESCURO = [9, 11, 15, 19, 23, 28, 35, 44]
const ALFA = [4, 8, 14, 20, 27, 36, 48, 64]

/** Variáveis CSS que sobrescrevem a escala de destaque do Radix (--accent-1…12, alfa, contraste) a partir de um hex. */
export function escalaDaMarca(hex: string, aparencia: 'light' | 'dark'): Record<string, string> {
  const base = hex.toLowerCase()
  const [h, s, l] = rgbParaHsl(hexParaRgb(base))
  const escuro = aparencia === 'dark'
  const v: Record<string, string> = {}
  ;(escuro ? LUZ_ESCURO : LUZ_CLARO).forEach((luz, i) => {
    // os passos de fundo carregam só um toque da cor, para a interface não ficar tingida
    const sat = Math.min(s, 20 + i * 8)
    v[`--accent-${i + 1}`] = hsl(h, sat, luz)
  })
  v['--accent-9'] = base
  v['--accent-10'] = escuro ? hsl(h, s, Math.min(l + 6, 92)) : hsl(h, s, Math.max(l - 6, 6))
  v['--accent-11'] = escuro ? hsl(h, Math.min(s, 90), Math.max(l, 72)) : hsl(h, Math.min(s, 90), Math.min(l, 36))
  v['--accent-12'] = escuro ? hsl(h, Math.min(s, 70), 93) : hsl(h, Math.min(s, 80), 15)
  ALFA.forEach((pct, i) => { v[`--accent-a${i + 1}`] = `color-mix(in srgb, ${base} ${escuro ? Math.min(pct + 4, 80) : pct}%, transparent)` })
  v['--accent-a9'] = base
  v['--accent-a10'] = v['--accent-10']
  v['--accent-a11'] = v['--accent-11']
  v['--accent-a12'] = v['--accent-12']
  v['--accent-contrast'] = textoSobre(base)
  v['--accent-surface'] = `color-mix(in srgb, ${base} ${escuro ? 12 : 6}%, transparent)`
  v['--accent-indicator'] = base
  v['--accent-track'] = base
  return v
}

/** Qual cor vale: a escolhida pela pessoa, senão a do escritório, senão o índigo. */
export function corEfetiva(escolhida: AccentColor | null, escritorio: string): { nome: AccentColor; marca: string | null } {
  if (escolhida) return { nome: escolhida, marca: null }
  if (ehAccent(escritorio)) return { nome: escritorio, marca: null }
  if (ehHexMarca(escritorio)) return { nome: ACCENT_PADRAO, marca: escritorio.toLowerCase() }
  return { nome: ACCENT_PADRAO, marca: null }
}

// ---- tamanho do texto (barra superior) -------------------------------------------------------------
export const ESCALA_MIN = 85
export const ESCALA_MAX = 130
export const ESCALA_PASSO = 5
export const ESCALA_PADRAO = 100

/** Percentual do tamanho do texto, limitado à faixa permitida e arredondado ao passo. Valor inválido volta ao padrão. */
export function limitarEscala(valor: unknown): number {
  const n = typeof valor === 'string' ? Number(valor) : valor
  if (typeof n !== 'number' || !Number.isFinite(n)) return ESCALA_PADRAO
  return Math.min(ESCALA_MAX, Math.max(ESCALA_MIN, Math.round(n / ESCALA_PASSO) * ESCALA_PASSO))
}
