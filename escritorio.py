"""Perfil do escritório (nome, documento, contato, endereço, advogado responsável e logo).

Uma linha só (id = 1) por instalação: o AstraJus é um escritório por servidor. A logo fica numa
tabela à parte para que ler o perfil não carregue a imagem. Só administradores alteram (ver as rotas
`/admin/escritorio/...` em usuarios_admin.tratar); esta camada valida e grava, sem tratar HTTP.
"""
import json
import re
import sqlite3
from datetime import datetime, timezone

from db import _abrir

LOGO_MAX_BYTES = 1_000_000  # 1 MB, o mesmo limite mostrado na tela
UFS = frozenset("AC AL AP AM BA CE DF ES GO MA MT MS MG PA PB PR PE PI RJ RN RS RO RR SC SP SE TO".split())
# campo -> tamanho máximo
CAMPOS = {
    "nome": 120, "documento": 14, "telefone": 15, "email": 254, "site": 200,
    "advogado_responsavel": 120,
    "cor_principal": 7,
    "cep": 8, "logradouro": 160, "numero": 20, "complemento": 80, "bairro": 80, "cidade": 80, "uf": 2,
}
# Cor principal da interface: vazio (cor de cada pessoa), um nome da paleta fixa ou o hex da marca (#rrggbb).
CORES_PALETA = frozenset("indigo violet teal crimson blue green orange tomato".split())
_HEX = re.compile(r"^#[0-9a-f]{6}$")
_NUMERICOS = ("documento", "telefone", "cep")
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_CONTROLE = re.compile(r"[\x00-\x1f\x7f]")


def agora() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _garantir(c: sqlite3.Connection) -> None:
    colunas = ", ".join(f"{campo} TEXT NOT NULL DEFAULT ''" for campo in CAMPOS)
    c.execute(f"""CREATE TABLE IF NOT EXISTS escritorio_perfil (
        id INTEGER PRIMARY KEY CHECK (id = 1), {colunas},
        atualizado_em TEXT NOT NULL, atualizado_por TEXT NOT NULL)""")
    existentes = {linha[1] for linha in c.execute("PRAGMA table_info(escritorio_perfil)")}
    for campo in CAMPOS:  # bancos criados antes de um campo novo
        if campo not in existentes:
            c.execute(f"ALTER TABLE escritorio_perfil ADD COLUMN {campo} TEXT NOT NULL DEFAULT ''")
    c.execute("""CREATE TABLE IF NOT EXISTS escritorio_logo (
        id INTEGER PRIMARY KEY CHECK (id = 1), tipo TEXT NOT NULL, dados BLOB NOT NULL,
        atualizado_em TEXT NOT NULL)""")
    c.execute("""CREATE TABLE IF NOT EXISTS usuarios_auditoria (
        id INTEGER PRIMARY KEY AUTOINCREMENT, ocorrido_em TEXT NOT NULL,
        ator TEXT NOT NULL, usuario TEXT NOT NULL, acao TEXT NOT NULL, campos TEXT NOT NULL)""")


def _auditar(c: sqlite3.Connection, ator: str, acao: str, campos: list[str]) -> None:
    c.execute("INSERT INTO usuarios_auditoria (ocorrido_em, ator, usuario, acao, campos) VALUES (?, ?, ?, ?, ?)",
              (agora(), ator, "(escritório)", acao, json.dumps(campos)))


# --- validação ----------------------------------------------------------------------------------

def cpf_valido(d: str) -> bool:
    if len(d) != 11 or d == d[0] * 11:
        return False
    for tamanho in (9, 10):
        soma = sum(int(d[i]) * (tamanho + 1 - i) for i in range(tamanho))
        if (soma * 10 % 11) % 10 != int(d[tamanho]):
            return False
    return True


def cnpj_valido(d: str) -> bool:
    if len(d) != 14 or d == d[0] * 14:
        return False
    for tamanho in (12, 13):
        pesos = [6, 5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2][13 - tamanho:]
        resto = sum(int(d[i]) * pesos[i] for i in range(tamanho)) % 11
        if (0 if resto < 2 else 11 - resto) != int(d[tamanho]):
            return False
    return True


def _texto(valor, campo: str) -> str:
    if valor is None:
        return ""
    if not isinstance(valor, str):
        raise ValueError(f"O campo '{campo}' deve ser um texto.")
    limpo = _CONTROLE.sub(" ", valor).strip()
    if len(limpo) > CAMPOS[campo]:
        raise ValueError(f"O campo '{campo}' passa de {CAMPOS[campo]} caracteres.")
    return limpo


def validar(dados: dict, responsaveis: set[str] | None = None) -> dict:
    """Normaliza e confere o que a tela enviou. Devolve só os campos conhecidos, todos como texto
    (documento, telefone e CEP só com dígitos). `responsaveis` = logins ativos; None não confere."""
    if not isinstance(dados, dict):
        raise ValueError("Informe um objeto JSON.")
    desconhecidos = sorted(set(dados) - set(CAMPOS))
    if desconhecidos:
        raise ValueError("Campo desconhecido: " + ", ".join(desconhecidos) + ".")
    r = {}
    for campo in CAMPOS:
        if campo in _NUMERICOS:  # aceita a máscara digitada; guarda só os dígitos
            bruto = dados.get(campo)
            if bruto is not None and not isinstance(bruto, str):
                raise ValueError(f"O campo '{campo}' deve ser um texto.")
            r[campo] = re.sub(r"\D", "", bruto or "")
        else:
            r[campo] = _texto(dados.get(campo), campo)
    if not r["nome"]:
        raise ValueError("Informe o nome do escritório.")
    if r["documento"]:
        if len(r["documento"]) == 11:
            if not cpf_valido(r["documento"]):
                raise ValueError("CPF inválido. Confira os números digitados.")
        elif len(r["documento"]) == 14:
            if not cnpj_valido(r["documento"]):
                raise ValueError("CNPJ inválido. Confira os números digitados.")
        else:
            raise ValueError("O CPF deve ter 11 dígitos e o CNPJ, 14.")
    if r["telefone"]:
        if r["telefone"].startswith("55") and len(r["telefone"]) in (12, 13):
            r["telefone"] = r["telefone"][2:]
        if len(r["telefone"]) not in (10, 11):
            raise ValueError("O telefone deve ter DDD e 8 ou 9 dígitos.")
    if r["email"] and not _EMAIL.match(r["email"]):
        raise ValueError("E-mail inválido.")
    if r["site"]:
        if not re.match(r"^https?://", r["site"], re.I):
            r["site"] = "https://" + r["site"]
        if len(r["site"]) > CAMPOS["site"] or re.search(r"\s", r["site"]) or "." not in r["site"]:
            raise ValueError("Site inválido.")
    r["cor_principal"] = r["cor_principal"].lower()
    if r["cor_principal"] and r["cor_principal"] not in CORES_PALETA and not _HEX.match(r["cor_principal"]):
        raise ValueError("Cor inválida. Escolha uma cor da lista ou informe o hex da marca (#rrggbb).")
    if r["cep"] and len(r["cep"]) != 8:
        raise ValueError("O CEP deve ter 8 dígitos.")
    if r["uf"]:
        r["uf"] = r["uf"].upper()
        if r["uf"] not in UFS:
            raise ValueError("UF inválida.")
    if r["advogado_responsavel"] and responsaveis is not None and r["advogado_responsavel"] not in responsaveis:
        raise ValueError("O advogado responsável deve ser uma pessoa ativa do escritório.")
    return r


# --- perfil -------------------------------------------------------------------------------------

def obter(caminho) -> dict:
    """Perfil atual (campos vazios quando nunca foi salvo) e dados da logo, sem a imagem."""
    with _abrir(caminho) as c:
        _garantir(c)
        linha = c.execute(f"SELECT {', '.join(CAMPOS)}, atualizado_em, atualizado_por "
                          "FROM escritorio_perfil WHERE id = 1").fetchone()
        logo = c.execute("SELECT atualizado_em FROM escritorio_logo WHERE id = 1").fetchone()
    perfil = dict(zip(CAMPOS, linha[:len(CAMPOS)])) if linha else {campo: "" for campo in CAMPOS}
    return {**perfil, "atualizado_em": linha[-2] if linha else None, "atualizado_por": linha[-1] if linha else None,
            "tem_logo": bool(logo), "logo_versao": logo[0] if logo else None}


def cor_principal(caminho) -> str:
    """Só a cor principal, para qualquer pessoa conectada (a tela a aplica a quem não escolheu a sua)."""
    try:
        return obter(caminho)["cor_principal"]
    except sqlite3.Error:
        return ""


def salvar(caminho, dados: dict, ator: str, responsaveis: set[str] | None = None) -> dict:
    novo = validar(dados, responsaveis)
    anterior = obter(caminho)
    alterados = sorted(campo for campo in CAMPOS if anterior.get(campo, "") != novo[campo])
    with _abrir(caminho) as c, c:
        _garantir(c)
        colunas = list(CAMPOS)
        c.execute(
            f"INSERT INTO escritorio_perfil (id, {', '.join(colunas)}, atualizado_em, atualizado_por) "
            f"VALUES (1, {', '.join('?' for _ in colunas)}, ?, ?) "
            f"ON CONFLICT(id) DO UPDATE SET {', '.join(f'{k} = excluded.{k}' for k in colunas)}, "
            "atualizado_em = excluded.atualizado_em, atualizado_por = excluded.atualizado_por",
            [novo[k] for k in colunas] + [agora(), ator])
        if alterados:
            _auditar(c, ator, "escritorio_atualizar", alterados)
    return obter(caminho)


# --- logo ---------------------------------------------------------------------------------------

def tipo_da_imagem(dados: bytes) -> str | None:
    """Tipo pelo conteúdo (o cabeçalho que o navegador manda não é confiável): PNG ou JPEG."""
    if dados.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if dados.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    return None


def salvar_logo(caminho, dados: bytes, ator: str) -> dict:
    if not dados:
        raise ValueError("Envie uma imagem PNG ou JPG.")
    if len(dados) > LOGO_MAX_BYTES:
        raise ValueError("A logo passa de 1 MB. Escolha uma imagem menor.")
    tipo = tipo_da_imagem(dados)
    if tipo is None:
        raise ValueError("Formato não aceito. Envie PNG ou JPG.")
    with _abrir(caminho) as c, c:
        _garantir(c)
        c.execute("INSERT INTO escritorio_logo (id, tipo, dados, atualizado_em) VALUES (1, ?, ?, ?) "
                  "ON CONFLICT(id) DO UPDATE SET tipo = excluded.tipo, dados = excluded.dados, "
                  "atualizado_em = excluded.atualizado_em", (tipo, dados, agora()))
        _auditar(c, ator, "escritorio_logo", ["logo"])
    return obter(caminho)


def obter_logo(caminho) -> tuple[str, bytes] | None:
    with _abrir(caminho) as c:
        _garantir(c)
        linha = c.execute("SELECT tipo, dados FROM escritorio_logo WHERE id = 1").fetchone()
    return (linha[0], bytes(linha[1])) if linha else None


def remover_logo(caminho, ator: str) -> dict:
    with _abrir(caminho) as c, c:
        _garantir(c)
        removida = c.execute("DELETE FROM escritorio_logo WHERE id = 1").rowcount
        if removida:
            _auditar(c, ator, "escritorio_logo_remover", ["logo"])
    return obter(caminho)
