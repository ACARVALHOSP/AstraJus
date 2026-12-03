import { useEffect, useRef, useState, type ReactNode } from 'react'
import { Button, Flex, IconButton, Text } from '@radix-ui/themes'
import { ChevronDown, ChevronUp, ExternalLink, X } from 'lucide-react'

const LARGURA_MIN = 300
const LARGURA_MAX = 680

function lerLargura(chave: string, padrao: number): number {
  try {
    const salvo = Number(localStorage.getItem(`astrajus-drawer-${chave}`))
    return Number.isFinite(salvo) && salvo >= LARGURA_MIN && salvo <= LARGURA_MAX ? salvo : padrao
  } catch {
    return padrao
  }
}

/** Split-view não-modal redimensionável: mantém a tabela clicável à esquerda enquanto
 *  exibe o painel lateral de leitura rápida à direita. */
export function SplitViewTabela({
  chave,
  aberto,
  onFechar,
  posicao,
  total,
  onAnterior,
  onProximo,
  onAbrirCompleto,
  rotuloAbrirCompleto = 'Abrir completo',
  tituloPainel,
  larguraInicial = 410,
  painel,
  children,
}: {
  chave: string
  aberto: boolean
  onFechar: () => void
  posicao?: number
  total?: number
  onAnterior?: () => void
  onProximo?: () => void
  onAbrirCompleto?: () => void
  rotuloAbrirCompleto?: string
  tituloPainel?: string
  larguraInicial?: number
  painel: ReactNode
  children: ReactNode
}) {
  const containerRef = useRef<HTMLDivElement>(null)
  const [largura, setLargura] = useState(() => lerLargura(chave, larguraInicial))
  const [arrastando, setArrastando] = useState(false)

  useEffect(() => {
    if (!arrastando) return
    function aoMover(e: MouseEvent) {
      const box = containerRef.current?.getBoundingClientRect()
      if (!box) return
      const nova = Math.round(Math.min(LARGURA_MAX, Math.max(LARGURA_MIN, box.right - e.clientX)))
      setLargura(nova)
      try { localStorage.setItem(`astrajus-drawer-${chave}`, String(nova)) } catch { /* noop */ }
    }
    function aoSoltar() { setArrastando(false) }
    window.addEventListener('mousemove', aoMover)
    window.addEventListener('mouseup', aoSoltar)
    return () => {
      window.removeEventListener('mousemove', aoMover)
      window.removeEventListener('mouseup', aoSoltar)
    }
  }, [arrastando, chave])

  return (
    <div ref={containerRef} className={`td-split${aberto ? ' td-split--aberto' : ''}${arrastando ? ' td-split--arrastando' : ''}`}>
      <div className="td-split-tabela">{children}</div>
      {aberto && (
        <>
          <div
            className="td-split-divisor"
            role="separator"
            aria-orientation="vertical"
            aria-label="Redimensionar painel lateral"
            title="Arraste para redimensionar o painel"
            onMouseDown={(e) => { e.preventDefault(); setArrastando(true) }}
          />
          <aside className="td-split-painel" style={{ width: largura }} aria-label={tituloPainel ?? 'Detalhes do item selecionado'}>
            <div className="td-split-cabecalho">
              <Flex align="center" gap="1">
                {onAnterior && (
                  <IconButton
                    type="button"
                    size="1"
                    variant="soft"
                    color="gray"
                    aria-label="Registro anterior (↑ ou K)"
                    title="Anterior (↑ ou K)"
                    disabled={posicao !== undefined && posicao <= 1}
                    onClick={onAnterior}
                  >
                    <ChevronUp size={14} aria-hidden="true" />
                  </IconButton>
                )}
                {onProximo && (
                  <IconButton
                    type="button"
                    size="1"
                    variant="soft"
                    color="gray"
                    aria-label="Próximo registro (↓ ou J)"
                    title="Próximo (↓ ou J)"
                    disabled={posicao !== undefined && total !== undefined && posicao >= total}
                    onClick={onProximo}
                  >
                    <ChevronDown size={14} aria-hidden="true" />
                  </IconButton>
                )}
                {posicao !== undefined && total !== undefined && total > 0 && (
                  <Text size="1" color="gray" ml="1" className="td-tabular">
                    {posicao} de {total}
                  </Text>
                )}
              </Flex>
              <Flex align="center" gap="1">
                {onAbrirCompleto && (
                  <Button type="button" size="1" variant="soft" color="gray" onClick={onAbrirCompleto}>
                    {rotuloAbrirCompleto}
                    <ExternalLink size={12} aria-hidden="true" />
                  </Button>
                )}
                <IconButton type="button" size="1" variant="ghost" color="gray" aria-label="Fechar painel lateral (Esc)" title="Fechar (Esc)" onClick={onFechar}>
                  <X size={14} aria-hidden="true" />
                </IconButton>
              </Flex>
            </div>
            <div className="td-split-corpo">{painel}</div>
          </aside>
        </>
      )}
    </div>
  )
}
