---
resumo: Modelos DOCX com {{variáveis}}, geração DOCX/PDF via LibreOffice e assinatura pela ZapSign.
arquivos: [documentos.py, frontend/src/routes/Documentos.tsx]
---
# Documentos e assinatura

**Fluxo:** modelo DOCX com `{{cliente_nome}}`, `{{poderes}}`… → campos preenchidos com dados do contato/processo (editáveis) → DOCX + PDF (LibreOffice) → envio à ZapSign → webhook (ou "atualizar") traz o assinado.

**Onde está:** [documentos.py](../documentos.py) e [Documentos.tsx](../frontend/src/routes/Documentos.tsx). Modelos de exemplo em `modelos_exemplo/`.

**Decisões:** os arquivos ficam no próprio banco (BLOB), junto do cadastro — não em disco.

**Armadilhas:** a conversão em PDF depende do LibreOffice instalado no container.

**Trechos-chave** (`python scripts/cofre.py ler <ref>` mostra só a função, sem abrir o arquivo): `documentos.py::preencher` · `documentos.py::enviar_para_assinatura` · `documentos.py::converter_pdf`

Testes: `test_documentos.py`, `test_documentos_http.py`.

Ligações: [[INDEX]] · [[integracoes]] · [[prazos]] (o dossiê do prazo também gera DOCX)
