"""Dossiê do prazo: registro da diligência de um prazo, com impressão digital e data do servidor.

Junta o que o AstraJus já guarda sobre UM prazo (a publicação capturada, o cálculo, a conferência, a ciência e os
alertas) num DOCX. O arquivo recebe uma impressão digital SHA-256 que fica registrada no banco com a data e o
usuário; depois, `verificar` diz se um arquivo é exatamente o que foi emitido.

ATENÇÃO: é um registro do próprio sistema, com a hora do servidor. NÃO é carimbo de tempo ICP-Brasil nem prova
absoluta; serve como registro de boa-fé e de diligência. Qualquer alteração no arquivo (inclusive abrir e salvar
no Word) muda a impressão digital. A decisão e a responsabilidade pelo prazo continuam sendo do advogado.
"""
import hashlib
import io
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Pt

import prazos_contraprova

BRASILIA = timezone(timedelta(hours=-3))
AVISO = ("Registro gerado pelo AstraJus com a data e a hora do servidor. Não é carimbo de tempo ICP-Brasil nem prova absoluta: "
         "serve como registro de boa-fé e de diligência. A decisão e a responsabilidade pelo prazo são do advogado.")


def sha256(conteudo: bytes) -> str:
    return hashlib.sha256(conteudo).hexdigest()


def hash_dos_fatos(fatos: dict) -> str:
    """Impressão digital do conteúdo (JSON canônico): o mesmo conteúdo dá sempre o mesmo valor."""
    return sha256(json.dumps(fatos, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _hora_br(iso) -> str:
    if not iso:
        return ""
    try:
        quando = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except ValueError:
        return str(iso)
    if quando.tzinfo is None:
        quando = quando.replace(tzinfo=timezone.utc)
    return quando.astimezone(BRASILIA).strftime("%d/%m/%Y %H:%M (Brasília)")


def _data_br(iso) -> str:
    return f"{iso[8:10]}/{iso[5:7]}/{iso[:4]}" if iso and len(str(iso)) >= 10 else ""


@contextmanager
def _abrir(caminho):
    conexao = sqlite3.connect(str(caminho), timeout=30)
    conexao.row_factory = sqlite3.Row
    try:
        with conexao:
            yield conexao
    finally:
        conexao.close()


def criar_tabelas(conexao) -> None:
    conexao.executescript("""
    CREATE TABLE IF NOT EXISTS dossies_prazo (
        id INTEGER PRIMARY KEY AUTOINCREMENT, documento_id INTEGER, atividade_id INTEGER NOT NULL, caso_id TEXT,
        sha256_arquivo TEXT NOT NULL UNIQUE, sha256_fatos TEXT NOT NULL, fatos TEXT NOT NULL,
        gerado_em TEXT NOT NULL, gerado_por TEXT);
    CREATE INDEX IF NOT EXISTS dossies_prazo_atividade ON dossies_prazo(atividade_id);
    """)


def coletar(caminho, atividade: dict, caso: dict | None, publicacao: dict | None, conferencia: dict, usuario: str, agora: datetime) -> dict:
    """Os fatos do dossiê, todos lidos do que o sistema já guarda (nada é inventado nem deduzido por IA)."""
    memoria = prazos_contraprova.ler_memoria(atividade.get("observacoes")) or {}
    dados = (publicacao or {}).get("dados") or {}
    eventos = []
    with _abrir(caminho) as c:
        if publicacao:
            eventos.append({"quando": publicacao.get("criado_em"), "evento": "Publicação capturada pelo AstraJus", "quem": None})
            for r in c.execute("SELECT usuario, status, acao, criado_em FROM publicacao_revisoes WHERE hash = ? ORDER BY id", (publicacao["hash"],)):
                eventos.append({"quando": r["criado_em"], "evento": f"Publicação: {r['acao']} (situação {r['status']})", "quem": r["usuario"]})
        eventos.append({"quando": atividade.get("criado_em"), "evento": "Prazo lançado no sistema", "quem": atividade.get("responsavel")})
        ciencia = c.execute("SELECT usuario, data_prazo, confirmado_em FROM atividade_ciencia WHERE atividade_id = ?", (atividade["id"],)).fetchone()
        if ciencia:
            eventos.append({"quando": ciencia["confirmado_em"], "evento": f"Ciência do prazo confirmada (prazo em {_data_br(ciencia['data_prazo'])})", "quem": ciencia["usuario"]})
        for n in c.execute("SELECT usuario, tipo, chave, criado_em FROM notificacao_eventos WHERE atividade_id = ? ORDER BY criado_em", (atividade["id"],)):
            faixa = str(n["chave"]).split(":")[-1]
            nome = "Alerta de prazo" if n["tipo"] == "prazo_vencendo" else "Aviso de prazo sem ciência" if n["tipo"] == "prazo_escalonado" else n["tipo"]
            eventos.append({"quando": n["criado_em"], "evento": f"{nome} enviado ({faixa})", "quem": n["usuario"]})
    eventos = [e for e in eventos if e["quando"]]
    eventos.sort(key=lambda e: str(e["quando"]))
    return {
        "emitido_em": agora.astimezone(timezone.utc).isoformat(), "emitido_por": usuario,
        "processo": {"caso_id": (caso or {}).get("id"), "titulo": (caso or {}).get("titulo"),
                     "numero": dados.get("numeroprocessocommascara") or (publicacao or {}).get("numero_processo") or memoria.get("numero_processo")},
        "prazo": {"atividade_id": atividade["id"], "titulo": atividade.get("titulo"), "data": atividade.get("data"),
                  "status": atividade.get("status"), "criado_em": atividade.get("criado_em"), "responsavel": atividade.get("responsavel")},
        "publicacao": {"hash": publicacao["hash"], "tribunal": dados.get("siglaTribunal"), "orgao": dados.get("nomeOrgao"),
                       "tipo": dados.get("tipoComunicacao"), "classe": dados.get("nomeClasse"),
                       "disponibilizada_em": dados.get("data_disponibilizacao"), "capturada_em": publicacao.get("criado_em"),
                       "link": dados.get("link"), "texto": str(dados.get("texto") or "")[:3000]} if publicacao else None,
        "calculo": {k: memoria.get(k) for k in ("regra", "quantidade_dias", "contagem", "em_dobro", "data_base", "termo_inicial",
                                                "sugestao_data_final", "data_final", "ajuste_manual", "suspensao_cpc", "calendario")} if memoria else None,
        "conferencia": {k: conferencia.get(k) for k in ("veredito", "data_lancada", "data_contraprova", "mais_conservadora", "ressalvas", "mensagem")},
        "diligencia": eventos,
    }


def montar_docx(fatos: dict, sha_fatos: str) -> bytes:
    doc = Document()
    doc.styles["Normal"].font.name = "Calibri"
    doc.styles["Normal"].font.size = Pt(10.5)
    doc.add_heading("Dossiê do prazo", level=0)
    p = doc.add_paragraph()
    p.add_run(AVISO).italic = True

    def tabela(titulo, linhas):
        doc.add_heading(titulo, level=1)
        linhas = [(a, b) for a, b in linhas if b not in (None, "")]
        if not linhas:
            doc.add_paragraph("Sem informação registrada.")
            return
        t = doc.add_table(rows=0, cols=2)
        t.style = "Table Grid"
        for rotulo, valor in linhas:
            celulas = t.add_row().cells
            celulas[0].text = str(rotulo)
            celulas[0].paragraphs[0].runs[0].bold = True
            celulas[1].text = str(valor)

    pr, pu, ca, co = fatos["processo"], fatos.get("publicacao"), fatos.get("calculo"), fatos["conferencia"]
    tabela("Identificação", [("Emitido em", _hora_br(fatos["emitido_em"])), ("Emitido por", fatos["emitido_por"]),
                             ("Processo", pr.get("titulo")), ("Número", pr.get("numero")),
                             ("Prazo", fatos["prazo"].get("titulo")), ("Vencimento lançado", _data_br(fatos["prazo"].get("data"))),
                             ("Situação da atividade", fatos["prazo"].get("status")), ("Responsável", fatos["prazo"].get("responsavel"))])
    if pu:
        tabela("Publicação de origem", [("Código da publicação (DJEN)", pu["hash"]), ("Tribunal", pu.get("tribunal")), ("Órgão", pu.get("orgao")),
                                        ("Tipo", pu.get("tipo")), ("Classe", pu.get("classe")),
                                        ("Disponibilizada em", _data_br(pu.get("disponibilizada_em"))),
                                        ("Capturada pelo AstraJus em", _hora_br(pu.get("capturada_em"))), ("Link", pu.get("link"))])
        if pu.get("texto"):
            doc.add_paragraph().add_run("Trecho do texto publicado").bold = True
            doc.add_paragraph(pu["texto"])
    if ca:
        calendario = ca.get("calendario") or {}
        tabela("Cálculo do prazo", [("Regra de início", ca.get("regra")), ("Dias", ca.get("quantidade_dias")),
                                    ("Contagem", "dias úteis" if ca.get("contagem") == "uteis" else "dias corridos" if ca.get("contagem") else None),
                                    ("Em dobro", "sim" if ca.get("em_dobro") else None), ("Data base", _data_br(ca.get("data_base"))),
                                    ("Início da contagem", _data_br(ca.get("termo_inicial"))), ("Vencimento sugerido pelo cálculo", _data_br(ca.get("sugestao_data_final"))),
                                    ("Vencimento confirmado", _data_br(ca.get("data_final"))), ("Ajuste manual", "sim" if ca.get("ajuste_manual") else None),
                                    ("Recesso 20/12 a 20/01 aplicado", "sim" if ca.get("suspensao_cpc") else None),
                                    ("Calendário", " / ".join(x for x in (calendario.get("municipio"), (calendario.get("tribunal") or "").upper()) if x)),
                                    ("Fonte do calendário", calendario.get("fonte")),
                                    ("Calendário completo", "sim" if calendario.get("completo") else "não: feriados municipais e suspensões podem faltar" if calendario else None)])
    tabela("Conferência auxiliar (segunda contagem)", [("Resultado", co.get("veredito")), ("Data lançada", _data_br(co.get("data_lancada"))),
                                                       ("Data da segunda contagem", _data_br(co.get("data_contraprova"))),
                                                       ("Data mais conservadora", _data_br(co.get("mais_conservadora"))), ("Mensagem", co.get("mensagem")),
                                                       ("Ressalvas", "; ".join(co.get("ressalvas") or []))])
    doc.add_heading("Linha do tempo da diligência", level=1)
    if fatos["diligencia"]:
        t = doc.add_table(rows=1, cols=3)
        t.style = "Table Grid"
        for i, titulo in enumerate(("Quando", "O que aconteceu", "Quem")):
            t.rows[0].cells[i].text = titulo
            t.rows[0].cells[i].paragraphs[0].runs[0].bold = True
        for e in fatos["diligencia"]:
            celulas = t.add_row().cells
            celulas[0].text, celulas[1].text, celulas[2].text = _hora_br(e["quando"]), e["evento"], e.get("quem") or ""
    else:
        doc.add_paragraph("Sem eventos registrados.")
    doc.add_heading("Integridade", level=1)
    doc.add_paragraph(f"Impressão digital do conteúdo (SHA-256): {sha_fatos}")
    doc.add_paragraph("A impressão digital do arquivo é registrada pelo AstraJus no momento da emissão. Para conferir se um arquivo é o original, "
                      "use a verificação de dossiês do sistema; qualquer alteração, inclusive abrir e salvar no Word, muda a impressão digital.")
    rodape = doc.sections[0].footer.paragraphs[0]
    rodape.alignment = WD_ALIGN_PARAGRAPH.CENTER
    rodape.text = f"AstraJus · dossiê do prazo · conteúdo SHA-256 {sha_fatos[:16]}…"
    saida = io.BytesIO()
    doc.save(saida)
    return saida.getvalue()


class Repositorio:
    def __init__(self, caminho):
        self.caminho = str(caminho)
        with _abrir(self.caminho) as c:
            criar_tabelas(c)

    def registrar(self, documento_id, atividade_id, caso_id, arquivo: bytes, fatos: dict, sha_fatos: str, usuario: str, agora: datetime) -> dict:
        impressao = sha256(arquivo)
        with _abrir(self.caminho) as c:
            c.execute("INSERT OR IGNORE INTO dossies_prazo (documento_id, atividade_id, caso_id, sha256_arquivo, sha256_fatos, fatos, gerado_em, gerado_por) VALUES (?,?,?,?,?,?,?,?)",
                      (documento_id, atividade_id, caso_id, impressao, sha_fatos, json.dumps(fatos, ensure_ascii=False), agora.astimezone(timezone.utc).isoformat(), usuario))
        return {"sha256_arquivo": impressao, "sha256_fatos": sha_fatos, "gerado_em": agora.astimezone(timezone.utc).isoformat(), "gerado_por": usuario}

    def verificar(self, arquivo: bytes) -> dict | None:
        """O dossiê emitido que tem exatamente esta impressão digital, ou None (arquivo alterado ou de outra origem)."""
        with _abrir(self.caminho) as c:
            l = c.execute("SELECT documento_id, atividade_id, caso_id, sha256_arquivo, sha256_fatos, gerado_em, gerado_por FROM dossies_prazo WHERE sha256_arquivo = ?",
                          (sha256(arquivo),)).fetchone()
        return dict(l) if l else None
