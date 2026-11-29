"""Módulo Dossiê Antiabusivo: monta, antes da distribuição, a prova de interesse de agir e de autenticidade que o
juiz pode exigir quando vê indício de litigância abusiva (Tema 1198 do STJ, Recomendação CNJ 159/2024).

Cada dossiê junta a entrevista com o cliente, os documentos-chave, a tentativa prévia de solução, a coerência do
foro, a checagem de ação repetida, a quantificação do dano (com a faixa de dano moral do TJSP como referência
interna) e a conferência das citações da peça no DataJud. Gera o anexo da inicial e a notificação prévia ao réu.

O anexo só sai com o checklist completo, para a ferramenta não virar fábrica de ações. As respostas da entrevista
ficam no escritório (sigilo profissional): o anexo diz quando e por quem ela foi feita, não o que o cliente disse."""
import asyncio
import io
import json
import sqlite3
import uuid
from datetime import date, datetime, timedelta, timezone
from urllib.parse import parse_qsl

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Pt

import cnj
from modulos.contrato import ferramenta
from modulos.dossie_antiabusivo import regras
from modulos.nucleo import nucleo

BRASILIA = timezone(timedelta(hours=-3))
PREFIXO = "/dossie-antiabusivo"
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
VALIDADE_FAIXA = timedelta(days=7)
PAGINAS_FAIXA = 3
LIMITE_CNJ, PARALELO_CNJ, TEMPO_MAX_CNJ_S = 15, 4, 60
LIMITE_TEXTO_CITACOES = 256 * 1024
_BANCO: str | None = None


def migrar(conexao) -> None:
    global _BANCO
    conexao.execute(
        "CREATE TABLE IF NOT EXISTS dossies_antiabusivos (id TEXT PRIMARY KEY, cliente_id TEXT NOT NULL, reu_chave TEXT NOT NULL, "
        "dados TEXT NOT NULL, criado_por TEXT, criado_em TEXT NOT NULL, atualizado_em TEXT NOT NULL)")
    conexao.execute("CREATE INDEX IF NOT EXISTS idx_dossies_antiabusivos_cliente ON dossies_antiabusivos (cliente_id, reu_chave)")
    conexao.execute("CREATE TABLE IF NOT EXISTS dossie_faixas_dano (tipo TEXT PRIMARY KEY, dados TEXT NOT NULL, atualizado_em TEXT NOT NULL)")
    arquivo = next((linha[2] for linha in conexao.execute("PRAGMA database_list") if linha[1] == "main"), "")
    _BANCO = arquivo or None


def _conectar() -> sqlite3.Connection:
    if not _BANCO:
        raise RuntimeError("O banco do módulo ainda não está pronto.")
    return sqlite3.connect(_BANCO)


def _agora() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _hoje() -> date:
    return datetime.now(BRASILIA).date()


# -- validação da entrada (fronteira de confiança) ----------------------------------------------------------
def _texto(valor, limite: int) -> str:
    if valor is None:
        return ""
    if not isinstance(valor, (str, int, float)):
        raise ValueError("Texto inválido.")
    return str(valor).strip()[:limite]


def _data(valor) -> str | None:
    if valor in (None, ""):
        return None
    try:
        return date.fromisoformat(str(valor)[:10]).isoformat()
    except ValueError:
        raise ValueError("Data inválida: use o formato AAAA-MM-DD.") from None


def _valor(valor) -> float | None:
    if valor in (None, ""):
        return None
    try:
        numero = round(float(valor), 2)
    except (TypeError, ValueError):
        raise ValueError("Valor inválido.") from None
    if not 0 <= numero <= 1e9:
        raise ValueError("Valor fora do limite.")
    return numero


def _dict(valor, nome: str) -> dict:
    if valor is None:
        return {}
    if not isinstance(valor, dict):
        raise ValueError(f"'{nome}' deve ser um objeto.")
    return valor


def _novo(cliente_id: str, tipo: str, usuario: str) -> dict:
    agora = _agora()
    return {"tipo": tipo, "cliente_id": cliente_id, "caso_id": None, "reu": "", "comarca": "",
            "entrevista": {"respostas": {}, "registrada_em": None, "registrada_por": None},
            "documentos": {"procuracao_data": None, "procuracao_especifica": False, "identidade": False, "residencia_data": None,
                           "residencia_em_nome": False, "residencia_declaracao": False, "provas": []},
            "tentativa": {"canal": "", "protocolo": "", "data": None},
            "justificativas": {"foro": "", "repeticao": ""},
            "dano": {"materiais": [], "moral_pedido": None},
            "citacoes": None, "criado_por": usuario, "criado_em": agora, "atualizado_em": agora}


def _aplicar(d: dict, pedido: dict, usuario: str, con: sqlite3.Connection) -> None:
    """Aplica uma alteração parcial já validada campo a campo. Só as chaves conhecidas entram."""
    if "tipo" in pedido:
        if pedido["tipo"] not in regras.TIPOS:
            raise ValueError("Tipo de ação inválido.")
        d["tipo"] = pedido["tipo"]
    if "reu" in pedido:
        d["reu"] = _texto(pedido["reu"], 200)
    if "comarca" in pedido:
        d["comarca"] = _texto(pedido["comarca"], 120)
    if "caso_id" in pedido:
        caso_id = _texto(pedido["caso_id"], 64) or None
        if caso_id and not con.execute(
                "SELECT 1 FROM casos WHERE id = ? AND (cliente_id = ? OR id IN (SELECT caso_id FROM caso_clientes WHERE cliente_id = ?))",
                (caso_id, d["cliente_id"], d["cliente_id"])).fetchone():
            raise ValueError("Processo não encontrado para este cliente.")
        d["caso_id"] = caso_id
    if "entrevista" in pedido:
        respostas = _dict(_dict(pedido["entrevista"], "entrevista").get("respostas"), "respostas")
        validas = {i for t in regras.TIPOS.values() for i, _ in t["perguntas"]}
        novas = {**d["entrevista"]["respostas"], **{k: _texto(v, 4000) for k, v in respostas.items() if k in validas}}
        if novas != d["entrevista"]["respostas"]:  # quem e quando: a prova de que houve entrevista real
            d["entrevista"] = {"respostas": novas, "registrada_em": _agora(), "registrada_por": usuario}
    if "documentos" in pedido:
        docs, atual = _dict(pedido["documentos"], "documentos"), d["documentos"]
        for campo in ("procuracao_data", "residencia_data"):
            if campo in docs:
                atual[campo] = _data(docs[campo])
        for campo in ("procuracao_especifica", "identidade", "residencia_em_nome", "residencia_declaracao"):
            if campo in docs:
                atual[campo] = bool(docs[campo])
        if "provas" in docs:
            if not isinstance(docs["provas"], list):
                raise ValueError("'provas' deve ser uma lista.")
            validas = {i for t in regras.TIPOS.values() for i, _, _ in t["provas"]}
            atual["provas"] = sorted({str(p) for p in docs["provas"] if str(p) in validas})
    if "tentativa" in pedido:
        t = _dict(pedido["tentativa"], "tentativa")
        canal = _texto(t.get("canal", d["tentativa"]["canal"]), 60)
        if canal and canal not in regras.CANAIS:
            raise ValueError("Canal da tentativa inválido.")
        d["tentativa"] = {"canal": canal, "protocolo": _texto(t.get("protocolo", d["tentativa"]["protocolo"]), 120),
                          "data": _data(t.get("data", d["tentativa"]["data"]))}
    if "justificativas" in pedido:
        j = _dict(pedido["justificativas"], "justificativas")
        for campo in ("foro", "repeticao"):
            if campo in j:
                d["justificativas"][campo] = _texto(j[campo], 1000)
    if "dano" in pedido:
        dano = _dict(pedido["dano"], "dano")
        if "materiais" in dano:
            if not isinstance(dano["materiais"], list) or len(dano["materiais"]) > 50:
                raise ValueError("'materiais' deve ser uma lista de até 50 itens.")
            itens = []
            for m in dano["materiais"]:
                m = _dict(m, "item de dano material")
                descricao, valor = _texto(m.get("descricao"), 200), _valor(m.get("valor"))
                if descricao or valor:
                    itens.append({"descricao": descricao, "valor": valor or 0.0})
            d["dano"]["materiais"] = itens
        if "moral_pedido" in dano:
            d["dano"]["moral_pedido"] = _valor(dano["moral_pedido"])
    d["atualizado_em"] = _agora()


# -- persistência ---------------------------------------------------------------------------------------------
def _cliente(con: sqlite3.Connection, cliente_id: str) -> dict | None:
    con.row_factory = sqlite3.Row
    linha = con.execute("SELECT id, nome, cpf_cnpj, tipo_pessoa, endereco_rua, endereco_numero, endereco_bairro, endereco_cidade, "
                        "endereco_estado FROM clientes WHERE id = ?", (cliente_id,)).fetchone()
    con.row_factory = None
    return dict(linha) if linha else None


def _carregar(con: sqlite3.Connection, id_: str) -> dict:
    linha = con.execute("SELECT dados FROM dossies_antiabusivos WHERE id = ?", (id_,)).fetchone()
    if not linha:
        raise LookupError("Dossiê não encontrado.")
    return {**json.loads(linha[0]), "id": id_}


def _salvar(con: sqlite3.Connection, d: dict) -> None:
    dados = {k: v for k, v in d.items() if k != "id"}
    con.execute(
        "INSERT INTO dossies_antiabusivos VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET cliente_id=excluded.cliente_id, "
        "reu_chave=excluded.reu_chave, dados=excluded.dados, atualizado_em=excluded.atualizado_em",
        (d["id"], d["cliente_id"], regras.chave_reu(d["reu"]), json.dumps(dados, ensure_ascii=False), d["criado_por"],
         d["criado_em"], d["atualizado_em"]))


def _repetidos(con: sqlite3.Connection, d: dict) -> list[str]:
    """Outros dossiês e processos do mesmo cliente que mencionam o mesmo réu (o processo do próprio dossiê não conta)."""
    chave = regras.chave_reu(d["reu"])
    if not chave:
        return []
    achados = []
    for id_, dados in con.execute("SELECT id, dados FROM dossies_antiabusivos WHERE cliente_id = ? AND reu_chave = ? AND id != ?",
                                  (d["cliente_id"], chave, d.get("id") or "")):
        outro = json.loads(dados)
        achados.append(f"outro dossiê de {regras.TIPOS.get(outro['tipo'], {}).get('rotulo', outro['tipo']).lower()} "
                       f"criado em {outro['criado_em'][:10]}")
    for caso_id, titulo, acao, nomes in con.execute(
            "SELECT c.id, c.titulo, c.acao, (SELECT group_concat(nome_processo, ' ') FROM caso_processo_capa WHERE caso_id = c.id) "
            "FROM casos c WHERE (c.cliente_id = ? OR c.id IN (SELECT caso_id FROM caso_clientes WHERE cliente_id = ?)) AND c.id != ?",
            (d["cliente_id"], d["cliente_id"], d.get("caso_id") or "")):
        if regras.menciona_reu(" ".join(x for x in (titulo, acao, nomes) if x), chave):
            achados.append(f"processo \"{titulo or acao or caso_id}\"")
    return achados


def _faixa_em_cache(con: sqlite3.Connection, tipo: str) -> dict | None:
    linha = con.execute("SELECT dados, atualizado_em FROM dossie_faixas_dano WHERE tipo = ?", (tipo,)).fetchone()
    return {**json.loads(linha[0]), "atualizado_em": linha[1]} if linha else None


def _avisos_dano(d: dict, faixa: dict | None) -> list[str]:
    pedido = d["dano"].get("moral_pedido")
    if not pedido or not faixa or faixa.get("n", 0) < 5:
        return []
    if pedido > 2 * faixa["p75"]:
        return [f"O dano moral pedido (R$ {pedido:,.2f}) passa do dobro do que o TJSP costuma fixar nesse tipo de caso "
                f"(75% das condenações até R$ {faixa['p75']:,.2f}). Pedido desproporcional também é indício de abuso."]
    return []


def _completo(con: sqlite3.Connection, d: dict) -> dict:
    cliente = _cliente(con, d["cliente_id"]) or {"id": d["cliente_id"], "nome": "(cliente excluído)"}
    faixa = _faixa_em_cache(con, d["tipo"])
    total_materiais = round(sum(m["valor"] for m in d["dano"]["materiais"]), 2)
    return {"dossie": d, "cliente": cliente, "avaliacao": regras.avaliar(d, cliente, _repetidos(con, d), _hoje()),
            "dano": {"total_materiais": total_materiais, "faixa_tjsp": faixa, "avisos": _avisos_dano(d, faixa)}}


def _listar() -> dict:
    with _conectar() as con:
        linhas = con.execute("SELECT d.id, d.dados, c.nome FROM dossies_antiabusivos d LEFT JOIN clientes c ON c.id = d.cliente_id "
                             "ORDER BY d.atualizado_em DESC LIMIT 500").fetchall()
        itens = []
        for id_, dados, nome in linhas:
            d = {**json.loads(dados), "id": id_}
            avaliacao = regras.avaliar(d, _cliente(con, d["cliente_id"]) or {}, _repetidos(con, d), _hoje())
            itens.append({"id": id_, "cliente_id": d["cliente_id"], "cliente_nome": nome or "(cliente excluído)", "tipo": d["tipo"],
                          "reu": d["reu"], "comarca": d["comarca"], "caso_id": d.get("caso_id"), "pronto": avaliacao["pronto"],
                          "pendencias": avaliacao["pendencias"], "atualizado_em": d["atualizado_em"]})
    con.close()
    return {"dossies": itens, "tipos": regras.tipos_publicos(), "canais": list(regras.CANAIS), "validade_dias": regras.VALIDADE_DIAS}


def _criar(pedido: dict, usuario: str) -> dict:
    cliente_id, tipo = _texto(pedido.get("cliente_id"), 64), pedido.get("tipo")
    if tipo not in regras.TIPOS:
        raise ValueError("Escolha o tipo de ação.")
    with _conectar() as con:
        if not cliente_id or not _cliente(con, cliente_id):
            raise ValueError("Cliente não encontrado.")
        d = {**_novo(cliente_id, tipo, usuario), "id": uuid.uuid4().hex}
        _aplicar(d, {k: v for k, v in pedido.items() if k in ("reu", "comarca", "caso_id")}, usuario, con)
        if not d["reu"]:
            raise ValueError("Informe o réu.")
        _salvar(con, d)
        resultado = _completo(con, d)
    con.close()
    return resultado


def _obter(id_: str) -> dict:
    with _conectar() as con:
        resultado = _completo(con, _carregar(con, id_))
    con.close()
    return resultado


def _atualizar(id_: str, pedido: dict, usuario: str) -> dict:
    with _conectar() as con:
        d = _carregar(con, id_)
        _aplicar(d, pedido, usuario, con)
        if not d["reu"]:
            raise ValueError("Informe o réu.")
        _salvar(con, d)
        resultado = _completo(con, d)
    con.close()
    return resultado


def _excluir(id_: str) -> None:
    with _conectar() as con:
        if not con.execute("DELETE FROM dossies_antiabusivos WHERE id = ?", (id_,)).rowcount:
            raise LookupError("Dossiê não encontrado.")
    con.close()


# -- citações e faixa (rede) ----------------------------------------------------------------------------------
async def _conferir_cnj(item: dict) -> dict:
    numero = item["numero"]
    if not cnj.dv_valido(numero):
        return {**item, "situacao": "invalida",
                "detalhe": f"O dígito verificador não confere (esperado {cnj.calcular_dv(numero)}): o número provavelmente foi digitado errado."}
    tribunal = cnj.tribunal_do_numero(numero)
    if not tribunal:
        return {**item, "situacao": "nao_verificavel", "detalhe": "Tribunal sem consulta pública no DataJud (ex.: STF). Confira no site do tribunal."}
    try:  # o DataJud sobrecarregado repete por minutos; a tela não pode esperar tanto por uma citação
        resposta = await asyncio.wait_for(nucleo.consultar_processo_datajud(tribunal, numero), TEMPO_MAX_CNJ_S)
    except asyncio.TimeoutError:
        resposta = {"erro": True, "mensagem": f"demorou mais de {TEMPO_MAX_CNJ_S} segundos. Tente de novo em alguns minutos."}
    if resposta.get("erro"):
        return {**item, "situacao": "nao_verificavel", "tribunal": tribunal.upper(),
                "detalhe": f"O DataJud não respondeu agora: {resposta.get('mensagem')}"}
    if not resposta.get("encontrado"):
        return {**item, "situacao": "nao_encontrada", "tribunal": tribunal.upper(),
                "detalhe": f"Não consta no DataJud do {tribunal.upper()}. Pode ser sigiloso ou recente demais; confirme antes de citar."}
    registros = [{"grau": p.get("grau_descricao"), "classe": p.get("classe"), "orgao": p.get("orgaoJulgador")}
                 for p in resposta.get("processos") or []]
    return {**item, "situacao": "confirmada", "tribunal": tribunal.upper(), "registros": registros,
            "detalhe": "Existe no DataJud. Confira se classe e órgão batem com o que a peça diz."}


async def verificar_texto(texto: str) -> dict:
    """Extrai as citações e confere no DataJud as que têm número CNJ. As demais ficam para conferência manual."""
    citacoes = regras.extrair_citacoes(texto or "")
    trava = asyncio.Semaphore(PARALELO_CNJ)
    cnjs = [c for c in citacoes if c["tipo"] == "processo"][:LIMITE_CNJ]

    async def conferir(item):
        async with trava:
            return await _conferir_cnj(item)
    conferidas = {c["chave"]: c for c in await asyncio.gather(*(conferir(c) for c in cnjs))}
    itens = []
    for c in citacoes:
        if c["chave"] in conferidas:
            itens.append(conferidas[c["chave"]])
        elif c["tipo"] == "processo":
            itens.append({**c, "situacao": "nao_verificavel", "detalhe": f"Passou do limite de {LIMITE_CNJ} conferências por vez."})
        else:
            onde = c.get("tribunal") or "STJ ou STF"
            itens.append({**c, "situacao": "conferir",
                          "detalhe": f"Sem base oficial aberta para conferir automaticamente: confira no site do {onde}."})
    contagem: dict[str, int] = {}
    for i in itens:
        contagem[i["situacao"]] = contagem.get(i["situacao"], 0) + 1
    return {"itens": itens, "contagem": contagem, "verificado_em": _agora(),
            "aviso": "A conferência mostra que o processo existe, não que o julgado sustenta a tese da peça."}


async def _verificar_dossie(id_: str, texto: str) -> dict:
    resultado = await verificar_texto(texto)
    with _conectar() as con:
        d = _carregar(con, id_)
        d["citacoes"] = resultado
        d["atualizado_em"] = _agora()
        _salvar(con, d)
        completo = _completo(con, d)
    con.close()
    return completo


async def _faixa(tipo: str, atualizar: bool) -> dict:
    if tipo not in regras.TIPOS:
        raise ValueError("Tipo de ação inválido.")
    with _conectar() as con:
        cache = _faixa_em_cache(con, tipo)
    con.close()
    if cache and not atualizar and datetime.fromisoformat(cache["atualizado_em"]) > datetime.now(timezone.utc) - VALIDADE_FAIXA:
        return cache
    from modulos.jurisprudencia import servico as jurisprudencia
    acordaos = []
    for pagina in range(1, PAGINAS_FAIXA + 1):
        resposta = await jurisprudencia.consultar_jurisprudencia_tjsp(regras.TIPOS[tipo]["termo"], pagina=pagina)
        if resposta.get("erro"):
            if acordaos:
                break
            raise RuntimeError(resposta.get("mensagem") or "Falha ao consultar a jurisprudência do TJSP.")
        acordaos.extend(resposta.get("resultados") or [])
        if len(resposta.get("resultados") or []) < 10:
            break
    faixa = {**regras.faixa_dano(acordaos), "termo": regras.TIPOS[tipo]["termo"], "fonte": "TJSP, jurisprudência selecionada (e-SAJ), acórdãos mais recentes"}
    agora = _agora()
    with _conectar() as con:
        con.execute("INSERT INTO dossie_faixas_dano VALUES (?, ?, ?) ON CONFLICT(tipo) DO UPDATE SET dados=excluded.dados, "
                    "atualizado_em=excluded.atualizado_em", (tipo, json.dumps(faixa, ensure_ascii=False), agora))
    con.close()
    return {**faixa, "atualizado_em": agora}


# -- documentos -----------------------------------------------------------------------------------------------
def _br(iso: str | None) -> str:
    return date.fromisoformat(iso[:10]).strftime("%d/%m/%Y") if iso else "—"


def _reais(valor: float | None) -> str:
    texto = f"{valor or 0:,.2f}"
    return "R$ " + texto.replace(",", "X").replace(".", ",").replace("X", ".")


def _endereco(c: dict) -> str:
    partes = [", ".join(x for x in (c.get("endereco_rua"), c.get("endereco_numero")) if x), c.get("endereco_bairro"),
              " / ".join(x for x in (c.get("endereco_cidade"), c.get("endereco_estado")) if x)]
    return " — ".join(p for p in partes if p) or "—"


def _documento() -> Document:
    doc = Document()
    doc.styles["Normal"].font.name = "Calibri"
    doc.styles["Normal"].font.size = Pt(11)
    return doc


def _tabela(doc, linhas: list[tuple[str, str]]) -> None:
    t = doc.add_table(rows=0, cols=2)
    t.style = "Table Grid"
    for rotulo, valor in linhas:
        celulas = t.add_row().cells
        celulas[0].text, celulas[1].text = rotulo, valor or "—"
        celulas[0].paragraphs[0].runs[0].bold = True


def _bytes(doc) -> bytes:
    saida = io.BytesIO()
    doc.save(saida)
    return saida.getvalue()


def montar_anexo(completo: dict) -> bytes:
    """Anexo da inicial. Só com o checklist completo; a entrevista entra como fato (data e responsável), sem o conteúdo."""
    d, cliente, avaliacao = completo["dossie"], completo["cliente"], completo["avaliacao"]
    if not avaliacao["pronto"]:
        raise ValueError(f"O checklist ainda tem {avaliacao['pendencias']} pendência(s). Resolva antes de gerar o anexo.")
    tipo = regras.TIPOS[d["tipo"]]
    docs, tentativa = d["documentos"], d["tentativa"]
    doc = _documento()
    doc.add_heading("Demonstração de interesse de agir e de autenticidade da postulação", level=1)
    doc.add_paragraph(
        "Em atenção ao Tema 1198 do Superior Tribunal de Justiça e à Recomendação CNJ nº 159/2024, a parte autora demonstra, "
        "desde a petição inicial, o interesse de agir e a autenticidade da postulação, com os elementos abaixo.")
    doc.add_heading("1. Identificação", level=2)
    _tabela(doc, [("Autor(a)", cliente.get("nome")), ("CPF/CNPJ", cliente.get("cpf_cnpj")), ("Endereço", _endereco(cliente)),
                  ("Réu", d["reu"]), ("Natureza da demanda", tipo["rotulo"]), ("Comarca", d["comarca"])])
    doc.add_heading("2. Autenticidade da postulação", level=2)
    _tabela(doc, [
        ("Atendimento pessoal", f"Entrevista com a parte autora realizada e registrada pelo escritório em "
                                f"{_br(d['entrevista']['registrada_em'])}, com relato próprio dos fatos."),
        ("Procuração", f"Outorgada em {_br(docs['procuracao_data'])}, com poderes específicos para esta demanda contra o réu."),
        ("Documento de identidade", "Juntado."),
        ("Comprovante de residência", f"Emitido em {_br(docs['residencia_data'])}"
                                      + ("" if docs.get("residencia_em_nome") else ", acompanhado de declaração de residência") + "."),
    ])
    doc.add_heading("3. Tentativa prévia de solução", level=2)
    _tabela(doc, [("Canal", tentativa["canal"]), ("Protocolo", tentativa["protocolo"]), ("Data", _br(tentativa["data"]))])
    doc.add_paragraph("A pretensão foi levada ao réu antes do ajuizamento, sem solução, o que evidencia a resistência e o interesse de agir.")
    doc.add_heading("4. Documentos que comprovam o fato", level=2)
    for i, rotulo, _ in tipo["provas"]:
        if i in docs["provas"]:
            doc.add_paragraph(rotulo, style="List Bullet")
    doc.add_heading("5. Foro", level=2)
    justificativa_foro = d["justificativas"].get("foro")
    item_foro = next(i for i in avaliacao["itens"] if i["id"] == "foro")
    doc.add_paragraph(f"A ação é proposta na comarca de {d['comarca']}"
                      + (f". Justificativa: {justificativa_foro}" if justificativa_foro and "justificada" in item_foro["detalhe"]
                         else ", domicílio da parte autora (art. 101, I, do CDC).") )
    doc.add_heading("6. Quantificação do pedido", level=2)
    linhas = [(m["descricao"] or "Dano material", _reais(m["valor"])) for m in d["dano"]["materiais"]]
    if linhas:
        linhas.append(("Total de danos materiais", _reais(completo["dano"]["total_materiais"])))
    if d["dano"].get("moral_pedido"):
        linhas.append(("Danos morais", _reais(d["dano"]["moral_pedido"])))
    _tabela(doc, linhas or [("Pedido", "Sem valores registrados.")])
    rodape = doc.sections[0].footer.paragraphs[0]
    rodape.alignment = WD_ALIGN_PARAGRAPH.CENTER
    rodape.text = f"Gerado pelo AstraJus em {datetime.now(BRASILIA).strftime('%d/%m/%Y %H:%M')}"
    return _bytes(doc)


def montar_notificacao(completo: dict) -> bytes:
    """Notificação extrajudicial ao réu, com proposta de composição. Serve também como tentativa prévia de solução."""
    d, cliente = completo["dossie"], completo["cliente"]
    respostas = d["entrevista"]["respostas"]
    if not d["reu"] or not str(respostas.get("fatos") or "").strip():
        raise ValueError("Preencha o réu e a pergunta sobre os fatos na entrevista antes de gerar a notificação.")
    doc = _documento()
    doc.add_heading("Notificação extrajudicial", level=1)
    _tabela(doc, [("Notificante", f"{cliente.get('nome')} (CPF/CNPJ {cliente.get('cpf_cnpj') or '—'})"), ("Notificado", d["reu"]),
                  ("Assunto", regras.TIPOS[d["tipo"]]["rotulo"])])
    doc.add_paragraph()
    doc.add_paragraph(f"Prezados, por meio de seus advogados, {cliente.get('nome')} vem notificá-los sobre os fatos a seguir, "
                      "a fim de buscar solução amigável antes de qualquer medida judicial.")
    doc.add_heading("Dos fatos", level=2)
    doc.add_paragraph(str(respostas["fatos"]).strip())
    materiais = d["dano"]["materiais"]
    total = completo["dano"]["total_materiais"] + (d["dano"].get("moral_pedido") or 0)
    if materiais or d["dano"].get("moral_pedido"):
        doc.add_heading("Da proposta de composição", level=2)
        linhas = [(m["descricao"] or "Dano material", _reais(m["valor"])) for m in materiais]
        if d["dano"].get("moral_pedido"):
            linhas.append(("Reparação dos danos morais", _reais(d["dano"]["moral_pedido"])))
        linhas.append(("Total", _reais(total)))
        _tabela(doc, linhas)
    doc.add_heading("Do prazo", level=2)
    doc.add_paragraph("Solicitamos resposta em até 10 (dez) dias do recebimento, com a regularização da situação e a proposta de "
                      "reparação. Sem resposta, a notificante adotará as medidas judiciais cabíveis, servindo esta notificação "
                      "como prova da tentativa prévia de solução.")
    doc.add_paragraph()
    doc.add_paragraph(f"{d['comarca'] or '__________'}, {datetime.now(BRASILIA).strftime('%d/%m/%Y')}.")
    doc.add_paragraph("\n______________________________________\nAdvogado(a) — OAB nº ________")
    return _bytes(doc)


# -- ferramentas MCP ------------------------------------------------------------------------------------------
@ferramenta
async def verificar_citacoes(texto: str) -> dict:
    """Confere as citações de jurisprudência de um texto (petição, minuta). Extrai números CNJ, julgados do STJ/STF
    (REsp, AREsp, AgInt, RE, ARE, HC...), súmulas e temas. Os números CNJ são conferidos no DataJud: 'confirmada'
    (existe), 'nao_encontrada', 'invalida' (dígito verificador errado) ou 'nao_verificavel'. Súmulas, temas e
    julgados sem número CNJ voltam como 'conferir' (conferência manual). Mostra que o processo existe, não que
    sustenta a tese."""
    if len(texto or "") > LIMITE_TEXTO_CITACOES:
        return nucleo._erro("Texto grande demais: envie até 256 KB.")
    return await verificar_texto(texto)


@ferramenta
async def avaliar_dossie_antiabusivo(dossie_id: str) -> dict:
    """Devolve um dossiê antiabusivo (Tema 1198 do STJ) com o checklist: entrevista, procuração, identidade,
    comprovante de residência, prova do fato, tentativa prévia, foro e ação repetida, cada item 'ok', 'pendente'
    ou 'alerta', além da quantificação do dano e das citações conferidas. 'pronto' indica se o anexo da inicial
    já pode ser gerado no painel."""
    try:
        return _obter(dossie_id)
    except (LookupError, RuntimeError) as e:
        return nucleo._erro(str(e))


# -- HTTP -----------------------------------------------------------------------------------------------------
async def _corpo_json(receive, send, limite: int = 64 * 1024) -> dict | None:
    bruto = await nucleo._ler_corpo(receive, limite)
    if bruto is None:
        await nucleo._json(send, 413, nucleo._erro("Corpo grande demais."))
        return None
    try:
        dados = json.loads(bruto.decode("utf-8") or "{}")
    except (ValueError, UnicodeDecodeError):
        dados = None
    if not isinstance(dados, dict):
        await nucleo._json(send, 400, nucleo._erro("JSON inválido."))
        return None
    return dados


async def _docx(send, nome: str, conteudo: bytes) -> None:
    await nucleo._responder(send, 200, conteudo, DOCX_MIME,
                            cabecalhos_extra=[(b"content-disposition", f'attachment; filename="{nome}"'.encode())])


async def http_com_corpo(scope, receive, send, caminho: str) -> bool:
    if caminho != PREFIXO and not caminho.startswith(PREFIXO + "/"):
        return False
    metodo, usuario = scope.get("method"), scope.get("usuario") or ""
    partes = [p for p in caminho[len(PREFIXO):].split("/") if p]
    try:
        if not partes and metodo == "GET":
            await nucleo._json(send, 200, _listar())
        elif not partes and metodo == "POST":
            pedido = await _corpo_json(receive, send)
            if pedido is not None:
                await nucleo._json(send, 201, _criar(pedido, usuario))
        elif len(partes) == 1 and metodo == "GET":
            await nucleo._json(send, 200, _obter(partes[0]))
        elif len(partes) == 1 and metodo == "PUT":
            pedido = await _corpo_json(receive, send)
            if pedido is not None:
                await nucleo._json(send, 200, _atualizar(partes[0], pedido, usuario))
        elif len(partes) == 1 and metodo == "DELETE":
            _excluir(partes[0])
            await nucleo._json(send, 200, {"excluido": True})
        elif len(partes) == 2 and partes[1] == "citacoes" and metodo == "POST":
            pedido = await _corpo_json(receive, send, LIMITE_TEXTO_CITACOES + 1024)
            if pedido is not None:
                _obter(partes[0])  # 404 antes de gastar consultas no DataJud
                await nucleo._json(send, 200, await _verificar_dossie(partes[0], _texto(pedido.get("texto"), LIMITE_TEXTO_CITACOES)))
        elif len(partes) == 2 and partes[1] == "faixa-dano" and metodo == "GET":
            parametros = dict(parse_qsl(scope.get("query_string", b"").decode("latin-1")))
            tipo = _obter(partes[0])["dossie"]["tipo"]
            await nucleo._json(send, 200, await _faixa(tipo, parametros.get("atualizar") == "1"))
        elif len(partes) == 2 and partes[1] in ("anexo.docx", "notificacao.docx") and metodo == "GET":
            completo = _obter(partes[0])
            montar = montar_anexo if partes[1] == "anexo.docx" else montar_notificacao
            await _docx(send, f"{partes[1][:-5]}-{partes[0][:8]}.docx", montar(completo))
        else:
            await nucleo._json(send, 405 if len(partes) <= 2 else 404, nucleo._erro("Rota ou método não suportado."))
    except LookupError as e:
        await nucleo._json(send, 404, nucleo._erro(str(e)))
    except ValueError as e:
        await nucleo._json(send, 409 if "pendência" in str(e) else 400, nucleo._erro(str(e)))
    except RuntimeError as e:
        await nucleo._json(send, 503, nucleo._erro(str(e)))
    return True


async def http(scope, send, caminho: str) -> bool:
    async def vazio():
        return {"type": "http.request", "body": b"", "more_body": False}
    return await http_com_corpo(scope, vazio, send, caminho)
