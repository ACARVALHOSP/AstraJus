---
resumo: Monitoramento recorrente no DJEN, captura por OAB, triagem com Jev e autocadastro de processos em rascunho.
arquivos: [monitoramento_runtime.py, triagem.py, autocadastro.py, polos.py, db.py]
---
# Monitoramento e publicações

**O que é:** acompanhamento de processo/OAB no DJEN (a cada 6 h; OAB a cada 24 h), com aviso por e-mail. Limite de 5 por usuário; expira após 180 dias sem publicação nova. Definição completa em [[CONTEXT]].

**Onde está:**
- [monitoramento_runtime.py](../monitoramento_runtime.py) — coleta e entregas duráveis; datas sem fuso = UTC.
- `RegistroMonitoramentos` e `RegistroPublicacoesOAB` em [db.py](../db.py).
- [polos.py](../polos.py) — quem é "nosso cliente" numa parte e em que polo.
- [autocadastro.py](../autocadastro.py) — processo novo vira **rascunho** quando reconhece exatamente um cliente.
- [triagem.py](../triagem.py) — classificação com o Jev (TypeSafe AI).
- Telas: `Monitoramentos.tsx`, `PublicacoesOab.tsx` + `publicacoes-oab/`.

**Regras/decisões:**
- Reconhecimento de cliente é estrito (CPF/CNPJ ou nome completo igual). Homônimo não avisa: melhor não avisar que avisar errado.
- Autocadastro nunca cria cliente nem mexe em processo existente; rascunho fica fora de listas, buscas e alertas.
- Triagem só **sugere**: nada é criado, tratado ou escondido por ela; o texto vai anonimizado (`anonimizar`).
- Vincular publicação a processo não a marca como tratada.
- Coleta incremental: a primeira captura por OAB traz todo o histórico (`historico_completo` no estado `:oab`); depois só desde o checkpoint − 2 dias. O DJEN limita ~20 req/min por IP: no 429 o cliente espera e repete.

**Armadilhas:** SMTP não garante "exatamente uma vez": queda entre envio e commit pode repetir e-mail.

**Trechos-chave** (`python scripts/cofre.py ler <ref>` mostra só a função, sem abrir o arquivo): `monitoramento_runtime.py::Repositorio.executar` · `monitoramento_runtime.py::Repositorio.ingerir` · `polos.py::cliente_da_parte` · `polos.py::destino_da_publicacao` · `triagem.py::anonimizar` · `autocadastro.py::Autocadastro.executar` · `server.py::_autocadastrar_rascunhos`

Testes: `test_monitoramento_confiavel.py`, `test_triagem.py`, `test_autocadastro.py`, `test_polos*.py`, `test_publicacoes_filtros.py`, `test_origem_djen.py`.

Ligações: [[INDEX]] · [[prazos]] · [[automacoes-avisos]]
