import { useEffect, useId, useMemo, useRef, useState } from 'react'
import { Flex, Text, TextField } from '@radix-ui/themes'
import { ChevronDown } from 'lucide-react'
import { filtrarPrazos, rotuloDoPrazo } from './prazosAutocomplete'

/** Escolha do tipo de prazo por busca: digite "contest", "apelação" ou "art. 335" e escolha na lista.
 *  Substitui a lista suspensa, que tinha mais de cem prazos. Setas e Enter escolhem; clicar fora fecha a lista. */
export default function BuscaPrazo({ valor, onChange, id, disabled }: {
  valor: string; onChange: (id: string) => void; id: string; disabled?: boolean
}) {
  const lista = useId()
  const [texto, setTexto] = useState<string | null>(null) // null = mostra o prazo escolhido
  const [aberta, setAberta] = useState(false)
  const [ativo, setAtivo] = useState(0)
  const itemAtivo = useRef<HTMLDivElement>(null)
  const opcoes = useMemo(() => filtrarPrazos(texto ?? ''), [texto])

  useEffect(() => { itemAtivo.current?.scrollIntoView({ block: 'nearest' }) }, [ativo, aberta])

  function escolher(idPrazo: string) {
    onChange(idPrazo)
    setTexto(null)
    setAberta(false)
  }
  function aoTeclar(e: React.KeyboardEvent) {
    if (e.key === 'ArrowDown') { e.preventDefault(); setAberta(true); setAtivo(a => Math.min(a + 1, opcoes.length - 1)) }
    else if (e.key === 'ArrowUp') { e.preventDefault(); setAtivo(a => Math.max(a - 1, 0)) }
    else if (e.key === 'Enter' && aberta && opcoes[ativo]) { e.preventDefault(); escolher(opcoes[ativo].id) }
  }

  // O título do grupo aparece só na primeira opção de cada grupo.
  const cabecalhos = opcoes.map((o, i) => (o.grupo && o.grupo !== opcoes[i - 1]?.grupo ? o.grupo : ''))
  return (
    <div style={{ position: 'relative' }}>
      <TextField.Root
        id={id} role="combobox" aria-expanded={aberta} aria-controls={lista} aria-autocomplete="list" autoComplete="off"
        aria-activedescendant={aberta && opcoes[ativo] ? `${lista}-${ativo}` : undefined}
        placeholder="Busque o prazo: contestação, apelação, art. 335…" disabled={disabled}
        value={texto ?? rotuloDoPrazo(valor)}
        onChange={e => { setTexto(e.target.value); setAberta(true); setAtivo(0) }}
        onFocus={e => { setAberta(true); e.target.select() }}
        onBlur={() => { setAberta(false); setTexto(null) }}
        onKeyDown={aoTeclar}
      >
        <TextField.Slot side="right"><ChevronDown size={14} aria-hidden="true" /></TextField.Slot>
      </TextField.Root>
      {aberta && (
        <Flex
          id={lista} role="listbox" aria-label="Tipos de prazo" direction="column"
          style={{ position: 'absolute', zIndex: 20, left: 0, right: 0, top: '100%', marginTop: 4, maxHeight: 320, overflowY: 'auto',
            background: 'var(--color-panel-solid)', border: '1px solid var(--gray-a6)', borderRadius: 'var(--radius-3)', boxShadow: 'var(--shadow-4)' }}
        >
          {opcoes.length === 0 && <Text size="1" color="gray" role="status" style={{ padding: 10 }}>Nenhum prazo encontrado. Escolha "Outro" e informe os dias.</Text>}
          {opcoes.map((o, i) => {
            const cabecalho = cabecalhos[i]
            return (
              <div key={o.id}>
                {cabecalho && <Text as="div" size="1" color="gray" weight="medium" style={{ padding: '8px 10px 2px' }}>{cabecalho}</Text>}
                <div
                  id={`${lista}-${i}`} ref={i === ativo ? itemAtivo : undefined} role="option" aria-selected={o.id === valor}
                  onMouseDown={e => { e.preventDefault(); escolher(o.id) }} onMouseEnter={() => setAtivo(i)}
                  style={{ padding: '6px 10px', cursor: 'pointer', background: i === ativo ? 'var(--accent-a4)' : undefined }}
                >
                  <Text size="2" as="div">{o.rotulo}</Text>
                  {o.detalhe && <Text size="1" color="gray" as="div">{o.detalhe}</Text>}
                </div>
              </div>
            )
          })}
        </Flex>
      )}
    </div>
  )
}
