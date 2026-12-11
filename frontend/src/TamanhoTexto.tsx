import { Button, Flex, Popover, Slider, Text } from '@radix-ui/themes'
import { Type } from 'lucide-react'
import { ESCALA_MAX, ESCALA_MIN, ESCALA_PADRAO, ESCALA_PASSO, limitarEscala } from './aparencia'

/** Barra superior: botão que abre uma barra deslizante para aumentar ou diminuir o texto de toda a interface. */
export default function TamanhoTexto({ escala, setEscala }: { escala: number; setEscala: (v: number) => void }) {
  return (
    <Popover.Root>
      <Popover.Trigger>
        <button type="button" className="aj-ib" aria-label={`Tamanho do texto: ${escala}%`} title="Tamanho do texto">
          <Type size={18} aria-hidden="true" />
        </button>
      </Popover.Trigger>
      <Popover.Content width="260px" size="2">
        <Flex direction="column" gap="3">
          <Flex justify="between" align="center">
            <Text as="label" size="2" weight="medium" id="rotulo-tamanho-texto">Tamanho do texto</Text>
            <Text size="2" color="gray" aria-live="polite">{escala}%</Text>
          </Flex>
          <Flex align="center" gap="3">
            <Text size="1" aria-hidden="true">A</Text>
            <Slider aria-labelledby="rotulo-tamanho-texto" min={ESCALA_MIN} max={ESCALA_MAX} step={ESCALA_PASSO} value={[escala]}
              onValueChange={([v]) => setEscala(limitarEscala(v))} />
            <Text size="5" aria-hidden="true">A</Text>
          </Flex>
          <Button variant="soft" size="1" disabled={escala === ESCALA_PADRAO} onClick={() => setEscala(ESCALA_PADRAO)}>Restaurar padrão</Button>
        </Flex>
      </Popover.Content>
    </Popover.Root>
  )
}
