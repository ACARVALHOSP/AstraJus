## Agent skills

### Carbon Builder: aprovação visual

Sempre que usar a skill `carbon-builder`, apresentar um mockup e obter autorização explícita do usuário antes de alterar o frontend. Preparar a prévia em um artefato separado, preservando a aplicação até a aprovação.

### Issue tracker

Markdown local — issues e specs vivem em `.scratch/<feature>/`. See `docs/agents/issue-tracker.md`.

### Triage labels

Labels padrão (needs-triage, needs-info, ready-for-agent, ready-for-human, wontfix). See `docs/agents/triage-labels.md`.

### Domain docs

Contexto único (`CONTEXT.md` + `docs/adr/` na raiz). See `docs/agents/domain.md`.

## Cofre de notas (`notas/`) — economia de tokens
O cofre é nosso próprio "Obsidian": `python scripts/cofre.py` abre a interface (http://127.0.0.1:8765, só neste computador; as notas nunca vão ao VPS nem ao painel) com busca, links `[[nota]]`, backlinks, grafo e edição. Ele também indexa os `.md` da raiz e de `docs/`.
1. **Antes de explorar o código**, rode `python scripts/cofre.py buscar <termos>` (devolve as seções mais relevantes de todos os `.md`, ordenadas: `arquivo#título (~tokens) — trecho`) ou leia `notas/INDEX.md` (≈300 tokens), e abra só a nota ou seção necessária. Cada nota de área traz **Trechos-chave** (`arquivo.py::funcao`): leia o código com `python scripts/cofre.py ler arquivo.py::funcao` (só aquela função/método) e, sem `::`, `ler arquivo.py` mostra o esboço do arquivo com as linhas. Em documentos `.md` grandes (`docs/referencia-tecnica.md`, `README.md`, `TODO.md`), use `ler arquivo.md` (lista os títulos com tokens) e `ler "arquivo.md#título"` (só aquela seção; título parcial e sem acento vale). **Não leia `db.py`, `server.py` nem telas `.tsx` inteiros**; se precisar de mais contexto, leia a faixa de linhas indicada no esboço. `python scripts/cofre.py links <nota>` mostra links e backlinks sem abrir arquivos.
2. `notas/mapa-backend.md`, `mapa-frontend.md` e `ferramentas-mcp.md` são **gerados** do código: nunca edite à mão; rode `python scripts/gerar_notas.py` depois de criar/renomear módulo, tela ou `@mcp.tool` (`--checar` só verifica).
3. Docs grandes (`docs/referencia-tecnica.md`, `TODO.md`, `docs/integracoes.md`): leia por seção (`ler "arquivo.md#título"`) ou use `grep`, nunca leitura inteira.
4. Nota nova: copie `notas/_modelo.md` (frontmatter `resumo:` obrigatório, é o que a busca devolve), ≤ 300 palavras, uma área por nota, registre uma linha no `INDEX.md`. Guarde só o que o código não mostra (porquês, armadilhas, decisões).
5. Ao fim de cada tarefa que mexa em código, rode `python scripts/gerar_notas.py --checar` (também acusa referência `arquivo::função` quebrada nas notas) e commite os mapas regenerados. No Claude Code isso é automático (hook em `.claude/settings.json`); em outra harness, rode à mão ou num `pre-commit`.
