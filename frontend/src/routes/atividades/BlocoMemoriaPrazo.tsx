import { Badge, Button, Callout, DataList, Flex, Text } from '@radix-ui/themes'
import { AlertTriangle, ExternalLink } from 'lucide-react'
import { useState } from 'react'
import { PRAZOS_PADRAO } from '../publicacoes-oab/prazos'
import { dataBr, separarObservacoes } from '../casos/memoriaPrazo'

function dataHoraBr(iso?: string) {
  const d = iso ? new Date(iso) : null
  return d && !Number.isNaN(d.getTime()) ? d.toLocaleString('pt-BR', { dateStyle: 'short', timeStyle: 'short' }) : ''
}

/** Observações de uma atividade: com memória de cálculo de prazo, mostra-a legível e recolhe o texto técnico. */
export default function BlocoMemoriaPrazo({ observacoes }: { observacoes?: string | null }) {
  const [tecnico, setTecnico] = useState(false)
  const { texto, memoria: m } = separarObservacoes(observacoes)
  const livre = (
    <div>
      <Text as="p" size="1" weight="bold" color="gray" className="atividades-rotulo">Observações</Text>
      <Text as="p" size="2" color={texto ? undefined : 'gray'} style={{ whiteSpace: 'pre-wrap' }}>{texto || 'Sem observações.'}</Text>
    </div>
  )
  if (!m) return livre
  const revisado = m.situacao_prazo === 'revisado' && !!m.data_final
  const padrao = PRAZOS_PADRAO.find(p => p.id === m.prazo_padrao)
  const c = m.calendario
  return (
    <Flex direction="column" gap="3">
      <Flex direction="column" gap="1">
        <Flex gap="2" wrap="wrap" align="center">
          <Badge color={revisado ? 'green' : 'amber'} variant="soft">{revisado ? 'Prazo revisado' : 'Pendente de revisão'}</Badge>
          {padrao && <Badge color="gray" variant="soft">{padrao.rotulo}</Badge>}
        </Flex>
        <Text as="p" size="4" weight="bold">{revisado ? `Vence ${dataBr(m.data_final, true)}` : 'Sem vencimento confirmado'}</Text>
        {m.quantidade_dias && (
          <Text as="p" size="2" color="gray">{m.quantidade_dias} dias {m.contagem === 'corridos' ? 'corridos' : 'úteis'} · {m.em_dobro ? 'em dobro' : 'contagem simples'}</Text>
        )}
      </Flex>
      <DataList.Root size="2">
        {m.data_base && <DataList.Item><DataList.Label minWidth="120px">Disponibilização</DataList.Label><DataList.Value>{dataBr(m.data_base, true)} no DJEN</DataList.Value></DataList.Item>}
        {m.termo_inicial && <DataList.Item><DataList.Label minWidth="120px">Termo inicial</DataList.Label><DataList.Value>{dataBr(m.termo_inicial, true)}</DataList.Value></DataList.Item>}
        {m.regra && <DataList.Item><DataList.Label minWidth="120px">Regra</DataList.Label><DataList.Value>{m.regra}</DataList.Value></DataList.Item>}
        {c && (
          <DataList.Item><DataList.Label minWidth="120px">Calendário</DataList.Label><DataList.Value>
            {[c.tribunal?.toUpperCase(), c.municipio, c.quantidade_impedimentos != null && `${c.quantidade_impedimentos} impedimentos${c.anos?.length ? ` em ${c.anos.join(', ')}` : ''}`, m.suspensao_cpc && 'recesso do art. 220 do CPC considerado'].filter(Boolean).join(' · ')}
          </DataList.Value></DataList.Item>
        )}
        {m.ajuste_manual && m.sugestao_data_final && (
          <DataList.Item><DataList.Label minWidth="120px">Data final</DataList.Label><DataList.Value>Ajustada à mão (o cálculo sugeria {dataBr(m.sugestao_data_final)})</DataList.Value></DataList.Item>
        )}
      </DataList.Root>
      {c?.completo === false && (
        <Callout.Root color="amber" size="1" style={{ width: 'fit-content' }}>
          <Callout.Icon><AlertTriangle size={16} /></Callout.Icon>
          <Callout.Text>Calendário incompleto: {c.fonte ? c.fonte.split(';').slice(1).join(';').trim() || c.fonte : 'impedimentos não verificados'}{c.consultadoEm ? ` (consulta de ${dataHoraBr(c.consultadoEm)})` : ''}.</Callout.Text>
        </Callout.Root>
      )}
      {m.link && (
        <Flex gap="2" wrap="wrap">
          <Button size="2" variant="soft" asChild><a href={m.link} target="_blank" rel="noopener noreferrer"><ExternalLink size={14} /> Documento da publicação</a></Button>
        </Flex>
      )}
      {livre}
      <div>
        <Button size="1" variant="ghost" color="gray" aria-expanded={tecnico} onClick={() => setTecnico(v => !v)}>{tecnico ? 'Ocultar memória completa' : 'Mostrar memória completa'}</Button>
        {tecnico && <Text as="p" size="1" color="gray" mt="2" style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', fontFamily: 'var(--code-font-family)' }}>{observacoes}</Text>}
      </div>
    </Flex>
  )
}
