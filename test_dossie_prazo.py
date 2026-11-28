"""Dossiê do prazo: fatos, impressão digital, DOCX e as rotas de gerar e verificar."""
import base64
import contextlib
import io
import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from docx import Document

import db
import documentos
import dossie_prazo as dp
import prazos_contraprova as pc
import server
import usuarios_admin
from helpers_http import chamar

AGORA = lambda: datetime(2026, 3, 4, 17, 2, tzinfo=timezone.utc)
FERIADOS = [{"data": "2026-04-03", "descricao": "Sexta-feira Santa"}, {"data": "2026-04-21", "descricao": "Tiradentes"}]
REGRA_DJE = "Disponibilização DJEN → publicação no 1º dia útil seguinte → início da contagem no dia útil seguinte"


async def _feriados(municipio, ano, tribunal):
    return {"feriados": FERIADOS if ano == 2026 else []}


def _texto(docx: bytes) -> str:
    d = Document(io.BytesIO(docx))
    partes = [p.text for p in d.paragraphs]
    for t in d.tables:
        partes += [c.text for linha in t.rows for c in linha.cells]
    return "\n".join(partes)


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.caminho = Path(tmp.name) / "teste.db"
        self.registro = db.RegistroUsuarios(self.caminho)
        self.token = {}
        for nome in ("ana@teste.com", "dora@teste.com"):
            _, _, self.token[nome] = server._criar_usuario_core(self.registro, nome)
        usuarios_admin.alterar(self.registro, {"permissoes": {"atividades": "nenhum", "casos": "nenhum"}}, "bootstrap", "dora@teste.com")
        self.gestao = db.RegistroClientesCasos(self.caminho)
        self.pubs = db.RegistroPublicacoesOAB(self.caminho)
        cliente = self.gestao.criar_cliente("Maria", None, None, AGORA)
        self.caso = self.gestao.criar_caso(cliente["id"], "Silva x Banco", "ana@teste.com", ["10012348320268260100"], AGORA)
        dados = {"data_disponibilizacao": "2026-03-04", "tipoComunicacao": "Intimação", "nomeOrgao": "1ª Vara Cível", "siglaTribunal": "TJSP",
                 "texto": "Manifeste-se no prazo de 15 dias.", "numeroprocessocommascara": "1001234-83.2026.8.26.0100"}
        self.pubs.registrar("h1", None, None, "10012348320268260100", dados, "nao_tratada", self.caso["id"], AGORA)
        certa = pc.contar_prazo("2026-03-04", 15, "dje", impedimentos=[{"inicio": f["data"], "fim": f["data"]} for f in FERIADOS])["data_final"]
        memoria = {"data_base": "2026-03-04", "quantidade_dias": 15, "contagem": "uteis", "em_dobro": False, "regra": REGRA_DJE, "suspensao_cpc": False,
                   "situacao_prazo": "revisado", "ajuste_manual": False, "sugestao_data_final": certa, "data_final": certa, "publicacao": "h1",
                   "calendario": {"municipio": "Santos", "tribunal": "tjsp", "completo": False, "fonte": "TJSP por município"}}
        self.ativ = self.gestao.criar_atividade(self.caso["id"], "prazo", "Contestação", certa, None, "Prazo revisado.\n" + json.dumps(memoria), AGORA,
                                                responsavel="ana@teste.com", origem_djen_hash="h1")
        self.tarefa = self.gestao.criar_atividade(self.caso["id"], "tarefa", "Ligar", None, None, None, AGORA)["id"]
        with contextlib.closing(sqlite3.connect(self.caminho)) as c, c:
            c.execute("INSERT INTO publicacao_revisoes (hash, usuario, status, acao, criado_em) VALUES ('h1','ana@teste.com','tratada','marcada como tratada','2026-03-04T18:00:00+00:00')")
            c.execute("INSERT INTO atividade_ciencia (atividade_id, caso_id, usuario, data_prazo, confirmado_em) VALUES (?,?,?,?,?)",
                      (self.ativ["id"], self.caso["id"], "ana@teste.com", certa, "2026-03-04T18:05:00+00:00"))
            c.execute("INSERT INTO notificacao_eventos (usuario, tipo, chave, caso_id, atividade_id, criado_em) VALUES (?,?,?,?,?,?)",
                      ("ana@teste.com", "prazo_vencendo", f"{self.ativ['id']}:2", self.caso["id"], self.ativ["id"], "2026-03-20T11:00:00+00:00"))
        self.mw = server._AutenticacaoBearer(None, self.registro, gestao=self.gestao, publicacoes=self.pubs)

    def req(self, metodo, url, corpo=None, quem="ana@teste.com"):
        return chamar(self.mw, metodo, url, self.token[quem], corpo)


class FatosTest(Base):
    def coletar(self):
        ativ = self.gestao.atividades_por_ids([self.ativ["id"]])[0]
        conf = {"veredito": "confere", "data_lancada": ativ["data"], "data_contraprova": ativ["data"], "ressalvas": ["Calendário incompleto."], "mensagem": "ok"}
        return dp.coletar(self.caminho, ativ, self.gestao.obter_caso(self.caso["id"]), self.pubs.obter("h1"), conf, "ana@teste.com", AGORA())

    def test_linha_do_tempo_vem_do_que_o_sistema_guarda(self):
        f = self.coletar()
        eventos = [(e["evento"], e["quem"]) for e in f["diligencia"]]
        self.assertEqual(f["publicacao"]["hash"], "h1")
        self.assertEqual(f["processo"]["numero"], "1001234-83.2026.8.26.0100")
        self.assertEqual([q for _, q in eventos if q], ["ana@teste.com"] * 4)
        textos = [e for e, _ in eventos]
        self.assertTrue(any("capturada pelo AstraJus" in t for t in textos))
        self.assertTrue(any("Ciência do prazo confirmada" in t for t in textos))
        self.assertTrue(any("Alerta de prazo enviado (2)" in t for t in textos))
        quandos = [e["quando"] for e in f["diligencia"]]
        self.assertEqual(quandos, sorted(quandos))  # em ordem de tempo

    def test_hash_do_conteudo_e_estavel_e_sensivel(self):
        f = self.coletar()
        self.assertEqual(dp.hash_dos_fatos(f), dp.hash_dos_fatos(json.loads(json.dumps(f))))
        outro = json.loads(json.dumps(f))
        outro["prazo"]["data"] = "2026-12-31"
        self.assertNotEqual(dp.hash_dos_fatos(f), dp.hash_dos_fatos(outro))

    def test_docx_traz_o_essencial_e_o_aviso(self):
        f = self.coletar()
        texto = _texto(dp.montar_docx(f, dp.hash_dos_fatos(f)))
        for esperado in ("Dossiê do prazo", "Não é carimbo de tempo ICP-Brasil", "Contestação", "h1", "Capturada pelo AstraJus em",
                         "Calendário completo", "não: feriados municipais", "Impressão digital do conteúdo (SHA-256)", "Ressalvas"):
            self.assertIn(esperado, texto)
        self.assertNotIn("garantia", texto.lower())

    def test_registro_e_verificacao_do_arquivo(self):
        f = self.coletar()
        arquivo = dp.montar_docx(f, dp.hash_dos_fatos(f))
        repo = dp.Repositorio(self.caminho)
        repo.registrar(None, self.ativ["id"], self.caso["id"], arquivo, f, dp.hash_dos_fatos(f), "ana@teste.com", AGORA())
        achado = repo.verificar(arquivo)
        self.assertEqual((achado["atividade_id"], achado["gerado_por"]), (self.ativ["id"], "ana@teste.com"))
        self.assertIsNone(repo.verificar(arquivo + b"x"))  # um byte a mais: já não é o original


class RotasTest(Base):
    def test_gerar_e_verificar(self):
        with mock.patch.object(server, "buscar_feriados_forenses", side_effect=_feriados):
            status, r = self.req("POST", "/atividades/dossie", {"atividade_id": self.ativ["id"]})
        self.assertEqual(status, 201, r)
        self.assertEqual(len(r["sha256_arquivo"]), 64)
        arquivo = documentos.Repositorio(self.caminho).arquivo(r["documento"]["id"], "docx")
        self.assertEqual(dp.sha256(arquivo), r["sha256_arquivo"])
        self.assertEqual(base64.b64decode(r["arquivo_base64"]), arquivo)  # a resposta já traz o arquivo para baixar
        self.assertEqual(r["documento"]["publicacao_hash"], "h1")
        self.assertIn("confere", _texto(arquivo).lower())  # a segunda contagem entrou no dossiê
        ok = self.req("POST", "/dossies/verificar", {"arquivo_base64": base64.b64encode(arquivo).decode()})
        self.assertEqual((ok[0], ok[1]["registrado"], ok[1]["dossie"]["atividade_id"]), (200, True, self.ativ["id"]))
        alterado = self.req("POST", "/dossies/verificar", {"arquivo_base64": base64.b64encode(arquivo + b"x").decode()})
        self.assertEqual((alterado[0], alterado[1]["registrado"]), (200, False))

    def test_sem_calendario_o_dossie_sai_dizendo_isso(self):
        with mock.patch.object(server, "buscar_feriados_forenses", side_effect=RuntimeError("rede")):
            status, r = self.req("POST", "/atividades/dossie", {"atividade_id": self.ativ["id"]})
        self.assertEqual(status, 201, r)
        self.assertIn("calendário indisponível", _texto(documentos.Repositorio(self.caminho).arquivo(r["documento"]["id"], "docx")))

    def test_entradas_invalidas_e_permissao(self):
        self.assertEqual(self.req("POST", "/atividades/dossie", {})[0], 400)
        self.assertEqual(self.req("POST", "/atividades/dossie", {"atividade_id": "x"})[0], 400)
        self.assertEqual(self.req("POST", "/atividades/dossie", {"atividade_id": 99999})[0], 404)
        self.assertEqual(self.req("POST", "/atividades/dossie", {"atividade_id": self.tarefa})[0], 404)  # só prazo tem dossiê
        self.assertEqual(self.req("POST", "/dossies/verificar", {})[0], 400)
        self.assertEqual(self.req("POST", "/dossies/verificar", {"arquivo_base64": "###"})[0], 400)
        self.assertEqual(self.req("GET", "/atividades/dossie")[0], 405)
        self.assertEqual(self.req("POST", "/atividades/dossie", {"atividade_id": self.ativ["id"]}, "dora@teste.com")[0], 403)
        self.assertEqual(self.req("POST", "/dossies/verificar", {"arquivo_base64": "QQ=="}, "dora@teste.com")[0], 403)


if __name__ == "__main__":
    unittest.main()
