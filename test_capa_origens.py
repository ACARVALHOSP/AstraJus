import unittest
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

import automacoes
import server
import test_unit


class CapaOrigensTest(test_unit.CapaProcessoHttpTest):
    def test_manual_nao_e_sobrescrito_e_limpar_restaura_valor_fonte(self):
        status, patched = self._chamar("PATCH", None, {"valor_causa": 500.0})
        self.assertEqual(status, 200)
        self.assertEqual(patched["origens"]["valor_causa"], "manual")
        self.assertTrue(patched["editado_em"])

        resultado = {
            "instancias": [],
            "capa_djen": {"tribunal": "TJSP", "valor_causa": 900.0, "classe": "Cobrança"},
            "partes": [{"nome": "Autor", "polo": "A"}],
            "advogados": [],
        }
        with patch.object(server, "consultar_processo_unificado", AsyncMock(return_value=resultado)):
            status, atualizado = self._chamar("POST", "atualizar", {"tribunal": "tjsp"})
        self.assertEqual(status, 200)
        self.assertEqual(atualizado["valor_causa"], 500.0)
        self.assertEqual(atualizado["origens"]["valor_causa"], "manual")
        self.assertEqual(atualizado["valores_fonte"]["valor_causa"], {"valor": 900.0, "origem": "djen"})

        status, restaurado = self._chamar("PATCH", None, {"valor_causa": None})
        self.assertEqual(status, 200)
        self.assertEqual(restaurado["valor_causa"], 900.0)
        self.assertEqual(restaurado["origens"]["valor_causa"], "djen")
        self.assertNotIn("valor_causa", restaurado["valores_fonte"])

    def test_atualizar_preenche_origens_e_consultado_em(self):
        resultado = {
            "instancias": [{
                "tribunal": "TJSP",
                "classe": "Cobrança",
                "assuntos": ["Dano Moral"],
                "grau": "G1",
                "dataAjuizamento": "20230101000000",
                "nivel_sigilo": 0,
                "codigoMunicipioIBGE": 3550308,
                "movimentos": [{"nome": "Distribuição", "dataHora": "2023-01-01T12:00:00Z"}],
                "orgaoJulgador": "3ª Vara Cível",
            }],
            "partes": [{"nome": "FULANO", "polo": "A"}, {"nome": "SICRANO", "polo": "P"}],
            "advogados": [{"nome": "ADV", "numero_oab": "1", "uf_oab": "SP"}],
        }
        with patch.object(server, "consultar_processo_unificado", AsyncMock(return_value=resultado)):
            status, capa = self._chamar("POST", "atualizar", {"tribunal": "tjsp"})
        self.assertEqual(status, 200)
        self.assertTrue(capa["consultado_em"])
        self.assertEqual(capa["origens"]["classe"], "datajud")
        self.assertEqual(capa["origens"]["partes"], "djen")
        self.assertEqual(capa["origens"]["tipo_justica"], "cnj")

    def test_atualizar_preserva_titulo_acao_pasta_acesso_e_preenche_vazios(self):
        self.gestao.atualizar_caso(
            self.caso["id"], "Caso Teste", None, "Ação Manual", None,
            None, None, None, pasta="P-1", acesso="privado",
        )
        resultado = {
            "instancias": [{"tribunal": "TJSP", "classe": "Cobrança", "orgaoJulgador": "3ª Vara Cível"}],
            "partes": [{"nome": "FULANO", "polo": "A"}, {"nome": "SICRANO", "polo": "P"}],
            "advogados": [],
        }
        with patch.object(server, "consultar_processo_unificado", AsyncMock(return_value=resultado)):
            status, _ = self._chamar("POST", "atualizar", {"tribunal": "tjsp"})
        self.assertEqual(status, 200)
        caso = self.gestao.obter_caso(self.caso["id"])
        self.assertEqual(caso["titulo"], "Caso Teste")
        self.assertEqual(caso["acao"], "Ação Manual")
        self.assertEqual(caso["foro"], "3ª Vara Cível")
        self.assertEqual(caso["pasta"], "P-1")
        self.assertEqual(caso["acesso"], "privado")

        # Título igual ao número (provisório) ou vazio é preenchido.
        self.gestao.atualizar_caso(
            self.caso["id"], self.numero, None, None, None,
            None, None, None, pasta="P-1", acesso="privado",
        )
        with patch.object(server, "consultar_processo_unificado", AsyncMock(return_value=resultado)):
            status, _ = self._chamar("POST", "atualizar", {"tribunal": "tjsp"})
        self.assertEqual(status, 200)
        caso2 = self.gestao.obter_caso(self.caso["id"])
        self.assertEqual(caso2["titulo"], "FULANO x SICRANO")
        self.assertEqual(caso2["acao"], "Cobrança")
        self.assertEqual(caso2["pasta"], "P-1")
        self.assertEqual(caso2["acesso"], "privado")

    def test_obter_caso_e_listar_casos_unificam_ultima_movimentacao(self):
        self.gestao.salvar_capa_processo(
            self.caso["id"], self.numero, agora=lambda: datetime(2026, 1, 11, tzinfo=timezone.utc),
            movimentos=[
                {"nome": "Antigo", "dataHora": "2026-01-05T10:00:00Z"},
                {"nome": "Recente Compacto", "dataHora": "20260110120000"},
            ],
        )
        detalhe = self.gestao.obter_caso(self.caso["id"])
        listado = next(c for c in self.gestao.listar_casos() if c["id"] == self.caso["id"])
        self.assertEqual(detalhe["ultima_movimentacao_data"], "2026-01-10T12:00:00")
        self.assertEqual(detalhe["ultima_movimentacao_descricao"], "Recente Compacto")
        self.assertEqual(listado["ultima_movimentacao_data"], detalhe["ultima_movimentacao_data"])
        self.assertEqual(listado["ultima_movimentacao_descricao"], detalhe["ultima_movimentacao_descricao"])

    def test_encerrado_no_tribunal(self):
        self.assertFalse(automacoes._encerrado_no_tribunal({"status_processo": "Arquivado provisoriamente"}))
        self.assertTrue(automacoes._encerrado_no_tribunal({"status_processo": "Arquivado definitivamente"}))
        self.assertTrue(automacoes._encerrado_no_tribunal({"status_processo": "Baixado"}))
        self.assertTrue(automacoes._encerrado_no_tribunal({"fase": "Processo arquivado"}))
        self.assertFalse(automacoes._encerrado_no_tribunal({"status_processo": "Desarquivado"}))
        self.assertFalse(automacoes._encerrado_no_tribunal({"status_processo": "Ativo"}))


if __name__ == "__main__":
    unittest.main()
