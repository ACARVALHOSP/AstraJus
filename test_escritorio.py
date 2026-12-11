import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import db
import escritorio
import server
import usuarios_admin as u

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
JPG = b"\xff\xd8\xff\xe0" + b"\x00" * 32
VALIDO = {
    "nome": "Guedes Advogados", "documento": "11.222.333/0001-81", "telefone": "+55 (51) 99999-8888",
    "email": "contato@guedes.adv.br", "site": "www.guedes.adv.br", "advogado_responsavel": "ana",
    "cep": "90010-000", "logradouro": "Rua dos Andradas", "numero": "100", "complemento": "Sala 5",
    "bairro": "Centro Histórico", "cidade": "Porto Alegre", "uf": "rs",
}


class EscritorioTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "teste.db"
        self.reg = db.RegistroUsuarios(self.path)
        self.admin = u.alterar(self.reg, dict(login="ana", nome_completo="Ana Admin", email="ana@example.org",
                                              nivel_acesso="administrador"), "bootstrap")
        self.operador = u.alterar(self.reg, dict(login="bia", nome_completo="Bia Operadora", email="bia@example.org"),
                                  "bootstrap")

    # --- camada de dados ---------------------------------------------------------------------

    def test_perfil_vazio_antes_do_primeiro_salvamento(self):
        p = escritorio.obter(self.path)
        self.assertEqual(p["nome"], "")
        self.assertFalse(p["tem_logo"])
        self.assertIsNone(p["atualizado_em"])

    def test_salvar_normaliza_e_guarda_so_digitos(self):
        p = escritorio.salvar(self.path, VALIDO, "usuario:ana", {"ana"})
        self.assertEqual(p["documento"], "11222333000181")
        self.assertEqual(p["telefone"], "51999998888")
        self.assertEqual(p["cep"], "90010000")
        self.assertEqual(p["uf"], "RS")
        self.assertEqual(p["site"], "https://www.guedes.adv.br")
        self.assertEqual(p["atualizado_por"], "usuario:ana")
        self.assertEqual(escritorio.obter(self.path)["nome"], "Guedes Advogados")

    def test_cor_principal(self):
        self.assertEqual(escritorio.cor_principal(self.path), "")
        self.assertEqual(escritorio.salvar(self.path, {**VALIDO, "cor_principal": "#1A7F5C"}, "usuario:ana")["cor_principal"], "#1a7f5c")
        self.assertEqual(escritorio.cor_principal(self.path), "#1a7f5c")
        self.assertEqual(escritorio.salvar(self.path, {**VALIDO, "cor_principal": "Teal"}, "usuario:ana")["cor_principal"], "teal")
        self.assertEqual(escritorio.salvar(self.path, VALIDO, "usuario:ana")["cor_principal"], "")

    def test_banco_criado_antes_do_campo_ganha_a_coluna(self):
        import sqlite3
        with sqlite3.connect(self.path) as c:
            c.execute("CREATE TABLE escritorio_perfil (id INTEGER PRIMARY KEY CHECK (id = 1), nome TEXT NOT NULL DEFAULT '', "
                      "atualizado_em TEXT NOT NULL, atualizado_por TEXT NOT NULL)")
            c.execute("INSERT INTO escritorio_perfil (id, nome, atualizado_em, atualizado_por) VALUES (1, 'Antigo', 'x', 'y')")
        p = escritorio.obter(self.path)
        self.assertEqual((p["nome"], p["cor_principal"]), ("Antigo", ""))

    def test_regravar_atualiza_a_mesma_linha(self):
        escritorio.salvar(self.path, VALIDO, "usuario:ana", {"ana"})
        escritorio.salvar(self.path, {**VALIDO, "nome": "Outro Nome"}, "usuario:ana", {"ana"})
        with db._abrir(self.path) as c:
            self.assertEqual(c.execute("SELECT count(*) FROM escritorio_perfil").fetchone()[0], 1)
        self.assertEqual(escritorio.obter(self.path)["nome"], "Outro Nome")

    def test_validacoes(self):
        invalidos = [
            {**VALIDO, "nome": "  "},
            {**VALIDO, "nome": "x" * 121},
            {**VALIDO, "cor_principal": "azul"},
            {**VALIDO, "cor_principal": "#12345"},
            {**VALIDO, "cor_principal": "#gg0000"},
            {**VALIDO, "documento": "11.222.333/0001-82"},  # dígito verificador errado
            {**VALIDO, "documento": "123"},
            {**VALIDO, "telefone": "12345"},
            {**VALIDO, "email": "sem-arroba"},
            {**VALIDO, "site": "http://tem espaço.com"},
            {**VALIDO, "cep": "123"},
            {**VALIDO, "uf": "XX"},
            {**VALIDO, "advogado_responsavel": "fantasma"},
            {**VALIDO, "nome": 5},
            {**VALIDO, "campo_inventado": "x"},
        ]
        for dados in invalidos:
            with self.subTest(dados=dados), self.assertRaises(ValueError):
                escritorio.validar(dados, {"ana"})
        with self.assertRaises(ValueError):
            escritorio.validar([], None)

    def test_aceita_cpf_e_campos_opcionais_vazios(self):
        r = escritorio.validar({"nome": "Fulano Advogado", "documento": "529.982.247-25"}, {"ana"})
        self.assertEqual(r["documento"], "52998224725")
        self.assertEqual(r["email"], "")

    def test_auditoria_registra_so_nomes_dos_campos(self):
        escritorio.salvar(self.path, VALIDO, "usuario:ana", {"ana"})
        escritorio.salvar(self.path, {**VALIDO, "telefone": ""}, "usuario:ana", {"ana"})
        with db._abrir(self.path) as c:
            linhas = c.execute("SELECT acao, campos FROM usuarios_auditoria WHERE acao LIKE 'escritorio%' ORDER BY id").fetchall()
        self.assertEqual(json.loads(linhas[1][1]), ["telefone"])
        self.assertNotIn("11222333000181", str(linhas))

    def test_logo_valida_conteudo_e_tamanho(self):
        for imagem in (b"", b"GIF89a....", b"<svg></svg>", PNG + b"\x00" * escritorio.LOGO_MAX_BYTES):
            with self.assertRaises(ValueError):
                escritorio.salvar_logo(self.path, imagem, "usuario:ana")
        p = escritorio.salvar_logo(self.path, PNG, "usuario:ana")
        self.assertTrue(p["tem_logo"])
        self.assertEqual(escritorio.obter_logo(self.path), ("image/png", PNG))
        escritorio.salvar_logo(self.path, JPG, "usuario:ana")
        self.assertEqual(escritorio.obter_logo(self.path)[0], "image/jpeg")
        self.assertFalse(escritorio.remover_logo(self.path, "usuario:ana")["tem_logo"])
        self.assertIsNone(escritorio.obter_logo(self.path))

    def test_logo_nao_entra_no_perfil(self):
        escritorio.salvar_logo(self.path, PNG, "usuario:ana")
        self.assertNotIn("dados", escritorio.obter(self.path))

    # --- HTTP --------------------------------------------------------------------------------

    async def chamar(self, path, token, method="GET", corpo=None):
        app = SimpleNamespace(registro=self.reg, falhas=None, oauth=None)
        corpo_bytes = corpo if isinstance(corpo, bytes) else json.dumps(corpo).encode()
        scope = {"path": path, "method": method, "headers": [(b"authorization", ("Bearer " + token).encode())],
                 "client": ("127.0.0.1", 1)}
        eventos = []

        async def send(e):
            eventos.append(e)

        async def receive():
            return {"type": "http.request", "body": corpo_bytes if corpo is not None else b"", "more_body": False}

        await u.tratar(app, scope, receive, send, server)
        return eventos[0], eventos[1]["body"]

    def req(self, *args, **kw):
        return asyncio.run(self.chamar(*args, **kw))

    def test_so_administrador_acessa(self):
        for rota, metodo in (("/admin/escritorio/api", "GET"), ("/admin/escritorio/logo", "GET")):
            for token in ("", "invalido", self.operador["token"]):
                status, _ = self.req(rota, token, metodo)
                self.assertEqual(status["status"], 403, (rota, token))
        status, _ = self.req("/admin/escritorio/api", self.operador["token"], "PUT", VALIDO)
        self.assertEqual(status["status"], 403)
        status, _ = self.req("/admin/escritorio/logo", self.operador["token"], "PUT", PNG)
        self.assertEqual(status["status"], 403)
        self.assertEqual(escritorio.obter(self.path)["nome"], "")  # nada foi gravado

    def test_http_perfil_ida_e_volta(self):
        token = self.admin["token"]
        status, corpo = self.req("/admin/escritorio/api", token)
        self.assertEqual(status["status"], 200)
        self.assertIn((b"cache-control", b"no-store"), status["headers"])
        self.assertEqual(json.loads(corpo)["escritorio"]["nome"], "")
        status, corpo = self.req("/admin/escritorio/api", token, "PUT", VALIDO)
        self.assertEqual(status["status"], 200)
        self.assertEqual(json.loads(corpo)["escritorio"]["documento"], "11222333000181")
        status, corpo = self.req("/admin/escritorio/api", token, "PUT", {**VALIDO, "uf": "ZZ"})
        self.assertEqual(status["status"], 400)
        self.assertIn("UF", json.loads(corpo)["mensagem"])
        status, _ = self.req("/admin/escritorio/api", token, "PUT", {**VALIDO, "advogado_responsavel": "fantasma"})
        self.assertEqual(status["status"], 400)

    def test_http_logo_ida_e_volta(self):
        token = self.admin["token"]
        status, _ = self.req("/admin/escritorio/logo", token)
        self.assertEqual(status["status"], 404)
        status, corpo = self.req("/admin/escritorio/logo", token, "PUT", PNG)
        self.assertEqual(status["status"], 200)
        self.assertTrue(json.loads(corpo)["escritorio"]["tem_logo"])
        status, corpo = self.req("/admin/escritorio/logo", token)
        self.assertEqual(status["status"], 200)
        self.assertEqual(corpo, PNG)
        self.assertIn((b"content-type", b"image/png"), status["headers"])
        self.assertIn((b"x-content-type-options", b"nosniff"), status["headers"])
        status, corpo = self.req("/admin/escritorio/logo", token, "PUT", b"nao e imagem")
        self.assertEqual(status["status"], 400)
        status, corpo = self.req("/admin/escritorio/logo", token, "PUT", PNG + b"\x00" * escritorio.LOGO_MAX_BYTES)
        self.assertEqual(status["status"], 413)
        status, corpo = self.req("/admin/escritorio/logo", token, "DELETE")
        self.assertFalse(json.loads(corpo)["escritorio"]["tem_logo"])
        status, _ = self.req("/admin/escritorio/logo", token)
        self.assertEqual(status["status"], 404)


if __name__ == "__main__":
    unittest.main()
