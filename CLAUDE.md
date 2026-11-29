# AstraJus — instruções para o agente

## Deploy
O deploy é **automático via GitHub Actions**. Há dois pipelines independentes:

### Frontend React/Radix (`frontend/`) — `deploy-radix.yml` ("Deploy Radix (C)")
Disparado a cada **push na branch `astrajus-radix`** (não depende de merge em `main`):
1. Verifica sintaxe Python
2. `npm ci` + `npm run build` em `frontend/`
3. Copia `frontend/dist/` via rsync para `/srv/astrajus-radix/` no VPS e recarrega o Caddy (nenhum container é reiniciado)
4. Checa `https://191-252-110-22.sslip.io/radix/`

Alterações no frontend Radix são publicadas assim que o push na `astrajus-radix` termina; acompanhe o workflow `deploy-radix.yml`.

### Interface legada (`static/`) e backend Python — `deploy.yml` ("Deploy para VPS")
Disparado por **merge/push na branch `main`**:
1. Verifica sintaxe Python e JS
2. SSH no VPS → `git pull` + `docker build` + `docker restart`
3. Checa `/healthz` para confirmar que o servidor subiu

Não é necessário nenhum comando manual de deploy. Status em:
`https://github.com/ACARVALHOSP/AstraJus/actions`

## Fluxo após cada alteração
O desenvolvimento acontece na branch `astrajus-radix`.

- **Somente frontend (`frontend/`, docs):** commit e push na `astrajus-radix`, depois verificar o workflow `deploy-radix.yml` via GitHub Actions API e reportar o resultado (success / failure). **Não** criar PR nem fazer merge em `main`.
- **Com alteração de backend (Python, `static/`, Dockerfile etc.):** após o push na `astrajus-radix`, perguntar se deve criar o PR e fazer o merge da `astrajus-radix` em `main`. Após o merge, verificar o workflow `deploy.yml` e reportar o resultado.

### Sessões em branch própria (`claude/...`) e o `/radix/`
Quando a sessão trabalha numa branch `claude/<nome>` (e não direto na `astrajus-radix`), o fluxo é:
1. Push na branch `claude/...`, PR para `main` e merge (a pedido do usuário). O `deploy.yml` publica backend, `static/` e o container, que também embute o build do `frontend/` servido pelo `server.py` (`frontend-dist`).
2. **O `/radix/` não é atualizado por esse merge**: ele só é publicado pelo `deploy-radix.yml`, disparado por push na `astrajus-radix`. Se o merge mexeu em `frontend/`, avance a `astrajus-radix` até a `main` (`git checkout -B astrajus-radix origin/main && git push origin astrajus-radix`, fast-forward) e verifique o `deploy-radix.yml`.
3. Antes de dizer que o front foi publicado, confira `git rev-list --left-right --count origin/astrajus-radix...origin/main` (esquerda = commits só na radix, direita = só na main). Direita > 0 significa que o `/radix/` está defasado.
4. Arquivo Python novo na raiz precisa entrar no `COPY` do `Dockerfile` e em `py-modules` do `pyproject.toml`, senão o container não sobe (ex.: `cnj.py`).

## Cofre de notas (`notas/`) — economia de tokens
O cofre é nosso próprio "Obsidian": `python scripts/cofre.py` abre a interface (http://127.0.0.1:8765; também em Configurações › Cofre de notas no painel, só admin, lendo direto deste computador — as notas nunca vão ao VPS) com busca, links `[[nota]]`, backlinks, grafo e edição. Ele também indexa os `.md` da raiz e de `docs/`.
1. **Antes de explorar o código**, rode `python scripts/cofre.py buscar <termos>` (devolve as seções mais relevantes de todos os `.md`, ordenadas: `arquivo#título (~tokens) — trecho`) ou leia `notas/INDEX.md` (≈300 tokens), e abra só a nota ou seção necessária. Cada nota de área traz **Trechos-chave** (`arquivo.py::funcao`): leia o código com `python scripts/cofre.py ler arquivo.py::funcao` (só aquela função/método) e, sem `::`, `ler arquivo.py` mostra o esboço do arquivo com as linhas. Em documentos `.md` grandes (`docs/referencia-tecnica.md`, `README.md`, `TODO.md`), use `ler arquivo.md` (lista os títulos com tokens) e `ler "arquivo.md#título"` (só aquela seção; título parcial e sem acento vale). **Não leia `db.py`, `server.py` nem telas `.tsx` inteiros**; se precisar de mais contexto, leia a faixa de linhas indicada no esboço. `python scripts/cofre.py links <nota>` mostra links e backlinks sem abrir arquivos.
2. `notas/mapa-backend.md`, `mapa-frontend.md` e `ferramentas-mcp.md` são **gerados** do código: nunca edite à mão; rode `python scripts/gerar_notas.py` depois de criar/renomear módulo, tela ou `@mcp.tool` (`--checar` só verifica).
3. Docs grandes (`docs/referencia-tecnica.md`, `TODO.md`, `docs/integracoes.md`): leia por seção (`ler "arquivo.md#título"`) ou use `grep`, nunca leitura inteira.
4. Nota nova: copie `notas/_modelo.md` (frontmatter `resumo:` obrigatório, é o que a busca devolve), ≤ 300 palavras, uma área por nota, registre uma linha no `INDEX.md`. Guarde só o que o código não mostra (porquês, armadilhas, decisões).
