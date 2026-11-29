---
resumo: Financeiro jurídico — lançamentos, contratos de honorários, horas trabalhadas e cobranças Asaas.
arquivos: [financeiro_juridico.py, contratos_honorarios.py, horas.py, asaas_integracao.py]
---
# Financeiro, honorários e horas

**Onde está:**
- [financeiro_juridico.py](../financeiro_juridico.py) — resumos por processo (honorários, custas, repasses) e inadimplência. Funções puras sobre a lista de lançamentos.
- [contratos_honorarios.py](../contratos_honorarios.py) — contrato nasce rascunho; ao ativar, gera entrada + grupo de parcelas no Financeiro.
- [horas.py](../horas.py) — lançamento manual, cronômetro, tarifa por pessoa, faturamento.
- [asaas_integracao.py](../asaas_integracao.py) — boleto, Pix, cartão (tela `Pagamentos.tsx`).
- Telas: `Financeiro.tsx`, `Horas.tsx`, `Pagamentos.tsx`; componente `PreviaParcelas`.

**Regras/decisões:**
- Ativação do contrato é uma transação só: falha não deixa lançamento solto nem contrato pela metade.
- O valor/hora é **copiado** no lançamento ao criar: mudar a tarifa não altera horas antigas. Hora faturada fica travada.
- `asaas_integracao.py` não conhece caso/cliente nem onde a chave fica; `server.py` passa o cliente HTTP e a api_key.

**Trechos-chave** (`python scripts/cofre.py ler <ref>` mostra só a função, sem abrir o arquivo): `horas.py::Repositorio.criar` · `horas.py::Repositorio.definir_tarifa` · `horas.py::Repositorio.faturar` · `contratos_honorarios.py::Repositorio.ativar` · `financeiro_juridico.py::inadimplencia` · `asaas_integracao.py::criar_cobranca`

Testes: `test_financeiro_juridico.py`, `test_contratos_honorarios.py`, `test_horas*.py`, `test_pagamentos_painel.py`, `test_preferencias_cobrancas.py`.

Ligações: [[INDEX]] · [[integracoes]] · [[clientes-processos]]
