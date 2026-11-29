---
resumo: Onde vive o cálculo de prazos e o Prazo Blindado (contraprova + dossiê com SHA-256).
arquivos: [regras_prazo.py, prazos_contraprova.py, dossie_prazo.py, frontend/src/routes/publicacoes-oab]
---
# Prazos e Prazo Blindado

**O que é:** a tela de publicações sugere e lança prazos; o Prazo Blindado confere esse cálculo e registra a diligência.

**Onde está:**
- [regras_prazo.py](../regras_prazo.py) — regras de sugestão por assunto, classe, tipo de publicação e palavras-chave (tela [RegrasPrazo.tsx](../frontend/src/routes/RegrasPrazo.tsx)).
- [prazos_contraprova.py](../prazos_contraprova.py) — marco 1: recalcula o prazo por uma segunda implementação e gera o selo de conferência.
- [dossie_prazo.py](../dossie_prazo.py) — marco 2: dossiê do prazo com impressão digital SHA-256 e data do servidor.
- Frontend: [publicacoes-oab/](../frontend/src/routes/publicacoes-oab) (`BuscaPrazo`, `CalendarioForense`, `imprimirDemonstrativoPrazo`).
- Feriados: pasta [feriados_forenses/](../feriados_forenses).

**Regras:** a contraprova é independente de propósito — não reaproveitar a função de cálculo da tela nela.

**Trechos-chave** (`python scripts/cofre.py ler <ref>` mostra só a função, sem abrir o arquivo): `prazos_contraprova.py::contar_prazo` · `prazos_contraprova.py::verificar` · `dossie_prazo.py::coletar` · `dossie_prazo.py::montar_docx` · `regras_prazo.py::validar_regra`

Testes: `test_regras_prazo*.py`, `test_prazos_contraprova.py`, `test_dossie_prazo.py`, `test_prazos.mjs`.

Ligações: [[INDEX]] · [[mapa-backend]]
