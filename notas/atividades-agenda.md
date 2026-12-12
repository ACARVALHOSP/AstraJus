---
resumo: Atividades e prazos dos processos, agenda e vínculo opcional com o Google Calendar.
arquivos: [agenda_atividades.py, google_integracao.py, frontend/src/routes/atividades]
---
# Atividades e agenda

**O que é:** tarefas e prazos ligados aos processos, vistos em lista (Atividades) e calendário (Agenda), com espelho opcional no Google Calendar de cada pessoa.

**Onde está:**
- [agenda_atividades.py](../agenda_atividades.py) — vínculo atividade ↔ evento do Calendar: operações persistidas e reconciliação por ID.
- [google_integracao.py](../google_integracao.py) — chamadas ao Calendar (`criar/atualizar/cancelar_evento_vinculado`, Meet).
- Telas: `Atividades.tsx` + [atividades/](../frontend/src/routes/atividades) (inclui `contraprova.tsx` e `dossie.ts` do [[prazos]]), `Agenda.tsx`, `MinhaAgendaGoogle`.

**Regras:**
- Nenhuma transação SQLite fica aberta durante acesso ao Google.
- Um lease impede dois processadores ao mesmo tempo; IDs estáveis e ETags tornam a retomada segura após interrupção.
- **Sem processo:** `caso_id = 'sem-processo'` (`db.CASO_SEM_PROCESSO`), que não existe em `casos`; por isso `caso_atividades.caso_id` não tem FK (migração `_migrar_atividades_sem_processo`) e o POST valida o processo. Um caso/cliente fictício foi descartado: vazaria em listas, numeração e buscas. No sino, o feed aceita `e.caso_id='sem-processo'` e o clique abre a atividade em modal (`CentralNotificacoes.tsx`).
- **Avisar cliente** (reunião/audiência, `AvisoClienteAtividade.tsx`): WhatsApp é só link `wa.me` com o texto (não há API); e-mail sai por `_smtp_do_ambiente` (Brevo/SMTP) via `/casos/<id>/atividades/<aid>/aviso`.

**Trechos-chave** (`python scripts/cofre.py ler <ref>` mostra só a função, sem abrir o arquivo): `agenda_atividades.py::processar` · `agenda_atividades.py::sincronizar` · `google_integracao.py::criar_evento_vinculado`

Testes: `test_agenda_atividades.py`, `test_atividades_globais.py`, `test_alertas_prazo.py`.

Ligações: [[INDEX]] · [[integracoes]] · [[prazos]]
