---
resumo: Como o código chega ao VPS — dois pipelines (radix e main), branches e cuidado com arquivo Python novo.
arquivos: [CLAUDE.md, Dockerfile, pyproject.toml]
---
# Deploy e branches

Resumo do [[CLAUDE]] (que é a fonte oficial):
- Push na `astrajus-radix` → `deploy-radix.yml` publica `frontend/dist` em `/srv/astrajus-radix/` (`/radix/`). Nenhum container reinicia.
- Merge na `main` → `deploy.yml`: `git pull` + `docker build` + restart no VPS, checa `/healthz`.
- Mudança só de frontend/docs: push na radix, sem PR. Com backend: perguntar antes de PR/merge na `main`.
- `/radix/` está defasado se `git rev-list --left-right --count origin/astrajus-radix...origin/main` tiver direita > 0.

**Armadilha:** arquivo Python novo na raiz precisa entrar no `COPY` do `Dockerfile` e em `py-modules` do `pyproject.toml`, senão o container não sobe.

**VPS:** SSH como `admin` (root dispara fail2ban), com sudo.

Ligações: [[INDEX]] · [[frontend]]
