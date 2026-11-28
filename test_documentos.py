import io
import tempfile
import unittest
from pathlib import Path

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH

import documentos


def _modelo():
    doc = Document()
    p = doc.add_paragraph()
    p.add_run("Outorgante: ")
    p.add_run("{{cliente_")  # o Word costuma partir o campo em vários trechos
    p.add_run("nome}}").bold = True
    p.add_run(", poderes: {{poderes}}.")
    tabela = doc.add_table(rows=1, cols=1)
    tabela.cell(0, 0).text = "Processo {{caso_numero}} e {{ sem_valor }}"
    doc.sections[0].footer.paragraphs[0].text = "Em {{data_extenso}}"
    saida = io.BytesIO()
    doc.save(saida)
    return saida.getvalue()


def _texto(docx):
    d = Document(io.BytesIO(docx))
    return "\n".join(p.text for p in documentos._paragrafos(d))


class TestDocumentos(unittest.TestCase):
    def test_variaveis_e_preenchimento(self):
        modelo = _modelo()
        self.assertEqual(documentos.validar_docx(modelo), ["cliente_nome", "poderes", "caso_numero", "sem_valor", "data_extenso"])
        pronto = documentos.preencher(modelo, {"cliente_nome": "Ana Souza", "poderes": "ad judicia\nreceber citação",
                                               "caso_numero": "123", "data_extenso": "1 de janeiro de 2026"})
        texto = _texto(pronto)
        self.assertIn("Outorgante: Ana Souza, poderes: ad judicia\nreceber citação.", texto)
        self.assertIn("Processo 123 e ________", texto)  # sem valor: linha para preencher à mão
        self.assertIn("Em 1 de janeiro de 2026", texto)
        self.assertNotIn("{{", texto)
        negrito = Document(io.BytesIO(pronto)).paragraphs[0].runs[1]
        self.assertIn("Ana Souza", negrito.text)  # o valor fica no trecho onde o campo começa, com a formatação dele

    def test_texto_do_modelo(self):
        doc = Document()
        titulo = doc.add_paragraph()
        titulo.add_run("{{cliente_nome}}").bold = True
        centro = doc.add_paragraph("Cidade, {{data_hoje}}.")
        centro.alignment = WD_ALIGN_PARAGRAPH.CENTER
        doc.add_paragraph("   ")  # vazio: não entra na prévia
        doc.add_table(rows=1, cols=1).cell(0, 0).text = "Processo {{caso_numero}}"
        saida = io.BytesIO()
        doc.save(saida)

        paragrafos = documentos.texto_do_modelo(saida.getvalue())

        self.assertEqual([p["texto"] for p in paragrafos],
                         ["{{cliente_nome}}", "Cidade, {{data_hoje}}.", "Processo {{caso_numero}}"])
        self.assertTrue(paragrafos[0]["negrito"])
        self.assertFalse(paragrafos[1]["negrito"])
        self.assertTrue(paragrafos[1]["centralizado"])
        self.assertFalse(paragrafos[2]["centralizado"])

    def test_arquivo_invalido(self):
        for ruim in (b"", b"nao e docx"):
            with self.assertRaises(documentos.ErroDocumento):
                documentos.validar_docx(ruim)
        vazio = io.BytesIO()
        Document().save(vazio)
        with tempfile.TemporaryDirectory() as pasta, self.assertRaises(documentos.ErroDocumento):
            documentos.Repositorio(Path(pasta) / "d.db").criar_modelo("Sem campos", "outro", vazio.getvalue(), "u")

    def test_valores_automaticos(self):
        v = documentos.valores_automaticos(
            {"nome": "Ana", "cpf_cnpj": "123", "nacionalidade": "brasileira", "estado_civil": "solteira", "profissao": "médica",
             "rg_numero": "1", "rg_emissor": "SSP", "endereco_rua": "Rua A", "endereco_numero": "10", "endereco_cidade": "SP", "endereco_estado": "SP"},
            {"numero": "0001", "titulo": "Caso"})
        self.assertEqual(v["cliente_qualificacao"], "Ana, brasileira, solteira, médica, RG 1 SSP, CPF/CNPJ 123, residente em Rua A, 10, SP/SP")
        self.assertEqual(v["caso_numero"], "0001")
        self.assertNotIn("cliente_email", v)

    def test_signatarios(self):
        s = documentos.signatarios_zapsign([{"nome": "Ana", "email": "a@b.com", "telefone": "+55 (11) 99999-8888"}], "email")
        self.assertEqual((s[0]["phone_number"], s[0]["send_automatic_email"], s[0]["send_automatic_whatsapp"]), ("11999998888", True, False))
        with self.assertRaises(documentos.ErroDocumento):
            documentos.signatarios_zapsign([{"nome": "Ana", "email": "ruim"}], "email")
        with self.assertRaises(documentos.ErroDocumento):
            documentos.signatarios_zapsign([{"nome": "Ana"}], "whatsapp")
        with self.assertRaises(documentos.ErroDocumento):
            documentos.signatarios_zapsign([], "email")

    def test_fluxo_de_estados(self):
        with tempfile.TemporaryDirectory() as pasta:
            repo = documentos.Repositorio(Path(pasta) / "d.db")
            modelo = repo.criar_modelo("Procuração", "procuracao", _modelo(), "u")
            doc = repo.criar_documento(modelo["id"], "Procuração Ana", "c1", None, {}, b"docx", b"pdf", "u")
            self.assertEqual(doc["status"], "gerado")
            repo.marcar_enviado(doc["id"], "tok", [{"nome": "Ana"}])
            self.assertTrue(repo.aplicar_estado("tok", "assinado", [{"nome": "Ana", "status": "signed"}], b"%PDF"))
            self.assertEqual(repo.documento(doc["id"])["status"], "assinado")
            repo.aplicar_estado("tok", "enviado")  # aviso atrasado/duplicado não desfaz a assinatura
            self.assertEqual(repo.documento(doc["id"])["status"], "assinado")
            self.assertEqual(repo.arquivo(doc["id"], "assinado"), b"%PDF")
            self.assertFalse(repo.aplicar_estado("outro", "assinado"))
            self.assertEqual(documentos.status_do_retorno({"status": "signed"}), "assinado")
            self.assertEqual(documentos.status_do_retorno({"status": "pending"}, "doc_refused"), "recusado")

    def test_migracao_de_tabela_antiga(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as pasta:
            caminho = Path(pasta) / "d.db"
            c = sqlite3.connect(caminho)
            c.execute("CREATE TABLE documentos_gerados (id INTEGER PRIMARY KEY AUTOINCREMENT, modelo_id INTEGER, nome TEXT NOT NULL, "
                      "cliente_id TEXT, caso_id TEXT, valores TEXT NOT NULL, docx BLOB NOT NULL, pdf BLOB, status TEXT NOT NULL DEFAULT 'gerado', "
                      "zap_token TEXT, signatarios TEXT, assinado BLOB, criado_em TEXT NOT NULL, criado_por TEXT, atualizado_em TEXT NOT NULL)")
            c.execute("INSERT INTO documentos_gerados (nome,valores,docx,criado_em,atualizado_em) VALUES ('Antigo','{}',x'00','a','a')")
            c.commit(); c.close()
            repo = documentos.Repositorio(caminho)
            doc = repo.documentos()[0]
            self.assertEqual((doc["nome"], doc["visualizado_em"], doc["alerta"]), ("Antigo", None, None))
            documentos.Repositorio(caminho)  # segunda abertura não falha


    def test_valores_da_publicacao(self):
        pub = {"hash": "h1", "numero_processo": "10012348320268260100", "dados": {
            "data_disponibilizacao": "2026-11-05T00:00:00", "tipoComunicacao": "Intimação", "nomeOrgao": "1ª Vara",
            "siglaTribunal": "TJSP", "texto": "x" * 9000, "numeroprocessocommascara": "1001234-83.2026.8.26.0100"}}
        atividades = [{"origem_djen_hash": "h1", "tipo": "prazo", "data": "2099-12-01"},
                      {"origem_djen_hash": "outra", "tipo": "prazo", "data": "2099-01-01"},
                      {"origem_djen_hash": "h1", "tipo": "tarefa", "data": "2099-02-01"}]
        caso = {"polos": [{"cliente_id": "c1", "polo": "ativo"}], "foro": "São Paulo"}
        v = documentos.valores_da_publicacao(pub, caso, {"orgao_julgador": "2ª Vara Cível"}, atividades, "c1",
                                             {"prazo_padrao": {"valor": "contestacao"}, "faixas": {"prazo_padrao": "alta"}})
        self.assertEqual(v["publicacao_data"], "05/11/2026")
        self.assertEqual(v["processo_numero"], "1001234-83.2026.8.26.0100")
        self.assertEqual(v["processo_vara"], "2ª Vara Cível")  # a capa vale mais que o órgão da publicação
        self.assertEqual((v["prazo_final"], v["cliente_polo"], v["tribunal"]), ("01/12/2099", "Polo ativo (autor)", "TJSP"))
        self.assertEqual(v["enderecamento"], "2ª Vara Cível da Comarca de São Paulo")
        self.assertEqual(len(v["publicacao_texto"]), 8000)
        self.assertIn("contestação", v["prazo_nome"])
        sem = documentos.valores_da_publicacao({"hash": "h2", "dados": {}}, None, None, [], None,
                                               {"prazo_padrao": {"valor": "contestacao"}, "faixas": {"prazo_padrao": "baixa"}})
        self.assertEqual(sem, {})  # sem dado, sem chave; triagem de baixa confiança não sugere prazo

    def test_enderecamento_orgao_mais_comarca(self):
        e = documentos.enderecamento
        self.assertEqual(e("1ª Vara Cível", "São Paulo"), "1ª Vara Cível da Comarca de São Paulo")
        self.assertEqual(e("1ª Vara Cível", "Comarca de Campinas"), "1ª Vara Cível da Comarca de Campinas")  # não repete "Comarca de"
        self.assertEqual(e("1ª Vara Cível da Comarca de Santos", "São Paulo"), "1ª Vara Cível da Comarca de Santos")  # o órgão já diz a comarca
        self.assertEqual(e("1ª Vara Cível", "Foro Regional de Pinheiros"), "1ª Vara Cível do Foro Regional de Pinheiros")
        self.assertEqual((e("1ª Vara Cível", ""), e("", "São Paulo"), e("", "")), ("1ª Vara Cível", "Comarca de São Paulo", ""))

    def test_campo_com_acento_e_maiuscula_no_modelo(self):
        d = Document()
        d.add_paragraph("AO JUÍZO DA {{Endereçamento}}. Processo {{ENDERECAMENTO}}.")
        s = io.BytesIO()
        d.save(s)
        self.assertEqual(documentos.extrair_variaveis(s.getvalue()), ["enderecamento"])  # os dois são o mesmo campo
        pronto = documentos.preencher(s.getvalue(), {"enderecamento": "1ª Vara da Comarca de Santos"})
        self.assertIn("AO JUÍZO DA 1ª Vara da Comarca de Santos. Processo 1ª Vara da Comarca de Santos.", _texto(pronto))

    def test_modelos_de_peca_de_exemplo(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("gerar_modelos_pecas", Path(__file__).parent / "scripts" / "gerar_modelos_pecas.py")
        modulo = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(modulo)
        with tempfile.TemporaryDirectory() as pasta:
            arquivos = modulo.gerar(Path(pasta))
            self.assertEqual(len(arquivos), 5)
            for arquivo in arquivos:
                docx = arquivo.read_bytes()
                campos = documentos.validar_docx(docx)
                desconhecidos = [c for c in campos if c not in documentos.VARIAVEIS]
                self.assertEqual(desconhecidos, [], arquivo.name)  # todo campo aparece no catálogo, com rótulo
                self.assertIn("enderecamento", campos, arquivo.name)
                pronto = documentos.preencher(docx, {c: "x" for c in campos})
                self.assertNotIn("{{", _texto(pronto), arquivo.name)

    def test_migracao_da_origem_da_publicacao(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as pasta:
            caminho = Path(pasta) / "d.db"
            c = sqlite3.connect(caminho)
            c.execute("CREATE TABLE documentos_gerados (id INTEGER PRIMARY KEY AUTOINCREMENT, modelo_id INTEGER, nome TEXT NOT NULL, "
                      "cliente_id TEXT, caso_id TEXT, valores TEXT NOT NULL, docx BLOB NOT NULL, pdf BLOB, status TEXT NOT NULL DEFAULT 'gerado', "
                      "zap_token TEXT, signatarios TEXT, assinado BLOB, visualizado_em TEXT, alerta TEXT, criado_em TEXT NOT NULL, criado_por TEXT, atualizado_em TEXT NOT NULL)")
            c.execute("INSERT INTO documentos_gerados (nome,valores,docx,criado_em,atualizado_em) VALUES ('Antigo','{}',x'00','a','a')")
            c.commit()
            c.close()
            repo = documentos.Repositorio(caminho)
            self.assertIsNone(repo.documentos()[0]["publicacao_hash"])
            self.assertEqual(repo.documentos(publicacao_hash="x"), [])


if __name__ == "__main__":
    unittest.main()
