---
resumo: Configuração cifrada de serviços externos (Google, Asaas, ZapSign, SMTP) e o fluxo OAuth do Google.
arquivos: [integracoes.py, integracoes_http.py, google_integracao.py]
---
# Integrações

**O que é:** cadastro administrativo dos serviços externos, com segredos cifrados, versionados e auditados.

**Onde está:**
- [integracoes.py](../integracoes.py) — armazenamento cifrado (Fernet) no SQLite.
- [integracoes_http.py](../integracoes_http.py) — rotas administrativas e OAuth Google (`iniciar_google`, `callback`).
- [google_integracao.py](../google_integracao.py) — Drive institucional e Calendar individual; recebe as credenciais do chamador.
- Telas: `Integracoes.tsx`, `administracao/IntegracoesAdmin.tsx`. Detalhes de cada serviço em [[docs/integracoes|integrações]].

**Regras:**
- A chave de cifragem é infraestrutura: `CNJ_INTEGRACOES_CHAVE`, fora do banco.
- Segredos **nunca** voltam ao navegador.
- Um escritório só por implantação — não é multi-tenant.
- `RegistroIntegracaoGoogle` (db.py) é legado, mantido para migração.

**Trechos-chave** (`python scripts/cofre.py ler <ref>` mostra só a função, sem abrir o arquivo): `integracoes.py::Cofre.ativar` · `integracoes.py::Cofre.valor` · `integracoes_http.py::callback`

Testes: `test_integracoes.py`, `test_pasta_drive.py`, `test_brevo.py`.

Ligações: [[INDEX]] · [[financeiro]] · [[atividades-agenda]] · [[documentos]]
