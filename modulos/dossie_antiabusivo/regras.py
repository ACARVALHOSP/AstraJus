"""Regras puras do Dossiê Antiabusivo: tipos de ação, checklist do Tema 1198 do STJ, extração de citações
e faixa de dano moral a partir de ementas. Sem banco e sem rede, para testar isolado.

O checklist não substitui o juízo do advogado: aponta o que falta para demonstrar o interesse de agir e a
autenticidade da postulação antes de distribuir a inicial."""
import re
import statistics
from datetime import date

from polos import normalizar_nome

VALIDADE_DIAS = 90  # procuração e comprovante de residência "recentes": o filtro mais comum das notas técnicas

_CONTATO = ("contato", "Procurou o réu antes de entrar com a ação? Como, quando e qual foi a resposta?")
_PREJUIZO = ("prejuizo", "Que prejuízo concreto você sofreu?")

TIPOS: dict[str, dict] = {
    "negativacao": {
        "rotulo": "Negativação indevida",
        "perguntas": [
            ("fatos", "Como e quando você descobriu a negativação?"),
            ("relacao", "Você tem ou teve algum contrato com o réu? Qual?"),
            ("divida", "Reconhece a dívida apontada? Se sim, já foi paga e quando?"),
            _CONTATO, _PREJUIZO,
        ],
        "provas": [
            ("extrato_protecao", "Extrato do órgão de proteção ao crédito com a anotação", True),
            ("pagamento_contrato", "Comprovante de pagamento ou contrato, se houver", False),
            ("credito_negado", "Prova de crédito negado, se houver", False),
        ],
        "termo": "inscrição indevida dano moral R$",
    },
    "bancario": {
        "rotulo": "Empréstimo ou desconto não contratado",
        "perguntas": [
            ("fatos", "Qual contrato ou desconto você não reconhece e desde quando?"),
            ("assinatura", "Assinou algum documento ou recebeu algum valor na conta? Devolveu?"),
            ("beneficio", "O desconto incide sobre benefício ou salário? Qual?"),
            _CONTATO, _PREJUIZO,
        ],
        "provas": [
            ("extratos", "Extratos com os descontos ou o crédito", True),
            ("historico_inss", "Histórico de empréstimos consignados do INSS, se for aposentado ou pensionista", False),
            ("contrato_banco", "Contrato apresentado pelo banco, se houver", False),
        ],
        "termo": "empréstimo consignado fraude dano moral R$",
    },
    "saude": {
        "rotulo": "Negativa de cobertura de plano de saúde",
        "perguntas": [
            ("fatos", "Qual procedimento ou medicamento foi negado, quando e por qual motivo?"),
            ("prescricao", "Quem prescreveu e qual é a urgência?"),
            ("plano", "Desde quando é beneficiário e qual é o plano?"),
            _CONTATO, _PREJUIZO,
        ],
        "provas": [
            ("contrato_plano", "Carteirinha e contrato do plano", True),
            ("prescricao_medica", "Prescrição ou relatório médico", True),
            ("negativa", "Negativa por escrito ou protocolo da negativa", True),
        ],
        "termo": "plano de saúde negativa de cobertura dano moral R$",
    },
    "aereo": {
        "rotulo": "Transporte aéreo (atraso, cancelamento, bagagem)",
        "perguntas": [
            ("fatos", "Qual voo, em que data, e o que aconteceu?"),
            ("assistencia", "A companhia ofereceu assistência, reacomodação ou reembolso?"),
            ("consequencias", "Perdeu algum compromisso ou pagou despesas extras?"),
            _CONTATO, _PREJUIZO,
        ],
        "provas": [
            ("bilhete", "Bilhete ou cartão de embarque", True),
            ("comprovante_ocorrencia", "Comprovante do atraso ou cancelamento, ou registro de bagagem (RIB)", True),
            ("despesas", "Comprovantes de despesas extras, se houver", False),
        ],
        "termo": "atraso cancelamento voo dano moral R$",
    },
    "telefonia": {
        "rotulo": "Telefonia, internet ou TV",
        "perguntas": [
            ("fatos", "Qual cobrança ou falha você contesta e desde quando?"),
            ("linha", "Qual é o plano ou a linha, e desde quando?"),
            _CONTATO, _PREJUIZO,
        ],
        "provas": [
            ("faturas", "Faturas com a cobrança contestada", True),
            ("protocolos", "Protocolos de atendimento ou registro na Anatel, se houver", False),
        ],
        "termo": "telefonia cobrança indevida dano moral R$",
    },
}

CANAIS = ("SAC", "Ouvidoria", "consumidor.gov.br", "Procon", "Agência reguladora", "Notificação extrajudicial", "Outro")

_IGNORAR_REU = {"banco", "sa", "s/a", "ltda", "me", "epp", "eireli", "cia", "companhia", "de", "do", "da", "dos", "das",
                "e", "brasil", "instituicao", "financeira", "servicos", "comercio", "grupo", "holding"}


def tipos_publicos() -> dict:
    """Tipos no formato JSON que a tela usa."""
    return {
        chave: {"rotulo": t["rotulo"],
                "perguntas": [{"id": i, "texto": p} for i, p in t["perguntas"]],
                "provas": [{"id": i, "rotulo": r, "obrigatoria": o} for i, r, o in t["provas"]]}
        for chave, t in TIPOS.items()
    }


def chave_reu(reu: str) -> str:
    """Palavras que identificam o réu, sem forma societária: 'Banco Bradesco S.A.' -> 'bradesco'."""
    palavras = re.findall(r"[a-z0-9]+", normalizar_nome(reu).replace("s/a", " "))
    significativas = [p for p in palavras if len(p) >= 3 and p not in _IGNORAR_REU]
    return " ".join(sorted(set(significativas or palavras)))


def menciona_reu(texto: str, chave: str) -> bool:
    if not chave:
        return False
    palavras = set(re.findall(r"[a-z0-9]+", normalizar_nome(texto)))
    return all(p in palavras for p in chave.split())


def _data(valor) -> date | None:
    try:
        return date.fromisoformat(str(valor)) if valor else None
    except ValueError:
        return None


def _br(d: date) -> str:
    return d.strftime("%d/%m/%Y")


def _item(id_: str, rotulo: str, situacao: str, detalhe: str) -> dict:
    return {"id": id_, "rotulo": rotulo, "situacao": situacao, "detalhe": detalhe}


def _validade(id_: str, rotulo: str, valor, hoje: date, falta: str) -> dict | None:
    """Pendência de uma data de documento que precisa ser recente; None se a data serve."""
    d = _data(valor)
    if d is None:
        return _item(id_, rotulo, "pendente", falta)
    if d > hoje:
        return _item(id_, rotulo, "alerta", f"A data informada ({_br(d)}) está no futuro.")
    if (hoje - d).days > VALIDADE_DIAS:
        return _item(id_, rotulo, "alerta", f"Emitido em {_br(d)}, há mais de {VALIDADE_DIAS} dias: providencie um atualizado.")
    return None


def _foro(dossie: dict, cliente: dict) -> dict:
    rotulo = "Foro coerente com o domicílio do cliente"
    cidade, comarca = normalizar_nome(cliente.get("endereco_cidade")), normalizar_nome(dossie.get("comarca"))
    justificativa = (dossie.get("justificativas") or {}).get("foro", "").strip()
    if not comarca:
        return _item("foro", rotulo, "pendente", "Informe a comarca onde a ação será distribuída.")
    if not cidade:
        return _item("foro", rotulo, "pendente", "Cadastre a cidade do endereço do cliente para comparar com a comarca.")
    if cidade in comarca or comarca in cidade:
        return _item("foro", rotulo, "ok", f"Comarca de {dossie['comarca']}, domicílio do cliente.")
    if len(justificativa) >= 10:
        return _item("foro", rotulo, "ok", f"Comarca diferente do domicílio, justificada: {justificativa}")
    return _item("foro", rotulo, "alerta",
                 f"A comarca ({dossie['comarca']}) não é a cidade do cliente ({cliente.get('endereco_cidade')}). "
                 "Escolha de foro sem ligação com o autor é um dos indícios de abuso: justifique ou corrija.")


def _repeticao(dossie: dict, repetidos: list[str]) -> dict:
    rotulo = "Sem ação repetida contra o mesmo réu"
    justificativa = (dossie.get("justificativas") or {}).get("repeticao", "").strip()
    if not repetidos:
        return _item("repeticao", rotulo, "ok", "Nenhuma outra ação ou dossiê do cliente contra este réu na base do escritório.")
    lista = "; ".join(repetidos[:5])
    if len(justificativa) >= 10:
        return _item("repeticao", rotulo, "ok", f"Há outros registros ({lista}), justificados: {justificativa}")
    return _item("repeticao", rotulo, "alerta",
                 f"O cliente já tem registro contra este réu: {lista}. Fracionar pedidos é indício de abuso: "
                 "justifique a diferença (outro contrato, outro fato) ou junte os pedidos.")


def avaliar(dossie: dict, cliente: dict, repetidos: list[str], hoje: date) -> dict:
    """Checklist do Tema 1198. Cada item fica 'ok', 'pendente' (falta informação) ou 'alerta' (indício a resolver)."""
    tipo = TIPOS[dossie["tipo"]]
    itens: list[dict] = []

    entrevista = dossie.get("entrevista") or {}
    respostas = entrevista.get("respostas") or {}
    faltando = [p for i, p in tipo["perguntas"] if len(str(respostas.get(i) or "").strip()) < 3]
    if faltando:
        itens.append(_item("entrevista", "Entrevista com o cliente registrada", "pendente",
                           f"Faltam {len(faltando)} de {len(tipo['perguntas'])} respostas."))
    else:
        quando = _data(str(entrevista.get("registrada_em") or "")[:10])
        itens.append(_item("entrevista", "Entrevista com o cliente registrada", "ok",
                           f"Registrada em {_br(quando) if quando else '?'} por {entrevista.get('registrada_por') or '?'}."))

    docs = dossie.get("documentos") or {}
    rotulo = "Procuração recente e específica"
    falha = _validade("procuracao", rotulo, docs.get("procuracao_data"), hoje, "Informe a data da procuração.")
    if falha:
        itens.append(falha)
    elif not docs.get("procuracao_especifica"):
        itens.append(_item("procuracao", rotulo, "pendente",
                           "Confirme que a procuração tem poderes específicos para esta ação contra este réu (procuração genérica é indício de abuso)."))
    else:
        itens.append(_item("procuracao", rotulo, "ok", f"Outorgada em {_br(_data(docs['procuracao_data']))}, específica para a ação."))

    rotulo = "Documento de identidade"
    itens.append(_item("identidade", rotulo, "ok", "Anexado.") if docs.get("identidade")
                 else _item("identidade", rotulo, "pendente", "Anexe o documento de identidade do cliente."))

    rotulo = "Comprovante de residência atual"
    falha = _validade("residencia", rotulo, docs.get("residencia_data"), hoje, "Informe a data do comprovante de residência.")
    if falha:
        itens.append(falha)
    elif not (docs.get("residencia_em_nome") or docs.get("residencia_declaracao")):
        itens.append(_item("residencia", rotulo, "pendente",
                           "O comprovante está em nome de terceiro: junte declaração de residência ou prova do vínculo."))
    else:
        itens.append(_item("residencia", rotulo, "ok", f"Emitido em {_br(_data(docs['residencia_data']))}."))

    marcadas = set(docs.get("provas") or [])
    obrigatorias = [(i, r) for i, r, o in tipo["provas"] if o]
    sem_prova = [r for i, r in obrigatorias if i not in marcadas]
    rotulo = "Prova mínima do fato"
    itens.append(_item("provas", rotulo, "pendente", "Falta: " + "; ".join(sem_prova)) if sem_prova
                 else _item("provas", rotulo, "ok", f"{len(marcadas & {i for i, _, _ in tipo['provas']})} documento(s) anexado(s)."))

    tentativa = dossie.get("tentativa") or {}
    rotulo = "Tentativa prévia de solução"
    d = _data(tentativa.get("data"))
    if tentativa.get("canal") not in CANAIS or not str(tentativa.get("protocolo") or "").strip() or d is None:
        itens.append(_item("tentativa", rotulo, "pendente", "Informe o canal, o protocolo e a data da tentativa de solução com o réu."))
    elif d > hoje:
        itens.append(_item("tentativa", rotulo, "alerta", f"A data da tentativa ({_br(d)}) está no futuro."))
    else:
        itens.append(_item("tentativa", rotulo, "ok", f"{tentativa['canal']}, protocolo {tentativa['protocolo']}, em {_br(d)}."))

    itens.append(_foro(dossie, cliente))
    itens.append(_repeticao(dossie, repetidos))
    return {"itens": itens, "pronto": all(i["situacao"] == "ok" for i in itens),
            "pendencias": sum(1 for i in itens if i["situacao"] != "ok")}


# -- citações ----------------------------------------------------------------------------------------------
_RE_CNJ = re.compile(r"(?<![\d.-])(\d{7})-?(\d{2})\.?(\d{4})\.?(\d)\.?(\d{2})\.?(\d{4})(?![\d])")
_RE_SUPERIOR = re.compile(
    r"\b(?:(AgInt|AgRg|EDcl)\s+(?:nos?|nas?)\s+)?(REsp|AREsp|EREsp|RE|ARE|AI|HC|RHC|RMS|MS|Rcl|CC)\s*"
    r"(?:n[º°o.]*\s*)?(\d{1,3}(?:\.\d{3})+|\d{3,7})(?:\s*/\s*([A-Z]{2})\b)?")
_RE_SUMULA = re.compile(r"\bS[úu]mula\s+(Vinculante\s+)?(?:n[º°o.]*\s*)?(\d{1,4})\b(?:\s+(?:do|da)\s+(?:[ECe]\.\s*)?(STJ|STF|TST|TJSP))?",
                        re.IGNORECASE)
_RE_TEMA = re.compile(r"\bTema\s+(?:Repetitivo\s+|de\s+Repercuss[ãa]o\s+Geral\s+)?(?:n[º°o.]*\s*)?(\d{1,4})\b(?:\s+(?:do|da)\s+(STJ|STF))?",
                      re.IGNORECASE)
_TRIBUNAL_CLASSE = {"REsp": "STJ", "AREsp": "STJ", "EREsp": "STJ", "RMS": "STJ", "CC": "STJ", "RE": "STF", "ARE": "STF", "AI": "STF"}
LIMITE_CITACOES = 40


def _tribunal_perto(texto: str, fim: int) -> str | None:
    achado = re.search(r"\b(STJ|STF)\b", texto[fim:fim + 40])
    return achado.group(1) if achado else None


def extrair_citacoes(texto: str) -> list[dict]:
    """Citações de julgados, súmulas e temas, na ordem em que aparecem e sem repetição."""
    achados: list[tuple[int, dict]] = []
    vistos: set[str] = set()

    def guardar(inicio: int, chave: str, item: dict) -> None:
        if chave not in vistos:
            vistos.add(chave)
            achados.append((inicio, {"chave": chave, **item}))

    for m in _RE_CNJ.finditer(texto):
        digitos = "".join(m.groups())
        guardar(m.start(), f"cnj:{digitos}", {"tipo": "processo", "texto": m.group(0), "numero": digitos})
    for m in _RE_SUPERIOR.finditer(texto):
        recurso, classe, numero, uf = m.groups()
        tribunal = _tribunal_perto(texto, m.end()) or _TRIBUNAL_CLASSE.get(classe)
        rotulo = " ".join(x for x in (f"{recurso} no" if recurso else None, classe, numero + (f"/{uf}" if uf else "")) if x)
        guardar(m.start(), f"sup:{recurso or ''}{classe}{numero.replace('.', '')}",
                {"tipo": "julgado_superior", "texto": rotulo, "tribunal": tribunal})
    for m in _RE_SUMULA.finditer(texto):
        vinculante, numero, tribunal = m.groups()
        tribunal = "STF" if vinculante else (tribunal or _tribunal_perto(texto, m.end()) or "").upper().replace(".", "") or None
        guardar(m.start(), f"sum:{'v' if vinculante else ''}{tribunal or ''}{int(numero)}",
                {"tipo": "sumula", "texto": m.group(0).strip(), "tribunal": tribunal})
    for m in _RE_TEMA.finditer(texto):
        numero, tribunal = m.groups()
        tribunal = (tribunal or _tribunal_perto(texto, m.end()) or "").upper() or None
        guardar(m.start(), f"tema:{tribunal or ''}{int(numero)}", {"tipo": "tema", "texto": m.group(0).strip(), "tribunal": tribunal})
    return [item for _, item in sorted(achados, key=lambda a: a[0])][:LIMITE_CITACOES]


# -- faixa de dano moral ------------------------------------------------------------------------------------
_RE_VALOR = re.compile(r"R\$\s*(\d{1,3}(?:\.\d{3})*(?:,\d{2})?|\d+(?:,\d{2})?)")
VALOR_MINIMO, VALOR_MAXIMO = 300.0, 500_000.0
_OUTRAS_VERBAS = ("honorario", "custas", "multa", "materia", "sucumb", "astreinte", "causa")


def valor_moral_da_ementa(ementa: str) -> float | None:
    """Último valor em reais ligado a 'dano moral' na ementa (o último costuma ser o fixado: 'reduzido de X para Y')."""
    escolhido = None
    for m in _RE_VALOR.finditer(ementa or ""):
        antes = normalizar_nome(ementa[max(0, m.start() - 160):m.start()])
        ultimo = max(antes.rfind("moral"), antes.rfind("morais"))
        # o valor precisa vir depois de "moral" sem outra verba no meio ("... R$ 8.000,00. Honorários de R$ 2.000,00")
        if ultimo < 0 or any(v in antes[ultimo:] for v in _OUTRAS_VERBAS):
            continue
        valor = float(m.group(1).replace(".", "").replace(",", "."))
        if VALOR_MINIMO <= valor <= VALOR_MAXIMO:
            escolhido = valor
    return escolhido


def faixa_dano(acordaos: list[dict]) -> dict:
    """Mínimo, quartis e máximo dos valores de dano moral extraídos das ementas, com as amostras usadas."""
    amostras = []
    for a in acordaos:
        valor = valor_moral_da_ementa(a.get("ementa") or "")
        if valor is not None:
            amostras.append({"valor": valor, **{c: a.get(c) for c in ("classe", "relator", "orgao_julgador", "data_julgamento", "pdf_url")}})
    valores = sorted(a["valor"] for a in amostras)
    if not valores:
        return {"n": 0, "amostras": []}
    q1, mediana, q3 = statistics.quantiles(valores, n=4, method="inclusive") if len(valores) >= 2 else (valores[0],) * 3
    return {"n": len(valores), "minimo": valores[0], "p25": round(q1, 2), "mediana": round(mediana, 2), "p75": round(q3, 2),
            "maximo": valores[-1], "analisados": len(acordaos), "amostras": amostras[:15]}
