"""Atividades sem processo (caso_id = CASO_SEM_PROCESSO) e aviso ao cliente por e-mail."""
import asyncio
import io
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

import db
import server

AGORA = lambda: datetime(2026, 12, 11, 8, tzinfo=timezone.utc)  # noqa: E731


def _chamar(mw, metodo, caminho, corpo=None, headers=()):
    respostas = []
    dados = json.dumps(corpo).encode() if corpo is not None else b""

    async def receive():
        return {"type": "http.request", "body": dados, "more_body": False}

    async def send(m):
        respostas.append(m)

    scope = {"type": "http", "method": metodo, "path": caminho, "query_string": b"",
             "headers": [(b"content-type", b"application/json"), *headers]}
    asyncio.run(mw(scope, receive, send))
    return respostas[0]["status"], json.loads(b"".join(m.get("body", b"") for m in respostas[1:]) or b"null")


class AtividadesSemProcessoTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.gestao = db.RegistroClientesCasos(self.tmp / "teste.db")
        cli = self.gestao.criar_cliente("Maria Teste", None, None, AGORA)
        self.cliente_id = cli["id"]
        with closing(sqlite3.connect(self.tmp / "teste.db")) as c, c:
            c.execute("UPDATE clientes SET email='maria@exemplo.com', telefone='11 98888-7777' WHERE id=?", (cli["id"],))
        self.caso = self.gestao.criar_caso(cli["id"], "Ação X", "ana", ["10012348320268260100"], AGORA)
        registro = server.RegistroUsuarios(self.tmp / "usuarios.json")
        saida = io.StringIO()
        with redirect_stdout(saida):
            server._criar_usuario(registro, "ana")
        self.auth = [(b"authorization", ("Bearer " + saida.getvalue().strip().splitlines()[-1]).encode())]
        self.mw = server._AutenticacaoBearer(None, registro, gestao=self.gestao)

    def test_migracao_tira_fk_sem_perder_checklist(self):
        a = self.gestao.criar_atividade(self.caso["id"], "tarefa", "Antiga", None, None, None, AGORA)
        self.gestao.criar_item_checklist(self.caso["id"], a["id"], "Item", AGORA)
        caminho = self.tmp / "teste.db"
        with closing(sqlite3.connect(caminho)) as c, c:  # volta ao esquema antigo, com FK para casos
            c.execute("PRAGMA foreign_keys = OFF")
            sql = c.execute("SELECT sql FROM sqlite_master WHERE name='caso_atividades'").fetchone()[0]
            c.execute(sql.replace("caso_atividades (", "velha (", 1).replace("caso_id TEXT NOT NULL,", "caso_id TEXT NOT NULL REFERENCES casos(id),", 1))
            c.execute("INSERT INTO velha SELECT * FROM caso_atividades")
            c.execute("DROP TABLE caso_atividades")
            c.execute("ALTER TABLE velha RENAME TO caso_atividades")
            self.assertTrue(any(fk[2] == "casos" for fk in c.execute("PRAGMA foreign_key_list(caso_atividades)")))
        db.conectar(caminho).close()
        with closing(sqlite3.connect(caminho)) as c:
            self.assertFalse(any(fk[2] == "casos" for fk in c.execute("PRAGMA foreign_key_list(caso_atividades)")))
            self.assertEqual(c.execute("SELECT COUNT(*) FROM atividade_checklist_itens").fetchone()[0], 1)
        self.assertEqual(self.gestao.listar_checklist(self.caso["id"], a["id"])[0]["texto"], "Item")

    def test_cria_lista_e_rejeita_processo_inexistente(self):
        status, a = _chamar(self.mw, "POST", f"/casos/{db.CASO_SEM_PROCESSO}/atividades",
                            {"tipo": "reuniao", "titulo": "Reunião inicial", "data": "2026-12-15", "hora": "10:00"}, self.auth)
        self.assertEqual(status, 201)
        self.assertEqual(a["caso_id"], db.CASO_SEM_PROCESSO)
        globais = self.gestao.listar_atividades_globais()
        self.assertEqual(globais[0]["caso"]["titulo"], None)
        self.assertEqual(globais[0]["caso"]["id"], db.CASO_SEM_PROCESSO)
        self.assertEqual(_chamar(self.mw, "POST", "/casos/naoexiste/atividades", {"titulo": "x"}, self.auth)[0], 404)
        alerta = self.gestao.atividades_para_alerta("2026-12-01", "2026-12-31", "2026-12-01")
        self.assertEqual(alerta, [])  # reunião não gera alerta; só garante que a consulta aceita sem processo

    def test_aviso_por_email(self):
        a = self.gestao.criar_atividade(self.caso["id"], "audiencia", "Audiência", "2026-12-20", "14:00", None, AGORA)
        url = f"/casos/{self.caso['id']}/atividades/{a['id']}/aviso"
        with mock.patch.object(server, "_smtp_do_ambiente", return_value=object()), \
                mock.patch.object(server, "_enviar_email_simples") as enviar:
            status, dados = _chamar(self.mw, "GET", url, headers=self.auth)
            self.assertEqual(status, 200)
            self.assertTrue(dados["email_disponivel"])
            self.assertEqual(dados["clientes"][0]["email"], "maria@exemplo.com")
            status, r = _chamar(self.mw, "POST", url, {"mensagem": "Olá\n\nAudiência dia 20.", "clientes": [self.cliente_id]}, self.auth)
            self.assertEqual((status, r["enviados"]), (200, ["Maria Teste"]))
            self.assertEqual(enviar.call_args.args[1], "maria@exemplo.com")
            self.assertEqual(_chamar(self.mw, "POST", url, {"mensagem": "x", "clientes": ["outro"]}, self.auth)[0], 400)
        with mock.patch.object(server, "_smtp_do_ambiente", return_value=None):
            self.assertEqual(_chamar(self.mw, "POST", url, {"mensagem": "x", "clientes": [self.cliente_id]}, self.auth)[0], 400)


if __name__ == "__main__":
    unittest.main()
