---
resumo: Rotinas automáticas (liga/desliga e parâmetros), regras de responsável, notificações e e-mails HTML.
arquivos: [automacoes.py, regras_responsavel.py, notificacoes.py, emails_html.py]
---
# Automações, responsáveis e avisos

**Onde está:**
- [automacoes.py](../automacoes.py) — catálogo de rotinas (`CATALOGO`); só o que o admin muda vai para `automacoes_config`, com histórico. Rotinas novas moram aqui, não no `server.py`.
- [regras_responsavel.py](../regras_responsavel.py) — distribui responsável por regras do admin; tela `administracao/RegrasResponsavel.tsx`.
- [notificacoes.py](../notificacoes.py) — outbox e feed individual (`CentralNotificacoes` no front).
- [emails_html.py](../emails_html.py) — layout dos e-mails.

**Regras/decisões:**
- Sem registro de configuração, vale o padrão do catálogo (rotina ligada). A execução continua em `monitoramento_runtime` e consulta `ativa`.
- Regras de responsável: de cima para baixo, a primeira que casa com pessoa ativa vence; nunca sobrescreve responsável definido (`definir_responsavel_se_vazio`). Auditoria em `regras_responsavel_aplicacoes`, **não** nos eventos do processo (eles calculam a "última movimentação").
- Notificações guardam referências, nunca inteiro teor nem tokens.
- E-mail é feito para cliente de e-mail: tabelas, estilo inline, 560 px, texto puro junto.

**Trechos-chave** (`python scripts/cofre.py ler <ref>` mostra só a função, sem abrir o arquivo): `automacoes.py::avisar_processos_parados` · `regras_responsavel.py::resolver_responsavel` · `regras_responsavel.py::aplicar` · `notificacoes.py::registrar_evento`

Testes: `test_automacoes.py`, `test_regras_responsavel.py`, `test_notificacoes*.py`, `test_resumo_publicacoes.py`.

Ligações: [[INDEX]] · [[monitoramento-publicacoes]]
