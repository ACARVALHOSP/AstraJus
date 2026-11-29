---
resumo: Usuários, perfis, permissões por rota e a credencial administrativa (token com hash SHA-256).
arquivos: [usuarios_admin.py, deploy_token_admin.py, frontend/src/routes/Acesso.tsx]
---
# Usuários e acesso

**Onde está:**
- [usuarios_admin.py](../usuarios_admin.py) — perfis estruturados, `permissoes_efetivas`, `exigencia_rota`/`liberar_rota`, token admin.
- [deploy_token_admin.py](../deploy_token_admin.py) — finaliza a migração da credencial no host do deploy.
- Telas: `Acesso.tsx`, `Administracao.tsx` (`administracao/perfis.ts`), `PerfilDialogo`, `ContaUsuario`.

**Regras:**
- Credencial administrativa: só o hash SHA-256 vai ao banco (`credencial_administrativa`); o token aparece uma vez (`--gerar-token-admin`). Gerar outro invalida o anterior. `CNJ_MCP_ADMIN_TOKEN` serve só à importação inicial.
- No frontend, só o 401 apaga o token salvo; falha passageira reconecta sozinha.
- Compatível com dados legados de `usuarios.json` (fora do git).

**Trechos-chave** (`python scripts/cofre.py ler <ref>` mostra só a função, sem abrir o arquivo): `usuarios_admin.py::permissoes_efetivas` · `usuarios_admin.py::exigencia_rota` · `usuarios_admin.py::validar_token_admin` · `usuarios_admin.py::gerar_token_admin`

Testes: `test_usuarios_admin.py`, `test_usuarios_acoes.py`, `test_permissoes.py`, `test_perfil_sessao.py`, `test_deploy_token_admin.py`.

Ligações: [[INDEX]] · [[CONTEXT]]
