---
resumo: Cadastro de contatos/clientes e processos (casos) — banco, polos, nomes e telas de Contatos e Casos.
arquivos: [db.py, polos.py, nomes.py, frontend/src/routes/casos, frontend/src/routes/contatos]
---
# Clientes, contatos e processos

**O que é:** o cadastro do escritório — contatos (perfil "cliente" ou "contato") e processos (casos) com partes, vínculos, atividades e linha do tempo.

**Onde está:**
- `RegistroClientesCasos` em [db.py](../db.py) — camada SQLite de clientes, casos, lançamentos e eventos.
- [nomes.py](../nomes.py) — normalização de nomes e saneamento em lote com desfazer (tela `administracao/NormalizarNomes.tsx`).
- [polos.py](../polos.py) — polo do cliente no processo.
- Telas: [casos/](../frontend/src/routes/casos) (`CapaProcesso`, `LinhaDoTempoCaso`, `ProcessosAConfirmar`, `AvisoProcessoParado`…) e [contatos/](../frontend/src/routes/contatos) (`ClientesLoteModal` para importação em lote).

**Regras:**
- `nomes.py` só altera nome todo em MAIÚSCULAS ou todo em minúsculas; caixa mista = digitado por gente, nunca mexe.
- O DJEN gruda CPF/CNPJ do MEI ao nome ("12.345.678 FULANA", "FULANA 12345678909"): `nomes.py::sem_documento` tira, em qualquer caixa, em cada parte do título. Nomes já gravados: tela de saneamento de nomes (prévia e desfazer).
- "Última movimentação" vem dos eventos do processo — não gravar auditoria lá (ver [[automacoes-avisos]]); na lista e no detalhe do caso vem de `db.py::_ultimas_movimentacoes`.
- Processos em rascunho (autocadastro) ficam fora de `listar_casos`.
- Campos editados à mão na capa têm origem `"manual"` e a atualização automática não os sobrescreve (o valor oficial fica em `valores_fonte`). `"Atualizar capa"` só preenche título/ação/foro vazios e preserva `pasta` e `acesso`.

**Trechos-chave** (`python scripts/cofre.py ler <ref>` mostra só a função, sem abrir o arquivo): `nomes.py::normalizar` · `nomes.py::sem_documento` · `nomes.py::precisa_normalizar` · `db.py::RegistroClientesCasos.definir_responsavel_se_vazio` · `db.py::RegistroClientesCasos.confirmar_rascunho` · `db.py::_ultimas_movimentacoes` · `db.py::RegistroClientesCasos.salvar_capa_processo`

Testes: `test_processos.py`, `test_cadastro_cliente.py`, `test_clientes_lote*.py`, `test_nomes.py`, `test_excluir_caso.py`, `test_duplicacao.py`, `test_vinculos_data.py`, `test_processo_parado.py`.

Ligações: [[INDEX]] · [[monitoramento-publicacoes]] · [[financeiro]]
