---
resumo: Porta de entrada do cofre de notas do AstraJus. Ler isto primeiro; abrir só a nota necessária.
---
# AstraJus — índice

> Regra de economia: leia este índice, escolha **uma** nota, abra-a. Para docs grandes, use `grep` em vez de ler inteiro.

## Mapas gerados do código (sempre atuais — `python scripts/gerar_notas.py`)
- [[mapa-backend]] — cada módulo Python: o que faz, tamanho, teste correspondente
- [[mapa-frontend]] — telas React/Radix e módulos opcionais
- [[ferramentas-mcp]] — ferramentas `@mcp.tool` do `server.py`

## Áreas (notas curtas, escritas à mão)
- [[consultas-cnj]] — DataJud, DJEN, TPU, número CNJ, ferramentas MCP
- [[monitoramento-publicacoes]] — monitoramento DJEN, captura por OAB, triagem, autocadastro
- [[prazos]] — Prazo Blindado: regras, contraprova, dossiê
- [[clientes-processos]] — contatos, clientes, casos, polos, nomes
- [[atividades-agenda]] — atividades, agenda, Google Calendar
- [[financeiro]] — lançamentos, contratos de honorários, horas, Asaas
- [[documentos]] — modelos DOCX, PDF, assinatura ZapSign
- [[integracoes]] — segredos cifrados, OAuth Google
- [[usuarios-acesso]] — perfis, permissões, credencial admin
- [[automacoes-avisos]] — rotinas, regras de responsável, notificações, e-mails
- [[modulos-opcionais]] — jurimetria, jurisprudência, caçador de alvarás
- [[frontend]] — React/Radix, padrões visuais, interface legada
- [[deploy]] — pipelines, branches, armadilhas do container

## Documentos de referência da raiz (grandes: preferir grep)
- [[CONTEXT]] — glossário do domínio (≈5 KB)
- [[PRODUCT]] — visão de produto (≈6 KB)
- [[DESIGN]] — padrões visuais (≈4 KB)
- [[TODO]] — pendências (≈12 KB)
- [[docs/referencia-tecnica|referência técnica]] — rotas, banco, ambiente (≈26 KB, **só grep**)
- [[docs/integracoes|integrações]] — Asaas, Google, ZapSign, SMTP (≈12 KB)
- [[CLAUDE]] — deploy e fluxo de branches

## Ler código sem abrir o arquivo
`python scripts/cofre.py ler <arquivo>` lista funções e linhas (ou títulos, em `.md`); `ler <arquivo>::<função>` mostra só o trecho de código e `ler "<arquivo.md>#<título>"` só a seção do documento; `buscar <termos>` ranqueia seções. As notas de área indicam as funções-chave; `python scripts/gerar_notas.py --checar` avisa se uma referência deixou de existir.

## Como criar nota nova
Copie [[_modelo]], ≤ 300 palavras, uma área por nota, e acrescente uma linha aqui.
