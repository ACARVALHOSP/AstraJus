---
resumo: Consultas às APIs públicas do CNJ (DataJud, DJEN), TPU offline, número CNJ e as ferramentas MCP.
arquivos: [server.py, cnj.py, tpu.py, db.py]
---
# Consultas CNJ (DataJud, DJEN, TPU)

**O que é:** o núcleo original do projeto — servidor MCP e painel que consultam processos no DataJud e publicações no DJEN.

**Onde está:**
- [server.py](../server.py) — as ferramentas MCP (lista em [[ferramentas-mcp]]) e os circuit breakers do DataJud e do DJEN (`status_apis`).
- [cnj.py](../cnj.py) — fonte única do número CNJ (NNNNNNN-DD.AAAA.J.TR.OOOO). Pontos de entrada usam `validar_cnj`; `tribunal_do_numero` só infere a sigla.
- [tpu.py](../tpu.py) — classes, assuntos e movimentos offline em `tpu_dados/*.json` (gerados por `scripts/gerar_tpu.py`); dá a hierarquia e o código para filtros.
- `CacheDataJud` em [db.py](../db.py).
- Telas: `Processo.tsx`, `Publicacoes.tsx`, `PublicacoesOab.tsx` (ver [[mapa-frontend]]).

**Regras:** `consultar_processo_unificado` junta DataJud (capa + movimentos) com DJEN (partes e advogados). Feriados forenses alimentam [[prazos]].

**Trechos-chave** (`python scripts/cofre.py ler <ref>` mostra só a função, sem abrir o arquivo): `cnj.py::validar_cnj` · `cnj.py::dv_valido` · `tpu.py::buscar` · `server.py::consultar_processo_unificado` · `server.py::status_apis`

Testes: `test_cnj.py`, `test_tpu.py`, `test_datajud_*.py`, `test_capa_fontes.py`.

Ligações: [[INDEX]] · [[monitoramento-publicacoes]]
