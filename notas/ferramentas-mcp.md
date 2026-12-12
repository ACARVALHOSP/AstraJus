---
resumo: Ferramentas @mcp.tool do server.py com linha e descrição.
---
<!-- gerado por scripts/gerar_notas.py — não editar à mão -->

# Ferramentas MCP

Funções `@mcp.tool` em [server.py](../server.py): linha · 1ª linha da docstring.

- `status_apis` (L601) — Retorna o estado atual dos circuit breakers do DataJud e do DJEN.
- `consultar_processo_datajud` (L670) — Consulta metadados de um processo judicial (classe, órgão julgador, data de ajuizamento,
- `buscar_processos_datajud` (L1117) — Busca processos no DataJud por classe, órgão julgador e/ou assunto (códigos das Tabelas
- `consultar_movimentos_datajud` (L1227) — Consulta só as movimentações de um processo no DataJud, opcionalmente apenas as POSTERIORES a
- `consultar_tpu` (L1314) — Consulta as Tabelas Processuais Unificadas (TPU) do CNJ, que dão código, nome e hierarquia padronizados
- `consultar_publicacoes_djen` (L1368) — Consulta publicações e intimações no Diário de Justiça Eletrônico Nacional (DJEN), via
- `consultar_processo_unificado` (L1628) — Combina DataJud (capa + movimentos) e DJEN (partes e advogados) do mesmo processo em um
- `buscar_feriados_forenses` (L1950) — Feriados forenses para um município/comarca e ano, usado para calcular prazos processuais
- `baixar_certidao_djen` (L2123) — Baixa a certidão em PDF de uma publicação do DJEN e salva em arquivo temporário local.
- `monitorar_publicacoes` (L3184) — Cria um Monitoramento: acompanha um processo e/ou uma OAB e avisa por e-mail (resumo + link
- `listar_monitoramentos` (L3220) — Lista os Monitoramentos ativos do usuário autenticado.
- `renovar_monitoramento` (L3234) — Renova por 180 dias preservando ID, coleta e entregas do usuário autenticado.
- `remover_monitoramento` (L3244) — Remove um Monitoramento do usuário autenticado.
