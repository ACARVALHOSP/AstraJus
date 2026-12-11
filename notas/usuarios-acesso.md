---
resumo: Usuários, perfis, permissões por rota e a credencial administrativa (token com hash SHA-256).
arquivos: [usuarios_admin.py, escritorio.py, deploy_token_admin.py, frontend/src/routes/Acesso.tsx]
---
# Usuários e acesso

**Onde está:**
- [usuarios_admin.py](../usuarios_admin.py) — perfis estruturados, `permissoes_efetivas`, `exigencia_rota`/`liberar_rota`, token admin.
- [deploy_token_admin.py](../deploy_token_admin.py) — finaliza a migração da credencial no host do deploy.
- Telas: `Acesso.tsx`, `Administracao.tsx` (`administracao/perfis.ts`; prop `modo`: `cadastros` = Administração com Usuários/Escritório, `avancado` = Configurações Avançadas com Integrações/Automações/Banco/Históricos; links `#/administracao?aba=<aba avançada>` redirecionam), `PerfilDialogo`, `ContaUsuario`.
- [escritorio.py](../escritorio.py) — perfil do escritório (uma linha, id=1) e logo (tabela à parte, BLOB). Rotas `/admin/escritorio/...` em `usuarios_admin.tratar` (só administrador); tela `administracao/EscritorioAdmin.tsx`.

**Regras:**
- Perfil do escritório: documento, telefone e CEP vão ao banco só com dígitos; a logo é validada pelo conteúdo (PNG/JPEG, ≤ 1 MB) e o navegador a reduz antes de enviar; cada alteração grava só os **nomes** dos campos em `usuarios_auditoria`.
- Credencial administrativa: só o hash SHA-256 vai ao banco (`credencial_administrativa`); o token aparece uma vez (`--gerar-token-admin`). Gerar outro invalida o anterior. `CNJ_MCP_ADMIN_TOKEN` serve só à importação inicial.
- No frontend, só o 401 apaga o token salvo; falha passageira reconecta sozinha.
- Compatível com dados legados de `usuarios.json` (fora do git).

**Trechos-chave** (`python scripts/cofre.py ler <ref>` mostra só a função, sem abrir o arquivo): `usuarios_admin.py::permissoes_efetivas` · `usuarios_admin.py::exigencia_rota` · `usuarios_admin.py::validar_token_admin` · `usuarios_admin.py::gerar_token_admin`

Testes: `test_escritorio.py`, `frontend/tests/escritorio.test.mjs`, `test_usuarios_admin.py`, `test_usuarios_acoes.py`, `test_permissoes.py`, `test_perfil_sessao.py`, `test_deploy_token_admin.py`.

Ligações: [[INDEX]] · [[CONTEXT]]
