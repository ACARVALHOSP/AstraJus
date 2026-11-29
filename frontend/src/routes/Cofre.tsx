import { useEffect, useMemo, useRef, useState, type MouseEvent } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Box, Button, Callout, Card, Code, Flex, Heading, Text, TextArea, TextField } from '@radix-ui/themes'
import { Info, Network, Search } from 'lucide-react'
import { marked } from 'marked'
import CabecalhoPagina from '../CabecalhoPagina'
import Carregamento from '../Carregamento'
import { confirmarSaida, useAlteracoesPendentes } from '../AlteracoesPendentes'
import { useAvisos } from '../Avisos'
import './cofre.css'

// O cofre roda no computador de quem usa (python scripts/cofre.py): as notas nunca passam pelo servidor do
// AstraJus. Esta tela fala direto com 127.0.0.1; se o cofre não estiver aberto, explica como abrir.
const COFRE = 'http://127.0.0.1:8765'

type Nota = { cofre: boolean; texto: string; resumo: string; links: string[]; backlinks: string[] }
type Notas = Record<string, Nota>

const WIKILINK = /(```[\s\S]*?```|`[^`\n]*`)|\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|([^\]]*))?\]\]/g
const escapar = (s: string) => s.replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]!))
// HTML cru dentro da nota aparece como texto: a tela não executa nada que venha do arquivo.
marked.use({ renderer: { html: ({ text }) => escapar(text) } })

function resolver(notas: Notas, alvo: string) {
  alvo = alvo.trim()
  if (notas[alvo]) return alvo
  const base = alvo.toLowerCase().split('/').pop()
  return Object.keys(notas).find(k => k.toLowerCase().split('/').pop() === base) ?? alvo
}

function renderizar(notas: Notas, texto: string) {
  const corpo = texto.replace(/^---\r?\n[\s\S]*?\r?\n---\r?\n/, '').replace(WIKILINK, (inteiro, codigo, alvo, rotulo) => {
    if (codigo) return inteiro
    const r = resolver(notas, alvo)
    return `<a href="#" data-nota="${escapar(r)}" class="${notas[r] ? '' : 'aj-cofre-faltando'}">${escapar(rotulo || alvo)}</a>`
  })
  return marked.parse(corpo, { async: false })
}

export default function Cofre() {
  const queryClient = useQueryClient()
  const { avisar } = useAvisos()
  const { data: notas, isLoading, isError, refetch } = useQuery({
    queryKey: ['cofre'],
    queryFn: async () => {
      const r = await fetch(`${COFRE}/api/notas`)
      if (!r.ok) throw new Error(String(r.status))
      return (await r.json()) as Notas
    },
    retry: false,
    refetchOnWindowFocus: true,
  })
  const [atual, setAtual] = useState('INDEX')
  const [busca, setBusca] = useState('')
  const [grafo, setGrafo] = useState(false)
  const [edicao, setEdicao] = useState<string | null>(null)
  const [salvando, setSalvando] = useState(false)
  const nota = notas?.[atual]
  useAlteracoesPendentes(edicao !== null && edicao !== (nota?.texto ?? ''))

  const abrir = (k: string) => confirmarSaida(() => { setAtual(k); setEdicao(null); setGrafo(false) })
  const html = useMemo(() => (notas && nota ? renderizar(notas, nota.texto) : ''), [notas, nota])
  const achadas = useMemo(() => {
    const t = busca.toLowerCase()
    return Object.keys(notas ?? {}).filter(k => !t || k.toLowerCase().includes(t) || notas![k].texto.toLowerCase().includes(t))
  }, [notas, busca])

  async function salvar() {
    if (edicao === null) return
    setSalvando(true)
    try {
      const r = await fetch(`${COFRE}/api/notas?n=${encodeURIComponent(atual)}`, { method: 'PUT', body: edicao })
      if (!r.ok) throw new Error((await r.json().catch(() => ({}))).erro ?? `erro ${r.status}`)
      await queryClient.invalidateQueries({ queryKey: ['cofre'] })
      setEdicao(null)
      avisar({ tipo: 'sucesso', texto: 'Nota salva no seu computador.' })
    } catch (e) {
      avisar({ tipo: 'erro', texto: `Não foi possível salvar a nota${e instanceof Error ? `: ${e.message}` : '.'}` })
    } finally {
      setSalvando(false)
    }
  }

  function cliqueNoTexto(e: MouseEvent<HTMLDivElement>) {
    const a = (e.target as HTMLElement).closest('a')
    if (!a) return
    const href = a.getAttribute('href') ?? ''
    if (/^https?:/.test(href)) { a.target = '_blank'; a.rel = 'noreferrer'; return }
    e.preventDefault()
    const alvo = a.dataset.nota ?? href.match(/([^/]+)\.md$/)?.[1]
    if (alvo && notas) abrir(resolver(notas, alvo))
  }

  const cabecalho = (
    <CabecalhoPagina
      titulo="Cofre"
      descricao="Notas do projeto com links, backlinks e grafo. Ficam só no seu computador."
      acoes={notas && <Button size="2" variant={grafo ? 'solid' : 'soft'} onClick={() => setGrafo(g => !g)}><Network size={16} /> Grafo</Button>}
    />
  )

  if (isLoading) return <>{cabecalho}<Carregamento tipo="detalhe" descricao="Procurando o cofre no seu computador…" /></>
  if (isError || !notas) {
    return (
      <>
        {cabecalho}
        <Callout.Root color="gray" className="aj-cofre-aviso">
          <Callout.Icon><Info size={16} /></Callout.Icon>
          <Callout.Text>
            O cofre não está aberto neste computador. Na pasta do projeto, rode <Code>python scripts/cofre.py --sem-navegador</Code> e
            tente de novo. Se o navegador pedir permissão para acessar a rede local, permita.
          </Callout.Text>
        </Callout.Root>
        <Button size="2" variant="soft" mt="3" onClick={() => void refetch()}>Tentar de novo</Button>
      </>
    )
  }

  const item = (k: string) => (
    <li key={k}>
      <button type="button" className={k === atual && !grafo ? 'ativo' : ''} title={notas[k]?.resumo || k} onClick={() => abrir(k)}>{k}</button>
    </li>
  )
  const doCofre = achadas.filter(k => notas[k].cofre)
  const doProjeto = achadas.filter(k => !notas[k].cofre)

  return (
    <>
      {cabecalho}
      <div className="aj-cofre">
        <Card variant="surface" className="aj-cofre-lista">
          <TextField.Root size="2" placeholder="Buscar nas notas" value={busca} onChange={e => setBusca(e.target.value)} aria-label="Buscar nas notas">
            <TextField.Slot><Search size={14} /></TextField.Slot>
          </TextField.Root>
          {doCofre.length > 0 && <><Text as="p" size="1" color="gray" weight="medium" mt="3">Notas</Text><ul>{doCofre.map(item)}</ul></>}
          {doProjeto.length > 0 && <><Text as="p" size="1" color="gray" weight="medium" mt="3">Documentos do projeto</Text><ul>{doProjeto.map(item)}</ul></>}
          {achadas.length === 0 && <Text as="p" size="2" color="gray" mt="3">Nada encontrado.</Text>}
        </Card>

        <Card variant="surface" className="aj-cofre-principal">
          {grafo ? <Grafo notas={notas} atual={atual} abrir={abrir} /> : (
            <>
              <Flex justify="between" align="start" gap="3" mb="2">
                <Box>
                  <Heading as="h2" size="4">{atual}</Heading>
                  {nota?.resumo && <Text as="p" size="2" color="gray">{nota.resumo}</Text>}
                </Box>
                <Flex gap="2">
                  {edicao !== null && <Button size="2" loading={salvando} onClick={() => void salvar()}>Salvar</Button>}
                  <Button size="2" variant="soft" color={edicao !== null ? 'gray' : undefined}
                    onClick={() => edicao !== null ? confirmarSaida(() => setEdicao(null)) : setEdicao(nota?.texto ?? `---\nresumo: \n---\n# ${atual.split('/').pop()}\n\n`)}>
                    {edicao !== null ? 'Cancelar' : nota ? 'Editar' : 'Criar nota'}
                  </Button>
                </Flex>
              </Flex>
              {edicao !== null
                ? <TextArea size="2" className="aj-cofre-editor" value={edicao} onChange={e => setEdicao(e.target.value)} aria-label={`Texto da nota ${atual}`}
                    onKeyDown={e => { if ((e.ctrlKey || e.metaKey) && e.key === 's') { e.preventDefault(); void salvar() } }} />
                : nota
                  ? <div className="aj-cofre-texto" onClick={cliqueNoTexto} dangerouslySetInnerHTML={{ __html: html }} />
                  : <Text as="p" size="2" color="gray">Esta nota ainda não existe. Use "Criar nota" para escrevê-la.</Text>}
            </>
          )}
        </Card>

        <Card variant="surface" className="aj-cofre-lado">
          <Text as="p" size="1" color="gray" weight="medium">Backlinks</Text>
          <ul>{(nota?.backlinks ?? Object.keys(notas).filter(o => notas[o].links.includes(atual))).map(item)}</ul>
          <Text as="p" size="1" color="gray" weight="medium" mt="3">Links de saída</Text>
          <ul>{(nota?.links ?? []).map(item)}</ul>
        </Card>
      </div>
    </>
  )
}

// Grafo de ligações entre notas: força simples em canvas, sem biblioteca.
// shortcut: força O(n²); suficiente até algumas centenas de notas, trocar por quadtree se o cofre crescer muito.
function Grafo({ notas, atual, abrir }: { notas: Notas; atual: string; abrir: (k: string) => void }) {
  const ref = useRef<HTMLCanvasElement>(null)
  useEffect(() => {
    const c = ref.current!
    const dpr = devicePixelRatio
    const w = (c.width = c.clientWidth * dpr), h = (c.height = c.clientHeight * dpr)
    const ctx = c.getContext('2d')!
    const cor = (v: string) => getComputedStyle(c).getPropertyValue(v)
    const nos = Object.keys(notas).map((k, i) => ({ k, x: w / 2 + Math.cos(i) * 150 * (1 + (i % 3)), y: h / 2 + Math.sin(i) * 150 * (1 + (i % 3)), vx: 0, vy: 0 }))
    const idx = Object.fromEntries(nos.map((n, i) => [n.k, i]))
    const arestas = nos.flatMap((n, i) => notas[n.k].links.filter(l => l in idx).map(l => [i, idx[l]] as const))
    const grau = nos.map((_, i) => arestas.filter(a => a.includes(i)).length)
    let dx = 0, dy = 0, quadros = 0, quadro = 0
    let arrasto: [number, number, boolean] | null = null
    function passo() {
      for (const a of nos) for (const b of nos) if (a !== b) {
        const x = a.x - b.x, y = a.y - b.y, d2 = Math.max(x * x + y * y, 100), f = (4000 * dpr) / d2 / Math.sqrt(d2)
        a.vx += x * f; a.vy += y * f
      }
      for (const [i, j] of arestas) {
        const a = nos[i], b = nos[j], x = (b.x - a.x) * 0.01, y = (b.y - a.y) * 0.01
        a.vx += x; a.vy += y; b.vx -= x; b.vy -= y
      }
      for (const n of nos) { n.vx += (w / 2 - n.x) * 0.002; n.vy += (h / 2 - n.y) * 0.002; n.x += (n.vx *= 0.6); n.y += (n.vy *= 0.6) }
    }
    function desenhar() {
      if (quadros++ < 300) passo()
      ctx.clearRect(0, 0, w, h); ctx.save(); ctx.translate(dx, dy)
      ctx.strokeStyle = cor('--gray-6'); ctx.lineWidth = dpr
      for (const [i, j] of arestas) { ctx.beginPath(); ctx.moveTo(nos[i].x, nos[i].y); ctx.lineTo(nos[j].x, nos[j].y); ctx.stroke() }
      ctx.font = `${12 * dpr}px system-ui`; ctx.textAlign = 'center'
      nos.forEach((n, i) => {
        const r = (4 + Math.sqrt(grau[i]) * 2) * dpr
        ctx.fillStyle = cor(n.k === atual ? '--accent-9' : '--gray-8')
        ctx.beginPath(); ctx.arc(n.x, n.y, r, 0, 7); ctx.fill()
        ctx.fillStyle = cor('--gray-12'); ctx.fillText(n.k.split('/').pop()!, n.x, n.y - r - 4)
      })
      ctx.restore()
      quadro = requestAnimationFrame(desenhar)
    }
    c.onmousedown = e => { arrasto = [e.offsetX * dpr - dx, e.offsetY * dpr - dy, false] }
    c.onmousemove = e => { if (arrasto) { dx = e.offsetX * dpr - arrasto[0]; dy = e.offsetY * dpr - arrasto[1]; arrasto[2] = true } }
    c.onmouseup = e => {
      const movido = arrasto?.[2]; arrasto = null
      if (movido) return
      const x = e.offsetX * dpr - dx, y = e.offsetY * dpr - dy
      const alvo = nos.find(n => Math.hypot(n.x - x, n.y - y) < 14 * dpr)
      if (alvo) abrir(alvo.k)
    }
    desenhar()
    return () => cancelAnimationFrame(quadro)
  }, [notas, atual, abrir])
  return (
    <>
      <Text as="p" size="2" color="gray" mb="2">Clique numa nota para abrir. Arraste o fundo para mover.</Text>
      <canvas ref={ref} className="aj-cofre-grafo" role="img" aria-label="Grafo de ligações entre as notas" />
    </>
  )
}
