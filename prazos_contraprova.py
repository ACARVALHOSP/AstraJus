"""Contraprova de prazo: recalcula, por uma segunda implementação, o prazo que a tela de prazos lançou.

A tela (frontend/src/routes/publicacoes-oab/prazos.ts) calcula o prazo e grava, na última linha das
observações da atividade, a memória do cálculo (data base, dias, regra, contagem...). Aqui o servidor lê essa
memória, busca os feriados de novo e conta outra vez. As duas contagens concordando é um bom sinal; discordando,
vale a data mais cedo até alguém conferir no tribunal. É conferência auxiliar: não substitui a análise do
advogado, e feriados municipais e suspensões (como indisponibilidade do sistema) podem não estar no calendário.
A paridade com o TypeScript é testada em test_prazos_contraprova.py com casos gerados pelo próprio prazos.ts.
"""
import json
import re
import unicodedata
from datetime import date, timedelta

REGRAS = ("dje", "portal", "inicio")
CONTAGENS = ("uteis", "corridos")
_LIMITE = 10_000  # passos de calendário antes de desistir (calendário sem dia útil)
_REGRA_PELO_TEXTO = (("disponibilizacao djen", "dje"), ("portal do tribunal", "portal"), ("termo inicial informado", "inicio"))


def _data(valor, campo: str) -> date:
    if not isinstance(valor, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", valor):
        raise ValueError(f"Informe {campo} no formato AAAA-MM-DD.")
    try:
        return date.fromisoformat(valor)
    except ValueError:
        raise ValueError(f"Informe {campo} como uma data válida.") from None


def _em_recesso(dia: date) -> bool:
    """20/12 a 20/01, a suspensão do CPC (art. 220)."""
    return (dia.month, dia.day) >= (12, 20) or (dia.month, dia.day) <= (1, 20)


def contar_prazo(base, dias, regra, contagem="uteis", em_dobro=False, suspensao_cpc=False, impedimentos=(), consulta=None) -> dict:
    """Termo inicial e vencimento. `impedimentos`: [{inicio, fim, tipo}] com tipo 'feriado' ou 'suspensao'
    (sem tipo vale feriado). Dia útil: não é fim de semana, feriado, suspensão nem (se marcado) recesso do CPC."""
    inicio = _data(base, "a data base")
    quando_consulta = _data(consulta, "a data da consulta") if consulta else None
    if isinstance(dias, bool) or not isinstance(dias, int) or not 1 <= dias <= 999:
        raise ValueError("Informe o prazo entre 1 e 999 dias.")
    if regra not in REGRAS or contagem not in CONTAGENS:
        raise ValueError("Informe uma regra de início e uma contagem válidas.")
    faixas = [(_data(i["inicio"], "o início do impedimento"), _data(i["fim"], "o fim do impedimento"), i.get("tipo") or "feriado")
              for i in impedimentos]

    def feriado(d):
        return any(a <= d <= b and tipo != "suspensao" for a, b, tipo in faixas)

    def suspenso(d):
        return (suspensao_cpc and _em_recesso(d)) or any(a <= d <= b and tipo == "suspensao" for a, b, tipo in faixas)

    def util(d, com_suspensao=True):
        return d.weekday() < 5 and not feriado(d) and not (com_suspensao and suspenso(d))

    passos = 0

    def depois(d, com_suspensao=True):
        """Primeiro dia útil estritamente depois de `d`."""
        nonlocal passos
        d += timedelta(days=1)
        while not util(d, com_suspensao):
            passos += 1
            if passos > _LIMITE:
                raise ValueError("Calendário sem dia útil disponível no intervalo.")
            d += timedelta(days=1)
        return d

    def a_partir_de(d):
        return d if util(d) else depois(d)

    if regra == "dje":
        publicacao = depois(inicio, com_suspensao=False)  # a publicação não espera suspensão
        atual = depois(publicacao)
    elif regra == "portal":
        tacita = inicio + timedelta(days=9)  # o envio é o 1º dos 10 dias corridos
        if quando_consulta and inicio <= quando_consulta <= tacita:
            atual = a_partir_de(quando_consulta)
        else:
            atual = tacita
        atual = depois(atual)
    else:
        atual = a_partir_de(inicio)
    termo_inicial = atual

    total = dias * 2 if em_dobro else dias
    for _ in range(total - 1):
        if contagem == "uteis":
            atual = depois(atual)
        else:
            atual += timedelta(days=1)
            while suspenso(atual):
                passos += 1
                if passos > _LIMITE:
                    raise ValueError("Calendário sem dia disponível no intervalo.")
                atual += timedelta(days=1)
    prorrogado = contagem == "corridos" and not util(atual)
    if prorrogado:  # CPC art. 224, §1º
        atual = depois(atual)
    return {"termo_inicial": termo_inicial.isoformat(), "data_final": atual.isoformat(), "prorrogado": prorrogado}


def ler_memoria(observacoes) -> dict | None:
    """A memória de cálculo é o JSON da última linha das observações; devolve-a com `regra_chave` ou None."""
    for linha in reversed(str(observacoes or "").splitlines()):
        linha = linha.strip()
        if not linha.startswith("{"):
            continue
        try:
            memoria = json.loads(linha)
        except ValueError:
            continue
        if isinstance(memoria, dict) and memoria.get("data_base") and memoria.get("quantidade_dias"):
            texto = re.sub(r"[̀-ͯ]", "", unicodedata.normalize("NFD", str(memoria.get("regra") or ""))).lower()
            memoria["regra_chave"] = next((chave for prefixo, chave in _REGRA_PELO_TEXTO if texto.startswith(prefixo)), None)
            return memoria
    return None


_SEMANA = ("seg.", "ter.", "qua.", "qui.", "sex.", "sáb.", "dom.")


def _data_br(iso, semana=False) -> str:
    try:
        d = date.fromisoformat(str(iso)[:10])
    except ValueError:
        return ""
    return f"{_SEMANA[d.weekday()]}, {d:%d/%m/%Y}" if semana else f"{d:%d/%m/%Y}"


def resumo_memoria(observacoes) -> list[str]:
    """Linhas legíveis da memória de cálculo (descrição do evento no Google). Espelha
    frontend/src/routes/casos/memoriaPrazo.ts::resumoMemoria; sem memória, lista vazia."""
    m = ler_memoria(observacoes)
    if not m:
        return []
    c = m.get("calendario") if isinstance(m.get("calendario"), dict) else None
    dias = m.get("quantidade_dias")
    linhas = [
        f"Prazo revisado · vence {_data_br(m['data_final'], True)}"
        if m.get("situacao_prazo") == "revisado" and m.get("data_final") else "Pendente de revisão · sem vencimento confirmado",
        " · ".join(filter(None, [dias and f"{dias} dias {'corridos' if m.get('contagem') == 'corridos' else 'úteis'}",
                                 "em dobro" if m.get("em_dobro") else "contagem simples"])),
        " · ".join(filter(None, [m.get("data_base") and f"Disponibilizado em {_data_br(m['data_base'])}",
                                 m.get("termo_inicial") and f"início em {_data_br(m['termo_inicial'])}"])),
        (f"Calendário {'/'.join(filter(None, [str(c.get('tribunal') or '').upper(), c.get('municipio')]))}"
         + ("; suspensões ainda não verificadas" if c.get("completo") is False else "")) if c else "",
        f"Documento: {m['link']}" if m.get("link") else "",
    ]
    return [linha for linha in linhas if linha]


def _br(iso) -> str:
    return f"{iso[8:10]}/{iso[5:7]}/{iso[:4]}" if iso else ""


def _cruza_recesso(base: str, final: str) -> bool:
    a0, a1 = int(base[:4]), int(final[:4])
    return any(base <= f"{ano + 1}-01-20" and final >= f"{ano}-12-20" for ano in range(a0 - 1, a1 + 1))


async def verificar(atividade: dict, buscar_feriados) -> dict:
    """Veredito da contraprova de UMA atividade. `buscar_feriados(municipio, ano, tribunal)` é uma corrotina que
    devolve {"feriados": [{"data", "descricao"}]} ou {"erro": ...}."""
    resposta = {"atividade_id": atividade.get("id"), "veredito": "sem_memoria", "data_lancada": atividade.get("data"),
                "data_contraprova": None, "mais_conservadora": None, "dias_diferenca": None, "regra": None,
                "contagem": None, "dias": None, "ressalvas": [], "fonte_calendario": None,
                "mensagem": "Este prazo não tem memória de cálculo para conferir."}
    memoria = ler_memoria(atividade.get("observacoes")) if atividade.get("tipo") == "prazo" else None
    if not memoria or memoria.get("regra_chave") not in REGRAS or memoria.get("contagem") not in CONTAGENS:
        return resposta
    resposta.update(regra=memoria["regra_chave"], contagem=memoria["contagem"], dias=memoria["quantidade_dias"],
                    fonte_calendario=(memoria.get("calendario") or {}).get("fonte"))
    if memoria.get("situacao_prazo") == "pendente_revisao" and not atividade.get("data"):
        resposta.update(veredito="pendente", mensagem="O prazo ainda aguarda revisão; não há data lançada para conferir.")
        return resposta
    calendario = memoria.get("calendario") or {}
    municipio, tribunal = str(calendario.get("municipio") or "").strip(), str(calendario.get("tribunal") or "tjsp")
    indisponivel = "Não foi possível conferir agora: calendário indisponível."
    if not municipio:
        resposta.update(veredito="sem_calendario", mensagem="Informe o município do prazo para a conferência buscar os feriados.")
        return resposta
    try:
        anos = [int(memoria["data_base"][:4])]
        anos.append(anos[0] + 1)
        calculo = None
        for _ in range(6):  # amplia o calendário até cobrir o ano do vencimento, como a tela
            impedimentos = []
            for ano in anos:
                feriados = await buscar_feriados(municipio, ano, tribunal)
                if not isinstance(feriados, dict) or feriados.get("erro") or not isinstance(feriados.get("feriados"), list):
                    resposta.update(veredito="sem_calendario", mensagem=indisponivel)
                    return resposta
                impedimentos += [{"inicio": f["data"], "fim": f["data"], "tipo": "feriado"} for f in feriados["feriados"] if f.get("data")]
            calculo = contar_prazo(memoria["data_base"], int(memoria["quantidade_dias"]), memoria["regra_chave"], memoria["contagem"],
                                   bool(memoria.get("em_dobro")), bool(memoria.get("suspensao_cpc")), impedimentos, memoria.get("consulta"))
            ano_final = int(calculo["data_final"][:4])
            if ano_final in anos:
                break
            anos = list(range(anos[0], ano_final + 1))
    except (ValueError, TypeError, KeyError):
        resposta.update(veredito="sem_calendario", mensagem=indisponivel)
        return resposta

    lancada, contraprova = atividade.get("data"), calculo["data_final"]
    resposta["data_contraprova"] = contraprova
    ressalvas = []
    if not calendario.get("completo"):
        ressalvas.append("Feriados municipais e suspensões do tribunal (como indisponibilidade do sistema) não foram verificados; confirme no tribunal.")
    if memoria.get("ajuste_manual"):
        ressalvas.append("A data foi ajustada à mão sobre a sugestão do cálculo.")
    if not memoria.get("suspensao_cpc") and _cruza_recesso(memoria["data_base"], max(lancada or "", contraprova)):
        ressalvas.append("O prazo atravessa 20/12 a 20/01 e a suspensão do CPC (art. 220) não foi marcada.")
    if atividade.get("status") == "concluida":
        ressalvas.append("Atividade já concluída.")
    resposta["ressalvas"] = ressalvas
    if lancada == contraprova:
        resposta.update(veredito="confere", mais_conservadora=contraprova, dias_diferenca=0,
                        mensagem="Conferência auxiliar: a segunda contagem chegou à mesma data.")
    else:
        mais_cedo = min(d for d in (lancada, contraprova) if d)
        diferenca = abs((date.fromisoformat(contraprova) - date.fromisoformat(lancada)).days) if lancada else None
        resposta.update(veredito="divergencia", mais_conservadora=mais_cedo, dias_diferenca=diferenca,
                        mensagem=f"A segunda contagem chegou a {_br(contraprova)}"
                                 + (f", {'antes' if contraprova < lancada else 'depois'} da data lançada ({_br(lancada)})" if lancada else "")
                                 + ". Confira no tribunal; a decisão é sua.")
    return resposta
