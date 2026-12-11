---
resumo: Cada módulo Python da raiz — o que faz, tamanho e teste.
---
<!-- gerado por scripts/gerar_notas.py — não editar à mão -->

# Mapa do backend

Módulos Python da raiz: 1ª linha da docstring · nº de linhas.

- [_util.py](../_util.py) (30) — —
- [agenda_atividades.py](../agenda_atividades.py) (314) — Vínculo opcional Calendar/atividade: operações persistidas e reconciliação por ID. · teste: [test_agenda_atividades.py](../test_agenda_atividades.py)
- [asaas_integracao.py](../asaas_integracao.py) (233) — Integração com a API do Asaas (gateway de pagamentos: boleto, Pix, cartão).
- [autocadastro.py](../autocadastro.py) (172) — Autocadastro de processos como rascunho: para publicação de processo ainda não cadastrado cujas partes reconhecem · teste: [test_autocadastro.py](../test_autocadastro.py)
- [automacoes.py](../automacoes.py) (511) — Configuração das rotinas automáticas: interruptor, parâmetros e histórico de alterações. · teste: [test_automacoes.py](../test_automacoes.py)
- [cnj.py](../cnj.py) (82) — Número único de processo (Resolução CNJ 65/2008): análise, dígito verificador e tribunal. · teste: [test_cnj.py](../test_cnj.py)
- [contratos_honorarios.py](../contratos_honorarios.py) (479) — Contratos de honorários: rascunho, prévia das parcelas e geração no Financeiro. · teste: [test_contratos_honorarios.py](../test_contratos_honorarios.py)
- [db.py](../db.py) (3388) — Camada SQLite do cnj-processual: usuários, monitoramentos, clientes, casos.
- [deploy_token_admin.py](../deploy_token_admin.py) (69) — Finaliza a migração da credencial administrativa no host do deploy, sem expor segredos. · teste: [test_deploy_token_admin.py](../test_deploy_token_admin.py)
- [documentos.py](../documentos.py) (578) — Modelos de documento (DOCX com {{variáveis}}), geração em DOCX/PDF e envio para assinatura na ZapSign. · teste: [test_documentos.py](../test_documentos.py)
- [dossie_prazo.py](../dossie_prazo.py) (204) — Dossiê do prazo: registro da diligência de um prazo, com impressão digital e data do servidor. · teste: [test_dossie_prazo.py](../test_dossie_prazo.py)
- [emails_html.py](../emails_html.py) (111) — Layout HTML dos e-mails do AstraJus (token, avisos de monitoramento, atividades e prazos).
- [escritorio.py](../escritorio.py) (207) — Perfil do escritório (nome, documento, contato, endereço, advogado responsável e logo). · teste: [test_escritorio.py](../test_escritorio.py)
- [financeiro_juridico.py](../financeiro_juridico.py) (95) — Resumos do financeiro jurídico: por processo (honorários, custas, repasses) e inadimplência. · teste: [test_financeiro_juridico.py](../test_financeiro_juridico.py)
- [google_integracao.py](../google_integracao.py) (272) — APIs Google para Drive institucional e Calendar individual.
- [helpers_http.py](../helpers_http.py) (30) — Ajuda comum aos testes HTTP que chamam o middleware ASGI diretamente.
- [horas.py](../horas.py) (345) — Horas trabalhadas por processo: lançamento manual, cronômetro, valor por hora, relatório e faturamento. · teste: [test_horas.py](../test_horas.py)
- [integracoes.py](../integracoes.py) (506) — Configurações de serviços cifradas, versionadas e auditadas em SQLite. · teste: [test_integracoes.py](../test_integracoes.py)
- [integracoes_http.py](../integracoes_http.py) (260) — Rotas administrativas de integrações; segredos nunca retornam ao navegador.
- [monitoramento_runtime.py](../monitoramento_runtime.py) (172) — Coleta e entregas duráveis. Datas legadas sem fuso são interpretadas como UTC.
- [nomes.py](../nomes.py) (170) — Normalização de nomes (clientes e títulos de processo) e saneamento em lote com desfazer. · teste: [test_nomes.py](../test_nomes.py)
- [notificacoes.py](../notificacoes.py) (408) — Outbox e feed individual. Eventos guardam referências, nunca inteiro teor ou tokens. · teste: [test_notificacoes.py](../test_notificacoes.py)
- [polos.py](../polos.py) (99) — Quem é "nosso cliente" numa parte de processo ou publicação, e em que polo ele está. · teste: [test_polos.py](../test_polos.py)
- [prazos_contraprova.py](../prazos_contraprova.py) (194) — Contraprova de prazo: recalcula, por uma segunda implementação, o prazo que a tela de prazos lançou. · teste: [test_prazos_contraprova.py](../test_prazos_contraprova.py)
- [regras_prazo.py](../regras_prazo.py) (846) — Regras de sugestão de prazos por assunto, classe, tipo de publicação e palavras-chave. · teste: [test_regras_prazo.py](../test_regras_prazo.py)
- [regras_responsavel.py](../regras_responsavel.py) (221) — Regras de distribuição de responsável: quem deve cuidar de um processo, segundo regras que o administrador escreve. · teste: [test_regras_responsavel.py](../test_regras_responsavel.py)
- [server.py](../server.py) (8950) — Servidor MCP "cnj-processual": consulta processual judicial brasileira via APIs públicas do CNJ.
- [tpu.py](../tpu.py) (84) — Tabelas Processuais Unificadas (TPU) do CNJ: classes, assuntos e movimentos, consultadas offline. · teste: [test_tpu.py](../test_tpu.py)
- [triagem.py](../triagem.py) (373) — Triagem de publicações com um modelo de decisão (Jev, da TypeSafe AI). · teste: [test_triagem.py](../test_triagem.py)
- [usuarios_admin.py](../usuarios_admin.py) (819) — Perfis estruturados e administração de usuários, compatíveis com dados legados. · teste: [test_usuarios_admin.py](../test_usuarios_admin.py)
