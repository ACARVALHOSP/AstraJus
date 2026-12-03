import type { ReactNode } from 'react'
import { Badge, Button, Text } from '@radix-ui/themes'

/** Barra flutuante fixa no rodapé para ações em massa quando há 1 ou mais linhas selecionadas. */
export function BarraLoteFlutuante({
  quantidade,
  rotuloSingular,
  rotuloPlural,
  textoPersonalizado,
  ocupado = false,
  onLimpar,
  children,
}: {
  quantidade: number
  rotuloSingular: string
  rotuloPlural: string
  textoPersonalizado?: string
  ocupado?: boolean
  onLimpar: () => void
  children: ReactNode
}) {
  if (quantidade <= 0) return null
  const rotulo = textoPersonalizado ?? `${quantidade === 1 ? rotuloSingular : rotuloPlural}`

  return (
    <div className="td-barra-lote" role="region" aria-label="Ações em lote">
      <div className="td-barra-lote-contagem">
        <Badge variant="solid" radius="full">{quantidade}</Badge>
        <Text size="2" weight="medium">{rotulo}</Text>
      </div>
      <div className="td-barra-lote-acoes">{children}</div>
      <Button type="button" size="1" variant="ghost" color="gray" disabled={ocupado} onClick={onLimpar}>
        Cancelar
      </Button>
    </div>
  )
}
