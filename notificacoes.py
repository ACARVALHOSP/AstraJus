"""Outbox e feed individual. Eventos guardam referências, nunca inteiro teor ou tokens."""
import base64
import hashlib
import json
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone


RETENCAO_DIAS = 180


def instante(valor=None):
    valor = valor or datetime.now(timezone.utc)
    if valor.tzinfo is None:
        valor = valor.replace(tzinfo=timezone.utc)
    return valor.astimezone(timezone.utc).isoformat(timespec="microseconds")


def registrar_evento(conexao, usuario, tipo, chave, *, caso_id=None, atividade_id=None, publicacao_hash=None, agora=None):
    if not usuario:
        return
    conexao.execute(
        "INSERT OR IGNORE INTO notificacao_eventos (usuario, tipo, chave, caso_id, atividade_id, publicacao_hash, criado_em) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (usuario, tipo, chave, caso_id, atividade_id, publicacao_hash, instante(agora)),
    )


# A aplicação compartilha processos/publicações entre usuários autenticados. Não
# reinterpretar campos acesso/responsavel como ACL. Existência/vínculo atual e
# destinatário são verificados aqui tanto para itens quanto contagem e leitura.
_FONTES = """
 FROM notificacao_eventos e
 JOIN usuarios u ON u.nome=e.usuario
 LEFT JOIN casos c ON c.id=e.caso_id
 LEFT JOIN caso_atividades a ON a.id=e.atividade_id AND a.caso_id=e.caso_id
 LEFT JOIN publicacoes_capturadas p ON p.hash=e.publicacao_hash
 LEFT JOIN atividade_ciencia ci ON ci.atividade_id=e.atividade_id AND ci.data_prazo=substr(a.data, 1, 10)
 LEFT JOIN documentos_gerados d ON e.tipo IN ('doc_visualizado','doc_email_devolvido','doc_prazo_assinatura')
     AND d.id = CAST(substr(e.chave, 1, instr(e.chave || ':', ':') - 1) AS INTEGER)
"""
_VISIVEL = """
 (json_extract(u.dados, '$.revogado') IS NULL OR json_extract(u.dados, '$.revogado')=0)
 AND (
   (e.tipo='atividade_delegada' AND a.id IS NOT NULL AND (c.id IS NOT NULL OR e.caso_id='sem-processo'))
   OR (e.tipo='publicacao_monitorada' AND p.hash IS NOT NULL AND (
       (e.caso_id IS NULL AND p.caso_id IS NULL)
       OR (c.id IS NOT NULL AND p.caso_id=e.caso_id)
   ))
   OR (e.tipo IN ('movimento_processual', 'processo_parado', 'processo_atribuido', 'processo_rascunho') AND c.id IS NOT NULL)
   OR (e.tipo IN ('prazo_vencendo', 'prazo_escalonado') AND a.id IS NOT NULL AND (c.id IS NOT NULL OR e.caso_id='sem-processo') AND a.status IN ('pendente', 'em_andamento', 'aguardando'))
   OR (e.tipo IN ('doc_visualizado', 'doc_email_devolvido', 'doc_prazo_assinatura') AND d.id IS NOT NULL)
 )
"""


def _data_br(iso):
    """'2026-09-15' vira '15/09/2026'; qualquer outra coisa volta como veio."""
    try:
        return datetime.fromisoformat(str(iso)[:10]).strftime("%d/%m/%Y")
    except ValueError:
        return str(iso)


_BRASILIA = timezone(timedelta(hours=-3))


def _quando(data, hora, agora_dt):
    """'hoje às 14:30', 'amanhã', 'em 3 dias (12/11)' ou 'venceu há 2 dias', pela data de Brasília."""
    try:
        dia = datetime.fromisoformat(str(data)[:10]).date()
    except (TypeError, ValueError):
        return "sem data"
    dias = (dia - agora_dt.astimezone(_BRASILIA).date()).days
    h = f" às {str(hora)[:5]}" if hora else ""
    if dias < 0:
        return "venceu ontem" if dias == -1 else f"venceu há {-dias} dias"
    if dias == 0:
        return f"hoje{h}"
    if dias == 1:
        return f"amanhã{h}"
    return f"em {dias} dias ({dia.strftime('%d/%m')}){h}"


class Repositorio:
    def __init__(self, caminho, agora=None):
        self.caminho = caminho
        self.agora = agora or (lambda: datetime.now(timezone.utc))
        # A central lê documentos_gerados pelo JOIN dos avisos da ZapSign; garante o schema
        # mesmo quando esta é a primeira parte do sistema a abrir o banco.
        from documentos import criar_tabelas

        conexao = sqlite3.connect(str(caminho), timeout=30)
        try:
            with conexao:
                criar_tabelas(conexao)
        finally:
            conexao.close()

    @contextmanager
    def transacao(self):
        from db import _abrir
        with _abrir(self.caminho) as c, c:
            c.row_factory = sqlite3.Row
            c.execute("BEGIN IMMEDIATE")
            yield c

    def registrar_monitoramento(self, usuario, itens):
        """Captura já consultada: não publicar conteúdo novo para toda a coleção.

        Sem publicação existente, a ocorrência fica pendente até existir destino
        autorizado pelos fluxos de captura atuais. Falha SMTP não remove o evento.
        """
        with self.transacao() as c:
            for item in itens:
                h = item.get("hash")
                if not isinstance(h, str) or not h:
                    continue
                linha = c.execute("SELECT caso_id FROM publicacoes_capturadas WHERE hash=?", (h,)).fetchone()
                registrar_evento(c, usuario, "publicacao_monitorada", h, publicacao_hash=h,
                                 caso_id=linha[0] if linha else None, agora=self.agora())

    def registrar_movimento_processual(self, caso_id, chave):
        """Avisa o responsável pelo processo (ou, sem responsável ativo, os administradores)
        de um andamento novo. A chave (processo + último movimento) evita avisos repetidos."""
        with self.transacao() as c:
            caso = c.execute("SELECT responsavel FROM casos WHERE id=?", (caso_id,)).fetchone()
            if not caso:
                return
            ativo = "json_extract(dados, '$.revogado') IS NULL OR json_extract(dados, '$.revogado')=0"
            destinatarios = [r[0] for r in c.execute(
                f"SELECT nome FROM usuarios WHERE nome=? AND ({ativo})", (caso[0],))] if caso[0] else []
            if not destinatarios:
                destinatarios = [r[0] for r in c.execute(
                    f"SELECT nome FROM usuarios WHERE nivel_acesso='administrador' AND status='ativo' AND ({ativo})")]
            for usuario in destinatarios:
                registrar_evento(c, usuario, "movimento_processual", chave, caso_id=caso_id, agora=self.agora())

    def registrar_processo_atribuido(self, caso_id, usuario):
        """Avisa (só no sino) quem passou a ser o responsável de um processo por regra. Um aviso por processo e pessoa."""
        with self.transacao() as c:
            registrar_evento(c, usuario, "processo_atribuido", f"{caso_id}:{usuario}", caso_id=caso_id, agora=self.agora())

    def registrar_processo_rascunho(self, caso_id, usuario):
        """Avisa (só no sino) quem é o responsável por um processo criado como rascunho pelo autocadastro."""
        with self.transacao() as c:
            registrar_evento(c, usuario, "processo_rascunho", f"{caso_id}:{usuario}", caso_id=caso_id, agora=self.agora())

    def registrar_processo_parado(self, caso_id, chave):
        """Avisa o responsável pelo processo (ou, sem responsável ativo, os administradores) de que ele
        está parado. A chave (processo, data do último movimento, rodada) dá um aviso por período de
        inatividade. Devolve quem ainda não tinha o aviso, para o e-mail sair uma vez só."""
        novos = []
        with self.transacao() as c:
            caso = c.execute("SELECT responsavel FROM casos WHERE id=?", (caso_id,)).fetchone()
            if not caso:
                return novos
            ativo = "json_extract(dados, '$.revogado') IS NULL OR json_extract(dados, '$.revogado')=0"
            destinatarios = [r[0] for r in c.execute(
                f"SELECT nome FROM usuarios WHERE nome=? AND ({ativo})", (caso[0],))] if caso[0] else []
            if not destinatarios:
                destinatarios = [r[0] for r in c.execute(
                    f"SELECT nome FROM usuarios WHERE nivel_acesso='administrador' AND status='ativo' AND ({ativo})")]
            for usuario in destinatarios:
                cursor = c.execute(
                    "INSERT OR IGNORE INTO notificacao_eventos (usuario, tipo, chave, caso_id, criado_em) VALUES (?, ?, ?, ?, ?)",
                    (usuario, "processo_parado", chave, caso_id, instante(self.agora())),
                )
                if cursor.rowcount:
                    novos.append(usuario)
        return novos

    def registrar_aviso_documento(self, doc_id, tipo, destinatarios):
        """Avisa (só no sino) o criador e o responsável pelo caso de um aviso da ZapSign.
        Uma vez por pessoa, documento e tipo. Devolve quem ainda não tinha o aviso."""
        sufixos = {"doc_visualizado": "visualizado", "doc_email_devolvido": "email_devolvido",
                   "doc_prazo_assinatura": "prazo"}
        sufixo = sufixos.get(tipo)
        if not sufixo:
            return []
        novos = []
        chave = f"{doc_id}:{sufixo}"
        with self.transacao() as c:
            ativo = "json_extract(dados, '$.revogado') IS NULL OR json_extract(dados, '$.revogado')=0"
            for usuario in dict.fromkeys(d for d in destinatarios if d):
                if not c.execute(f"SELECT 1 FROM usuarios WHERE nome=? AND ({ativo})", (usuario,)).fetchone():
                    continue
                cursor = c.execute(
                    "INSERT OR IGNORE INTO notificacao_eventos (usuario, tipo, chave, criado_em) VALUES (?, ?, ?, ?)",
                    (usuario, tipo, chave, instante(self.agora())),
                )
                if cursor.rowcount:
                    novos.append(usuario)
        return novos

    def registrar_alerta_prazo(self, caso_id, atividade_id, faixa, destinatarios):
        """Um aviso por pessoa e faixa (5, 2, 1 dia, hoje, atrasado). Devolve os destinatários que
        ainda não tinham recebido essa faixa, para o e-mail sair uma vez só."""
        novos = []
        chave = f"{atividade_id}:{faixa}"
        with self.transacao() as c:
            for usuario in destinatarios:
                cursor = c.execute(
                    "INSERT OR IGNORE INTO notificacao_eventos (usuario, tipo, chave, caso_id, atividade_id, criado_em) VALUES (?, ?, ?, ?, ?, ?)",
                    (usuario, "prazo_vencendo", chave, caso_id, atividade_id, instante(self.agora())),
                )
                if cursor.rowcount:
                    novos.append(usuario)
        return novos

    def registrar_escalonamento(self, caso_id, atividade_id, destinatarios):
        """Avisa os contatos de reserva de um prazo sem ciência. Uma vez por atividade e pessoa.
        Devolve quem ainda não tinha sido avisado, para o e-mail sair uma vez só."""
        novos = []
        chave = f"{atividade_id}:escalonado"
        with self.transacao() as c:
            for usuario in destinatarios:
                cursor = c.execute(
                    "INSERT OR IGNORE INTO notificacao_eventos (usuario, tipo, chave, caso_id, atividade_id, criado_em) VALUES (?, ?, ?, ?, ?, ?)",
                    (usuario, "prazo_escalonado", chave, caso_id, atividade_id, instante(self.agora())),
                )
                if cursor.rowcount:
                    novos.append(usuario)
        return novos

    def _processar(self, c, usuario, corte, agora):
        c.execute("UPDATE notificacao_eventos SET pendencia='destino_indisponivel' WHERE usuario=? AND criado_em>=? AND processado_em IS NULL AND pendencia IS NULL", (usuario, corte))
        ids = [linha[0] for linha in c.execute("SELECT e.id" + _FONTES + " WHERE e.usuario=? AND e.criado_em>=? AND e.processado_em IS NULL AND " + _VISIVEL, (usuario, corte))]
        c.executemany("INSERT OR IGNORE INTO notificacoes (evento_id) VALUES (?)", [(i,) for i in ids])
        c.executemany("UPDATE notificacao_eventos SET processado_em=COALESCE(processado_em, ?), pendencia=NULL WHERE id=?", [(agora, i) for i in ids])

    @staticmethod
    def _cursor(usuario, estado, teto, antes):
        dados = [hashlib.sha256(usuario.encode()).hexdigest(), estado, teto, *antes]
        return base64.urlsafe_b64encode(json.dumps(dados, separators=(",", ":")).encode()).decode().rstrip("=")

    @staticmethod
    def _ler_cursor(cursor, usuario, estado):
        try:
            if len(cursor) > 2048 or not re.fullmatch(r"[A-Za-z0-9_-]+", cursor):
                raise ValueError
            dados = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
            if not isinstance(dados, list) or len(dados) != 5:
                raise ValueError
            dono, filtro, teto, data, identificador = dados
            if dono != hashlib.sha256(usuario.encode()).hexdigest() or filtro != estado:
                raise ValueError
            if type(teto) is not int or type(identificador) is not int or not 0 < identificador <= teto <= 9223372036854775807:
                raise ValueError
            if not isinstance(data, str) or instante(datetime.fromisoformat(data)) != data:
                raise ValueError
            return teto, data, identificador
        except (ValueError, TypeError, UnicodeError, json.JSONDecodeError):
            raise ValueError("Cursor de notificações inválido. Atualize a lista.") from None

    def listar(self, usuario, limite=20, estado="todas", cursor=None):
        if type(limite) is not int or not 1 <= limite <= 100 or estado not in ("todas", "nao_lidas"):
            raise ValueError("Informe limite entre 1 e 100 e estado todas ou nao_lidas.")
        agora_dt = datetime.fromisoformat(instante(self.agora()))
        corte = instante(agora_dt - timedelta(days=RETENCAO_DIAS))
        with self.transacao() as c:
            self._processar(c, usuario, corte, instante(agora_dt))
            if cursor:
                teto, data, anterior = self._ler_cursor(cursor, usuario, estado)
            else:
                teto = c.execute("SELECT COALESCE(MAX(id),0) FROM notificacao_eventos WHERE usuario=?", (usuario,)).fetchone()[0]
                data, anterior = None, None
            base = _FONTES + " JOIN notificacoes n ON n.evento_id=e.id WHERE e.usuario=? AND e.criado_em>=? AND " + _VISIVEL
            argumentos = [usuario, corte]
            nao_lidas = c.execute("SELECT COUNT(*)" + base + " AND n.lida_em IS NULL", argumentos).fetchone()[0]
            query = base + " AND e.id<=?"
            argumentos.append(teto)
            if data is not None:
                query += " AND (e.criado_em<? OR (e.criado_em=? AND e.id<?))"
                argumentos.extend([data, data, anterior])
            if estado == "nao_lidas":
                query += " AND n.lida_em IS NULL"
            linhas = c.execute(
                "SELECT e.id, e.tipo, e.caso_id, e.atividade_id, e.criado_em, n.lida_em, a.titulo, a.responsavel, c.titulo AS caso_titulo, a.data AS ativ_data, a.hora AS ativ_hora, a.tipo AS ativ_tipo, ci.confirmado_em AS ciente_em, e.chave AS chave, d.nome AS doc_nome" + query
                + " ORDER BY e.criado_em DESC, e.id DESC LIMIT ?", [*argumentos, limite + 1],
            ).fetchall()
            mais = len(linhas) > limite
            linhas = linhas[:limite]
            itens = []
            for linha in linhas:
                delegacao = linha["tipo"] == "atividade_delegada"
                if linha["tipo"] == "prazo_escalonado":
                    itens.append({"id": str(linha["id"]), "tipo": linha["tipo"], "titulo": "Prazo sem confirmação de ciência",
                                  "mensagem": f"{linha['titulo']} — {_quando(linha['ativ_data'], linha['ativ_hora'], agora_dt)}"
                                              + (f" ({linha['caso_titulo']})" if linha["caso_titulo"] else "")
                                              + (f". Responsável: {linha['responsavel']}" if linha["responsavel"] else ""),
                                  "criado_em": linha["criado_em"], "lida_em": linha["lida_em"],
                                  "exige_ciencia": True, "ciente": linha["ciente_em"] is not None,
                                  "destino": {"tipo": "atividade", "caso_id": linha["caso_id"], "atividade_id": linha["atividade_id"]}})
                    continue
                if linha["tipo"] == "prazo_vencendo":
                    itens.append({"id": str(linha["id"]), "tipo": linha["tipo"],
                                  "titulo": "Audiência próxima" if linha["ativ_tipo"] == "audiencia" else "Prazo vencendo",
                                  "mensagem": f"{linha['titulo']} — {_quando(linha['ativ_data'], linha['ativ_hora'], agora_dt)}"
                                              + (f" ({linha['caso_titulo']})" if linha["caso_titulo"] else ""),
                                  "criado_em": linha["criado_em"], "lida_em": linha["lida_em"],
                                  "exige_ciencia": linha["ativ_tipo"] == "prazo", "ciente": linha["ciente_em"] is not None,
                                  "destino": {"tipo": "atividade", "caso_id": linha["caso_id"], "atividade_id": linha["atividade_id"]}})
                    continue
                if linha["tipo"] == "doc_visualizado":
                    itens.append({"id": str(linha["id"]), "tipo": linha["tipo"], "titulo": "Documento visualizado",
                                  "mensagem": f"{linha['doc_nome']}: o signatário abriu o link para assinar.",
                                  "criado_em": linha["criado_em"], "lida_em": linha["lida_em"],
                                  "destino": {"tipo": "documentos"}})
                    continue
                if linha["tipo"] == "doc_email_devolvido":
                    itens.append({"id": str(linha["id"]), "tipo": linha["tipo"], "titulo": "E-mail devolvido",
                                  "mensagem": f"{linha['doc_nome']}: o e-mail do signatário não foi entregue. "
                                              "Corrija o contato ou envie por WhatsApp.",
                                  "criado_em": linha["criado_em"], "lida_em": linha["lida_em"],
                                  "destino": {"tipo": "documentos"}})
                    continue
                if linha["tipo"] == "doc_prazo_assinatura":
                    itens.append({"id": str(linha["id"]), "tipo": linha["tipo"], "titulo": "Prazo para assinar acabando",
                                  "mensagem": f"{linha['doc_nome']}: o prazo de assinatura está perto do fim. Cobre o signatário.",
                                  "criado_em": linha["criado_em"], "lida_em": linha["lida_em"],
                                  "destino": {"tipo": "documentos"}})
                    continue
                if linha["tipo"] == "processo_rascunho":
                    itens.append({"id": str(linha["id"]), "tipo": linha["tipo"], "titulo": "Novo processo a confirmar",
                                  "mensagem": f"{linha['caso_titulo'] or 'Processo'}: criado automaticamente a partir de uma publicação. Confirme ou descarte.",
                                  "criado_em": linha["criado_em"], "lida_em": linha["lida_em"],
                                  "destino": {"tipo": "processos_a_confirmar"}})
                    continue
                if linha["tipo"] == "processo_atribuido":
                    itens.append({"id": str(linha["id"]), "tipo": linha["tipo"], "titulo": "Processo atribuído a você",
                                  "mensagem": f"{linha['caso_titulo'] or 'Processo'}: você é o responsável, por regra de distribuição.",
                                  "criado_em": linha["criado_em"], "lida_em": linha["lida_em"],
                                  "destino": {"tipo": "processo", "caso_id": linha["caso_id"]}})
                    continue
                if linha["tipo"] == "processo_parado":
                    # chave = "<caso>:<data do último movimento>:<rodada>"
                    desde = linha["chave"].split(":")[1] if linha["chave"].count(":") >= 2 else ""
                    itens.append({"id": str(linha["id"]), "tipo": linha["tipo"], "titulo": "Processo sem movimentação",
                                  "mensagem": f"{linha['caso_titulo'] or 'Processo'}: sem movimentação desde {_data_br(desde)}. "
                                              "Vale conferir o andamento.",
                                  "criado_em": linha["criado_em"], "lida_em": linha["lida_em"],
                                  "destino": {"tipo": "movimentos_processo", "caso_id": linha["caso_id"]}})
                    continue
                if linha["tipo"] == "movimento_processual":
                    itens.append({"id": str(linha["id"]), "tipo": linha["tipo"], "titulo": "Novo andamento no processo",
                                  "mensagem": f"{linha['caso_titulo'] or 'Processo'}: há movimentação nova. Confira a aba Movimentações.",
                                  "criado_em": linha["criado_em"], "lida_em": linha["lida_em"],
                                  "destino": {"tipo": "movimentos_processo", "caso_id": linha["caso_id"]}})
                    continue
                destino = {"tipo": "atividade", "caso_id": linha["caso_id"], "atividade_id": linha["atividade_id"]} if delegacao else (
                    {"tipo": "publicacoes_processo", "caso_id": linha["caso_id"]} if linha["caso_id"] else {"tipo": "publicacoes_monitoradas"})
                mensagem = linha["titulo"] if delegacao else "Confira a publicação na área autorizada."
                if delegacao and linha["responsavel"] != usuario:
                    mensagem = f"{mensagem} — a atribuição mudou desde este aviso."
                itens.append({"id": str(linha["id"]), "tipo": linha["tipo"], "titulo": "Atividade atribuída" if delegacao else "Nova publicação monitorada",
                              "mensagem": mensagem, "criado_em": linha["criado_em"], "lida_em": linha["lida_em"], "destino": destino})
            proximo = self._cursor(usuario, estado, teto, (linhas[-1]["criado_em"], linhas[-1]["id"])) if mais else None
            return {"notificacoes": itens, "proximo_cursor": proximo, "nao_lidas": nao_lidas, "retencao_dias": RETENCAO_DIAS}

    def marcar_lida(self, usuario, identificador):
        if not isinstance(identificador, str) or not identificador.isdigit():
            return None
        agora_dt = datetime.fromisoformat(instante(self.agora()))
        corte = instante(agora_dt - timedelta(days=RETENCAO_DIAS))
        with self.transacao() as c:
            self._processar(c, usuario, corte, instante(agora_dt))
            linha = c.execute("SELECT e.id" + _FONTES + " JOIN notificacoes n ON n.evento_id=e.id WHERE e.usuario=? AND e.id=? AND e.criado_em>=? AND " + _VISIVEL,
                              (usuario, identificador, corte)).fetchone()
            if not linha:
                return None
            c.execute("UPDATE notificacoes SET lida_em=COALESCE(lida_em, ?) WHERE evento_id=?", (instante(agora_dt), linha[0]))
            return {"id": str(linha[0]), "lida_em": c.execute("SELECT lida_em FROM notificacoes WHERE evento_id=?", (linha[0],)).fetchone()[0]}

    def marcar_todas_lidas(self, usuario):
        agora_dt = datetime.fromisoformat(instante(self.agora()))
        corte = instante(agora_dt - timedelta(days=RETENCAO_DIAS))
        with self.transacao() as c:
            self._processar(c, usuario, corte, instante(agora_dt))
            # Mesmo predicado do feed: marca todas as não lidas visíveis, não só a página carregada.
            cur = c.execute("UPDATE notificacoes SET lida_em=? WHERE lida_em IS NULL AND evento_id IN (SELECT e.id" + _FONTES
                      + " JOIN notificacoes n ON n.evento_id=e.id WHERE e.usuario=? AND e.criado_em>=? AND " + _VISIVEL + ")",
                      (instante(agora_dt), usuario, corte))
            return {"marcadas": cur.rowcount}

    def destino(self, usuario, identificador):
        # O mesmo predicado usado no feed, reavaliado no momento de abrir o destino.
        if not isinstance(identificador, str) or not identificador.isdigit():
            return None
        corte = instante(datetime.fromisoformat(instante(self.agora())) - timedelta(days=RETENCAO_DIAS))
        with self.transacao() as c:
            linha = c.execute("SELECT e.tipo, e.caso_id, e.atividade_id" + _FONTES
                              + " JOIN notificacoes n ON n.evento_id=e.id WHERE e.usuario=? AND e.id=? AND e.criado_em>=? AND " + _VISIVEL,
                              (usuario, identificador, corte)).fetchone()
            if not linha:
                return None
            if linha["tipo"] in ("movimento_processual", "processo_parado"):
                return {"tipo": "movimentos_processo", "caso_id": linha["caso_id"]}
            if linha["tipo"] == "processo_atribuido":
                return {"tipo": "processo", "caso_id": linha["caso_id"]}
            if linha["tipo"] == "processo_rascunho":
                return {"tipo": "processos_a_confirmar"}
            if linha["tipo"] in ("doc_visualizado", "doc_email_devolvido", "doc_prazo_assinatura"):
                return {"tipo": "documentos"}
            if linha["tipo"] in ("atividade_delegada", "prazo_vencendo", "prazo_escalonado"):
                return {"tipo": "atividade", "caso_id": linha["caso_id"], "atividade_id": linha["atividade_id"]}
            return {"tipo": "publicacoes_processo", "caso_id": linha["caso_id"]} if linha["caso_id"] else {"tipo": "publicacoes_monitoradas"}
