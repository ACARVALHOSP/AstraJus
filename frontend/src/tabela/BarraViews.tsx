import { useState, type ReactNode } from 'react'
import { Badge, Button, Checkbox, Flex, IconButton, Popover, Text, TextField } from '@radix-ui/themes'
import { Bookmark, Link2, Plus, Trash2, Users } from 'lucide-react'
import { useAvisos } from '../Avisos'
import type { EstadoViewTabela, ViewSalva } from './useViewsSalvas'

export type ViewPadrao = {
  id: string
  rotulo: string
  contagem?: number
  alerta?: boolean
  icone?: ReactNode
}

export function BarraViews({
  viewsPadrao,
  viewsSalvas,
  ativaId,
  onSelecionarPadrao,
  onSelecionarSalva,
  onSalvarAtual,
  onExcluirSalva,
  salvando = false,
  rotuloGrupo = 'Views da tabela',
}: {
  viewsPadrao: ViewPadrao[]
  viewsSalvas: ViewSalva[]
  ativaId: string
  onSelecionarPadrao: (id: string) => void
  onSelecionarSalva: (view: ViewSalva) => void
  onSalvarAtual: (dados: { nome: string; compartilhada: boolean }) => Promise<void>
  onExcluirSalva?: (view: ViewSalva) => Promise<void>
  salvando?: boolean
  rotuloGrupo?: string
}) {
  const { avisar } = useAvisos()
  const [popoverAberto, setPopoverAberto] = useState(false)
  const [nome, setNome] = useState('')
  const [compartilhada, setCompartilhada] = useState(true)

  async function salvar() {
    const limpo = nome.trim()
    if (!limpo) return
    try {
      await onSalvarAtual({ nome: limpo, compartilhada })
      setNome('')
      setPopoverAberto(false)
      avisar({ texto: `View "${limpo}" salva.` })
    } catch {
      avisar({ tipo: 'erro', texto: 'Não foi possível salvar a view.' })
    }
  }

  function copiarLink() {
    const url = window.location.href
    void navigator.clipboard?.writeText(url).then(
      () => avisar({ texto: 'Link exato desta view copiado.' }),
      () => avisar({ tipo: 'info', texto: 'Copie o endereço da barra do navegador.' }),
    )
  }

  return (
    <div className="td-views-barra" role="group" aria-label={rotuloGrupo}>
      <div className="td-views-abas">
        {viewsPadrao.map(v => {
          const ativa = ativaId === v.id
          return (
            <Button
              key={v.id}
              type="button"
              size="2"
              radius="full"
              variant={ativa ? 'soft' : 'outline'}
              color={ativa ? undefined : 'gray'}
              aria-pressed={ativa}
              onClick={() => onSelecionarPadrao(v.id)}
            >
              {v.icone}
              {v.rotulo}
              {v.contagem !== undefined && (
                v.alerta && v.contagem > 0
                  ? <Badge color="red" variant="solid" radius="full">{v.contagem}</Badge>
                  : <Text size="1" color="gray">{v.contagem}</Text>
              )}
            </Button>
          )
        })}

        {viewsSalvas.map(v => {
          const ativa = ativaId === `salva:${v.id}`
          return (
            <div key={v.id} className="td-view-salva-chip">
              <Button
                type="button"
                size="2"
                radius="full"
                variant={ativa ? 'soft' : 'outline'}
                color={ativa ? undefined : 'gray'}
                aria-pressed={ativa}
                onClick={() => onSelecionarSalva(v)}
                title={v.compartilhada ? 'View compartilhada com o escritório' : 'View pessoal'}
              >
                {v.compartilhada ? <Users size={13} aria-hidden="true" /> : <Bookmark size={13} aria-hidden="true" />}
                {v.nome}
              </Button>
              {v.propria && onExcluirSalva && (
                <IconButton
                  type="button"
                  size="1"
                  variant="ghost"
                  color="gray"
                  aria-label={`Excluir view ${v.nome}`}
                  className="td-view-salva-remover"
                  onClick={() => void onExcluirSalva(v).then(() => avisar({ texto: `View "${v.nome}" excluída.` }))}
                >
                  <Trash2 size={12} aria-hidden="true" />
                </IconButton>
              )}
            </div>
          )
        })}
      </div>

      <Flex align="center" gap="2" className="td-views-acoes">
        <Popover.Root open={popoverAberto} onOpenChange={setPopoverAberto}>
          <Popover.Trigger>
            <Button type="button" size="2" variant="soft">
              <Plus size={14} aria-hidden="true" />
              Salvar view
            </Button>
          </Popover.Trigger>
          <Popover.Content maxWidth="300px">
            <Flex direction="column" gap="3">
              <div>
                <Text as="p" size="2" weight="bold">Salvar filtros atuais como view</Text>
                <Text as="p" size="1" color="gray">
                  Salva filtros, ordenação e colunas visíveis como aba no topo da tabela.
                </Text>
              </div>
              <TextField.Root
                placeholder="Ex.: Prazos da semana · TJSP"
                value={nome}
                maxLength={80}
                onChange={e => setNome(e.target.value)}
                onKeyDown={e => { if (e.key === 'Enter') void salvar() }}
              />
              <Text as="label" size="2">
                <Flex gap="2" align="center">
                  <Checkbox checked={compartilhada} onCheckedChange={v => setCompartilhada(v === true)} />
                  Compartilhar com o escritório
                </Flex>
              </Text>
              <Flex justify="end" gap="2">
                <Button type="button" size="1" variant="soft" color="gray" onClick={() => setPopoverAberto(false)}>
                  Cancelar
                </Button>
                <Button type="button" size="1" disabled={!nome.trim() || salvando} onClick={() => void salvar()}>
                  {salvando ? 'Salvando…' : 'Salvar aba'}
                </Button>
              </Flex>
            </Flex>
          </Popover.Content>
        </Popover.Root>

        <Button type="button" size="2" variant="soft" color="gray" onClick={copiarLink} title="Copiar link exato desta lista filtrada">
          <Link2 size={14} aria-hidden="true" />
          Copiar link
        </Button>
      </Flex>
    </div>
  )
}

export type { EstadoViewTabela }
