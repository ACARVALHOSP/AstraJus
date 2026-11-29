---
resumo: Sistema de módulos liga/desliga (jurimetria, jurisprudência TJSP, caçador de alvarás, triagem) no back e no front.
arquivos: [modulos, frontend/src/modulos/registro.ts]
---
# Módulos opcionais

**O que é:** funcionalidades que o administrador liga ou desliga (tela `Modulos.tsx`), cada uma numa pasta própria.

**Onde está:**
- Backend: [modulos/](../modulos) — `registro.py`, `nucleo.py`, `contrato.py` e uma pasta por módulo com `manifest.json` (ver `modulos/README.md`).
- Frontend: [registro.ts](../frontend/src/modulos/registro.ts) acha `frontend/src/modulos/<id>/index.tsx` por glob.
- Módulos: `jurimetria` (CJPG/TJSP, perfil de magistrado), `jurisprudencia` (TJSP), `cacador_alvaras`, `triagem` (ver [[monitoramento-publicacoes]]).

**Regra:** o servidor diz quais módulos existem, estão ligados e onde aparecem no menu; módulo novo = pasta nova, sem mexer no `App`.

**Trechos-chave** (`python scripts/cofre.py ler <ref>` mostra só a função, sem abrir o arquivo): `modulos/registro.py::RegistroModulos.definir_ativo` · `modulos/registro.py::RegistroModulos.despachar_http`

Testes: `test_modulos.py`, `test_jurimetria_*.py`, `test_cacador_alvaras.py`.

Ligações: [[INDEX]] · [[frontend]]
