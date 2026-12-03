---
resumo: Ferramentas @mcp.tool do server.py com linha e descrição.
---
<!-- gerado por scripts/gerar_notas.py — não editar à mão -->

# Ferramentas MCP

Funções `@mcp.tool` em [server.py](../server.py): linha · 1ª linha da docstring.

- `status_apis` (L535) — Retorna o estado atual dos circuit breakers do DataJud e do DJEN.
- `consultar_processo_datajud` (L602) — Consulta metadados de um processo judicial (classe, órgão julgador, data de ajuizamento,
- `buscar_processos_datajud` (L1030) — Busca processos no DataJud por classe, órgão julgador e/ou assunto (códigos das Tabelas
- `consultar_movimentos_datajud` (L1139) — Consulta só as movimentações de um processo no DataJud, opcionalmente apenas as POSTERIORES a
- `consultar_tpu` (L1214) — Consulta as Tabelas Processuais Unificadas (TPU) do CNJ, que dão código, nome e hierarquia padronizados
- `consultar_publicacoes_djen` (L1268) — Consulta publicações e intimações no Diário de Justiça Eletrônico Nacional (DJEN), via
- `consultar_processo_unificado` (L1511) — Combina DataJud (capa + movimentos) e DJEN (partes e advogados) do mesmo processo em um
- `buscar_feriados_forenses` (L1812) — Feriados forenses para um município/comarca e ano, usado para calcular prazos processuais
- `baixar_certidao_djen` (L1985) — Baixa a certidão em PDF de uma publicação do DJEN e salva em arquivo temporário local.
- `monitorar_publicacoes` (L3047) — Cria um Monitoramento: acompanha um processo e/ou uma OAB e avisa por e-mail (resumo + link
- `listar_monitoramentos` (L3083) — Lista os Monitoramentos ativos do usuário autenticado.
- `renovar_monitoramento` (L3097) — Renova por 180 dias preservando ID, coleta e entregas do usuário autenticado.
- `remover_monitoramento` (L3107) — Remove um Monitoramento do usuário autenticado.
