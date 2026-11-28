import { Badge, Flex, Text, Tooltip } from '@radix-ui/themes'

import type { Contraprova } from './useContraprovas'

const br = (iso?: string | null) => (iso ? `${iso.slice(8, 10)}/${iso.slice(5, 7)}/${iso.slice(0, 4)}` : '')

/** Selo ao lado do tipo da atividade. Só aparece quando há o que dizer (conferido, divergência ou sem calendário). */
export function SeloContraprova({ c }: { c?: Contraprova }) {
  if (!c || c.veredito === 'pendente' || c.veredito === 'sem_memoria') return null
  const ressalvas = c.ressalvas ?? []
  const [texto, cor] = c.veredito === 'divergencia' ? ['Prazo diverge', 'red' as const]
    : c.veredito === 'confere' ? (ressalvas.length ? ['Prazo conferido, com ressalvas', 'amber' as const] : ['Prazo conferido', 'green' as const])
      : ['Sem conferência', 'gray' as const]
  const conteudo = (
    <Flex direction="column" gap="1" style={{ maxWidth: 320 }}>
      <Text size="1">{c.mensagem}</Text>
      {c.veredito === 'divergencia' && c.mais_conservadora && <Text size="1" weight="bold">Na dúvida, trate como vencimento: {br(c.mais_conservadora)}.</Text>}
      {ressalvas.map(r => <Text key={r} size="1">• {r}</Text>)}
      <Text size="1" color="gray">Conferência auxiliar; a decisão é do advogado.</Text>
    </Flex>
  )
  return (
    <Tooltip content={conteudo}>
      <span tabIndex={0} aria-label={`${texto}. ${c.mensagem}`} style={{ display: 'inline-flex' }}>
        <Badge color={cor} variant="soft">{texto}</Badge>
      </span>
    </Tooltip>
  )
}
