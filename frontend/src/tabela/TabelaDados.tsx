import { Fragment, useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import {
  columnVisibilityFeature,
  createSortedRowModel,
  flexRender,
  rowSelectionFeature,
  rowSortingFeature,
  tableFeatures,
  useTable,
  type ColumnDef,
  type ColumnVisibilityState,
  type OnChangeFn,
  type Row,
  type RowData,
  type RowSelectionState,
  type SortingState,
} from '@tanstack/react-table'
import { Button, Checkbox, Flex, Popover, Text } from '@radix-ui/themes'
import { ArrowDown, ArrowUp, ArrowUpDown, Columns3 } from 'lucide-react'
import './tabela-dados.scss'

const tabelaFeatures = tableFeatures({
  columnVisibilityFeature,
  rowSelectionFeature,
  rowSortingFeature,
})

export type TabelaFeatures = typeof tabelaFeatures
export type ColunaTabela<T extends RowData> = ColumnDef<TabelaFeatures, T, unknown>

export type ColunaMeta = {
  className?: string
  cabecalhoClassName?: string
  numerica?: boolean
  monetaria?: boolean
  controle?: boolean
  acoes?: boolean
}

export type AtalhoExtra = {
  tecla: string
  rotulo: string
  executar: (rowId: string) => void
}

export function TabelaDados<T extends RowData>({
  dados,
  colunas,
  getRowId,
  ariaLabel,
  className,
  sorting,
  onSortingChange,
  ordenacaoManual = false,
  columnVisibility,
  onColumnVisibilityChange,
  rowSelection,
  onRowSelectionChange,
  habilitarSelecao = false,
  selecaoDesabilitada = false,
  activeRowId,
  onRowClick,
  onLimparSelecao,
  onFecharPainel,
  atalhosTeclado = true,
  atalhosExtras,
  rowClassName,
  grupoDe,
  renderCabecalhoGrupo,
  renderLinhaExpandida,
  dicaAtalhos = true,
  rodapeEsquerda,
}: {
  dados: T[]
  colunas: ColunaTabela<T>[]
  getRowId: (item: T) => string
  ariaLabel: string
  className?: string
  sorting?: SortingState
  onSortingChange?: OnChangeFn<SortingState>
  ordenacaoManual?: boolean
  columnVisibility?: ColumnVisibilityState
  onColumnVisibilityChange?: OnChangeFn<ColumnVisibilityState>
  rowSelection?: RowSelectionState
  onRowSelectionChange?: OnChangeFn<RowSelectionState>
  habilitarSelecao?: boolean
  selecaoDesabilitada?: boolean
  activeRowId?: string | null
  onRowClick?: (item: T, rowId: string) => void
  onLimparSelecao?: () => void
  onFecharPainel?: () => void
  atalhosTeclado?: boolean
  atalhosExtras?: AtalhoExtra[]
  rowClassName?: (item: T, rowId: string) => string | undefined
  /** Agrupamento visual opcional (ex.: Atrasadas / Hoje / Semana em Atividades). */
  grupoDe?: (item: T) => string | null
  renderCabecalhoGrupo?: (grupo: string, quantidade: number) => ReactNode
  /** Conteúdo opcional exibido em linha expandida abaixo do registro. */
  renderLinhaExpandida?: (item: T, rowId: string) => ReactNode
  dicaAtalhos?: boolean
  rodapeEsquerda?: ReactNode
}) {
  const colunasCompletas: ColunaTabela<T>[] = habilitarSelecao
    ? [
        {
          id: '__selecao__',
          enableSorting: false,
          enableHiding: false,
          meta: { controle: true } as Record<string, unknown>,
          header: ({ table }) => (
            <Checkbox
              aria-label="Selecionar todos os registros desta página"
              disabled={selecaoDesabilitada || !dados.length}
              checked={table.getIsAllRowsSelected() ? true : table.getIsSomeRowsSelected() ? 'indeterminate' : false}
              onCheckedChange={(v) => table.toggleAllRowsSelected(v === true)}
            />
          ),
          cell: ({ row }) => (
            <Checkbox
              aria-label="Selecionar registro"
              disabled={selecaoDesabilitada}
              checked={row.getIsSelected()}
              onCheckedChange={(v) => row.toggleSelected(v === true)}
            />
          ),
        },
        ...colunas,
      ]
    : colunas

  const table = useTable<TabelaFeatures, T>({
    features: tabelaFeatures,
    data: dados,
    columns: colunasCompletas,
    getRowId,
    state: {
      ...(sorting !== undefined ? { sorting } : {}),
      ...(columnVisibility !== undefined ? { columnVisibility } : {}),
      ...(rowSelection !== undefined ? { rowSelection } : {}),
    },
    onSortingChange,
    onColumnVisibilityChange,
    onRowSelectionChange,
    manualSorting: ordenacaoManual,
    enableRowSelection: habilitarSelecao,
    ...(ordenacaoManual ? {} : { sortedRowModel: createSortedRowModel() }),
  })

  const rows = table.getRowModel().rows

  // Navegação jurídica por teclado: ↑/↓ ou J/K muda a linha ativa, Espaço seleciona, Esc limpa/fecha.
  useEffect(() => {
    if (!atalhosTeclado || !rows.length) return
    function aoTeclar(e: KeyboardEvent) {
      const alvo = document.activeElement
      if (alvo && (alvo.tagName === 'INPUT' || alvo.tagName === 'TEXTAREA' || alvo.tagName === 'SELECT' || (alvo as HTMLElement).isContentEditable)) {
        return
      }
      if (document.querySelector('[role="dialog"], [role="alertdialog"]')) return
      if (e.ctrlKey || e.metaKey || e.altKey) return

      const tecla = e.key
      const lower = tecla.toLowerCase()

      if (tecla === 'ArrowDown' || lower === 'j') {
        if (!onRowClick) return
        e.preventDefault()
        const idx = rows.findIndex(r => r.id === activeRowId)
        const prox = rows[Math.min(rows.length - 1, idx < 0 ? 0 : idx + 1)]
        if (prox) onRowClick(prox.original, prox.id)
        return
      }
      if (tecla === 'ArrowUp' || lower === 'k') {
        if (!onRowClick) return
        e.preventDefault()
        const idx = rows.findIndex(r => r.id === activeRowId)
        const ant = rows[Math.max(0, idx < 0 ? 0 : idx - 1)]
        if (ant) onRowClick(ant.original, ant.id)
        return
      }
      if (tecla === ' ' && habilitarSelecao && activeRowId && !selecaoDesabilitada) {
        const atual = rows.find(r => r.id === activeRowId)
        if (atual) {
          e.preventDefault()
          atual.toggleSelected(!atual.getIsSelected())
        }
        return
      }
      if (tecla === 'Escape') {
        const qtdSel = Object.keys(rowSelection ?? {}).filter(k => rowSelection?.[k]).length
        if (qtdSel > 0 && onLimparSelecao) {
          onLimparSelecao()
        } else if (activeRowId && onFecharPainel) {
          onFecharPainel()
        }
        return
      }
      if (activeRowId && atalhosExtras?.length) {
        const extra = atalhosExtras.find(a => a.tecla.toLowerCase() === lower)
        if (extra) {
          e.preventDefault()
          extra.executar(activeRowId)
        }
      }
    }
    window.addEventListener('keydown', aoTeclar)
    return () => window.removeEventListener('keydown', aoTeclar)
  }, [atalhosTeclado, rows, activeRowId, onRowClick, habilitarSelecao, selecaoDesabilitada, rowSelection, onLimparSelecao, onFecharPainel, atalhosExtras])

  const totalColunasVisiveis = table.getVisibleLeafColumns().length

  function renderLinha(row: Row<TabelaFeatures, T>) {
    const ativa = activeRowId === row.id
    const selecionada = row.getIsSelected()
    const extraClass = rowClassName?.(row.original, row.id)
    const classes = [
      onRowClick ? 'td-linha-clicavel' : '',
      ativa ? 'td-linha-ativa' : '',
      selecionada ? 'td-linha-selecionada' : '',
      extraClass ?? '',
    ].filter(Boolean).join(' ') || undefined

    const expandido = renderLinhaExpandida?.(row.original, row.id)

    return (
      <Fragment key={row.id}>
        <tr
          data-row-id={row.id}
          className={classes}
          onClick={(e) => {
            if (!onRowClick) return
            const alvo = e.target as HTMLElement
            if (alvo.closest('button, a, input, [role="checkbox"], [role="menuitem"], [data-sem-clique-linha="1"]')) return
            onRowClick(row.original, row.id)
          }}
        >
          {row.getVisibleCells().map(cell => {
            const meta = (cell.column.columnDef.meta ?? {}) as ColunaMeta
            const tdClass = [
              meta.className,
              meta.controle ? 'td-col-controle' : '',
              meta.acoes ? 'td-col-acoes' : '',
              meta.monetaria ? 'td-col-numero td-col-valor' : meta.numerica ? 'td-col-numero' : '',
            ].filter(Boolean).join(' ') || undefined

            const limitar = !meta.controle && !meta.acoes && !meta.numerica && !meta.monetaria
            const conteudo = flexRender(cell.column.columnDef.cell, cell.getContext())

            return (
              <td key={cell.id} className={tdClass} data-sem-clique-linha={meta.controle || meta.acoes ? '1' : undefined}>
                {limitar ? <CelulaLimitada>{conteudo}</CelulaLimitada> : conteudo}
              </td>
            )
          })}
        </tr>
        {expandido && (
          <tr className="td-linha-expandida">
            <td colSpan={totalColunasVisiveis}>{expandido}</td>
          </tr>
        )}
      </Fragment>
    )
  }

  const blocos: Array<{ grupo: string | null; linhas: Row<TabelaFeatures, T>[] }> = []
  if (grupoDe) {
    for (const r of rows) {
      const g = grupoDe(r.original)
      const ultimo = blocos[blocos.length - 1]
      if (!ultimo || ultimo.grupo !== g) blocos.push({ grupo: g, linhas: [r] })
      else ultimo.linhas.push(r)
    }
  } else {
    blocos.push({ grupo: null, linhas: rows })
  }

  return (
    <div className={`td-wrap${className ? ` ${className}` : ''}`}>
      <div className="td-scroll">
        <table aria-label={ariaLabel} className="td-tabela">
          <thead>
            {table.getHeaderGroups().map(hg => (
              <tr key={hg.id}>
                {hg.headers.map(header => {
                  const meta = (header.column.columnDef.meta ?? {}) as ColunaMeta
                  const podeOrdenar = header.column.columnDef.enableSorting !== false && Boolean(onSortingChange || header.column.getCanSort())
                  const itemOrdem = sorting?.find(s => s.id === header.column.id)
                  const direcao = header.column.getIsSorted() || (itemOrdem ? (itemOrdem.desc ? 'desc' : 'asc') : false)
                  const alternarOrdenacao = () => {
                    if (header.column.getCanSort()) {
                      header.column.toggleSorting(direcao === 'asc')
                      return
                    }
                    if (!onSortingChange) return
                    const nova: SortingState = [{ id: header.column.id, desc: direcao === 'asc' }]
                    onSortingChange(nova)
                  }
                  const thClass = [
                    meta.cabecalhoClassName ?? meta.className,
                    meta.controle ? 'td-col-controle' : '',
                    meta.acoes ? 'td-col-acoes' : '',
                    meta.monetaria ? 'td-col-numero td-col-valor' : meta.numerica ? 'td-col-numero' : '',
                  ].filter(Boolean).join(' ') || undefined

                  return (
                    <th
                      key={header.id}
                      scope="col"
                      className={thClass}
                      aria-sort={podeOrdenar ? (direcao === 'asc' ? 'ascending' : direcao === 'desc' ? 'descending' : 'none') : undefined}
                    >
                      {header.isPlaceholder ? null : podeOrdenar ? (
                        <button
                          type="button"
                          className={`td-th-ordenar${direcao ? ' td-th-ordenar--ativo' : ''}`}
                          onClick={alternarOrdenacao}
                        >
                          {flexRender(header.column.columnDef.header, header.getContext())}
                          {direcao === 'asc'
                            ? <ArrowUp size={13} aria-hidden="true" />
                            : direcao === 'desc'
                              ? <ArrowDown size={13} aria-hidden="true" />
                              : <ArrowUpDown size={13} aria-hidden="true" />}
                        </button>
                      ) : (
                        flexRender(header.column.columnDef.header, header.getContext())
                      )}
                    </th>
                  )
                })}
              </tr>
            ))}
          </thead>
          <tbody>
            {blocos.map((bloco, indice) => (
              <Fragment key={`${bloco.grupo ?? 'todos'}-${indice}`}>
                {bloco.grupo && renderCabecalhoGrupo && (
                  <tr className="td-grupo-linha">
                    <td colSpan={totalColunasVisiveis}>
                      {renderCabecalhoGrupo(bloco.grupo, bloco.linhas.length)}
                    </td>
                  </tr>
                )}
                {bloco.linhas.map(renderLinha)}
              </Fragment>
            ))}
          </tbody>
        </table>
      </div>

      {(dicaAtalhos && onRowClick) || rodapeEsquerda ? (
        <div className="td-rodape">
          <div>{rodapeEsquerda}</div>
          {dicaAtalhos && onRowClick && (
            <div className="td-atalhos-dica" aria-hidden="true">
              <span><kbd className="td-kbd">↑</kbd> <kbd className="td-kbd">↓</kbd> ou <kbd className="td-kbd">J</kbd> <kbd className="td-kbd">K</kbd> navegar</span>
              {habilitarSelecao && <span><kbd className="td-kbd">Espaço</kbd> selecionar</span>}
              {atalhosExtras?.map(a => (
                <span key={a.tecla}><kbd className="td-kbd">{a.tecla.toUpperCase()}</kbd> {a.rotulo}</span>
              ))}
              <span><kbd className="td-kbd">Esc</kbd> limpar</span>
            </div>
          )}
        </div>
      ) : null}
    </div>
  )
}

export type ColunaOpcionalDef = { id: string; rotulo: string }

/** Limita o conteúdo da célula a 3 linhas; o texto completo fica no title quando há corte. */
function CelulaLimitada({ children }: { children: ReactNode }) {
  const alvo = useRef<HTMLDivElement>(null)
  const [completo, setCompleto] = useState<string>()
  useLayoutEffect(() => {
    const el = alvo.current
    if (!el) return
    const medir = () => setCompleto(el.scrollHeight > el.clientHeight + 1 ? el.innerText.trim() : undefined)
    medir()
    const observador = new ResizeObserver(medir)
    observador.observe(el)
    return () => observador.disconnect()
  }, [children])
  return <div ref={alvo} className="td-celula-limitada" title={completo}>{children}</div>
}

/** Popover Radix para alternar visibilidade de colunas do TanStack Table. */
export function SeletorColunasTabela({
  colunas,
  visibilidade,
  onChange,
}: {
  colunas: ColunaOpcionalDef[]
  visibilidade: ColumnVisibilityState
  onChange: (nova: ColumnVisibilityState) => void
}) {
  const visiveis = colunas.filter(c => visibilidade[c.id] !== false).length
  return (
    <Popover.Root>
      <Popover.Trigger>
        <Button type="button" size="2" variant="soft" color="gray">
          <Columns3 size={14} aria-hidden="true" />
          Colunas ({visiveis}/{colunas.length})
        </Button>
      </Popover.Trigger>
      <Popover.Content maxWidth="260px">
        <Text as="p" size="2" weight="bold" mb="2">Mostrar colunas</Text>
        <Flex direction="column" gap="2">
          {colunas.map(c => (
            <Text as="label" size="2" key={c.id}>
              <Flex gap="2" align="center">
                <Checkbox
                  checked={visibilidade[c.id] !== false}
                  onCheckedChange={v => onChange({ ...visibilidade, [c.id]: v === true })}
                />
                {c.rotulo}
              </Flex>
            </Text>
          ))}
        </Flex>
      </Popover.Content>
    </Popover.Root>
  )
}
