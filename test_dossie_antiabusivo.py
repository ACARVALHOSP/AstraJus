"""Dossiê Antiabusivo: checklist do Tema 1198, citações, faixa de dano, serviço, HTTP e DOCX."""
import asyncio
import io
import json
import sqlite3
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from docx import Document

import server
from modulos.dossie_antiabusivo import regras, servico

HOJE = date(2026, 11, 29)


def _completo(**mudar) -> dict:
    """Dossiê de negativação com tudo certo (o checklist fecha)."""
    d = servico._novo("c1", "negativacao", "ana")
    d.update(reu="Banco Bradesco S.A.", comarca="Campinas")
    d["entrevista"] = {"respostas": {i: "resposta do cliente" for i, _ in regras.TIPOS["negativacao"]["perguntas"]},
                       "registrada_em": "2026-11-20T12:00:00+00:00", "registrada_por": "ana"}
    d["documentos"].update(procuracao_data="2026-11-10", procuracao_especifica=True, identidade=True,
                           residencia_data="2026-11-01", residencia_em_nome=True, provas=["extrato_protecao"])
    d["tentativa"] = {"canal": "SAC", "protocolo": "123", "data": "2026-10-01"}
    for chave, valor in mudar.items():
        d[chave] = valor
    return d


CLIENTE = {"id": "c1", "nome": "Maria", "endereco_cidade": "Campinas"}


def _item(avaliacao, id_):
    return next(i for i in avaliacao["itens"] if i["id"] == id_)


class ChecklistTest(unittest.TestCase):
    def test_completo_fica_pronto(self):
        a = regras.avaliar(_completo(), CLIENTE, [], HOJE)
        self.assertTrue(a["pronto"], a)
        self.assertEqual(a["pendencias"], 0)

    def test_vazio_tem_pendencias_em_tudo_menos_repeticao(self):
        a = regras.avaliar(servico._novo("c1", "negativacao", "ana"), {}, [], HOJE)
        self.assertFalse(a["pronto"])
        self.assertEqual({i["id"] for i in a["itens"] if i["situacao"] != "ok"},
                         {"entrevista", "procuracao", "identidade", "residencia", "provas", "tentativa", "foro"})

    def test_procuracao_velha_ou_generica(self):
        d = _completo()
        d["documentos"]["procuracao_data"] = (HOJE - timedelta(days=regras.VALIDADE_DIAS + 1)).isoformat()
        self.assertEqual(_item(regras.avaliar(d, CLIENTE, [], HOJE), "procuracao")["situacao"], "alerta")
        d = _completo()
        d["documentos"]["procuracao_especifica"] = False
        self.assertEqual(_item(regras.avaliar(d, CLIENTE, [], HOJE), "procuracao")["situacao"], "pendente")

    def test_data_no_futuro_e_alerta(self):
        d = _completo()
        d["documentos"]["residencia_data"] = "2027-01-01"
        self.assertEqual(_item(regras.avaliar(d, CLIENTE, [], HOJE), "residencia")["situacao"], "alerta")

    def test_comprovante_de_terceiro_precisa_de_declaracao(self):
        d = _completo()
        d["documentos"]["residencia_em_nome"] = False
        self.assertEqual(_item(regras.avaliar(d, CLIENTE, [], HOJE), "residencia")["situacao"], "pendente")
        d["documentos"]["residencia_declaracao"] = True
        self.assertEqual(_item(regras.avaliar(d, CLIENTE, [], HOJE), "residencia")["situacao"], "ok")

    def test_prova_obrigatoria_do_tipo(self):
        d = _completo()
        d["documentos"]["provas"] = ["credito_negado"]  # só a opcional
        self.assertEqual(_item(regras.avaliar(d, CLIENTE, [], HOJE), "provas")["situacao"], "pendente")

    def test_foro_distante_exige_justificativa(self):
        d = _completo(comarca="Manaus")
        self.assertEqual(_item(regras.avaliar(d, CLIENTE, [], HOJE), "foro")["situacao"], "alerta")
        d["justificativas"]["foro"] = "Contrato assinado e executado em Manaus."
        self.assertEqual(_item(regras.avaliar(d, CLIENTE, [], HOJE), "foro")["situacao"], "ok")
        self.assertEqual(_item(regras.avaliar(_completo(comarca="Foro de Campinas"), {**CLIENTE, "endereco_cidade": "CAMPINAS"}, [], HOJE),
                               "foro")["situacao"], "ok")

    def test_repeticao_exige_justificativa(self):
        d = _completo()
        a = regras.avaliar(d, CLIENTE, ['processo "Maria x Bradesco"'], HOJE)
        self.assertEqual(_item(a, "repeticao")["situacao"], "alerta")
        d["justificativas"]["repeticao"] = "Outro contrato, de 2019, já quitado."
        self.assertTrue(regras.avaliar(d, CLIENTE, ['processo "Maria x Bradesco"'], HOJE)["pronto"])

    def test_chave_do_reu(self):
        self.assertEqual(regras.chave_reu("Banco Bradesco S.A."), "bradesco")
        self.assertEqual(regras.chave_reu("Itaú Unibanco S/A"), "itau unibanco")
        self.assertTrue(regras.menciona_reu("Maria da Silva x BRADESCO", "bradesco"))
        self.assertFalse(regras.menciona_reu("Maria x Itaú", "bradesco"))


class CitacoesTest(unittest.TestCase):
    TEXTO = ("Conforme a Apelação Cível 1001234-56.2023.8.26.0100 e o AgInt no REsp 1.234.567/SP (STJ), "
             "e ainda a Súmula 385 do STJ, a Súmula Vinculante 13 e o Tema 1198 do STJ. Repete: 1001234-56.2023.8.26.0100.")

    def test_extrai_tipos_sem_repetir(self):
        c = regras.extrair_citacoes(self.TEXTO)
        self.assertEqual([i["tipo"] for i in c], ["processo", "julgado_superior", "sumula", "sumula", "tema"])
        self.assertEqual(c[0]["numero"], "10012345620238260100")
        self.assertEqual((c[1]["texto"], c[1]["tribunal"]), ("AgInt no REsp 1.234.567/SP", "STJ"))
        self.assertEqual([c[2]["tribunal"], c[3]["tribunal"], c[4]["tribunal"]], ["STJ", "STF", "STJ"])

    def test_verificar_texto_com_datajud_falso(self):
        def com_dv(sem_dv: str) -> str:  # 7 dígitos + 11 dígitos -> número CNJ com dígito verificador correto
            return sem_dv[:7] + servico.cnj.calcular_dv(sem_dv[:7] + "00" + sem_dv[7:]) + sem_dv[7:]
        valido, outro = com_dv("100123420238260100"), com_dv("100999920248260100")
        errado = valido[:7] + f"{(int(valido[7:9]) + 1) % 100:02d}" + valido[9:]
        chamadas = []

        async def falso(tribunal, numero):
            chamadas.append((tribunal, numero))
            if numero == valido:
                return {"encontrado": True, "processos": [{"grau_descricao": "2º grau", "classe": "Apelação Cível", "orgaoJulgador": "10ª Câmara"}]}
            return {"encontrado": False}
        original = server.consultar_processo_datajud
        server.consultar_processo_datajud = falso
        try:
            texto = f"Ver {valido}, {outro}, o errado {errado} e a Súmula 7 do STJ."
            r = asyncio.run(servico.verificar_texto(texto))
        finally:
            server.consultar_processo_datajud = original
        situacoes = [i["situacao"] for i in r["itens"]]
        self.assertEqual(situacoes, ["confirmada", "nao_encontrada", "invalida", "conferir"])
        self.assertEqual(r["itens"][0]["registros"][0]["classe"], "Apelação Cível")
        self.assertEqual({t for t, _ in chamadas}, {"tjsp"})
        self.assertEqual(len(chamadas), 2)  # o de dígito errado nem consulta


    def test_datajud_lento_vira_nao_verificavel(self):
        async def lento(tribunal, numero):
            await asyncio.sleep(5)
        original, limite = server.consultar_processo_datajud, servico.TEMPO_MAX_CNJ_S
        server.consultar_processo_datajud, servico.TEMPO_MAX_CNJ_S = lento, 0.05
        try:
            r = asyncio.run(servico.verificar_texto("Autos 1006314-27.2023.8.26.0005."))
        finally:
            server.consultar_processo_datajud, servico.TEMPO_MAX_CNJ_S = original, limite
        self.assertEqual(r["itens"][0]["situacao"], "nao_verificavel")
        self.assertIn("demorou", r["itens"][0]["detalhe"])


class FaixaTest(unittest.TestCase):
    def test_valor_ligado_ao_dano_moral(self):
        ementa = ("APELAÇÃO. Inscrição indevida. Dano moral configurado. Indenização reduzida de R$ 20.000,00 para R$ 8.000,00. "
                  "Honorários de R$ 2.000,00.")
        self.assertEqual(regras.valor_moral_da_ementa(ementa), 8000.0)
        self.assertIsNone(regras.valor_moral_da_ementa("Custas de R$ 500,00. Recurso provido."))

    def test_quartis(self):
        acordaos = [{"ementa": f"Danos morais fixados em R$ {v}.000,00.", "classe": "Apelação"} for v in (2, 4, 6, 8, 10)]
        acordaos.append({"ementa": "Sem valor."})
        f = regras.faixa_dano(acordaos)
        self.assertEqual((f["n"], f["minimo"], f["mediana"], f["maximo"], f["analisados"]), (5, 2000.0, 6000.0, 10000.0, 6))
        self.assertEqual((f["p25"], f["p75"]), (4000.0, 8000.0))
        self.assertEqual(regras.faixa_dano([]), {"n": 0, "amostras": []})


class ServicoTest(unittest.TestCase):
    def setUp(self):
        self.banco = str(Path(tempfile.mkdtemp()) / "t.db")
        con = sqlite3.connect(self.banco)
        con.executescript("""
            CREATE TABLE clientes (id TEXT PRIMARY KEY, nome TEXT, cpf_cnpj TEXT, tipo_pessoa TEXT, endereco_rua TEXT, endereco_numero TEXT,
                                   endereco_bairro TEXT, endereco_cidade TEXT, endereco_estado TEXT);
            CREATE TABLE casos (id TEXT PRIMARY KEY, cliente_id TEXT, titulo TEXT, acao TEXT);
            CREATE TABLE caso_clientes (caso_id TEXT, cliente_id TEXT);
            CREATE TABLE caso_processo_capa (caso_id TEXT, numero_processo TEXT, nome_processo TEXT);
            INSERT INTO clientes VALUES ('c1', 'Maria Souza', '123.456.789-00', 'fisica', 'Rua A', '10', 'Centro', 'Campinas', 'SP');
            INSERT INTO clientes VALUES ('c2', 'João', NULL, 'fisica', NULL, NULL, NULL, NULL, NULL);
            INSERT INTO casos VALUES ('k1', 'c1', 'Maria x Bradesco (cartão)', 'Indenização');
            INSERT INTO casos VALUES ('k2', 'c2', 'João x Vivo', NULL);
        """)
        servico.migrar(con)
        con.commit()
        con.close()

    def _preencher(self, id_: str) -> dict:
        hoje = servico._hoje()
        return servico._atualizar(id_, {
            "entrevista": {"respostas": {i: "relato do cliente" for i, _ in regras.TIPOS["negativacao"]["perguntas"]}},
            "documentos": {"procuracao_data": hoje.isoformat(), "procuracao_especifica": True, "identidade": True,
                           "residencia_data": hoje.isoformat(), "residencia_em_nome": True, "provas": ["extrato_protecao", "inventada"]},
            "tentativa": {"canal": "consumidor.gov.br", "protocolo": "2026.11.001", "data": hoje.isoformat()},
            "dano": {"materiais": [{"descricao": "Taxa paga", "valor": "150.5"}, {"descricao": "", "valor": None}], "moral_pedido": 8000},
        }, "ana")

    def test_fluxo_completo_e_anexo(self):
        criado = servico._criar({"cliente_id": "c1", "tipo": "negativacao", "reu": "Banco Bradesco S.A.", "comarca": "Campinas"}, "ana")
        id_ = criado["dossie"]["id"]
        self.assertFalse(criado["avaliacao"]["pronto"])
        with self.assertRaises(ValueError):
            servico.montar_anexo(criado)  # sem checklist completo, sem anexo
        r = self._preencher(id_)
        self.assertEqual(r["dossie"]["documentos"]["provas"], ["extrato_protecao"])  # prova desconhecida é descartada
        self.assertEqual(r["dossie"]["entrevista"]["registrada_por"], "ana")
        self.assertEqual(r["dano"]["total_materiais"], 150.5)
        self.assertEqual(len(r["dossie"]["dano"]["materiais"]), 1)
        # o caso k1 menciona o Bradesco: ação repetida até justificar ou vincular o dossiê a ele
        self.assertEqual(_item(r["avaliacao"], "repeticao")["situacao"], "alerta")
        r = servico._atualizar(id_, {"caso_id": "k1"}, "ana")
        self.assertTrue(r["avaliacao"]["pronto"], r["avaliacao"])
        texto = "\n".join(p.text for p in Document(io.BytesIO(servico.montar_anexo(r))).paragraphs)
        self.assertIn("Tema 1198", texto)
        self.assertNotIn("relato do cliente", texto)  # a entrevista não vai para o anexo (sigilo)
        tabelas = " ".join(c.text for t in Document(io.BytesIO(servico.montar_anexo(r))).tables for row in t.rows for c in row.cells)
        self.assertIn("2026.11.001", tabelas)
        self.assertIn("R$ 8.000,00", tabelas)
        notificacao = Document(io.BytesIO(servico.montar_notificacao(r)))
        self.assertIn("relato do cliente", "\n".join(p.text for p in notificacao.paragraphs))
        self.assertEqual(servico._listar()["dossies"][0]["pronto"], True)

    def test_outro_dossie_do_mesmo_reu_e_repeticao(self):
        a = servico._criar({"cliente_id": "c1", "tipo": "negativacao", "reu": "Bradesco", "comarca": "Campinas", "caso_id": "k1"}, "ana")
        b = servico._criar({"cliente_id": "c1", "tipo": "bancario", "reu": "BANCO BRADESCO SA", "comarca": "Campinas"}, "ana")
        self.assertIn("outro dossiê", _item(b["avaliacao"], "repeticao")["detalhe"])
        self.assertEqual(_item(servico._obter(a["dossie"]["id"])["avaliacao"], "repeticao")["situacao"], "alerta")

    def test_validacoes(self):
        with self.assertRaises(ValueError):
            servico._criar({"cliente_id": "zz", "tipo": "negativacao", "reu": "X"}, "ana")
        with self.assertRaises(ValueError):
            servico._criar({"cliente_id": "c1", "tipo": "inexistente", "reu": "X"}, "ana")
        with self.assertRaises(ValueError):
            servico._criar({"cliente_id": "c1", "tipo": "aereo", "reu": "  "}, "ana")
        id_ = servico._criar({"cliente_id": "c1", "tipo": "aereo", "reu": "Azul"}, "ana")["dossie"]["id"]
        for pedido in ({"caso_id": "k2"}, {"documentos": {"procuracao_data": "31/12/2026"}}, {"tentativa": {"canal": "WhatsApp"}},
                       {"dano": {"moral_pedido": -1}}, {"dano": {"materiais": "x"}}, {"entrevista": []}):
            with self.assertRaises(ValueError, msg=pedido):
                servico._atualizar(id_, pedido, "ana")
        with self.assertRaises(LookupError):
            servico._obter("nao-existe")

    def test_entrevista_so_registra_quando_muda(self):
        id_ = servico._criar({"cliente_id": "c1", "tipo": "aereo", "reu": "Azul"}, "ana")["dossie"]["id"]
        r = servico._atualizar(id_, {"entrevista": {"respostas": {"fatos": "Voo cancelado"}}}, "ana")
        self.assertEqual(r["dossie"]["entrevista"]["registrada_por"], "ana")
        r = servico._atualizar(id_, {"entrevista": {"respostas": {"fatos": "Voo cancelado"}}, "comarca": "Campinas"}, "bia")
        self.assertEqual(r["dossie"]["entrevista"]["registrada_por"], "ana")

    def test_http(self):
        enviados = []

        async def send(msg):
            enviados.append(msg)

        def corpo(dados):
            async def receber():
                return {"type": "http.request", "body": json.dumps(dados).encode(), "more_body": False}
            return receber

        def chamar(metodo, caminho, dados=None):
            enviados.clear()
            escopo = {"method": metodo, "query_string": b"", "usuario": "ana"}
            self.assertTrue(asyncio.run(servico.http_com_corpo(escopo, corpo(dados or {}), send, caminho)))
            return enviados[0]["status"], enviados[1]["body"]

        status, bruto = chamar("POST", "/dossie-antiabusivo", {"cliente_id": "c1", "tipo": "negativacao", "reu": "Serasa", "comarca": "Campinas"})
        self.assertEqual(status, 201)
        id_ = json.loads(bruto)["dossie"]["id"]
        self.assertEqual(chamar("GET", "/dossie-antiabusivo")[0], 200)
        self.assertEqual(chamar("PUT", f"/dossie-antiabusivo/{id_}", {"tipo": "xx"})[0], 400)
        self.assertEqual(chamar("GET", f"/dossie-antiabusivo/{id_}/anexo.docx")[0], 409)
        self.assertEqual(chamar("GET", f"/dossie-antiabusivo/{id_}/notificacao.docx")[0], 400)
        chamar("PUT", f"/dossie-antiabusivo/{id_}", {"entrevista": {"respostas": {"fatos": "Descobri ao pedir crédito."}}})
        status, bruto = chamar("GET", f"/dossie-antiabusivo/{id_}/notificacao.docx")
        self.assertEqual(status, 200)
        self.assertTrue(bruto.startswith(b"PK"))
        self.assertEqual(chamar("GET", "/dossie-antiabusivo/nada")[0], 404)
        self.assertEqual(chamar("DELETE", f"/dossie-antiabusivo/{id_}")[0], 200)
        self.assertEqual(chamar("DELETE", f"/dossie-antiabusivo/{id_}")[0], 404)
        self.assertFalse(asyncio.run(servico.http_com_corpo({"method": "GET"}, corpo({}), send, "/dossie-antiabusivox")))

    def test_faixa_usa_cache(self):
        chamadas = []

        async def falsa(termo, pagina=1, **_):
            chamadas.append(pagina)
            return {"resultados": [{"ementa": f"Dano moral de R$ {v}.000,00."} for v in range(1, 11)] if pagina == 1 else []}
        from modulos.jurisprudencia import servico as jurisprudencia
        original = jurisprudencia.consultar_jurisprudencia_tjsp
        jurisprudencia.consultar_jurisprudencia_tjsp = falsa
        try:
            f = asyncio.run(servico._faixa("negativacao", False))
            self.assertEqual((f["n"], f["mediana"]), (10, 5500.0))
            asyncio.run(servico._faixa("negativacao", False))
            self.assertEqual(chamadas, [1, 2])  # a segunda vem do cache
            asyncio.run(servico._faixa("negativacao", True))
            self.assertEqual(chamadas, [1, 2, 1, 2])
        finally:
            jurisprudencia.consultar_jurisprudencia_tjsp = original
        id_ = servico._criar({"cliente_id": "c1", "tipo": "negativacao", "reu": "Serasa", "comarca": "Campinas"}, "ana")["dossie"]["id"]
        r = servico._atualizar(id_, {"dano": {"moral_pedido": 50000}}, "ana")
        self.assertEqual(r["dano"]["faixa_tjsp"]["n"], 10)
        self.assertEqual(len(r["dano"]["avisos"]), 1)  # 50 mil passa do dobro do 3º quartil


if __name__ == "__main__":
    unittest.main()
