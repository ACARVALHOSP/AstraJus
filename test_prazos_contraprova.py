"""Contraprova de prazo: paridade com o cálculo da tela, leitura da memória, vereditos e a rota HTTP."""
import asyncio
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

import db
import prazos_contraprova as pc
import server
import usuarios_admin
from helpers_http import chamar

AGORA = lambda: datetime(2026, 3, 4, 12, tzinfo=timezone.utc)
FERIADOS = [{"data": "2026-04-03", "descricao": "Sexta-feira Santa"}, {"data": "2026-04-21", "descricao": "Tiradentes"}]
REGRA_DJE = "Disponibilização DJEN → publicação no 1º dia útil seguinte → início da contagem no dia útil seguinte"


async def _feriados(municipio, ano, tribunal):
    return {"feriados": FERIADOS if ano == 2026 else []}


def _memoria(**extra):
    return {"data_base": "2026-03-04", "quantidade_dias": 15, "contagem": "uteis", "em_dobro": False, "regra": REGRA_DJE,
            "suspensao_cpc": False, "situacao_prazo": "revisado", "ajuste_manual": False,
            "calendario": {"municipio": "Santos", "tribunal": "tjsp", "completo": True, "fonte": "teste"}, **extra}


def _atividade(data, memoria=None, **extra):
    obs = "Prazo revisado antes da confirmação.\n" + json.dumps(memoria if memoria is not None else _memoria())
    return {"id": 1, "tipo": "prazo", "data": data, "observacoes": obs, "status": "pendente", **extra}


def correr(corrotina):
    return asyncio.run(corrotina)


class ParidadeTest(unittest.TestCase):
    def test_bate_com_o_calculo_da_tela_em_todos_os_casos(self):
        casos = json.loads((Path(__file__).parent / "test_dados" / "prazos_paridade.json").read_text(encoding="utf-8"))
        self.assertGreater(len(casos), 50)
        for caso in casos:
            e = caso["entrada"]
            r = pc.contar_prazo(e["base"], e["dias"], e["regra"], e["contagem"], e["em_dobro"], e["suspensao_cpc"], e["impedimentos"], e.get("consulta"))
            self.assertEqual(r, caso["saida"], e)

    def test_entrada_invalida(self):
        for ruim in ({"base": "2026-02-30", "dias": 5}, {"base": "04/03/2026", "dias": 5}, {"base": "2026-03-04", "dias": 0},
                     {"base": "2026-03-04", "dias": 1000}, {"base": "2026-03-04", "dias": True}, {"base": "2026-03-04", "dias": 5, "regra": "x"}):
            with self.assertRaises(ValueError, msg=ruim):
                pc.contar_prazo(**{"regra": "dje", **ruim})


class MemoriaTest(unittest.TestCase):
    def test_le_a_ultima_linha_json_e_mapeia_a_regra(self):
        for texto, chave in (("Disponibilização DJEN → publicação", "dje"), ("Portal do tribunal (Lei 11.419/2006)", "portal"),
                             ("Termo inicial informado: conta", "inicio"), ("Outra coisa", None)):
            m = pc.ler_memoria("linha livre\n{\"foo\": 1}\n" + json.dumps({"data_base": "2026-03-04", "quantidade_dias": 5, "regra": texto}))
            self.assertEqual(m["regra_chave"], chave, texto)

    def test_sem_memoria_legivel(self):
        self.assertIsNone(pc.ler_memoria(None))
        self.assertIsNone(pc.ler_memoria("só texto"))
        self.assertIsNone(pc.ler_memoria('{"foo": 1}'))
        self.assertIsNone(pc.ler_memoria("{quebrado"))


class VeredictoTest(unittest.TestCase):
    def esperada(self):
        return pc.contar_prazo("2026-03-04", 15, "dje", impedimentos=[{"inicio": f["data"], "fim": f["data"]} for f in FERIADOS])["data_final"]

    def test_confere_e_divergencia(self):
        certa = self.esperada()
        r = correr(pc.verificar(_atividade(certa), _feriados))
        self.assertEqual((r["veredito"], r["data_contraprova"], r["dias_diferenca"], r["mais_conservadora"]), ("confere", certa, 0, certa))
        self.assertIn("Conferência auxiliar", r["mensagem"])
        errada = "2026-03-30"
        r = correr(pc.verificar(_atividade(errada), _feriados))
        self.assertEqual(r["veredito"], "divergencia")
        self.assertEqual(r["mais_conservadora"], min(errada, certa))  # na dúvida, vale a data mais cedo
        self.assertIn("a decisão é sua", r["mensagem"])
        self.assertNotIn("garant", r["mensagem"].lower())

    def test_pendente_sem_memoria_e_sem_calendario(self):
        self.assertEqual(correr(pc.verificar(_atividade(None, _memoria(situacao_prazo="pendente_revisao")), _feriados))["veredito"], "pendente")
        self.assertEqual(correr(pc.verificar({"id": 2, "tipo": "prazo", "data": "2026-03-30", "observacoes": "sem json"}, _feriados))["veredito"], "sem_memoria")
        self.assertEqual(correr(pc.verificar({"id": 3, "tipo": "tarefa", "data": "2026-03-30", "observacoes": json.dumps(_memoria())}, _feriados))["veredito"], "sem_memoria")

        async def fora(*_):
            return {"erro": "falha ao consultar"}
        r = correr(pc.verificar(_atividade("2026-03-30"), fora))
        self.assertEqual(r["veredito"], "sem_calendario")
        self.assertIn("calendário indisponível", r["mensagem"])
        sem_municipio = _memoria(calendario={"municipio": "", "tribunal": "tjsp", "completo": True})
        self.assertEqual(correr(pc.verificar(_atividade("2026-03-30", sem_municipio), _feriados))["veredito"], "sem_calendario")

    def test_ressalvas(self):
        certa = self.esperada()
        r = correr(pc.verificar(_atividade(certa, _memoria(ajuste_manual=True, calendario={"municipio": "Santos", "tribunal": "tjsp", "completo": False})),
                                _feriados))
        textos = " ".join(r["ressalvas"])
        self.assertIn("não foram verificados", textos)
        self.assertIn("ajustada à mão", textos)
        r = correr(pc.verificar(_atividade("2027-01-12", _memoria(data_base="2026-12-10", quantidade_dias=15)), _feriados))
        self.assertTrue(any("20/12 a 20/01" in t for t in r["ressalvas"]), r)
        r = correr(pc.verificar(_atividade(certa, status="concluida"), _feriados))
        self.assertIn("Atividade já concluída.", r["ressalvas"])
        self.assertEqual(correr(pc.verificar(_atividade(certa), _feriados))["ressalvas"], [])


class ResumoMemoriaTest(unittest.TestCase):
    def test_linhas_legiveis_sem_json(self):
        obs = _atividade("2026-12-17", _memoria(data_base="2026-12-09", termo_inicial="2026-12-11", quantidade_dias=5,
                                                 data_final="2026-12-17", link="https://eproc/doc",
                                                 calendario={"municipio": "Guarulhos", "tribunal": "tjsp", "completo": False}))["observacoes"]
        self.assertEqual(pc.resumo_memoria(obs), [
            "Prazo revisado · vence qui., 17/12/2026", "5 dias úteis · contagem simples",
            "Disponibilizado em 09/12/2026 · início em 11/12/2026",
            "Calendário TJSP/Guarulhos; suspensões ainda não verificadas", "Documento: https://eproc/doc",
        ])

    def test_pendente_e_sem_memoria(self):
        obs = _atividade(None, _memoria(situacao_prazo="pendente_revisao", data_final=None))["observacoes"]
        self.assertEqual(pc.resumo_memoria(obs)[0], "Pendente de revisão · sem vencimento confirmado")
        self.assertEqual(pc.resumo_memoria("Nota livre"), [])
        self.assertEqual(pc.resumo_memoria(None), [])


class RotaTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        caminho = Path(tmp.name) / "teste.db"
        self.registro = db.RegistroUsuarios(caminho)
        self.token = {}
        for nome in ("ana@teste.com", "dora@teste.com"):
            _, _, self.token[nome] = server._criar_usuario_core(self.registro, nome)
        usuarios_admin.alterar(self.registro, {"permissoes": {"atividades": "nenhum", "casos": "nenhum"}}, "bootstrap", "dora@teste.com")
        self.gestao = db.RegistroClientesCasos(caminho)
        cliente = self.gestao.criar_cliente("Maria", None, None, AGORA)
        caso = self.gestao.criar_caso(cliente["id"], "Silva x Banco", "ana@teste.com", [], AGORA)
        certa = pc.contar_prazo("2026-03-04", 15, "dje", impedimentos=[{"inicio": f["data"], "fim": f["data"]} for f in FERIADOS])["data_final"]
        obs = "Prazo revisado.\n" + json.dumps(_memoria())
        self.a_certa = self.gestao.criar_atividade(caso["id"], "prazo", "Contestação", certa, None, obs, AGORA)["id"]
        self.a_errada = self.gestao.criar_atividade(caso["id"], "prazo", "Réplica", "2026-03-30", None, obs, AGORA)["id"]
        self.tarefa = self.gestao.criar_atividade(caso["id"], "tarefa", "Ligar", None, None, None, AGORA)["id"]
        self.mw = server._AutenticacaoBearer(None, self.registro, gestao=self.gestao)

    def req(self, url, quem="ana@teste.com"):
        return chamar(self.mw, "GET", url, self.token[quem])

    def test_contraprova_dos_prazos(self):
        with mock.patch.object(server, "buscar_feriados_forenses", side_effect=_feriados) as buscar:
            status, r = self.req(f"/atividades/contraprova?ids={self.a_certa},{self.a_errada},{self.tarefa},9999")
        self.assertEqual(status, 200, r)
        veredito = {k: v["veredito"] for k, v in r["contraprovas"].items()}
        self.assertEqual(veredito, {str(self.a_certa): "confere", str(self.a_errada): "divergencia"})  # tarefa e id inexistente ficam de fora
        self.assertLessEqual(buscar.call_count, 2)  # o mesmo município e ano é consultado uma vez por pedido

    def test_falha_no_calendario_vira_sem_calendario(self):
        with mock.patch.object(server, "buscar_feriados_forenses", side_effect=RuntimeError("rede")):
            status, r = self.req(f"/atividades/contraprova?ids={self.a_certa}")
        self.assertEqual((status, r["contraprovas"][str(self.a_certa)]["veredito"]), (200, "sem_calendario"))

    def test_ids_invalidos_e_permissao(self):
        for url in ("/atividades/contraprova", "/atividades/contraprova?ids=", "/atividades/contraprova?ids=a,b",
                    "/atividades/contraprova?ids=" + ",".join(str(i) for i in range(1, 102))):
            self.assertEqual(self.req(url)[0], 400, url)
        self.assertEqual(self.req(f"/atividades/contraprova?ids={self.a_certa}", "dora@teste.com")[0], 403)


if __name__ == "__main__":
    unittest.main()
