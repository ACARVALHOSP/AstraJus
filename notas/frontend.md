---
resumo: Arquitetura e padrões do frontend React/Radix (frontend/) e da interface legada (static/).
arquivos: [frontend/src/App.tsx, frontend/src/api, DESIGN.md]
---
# Frontend

**Duas interfaces:**
- `frontend/` — React + Radix Themes + TanStack Query; publicada em `/radix/` pelo `deploy-radix.yml` e também embutida no container (`frontend-dist`).
- `static/` — interface legada, publicada com o backend (`deploy.yml`).

**Onde está:** telas em `frontend/src/routes` ([[mapa-frontend]]); acesso à API em `frontend/src/api` (`requisitar`, `queryClient`, `useFiltrosUrl`); utilidades em `frontend/src/utils`.

**Padrões visuais (decididos):**
- Callouts na largura do texto; botões `size="2"`; cards e tabelas sempre `variant="surface"`.
- Reaproveitar componentes da casa: `CabecalhoPagina`, `TabelaResponsiva`, `LinhaFiltros`, `CampoData`, `Carregamento`, `Avisos`.
- Mais em [[DESIGN]].

**Nomes de partes e títulos de processo (regra):**
- Título de processo em lista, cartão, seletor, aviso ou `aria-label`: sempre `tituloProcesso(titulo)`; parte avulsa: `formatarNomeExibicao`. O DJEN manda caixa quebrada ("FáTIMA", "AçãO"), então texto cru nunca vai para a tela.
- Por polo, até `MAX_PARTES_POR_POLO` (2) partes aparecem; acima disso, `resumirPartes` mostra uma e "e mais N", com o cliente do escritório à vista. A lista completa só na capa do processo e no detalhe da publicação.

**Armadilhas:** `confirmarSaida` (em `AlteracoesPendentes`) protege formulários com edição não salva — usar em telas de cadastro.

**Trechos-chave** (`python scripts/cofre.py ler <ref>` mostra só a função, sem abrir o arquivo): `frontend/src/AlteracoesPendentes.tsx::confirmarSaida` · `frontend/src/CabecalhoPagina.tsx::CabecalhoPagina` · `frontend/src/utils/formatadores.ts::tituloProcesso` · `frontend/src/utils/formatadores.ts::resumirPartes`

Testes: `test_prazos.mjs`, `test_interface.py` e os `*.cjs` da raiz.

Ligações: [[INDEX]] · [[deploy]] · [[modulos-opcionais]]
