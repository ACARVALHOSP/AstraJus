"""Perfis estruturados e administração de usuários, compatíveis com dados legados."""
import asyncio
import autocadastro
import automacoes
import emails_html
import escritorio
import hmac
import json
import monitoramento_runtime
import nomes
import os
import re
import regras_responsavel
import secrets
import sqlite3
import tempfile
import uuid
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote

CAMPOS = ('usuario_id', 'nome_completo', 'email', 'email_verificado_em', 'criado_em',
          'atualizado_em', 'ultimo_acesso_em', 'nivel_acesso', 'status', 'criado_por',
          'revogado_em', 'revogado_por')
EDITAVEIS = {'nome_completo', 'email', 'nivel_acesso', 'status', 'permissoes'}
NIVEIS = {'administrador', 'operador', 'consulta'}
STATUS = {'pendente', 'ativo', 'bloqueado', 'revogado'}
# Áreas do sistema que o administrador pode liberar ou restringir por pessoa.
MODULOS = {
    'casos': 'Processos', 'atividades': 'Atividades', 'publicacoes_oab': 'Publicações recebidas',
    'contatos': 'Contatos', 'pesquisa': 'Pesquisa (processo, DJEN, jurisprudência, jurimetria)',
    'financeiro': 'Lançamentos', 'pagamentos': 'Pagamentos', 'integracoes': 'Integrações',
}
GRAUS = {'nenhum': 0, 'ver': 1, 'editar': 2}


def permissoes_padrao(nivel):
    """Administrador e operador editam tudo; consulta só vê. Administração é só do administrador."""
    return dict.fromkeys(MODULOS, 'ver' if nivel == 'consulta' else 'editar')


def permissoes_efetivas(perfil):
    """Padrão do nível com as exceções da pessoa. Administrador não tem restrições; consulta
    nunca passa de 'ver'."""
    nivel = perfil.get('nivel_acesso') or 'operador'
    efetivas = permissoes_padrao(nivel)
    if nivel == 'administrador':
        return efetivas
    for modulo, grau in (perfil.get('permissoes') or {}).items():
        if modulo in MODULOS and grau in GRAUS:
            efetivas[modulo] = 'ver' if nivel == 'consulta' and grau == 'editar' else grau
    return efetivas


def exigencia_rota(caminho, metodo):
    """Áreas que uma rota HTTP exige: (áreas alternativas, exige edição) ou None se for livre.
    Na leitura basta uma das áreas; telas de uma área consultam dados de outras (a busca de
    cliente em Processos, por exemplo), por isso a leitura aceita as áreas relacionadas."""
    escrita = metodo not in ('GET', 'HEAD', 'OPTIONS')
    todas_leitura = ('casos', 'atividades', 'publicacoes_oab', 'contatos', 'financeiro', 'pagamentos')

    def rota(*areas, leitura=None):
        return ((leitura or areas) if not escrita else areas), escrita

    if caminho == '/clientes' or caminho.startswith('/clientes/'):
        return rota('contatos', leitura=todas_leitura)
    if caminho.startswith('/dossies/'):
        return rota('atividades', 'casos')  # verificar um dossiê de prazo: quem lida com atividades ou processos
    if caminho == '/documentos' or caminho.startswith('/documentos/'):
        return rota('contatos', 'casos')  # peças nascem de publicações e processos; leitura usa as mesmas áreas
    if caminho == '/horas/faturar':
        return rota('financeiro')  # cria um lançamento de honorário
    if caminho == '/horas' or caminho.startswith('/horas/'):
        return rota('atividades', leitura=('atividades', 'casos', 'financeiro'))
    if caminho == '/atividades' or caminho.endswith('/evento-calendar') or '/atividades' in caminho \
            or '/tipos-prazo' in caminho or '/regras-prazo' in caminho:
        return rota('atividades', leitura=('atividades', 'casos'))
    if caminho == '/casos' or caminho.startswith('/casos/'):
        return rota('casos', leitura=todas_leitura)
    if caminho == '/lancamentos' or caminho.startswith('/lancamentos/'):
        return rota('financeiro', leitura=('financeiro', 'pagamentos'))
    if caminho == '/contratos-honorarios' or caminho.startswith('/contratos-honorarios/'):
        return rota('financeiro', leitura=('financeiro', 'pagamentos', 'contatos', 'casos'))
    if caminho == '/pagamentos' or caminho.startswith('/pagamentos/'):
        return rota('pagamentos', leitura=('pagamentos', 'financeiro'))
    if caminho in ('/pendentes', '/automacoes') or caminho.startswith(('/pendentes/', '/publicacoes-oab')):
        return rota('publicacoes_oab')
    if caminho == '/mcp':
        return ('pesquisa', 'casos', 'publicacoes_oab'), False
    if caminho.startswith('/certidoes/'):
        return rota('pesquisa')
    from modulos.registro import modulos as registro_modulos
    area_modulo = registro_modulos.area_da_rota(caminho)  # rotas dos módulos vêm dos manifestos
    if area_modulo:
        return rota(area_modulo)
    if caminho.startswith('/integracoes') and caminho != '/integracoes/status' \
            and not caminho.startswith('/integracoes/calendar'):
        return rota('integracoes')
    return None


def liberar_rota(perfil, caminho, metodo):
    """None se liberada; senão a mensagem de recusa."""
    exigencia = exigencia_rota(caminho, metodo)
    if exigencia is None:
        return None
    areas, edicao = exigencia
    efetivas = permissoes_efetivas(perfil)
    exigido = GRAUS['editar' if edicao else 'ver']
    if any(GRAUS[efetivas[a]] >= exigido for a in areas):
        return None
    if edicao and any(GRAUS[efetivas[a]] >= GRAUS['ver'] for a in areas):
        return 'Seu perfil permite somente consulta nesta área.'
    return 'Seu perfil não tem acesso a esta área. Peça ao administrador.'
CATEGORIAS_LIMPEZA = {
    'publicacoes': ('publicacoes_capturadas', 'publicacao_revisoes', 'origem_djen_migracao_pendencias'),
    'monitoramento_tecnico': ('monitoramento_entregas', 'monitoramento_coletas', 'automacao_execucoes', 'automacao_leases'),
    'notificacoes': ('notificacoes', 'notificacao_eventos'),
}


# Publicações capturadas antes do campo `texto_html` não têm a chave em `dados`. A recaptura consulta o DJEN por
# processo e grava só esse campo (json_set): status, vínculo com o caso, triagem e o texto não mudam.
_PENDENTES_FORMATACAO = ("FROM publicacoes_capturadas WHERE json_type(dados, '$.texto_html') IS NULL "
                         "AND coalesce(numero_processo, '') <> ''")


async def _recapturar_formatacao(caminho, s, limite_processos: int = 10) -> dict:
    """Um lote: até `limite_processos` processos com publicações sem `texto_html`. Devolve os totais do lote e
    quantas publicações ainda faltam. Falha do DJEN deixa as publicações do processo como estão (nova tentativa depois)."""
    from db import _abrir
    atualizadas = sem_formatacao = nao_encontradas = falhas = 0
    with _abrir(caminho) as c:
        processos = [r[0] for r in c.execute(
            f'SELECT DISTINCT numero_processo {_PENDENTES_FORMATACAO} ORDER BY numero_processo LIMIT ?', (limite_processos,))]
    for numero in processos:
        numero_cnj, erro_cnj = s.cnj.validar_cnj(numero)
        with _abrir(caminho) as c:
            hashes = {r[0] for r in c.execute(
                f'SELECT hash {_PENDENTES_FORMATACAO} AND numero_processo = ?', (numero,))}
        achados, falhou = {}, False
        if not erro_cnj:   # número que o DJEN não aceita: sem como recapturar, fica como "não encontrada" e não volta
            for pagina in range(1, 11):
                resposta = await s._djen_get_com_retry(
                    s.DJEN_BASE_URL, params={'numeroProcesso': numero_cnj, 'pagina': pagina, 'itensPorPagina': 100})
                dados, erro = (None, resposta) if isinstance(resposta, dict) else s._json_da_resposta(resposta)
                if erro or not isinstance(dados, dict) or not isinstance(dados.get('items'), list):
                    falhou = True
                    break
                for item in dados['items']:
                    if isinstance(item, dict) and item.get('hash') in hashes:
                        achados[item['hash']] = s._html_sanitizado(item.get('texto'))
                if len(dados['items']) < 100 or hashes <= set(achados):
                    break
        if falhou:
            falhas += len(hashes)
            continue
        with _abrir(caminho) as c, c:
            for h in hashes:
                html = achados.get(h)
                c.execute("UPDATE publicacoes_capturadas SET dados = json_set(dados, '$.texto_html', ?) WHERE hash = ?", (html, h))
                if h not in achados:
                    nao_encontradas += 1
                elif html:
                    atualizadas += 1
                else:
                    sem_formatacao += 1
    with _abrir(caminho) as c:
        restantes = c.execute(f'SELECT count(*) {_PENDENTES_FORMATACAO}').fetchone()[0]
    return {'atualizadas': atualizadas, 'sem_formatacao': sem_formatacao, 'nao_encontradas': nao_encontradas,
            'falhas': falhas, 'restantes': restantes}


def agora():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def completar(nome, dados):
    r = dict(dados)
    defaults = dict.fromkeys(CAMPOS)
    defaults.update(usuario_id=uuid.uuid4().hex, nome_completo=nome,
                    email=nome if re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', nome) else None,
                    nivel_acesso='operador', status='revogado' if r.get('revogado') else 'ativo')
    for k, v in defaults.items():
        r.setdefault(k, v)
    if r.get('revogado'):
        r['status'] = 'revogado'
    r['revogado'] = r['status'] == 'revogado'
    return r


def gravar(c, nome, dados):
    r = completar(nome, dados)
    colunas = ', '.join(('nome', 'dados') + CAMPOS)
    valores = [nome, json.dumps(r, ensure_ascii=False)] + [r[k] for k in CAMPOS]
    atualizacoes = ', '.join(f'{k}=excluded.{k}' for k in ('dados',) + CAMPOS)
    c.execute(f'INSERT INTO usuarios ({colunas}) VALUES ({", ".join("?" for _ in valores)}) '
              f'ON CONFLICT(nome) DO UPDATE SET {atualizacoes}', valores)
    return r


def migrar(c):
    existentes = {r[1] for r in c.execute('PRAGMA table_info(usuarios)')}
    with c:
        for campo in CAMPOS:
            if campo not in existentes:
                c.execute(f'ALTER TABLE usuarios ADD COLUMN {campo} TEXT')
        c.execute('CREATE UNIQUE INDEX IF NOT EXISTS usuarios_id_unico ON usuarios(usuario_id)')
        c.execute('''CREATE TABLE IF NOT EXISTS credencial_administrativa (
            id INTEGER PRIMARY KEY CHECK (id = 1), hash_token TEXT NOT NULL,
            atualizado_em TEXT NOT NULL)''')
        c.execute('''CREATE TABLE IF NOT EXISTS usuarios_auditoria (
            id INTEGER PRIMARY KEY AUTOINCREMENT, ocorrido_em TEXT NOT NULL,
            ator TEXT NOT NULL, usuario TEXT NOT NULL, acao TEXT NOT NULL,
            campos TEXT NOT NULL)''')
        c.execute('''CREATE TABLE IF NOT EXISTS usuarios_acessos (
            id INTEGER PRIMARY KEY AUTOINCREMENT, ocorrido_em TEXT NOT NULL,
            usuario TEXT NOT NULL)''')
        for nome, dados in c.execute('SELECT nome, dados FROM usuarios WHERE usuario_id IS NULL').fetchall():
            gravar(c, nome, json.loads(dados))


def publico(nome, dados):
    return {'login': nome, **{k: dados.get(k) for k in CAMPOS},
            'permissoes': dados.get('permissoes') or {}, 'permissoes_efetivas': permissoes_efetivas(dados)}


def configurar_token_admin(registro, token, *, somente_se_ausente=False):
    """Persiste apenas SHA-256 de um token de alta entropia; nunca o valor original."""
    from db import _abrir
    from _util import _hash_token
    if not isinstance(token, str) or not token:
        raise ValueError('Token administrativo vazio.')
    with registro._trava, _abrir(registro.caminho) as c, c:
        if somente_se_ausente:
            c.execute('INSERT OR IGNORE INTO credencial_administrativa VALUES (1, ?, ?)', (_hash_token(token), agora()))
        else:
            c.execute('INSERT INTO credencial_administrativa VALUES (1, ?, ?) '
                      'ON CONFLICT(id) DO UPDATE SET hash_token=excluded.hash_token, atualizado_em=excluded.atualizado_em',
                      (_hash_token(token), agora()))


def token_admin_configurado(registro):
    from db import _abrir
    with _abrir(registro.caminho) as c:
        return c.execute('SELECT 1 FROM credencial_administrativa WHERE id=1').fetchone() is not None


def validar_token_admin(registro, token):
    from db import _abrir
    from _util import _hash_token
    if not isinstance(token, str) or not token:
        return False
    with _abrir(registro.caminho) as c:
        row = c.execute('SELECT hash_token FROM credencial_administrativa WHERE id=1').fetchone()
    return bool(row and hmac.compare_digest(_hash_token(token), row[0]))


def gerar_token_admin(registro):
    token = secrets.token_urlsafe(32)
    configurar_token_admin(registro, token)
    return token


def validar(dados):
    if not isinstance(dados, dict) or set(dados) - EDITAVEIS - {'login'}:
        raise ValueError('Campos de usuário inválidos.')
    for k in ('login', 'nome_completo', 'email', 'nivel_acesso', 'status'):
        if k in dados and not isinstance(dados[k], str):
            raise ValueError(f'Informe {k} como texto.')
    if 'nome_completo' in dados and (not dados['nome_completo'].strip() or len(dados['nome_completo']) > 200):
        raise ValueError('Nome completo deve ter entre 1 e 200 caracteres.')
    if 'email' in dados and (len(dados['email']) > 254 or (dados['email'] and not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', dados['email']))):
        raise ValueError('E-mail inválido.')
    if 'nivel_acesso' in dados and dados['nivel_acesso'] not in NIVEIS:
        raise ValueError('Nível de acesso inválido.')
    if 'status' in dados and dados['status'] not in STATUS:
        raise ValueError('Status inválido.')
    if 'permissoes' in dados:
        permissoes = dados['permissoes']
        if not isinstance(permissoes, dict) or any(m not in MODULOS or g not in GRAUS for m, g in permissoes.items()):
            raise ValueError('Permissões inválidas.')
    return {k: v.strip() if isinstance(v, str) else v for k, v in dados.items()}


def alterar(registro, dados, ator, login=None):
    from db import _abrir
    from _util import _hash_token
    dados = validar(dados)
    novo = login is None
    login = dados.get('login', '').lower() if novo else login
    if not re.fullmatch(r'[a-z0-9._+@-]{2,254}', login):
        raise ValueError('Login inválido: use de 2 a 254 letras minúsculas, números ou . _ + @ - .')
    if not novo and 'login' in dados:
        raise ValueError('O login não pode ser alterado.')
    with registro._trava, _abrir(registro.caminho) as c, c:
        c.execute('BEGIN IMMEDIATE')
        row = c.execute('SELECT dados FROM usuarios WHERE nome=?', (login,)).fetchone()
        if novo and row:
            raise ValueError('Esse login já está cadastrado.')
        if not novo and not row:
            raise LookupError('Usuário não encontrado.')
        token = secrets.token_urlsafe(32) if novo else None
        anterior = json.loads(row[0]) if row else {}
        r = completar(login, anterior)
        if novo:
            if not dados.get('nome_completo') or not dados.get('email'):
                raise ValueError('Informe nome completo e e-mail.')
            r.update(hash=_hash_token(token), criado_em=agora(), criado_por=ator, origem='admin')
        r.update({k: v or None for k, v in dados.items() if k in EDITAVEIS})
        if 'nivel_acesso' in dados and r['nivel_acesso'] != 'administrador':
            r['administrador_integracoes'] = False
        if r['email']:
            duplicado = c.execute('SELECT 1 FROM usuarios WHERE lower(email)=lower(?) AND nome<>?', (r['email'], login)).fetchone()
            if duplicado:
                raise ValueError('E-mail já utilizado por outro usuário.')
        if anterior.get('email') != r['email']:
            r['email_verificado_em'] = None
        if ator == 'usuario:' + login and (r['status'] != 'ativo' or r['nivel_acesso'] != 'administrador'):
            raise ValueError('Você não pode remover o próprio acesso administrativo.')
        if anterior.get('nivel_acesso') == 'administrador' and anterior.get('status') == 'ativo' and (r['status'] != 'ativo' or r['nivel_acesso'] != 'administrador'):
            if c.execute("SELECT count(*) FROM usuarios WHERE nivel_acesso='administrador' AND status='ativo'").fetchone()[0] <= 1:
                raise ValueError('Mantenha pelo menos um administrador ativo.')
        if anterior.get('status') == 'revogado' and r['status'] != 'revogado':
            raise ValueError('Acesso revogado não pode ser reativado. Crie uma nova conta.')
        r['revogado'] = r['status'] == 'revogado'
        if r['revogado'] and anterior.get('status') != 'revogado':
            r.update(revogado_em=agora(), revogado_por=ator)
        r['atualizado_em'] = agora()
        r = gravar(c, login, r)
        campos = sorted(k for k in EDITAVEIS if anterior.get(k) != r.get(k))
        c.execute('INSERT INTO usuarios_auditoria (ocorrido_em, ator, usuario, acao, campos) VALUES (?, ?, ?, ?, ?)',
                  (agora(), ator, login, 'criar' if novo else 'atualizar', json.dumps(campos)))
    return {'usuario': publico(login, r), **({'token': token} if token else {})}


FOTO_MAX_CHARS = 150_000  # ~110 KB de imagem; o navegador reduz a foto antes de enviar
_FOTO_RE = re.compile(r'data:image/(?:jpeg|png|webp);base64,[A-Za-z0-9+/]+={0,2}')


def atualizar_perfil(registro, login, dados):
    """Autoatendimento: a própria pessoa muda nome de exibição, e-mail e foto. Nível, status e permissões
    não passam por aqui. `foto` aceita uma imagem pequena em data URL, ou '' para remover."""
    from db import _abrir
    if not isinstance(dados, dict) or set(dados) - {'nome_completo', 'email', 'foto', 'avisos_publicacao'}:
        raise ValueError('Campos de perfil inválidos.')
    if 'avisos_publicacao' in dados and dados['avisos_publicacao'] not in ('imediato', 'resumo', 'ambos'):
        raise ValueError('Escolha como receber os e-mails de publicações: imediato, resumo ou ambos.')
    comuns = {k: dados[k] for k in ('nome_completo', 'email') if k in dados}
    comuns = {k: v for k, v in validar(comuns).items()} if comuns else {}
    if 'email' in comuns and not comuns['email']:
        raise ValueError('Informe um e-mail.')
    if 'foto' in dados:
        foto = dados['foto']
        if not isinstance(foto, str) or (foto and (len(foto) > FOTO_MAX_CHARS or not _FOTO_RE.fullmatch(foto))):
            raise ValueError('Foto inválida. Use uma imagem JPEG, PNG ou WebP pequena.')
    with registro._trava, _abrir(registro.caminho) as c, c:
        c.execute('BEGIN IMMEDIATE')
        row = c.execute('SELECT dados FROM usuarios WHERE nome=?', (login,)).fetchone()
        if not row:
            raise LookupError('Usuário não encontrado.')
        anterior = json.loads(row[0])
        r = completar(login, anterior)
        r.update(comuns)
        if 'foto' in dados:
            r['foto'] = dados['foto'] or None
        if 'avisos_publicacao' in dados:
            r['avisos_publicacao'] = dados['avisos_publicacao']
        if r.get('email'):
            if c.execute('SELECT 1 FROM usuarios WHERE lower(email)=lower(?) AND nome<>?', (r['email'], login)).fetchone():
                raise ValueError('E-mail já utilizado por outro usuário.')
        if anterior.get('email') != r.get('email'):
            r['email_verificado_em'] = None
        r['atualizado_em'] = agora()
        r = gravar(c, login, r)
        campos = sorted([k for k in ('nome_completo', 'email') if anterior.get(k) != r.get(k)]
                        + (['foto'] if anterior.get('foto') != r.get('foto') else [])
                        + (['avisos_publicacao'] if anterior.get('avisos_publicacao') != r.get('avisos_publicacao') else []))
        if campos:
            c.execute('INSERT INTO usuarios_auditoria (ocorrido_em, ator, usuario, acao, campos) VALUES (?, ?, ?, ?, ?)',
                      (agora(), 'usuario:' + login, login, 'perfil', json.dumps(campos)))
    return r


def _tem_tabela(c, nome):
    return c.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (nome,)).fetchone() is not None


def _contar(c, tabela, coluna, login):
    """Quantas linhas de `tabela` têm `login` em `coluna` (0 se a tabela ainda não existe)."""
    if not _tem_tabela(c, tabela):
        return 0
    return c.execute(f'SELECT count(*) FROM {tabela} WHERE {coluna} = ?', (login,)).fetchone()[0]


def _monitoramentos_de(c, login):
    """Ids dos monitoramentos de publicações cujo dono é `login` (o dono fica dentro de um JSON)."""
    ids = []
    for mid, dados in c.execute('SELECT id, dados FROM monitoramentos').fetchall():
        try:
            if json.loads(dados).get('usuario') == login:
                ids.append(mid)
        except (ValueError, AttributeError):
            continue
    return ids


def _vinculos(c, login):
    """O que depende de um usuário. Os quatro primeiros ficam "sem responsável" quando ele é apagado; os
    demais são pessoais e somem junto; `horas` é histórico de trabalho e fica; `agenda` impede a exclusão."""
    return {
        'processos': _contar(c, 'casos', 'responsavel', login),
        'atividades': _contar(c, 'caso_atividades', 'responsavel', login),
        'lancamentos': _contar(c, 'lancamentos_financeiros', 'responsavel', login),
        'monitoramentos': len(_monitoramentos_de(c, login)),
        'notificacoes': _contar(c, 'notificacao_eventos', 'usuario', login),
        'horas': _contar(c, 'horas_lancamentos', 'usuario', login),
        'agenda': c.execute("SELECT count(*) FROM atividade_agenda WHERE usuario = ? AND estado <> 'cancelado'", (login,)).fetchone()[0]
                  if _tem_tabela(c, 'atividade_agenda') else 0,
    }


def vinculos(registro, login):
    """Resumo do que está ligado a um usuário (para a confirmação de exclusão)."""
    from db import _abrir
    with _abrir(registro.caminho) as c:
        if not c.execute('SELECT 1 FROM usuarios WHERE nome = ?', (login,)).fetchone():
            raise LookupError('Usuário não encontrado.')
        return _vinculos(c, login)


def novo_token(registro, login, ator):
    """Gera um token novo para um usuário ativo. O anterior deixa de valer na hora. Só o hash é guardado;
    o token em claro é devolvido uma única vez, para quem chamou entregá-lo."""
    from db import _abrir
    from _util import _hash_token
    with registro._trava, _abrir(registro.caminho) as c, c:
        c.execute('BEGIN IMMEDIATE')
        row = c.execute('SELECT dados FROM usuarios WHERE nome=?', (login,)).fetchone()
        if not row:
            raise LookupError('Usuário não encontrado.')
        r = completar(login, json.loads(row[0]))
        if r['status'] != 'ativo':
            raise ValueError('Só é possível gerar um novo token para usuários ativos. Ative o usuário antes (usuários revogados não voltam).')
        token = secrets.token_urlsafe(32)
        r.update(hash=_hash_token(token), atualizado_em=agora())
        r = gravar(c, login, r)
        c.execute('INSERT INTO usuarios_auditoria (ocorrido_em, ator, usuario, acao, campos) VALUES (?, ?, ?, ?, ?)',
                  (agora(), ator, login, 'novo_token', json.dumps([])))
    return token, publico(login, r)


def apagar(registro, login, ator):
    """Apaga o usuário. O que era dele e tem "responsável" fica sem responsável (processos, atividades e
    lançamentos financeiros); o que é pessoal some junto (monitoramentos, notificações, preferências, valor
    por hora, cronômetro e conexão com a Google Agenda). Horas já lançadas, ciências e o histórico de
    auditoria ficam. Devolve o resumo do que foi desatribuído e removido."""
    from db import _abrir
    with registro._trava, _abrir(registro.caminho) as c, c:
        c.execute('BEGIN IMMEDIATE')
        row = c.execute('SELECT dados FROM usuarios WHERE nome=?', (login,)).fetchone()
        if not row:
            raise LookupError('Usuário não encontrado.')
        anterior = json.loads(row[0])
        if ator == 'usuario:' + login:
            raise ValueError('Você não pode apagar o próprio acesso.')
        if anterior.get('nivel_acesso') == 'administrador' and anterior.get('status') == 'ativo' \
                and c.execute("SELECT count(*) FROM usuarios WHERE nivel_acesso='administrador' AND status='ativo' AND nome<>?", (login,)).fetchone()[0] < 1:
            raise ValueError('Mantenha pelo menos um administrador ativo.')
        resumo = _vinculos(c, login)
        if resumo['agenda']:
            raise ValueError(f"Esta pessoa tem {resumo['agenda']} atividade(s) sincronizada(s) com a Google Agenda. "
                             "Peça para ela cancelar esses vínculos antes de apagar o usuário.")
        monitoramentos = _monitoramentos_de(c, login)
        # Fica sem responsável (a coluna dos lançamentos financeiros não aceita nulo: vazio = sem responsável).
        c.execute('UPDATE casos SET responsavel = NULL WHERE responsavel = ?', (login,))
        c.execute('UPDATE caso_atividades SET responsavel = NULL WHERE responsavel = ?', (login,))
        c.execute("UPDATE lancamentos_financeiros SET responsavel = '' WHERE responsavel = ?", (login,))
        # Pessoal: some junto.
        for mid in monitoramentos:
            c.execute('DELETE FROM monitoramentos WHERE id = ?', (mid,))
        c.execute('DELETE FROM notificacoes WHERE evento_id IN (SELECT id FROM notificacao_eventos WHERE usuario = ?)', (login,))
        c.execute('DELETE FROM notificacao_eventos WHERE usuario = ?', (login,))
        for tabela, coluna in (('preferencias_usuario', 'usuario'), ('horas_tarifas', 'usuario'), ('horas_cronometro', 'usuario'),
                               ('integracoes_google', 'dono')):
            if _tem_tabela(c, tabela):
                c.execute(f'DELETE FROM {tabela} WHERE {coluna} = ?', (login,))
        c.execute('DELETE FROM usuarios WHERE nome = ?', (login,))
        c.execute('INSERT INTO usuarios_auditoria (ocorrido_em, ator, usuario, acao, campos) VALUES (?, ?, ?, ?, ?)',
                  (agora(), ator, login, 'apagar', json.dumps(resumo)))
    if monitoramentos:   # dados de execução dos monitoramentos removidos (mesmo banco, outra transação)
        import monitoramento_runtime
        repo = monitoramento_runtime.Repositorio(registro.caminho)
        for mid in monitoramentos:
            repo.remover(mid)
    return resumo


async def _enviar_token_por_email(s, perfil, token):
    """Envia o novo token para o e-mail do usuário. Devolve {enviado, destino, motivo}; nunca levanta erro
    (o token já foi gerado e será mostrado a quem chamou). O token não vai para o log."""
    valido = lambda t: bool(re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', t))
    email = (perfil.get('email') or '').strip()
    if not valido(email):
        # Muitos usuários entram com o e-mail como login, sem preencher o campo e-mail.
        email = (perfil.get('login') or '').strip()
    if not valido(email):
        return {'enviado': False, 'destino': None, 'motivo': 'O usuário não tem um e-mail válido cadastrado (nem o login é um e-mail).'}
    cfg = s._smtp_do_ambiente()
    if cfg is None:
        return {'enviado': False, 'destino': email, 'motivo': 'O envio de e-mail não está configurado no servidor (Brevo ou SMTP).'}
    base = (os.environ.get('CNJ_MCP_URL_PUBLICA') or '').rstrip('/')
    corpo = (f"Olá, {perfil.get('nome_completo') or perfil.get('login')}.\n\n"
             "Um administrador gerou um novo token de acesso ao AstraJus para você:\n\n"
             f"{token}\n\n"
             "O token anterior deixou de funcionar. Cole este token na tela de Acesso"
             + (f" ({base}/radix/#/acesso)" if base else "") + " e guarde-o em um local seguro: ele funciona como uma senha.\n")
    acesso = f'{base}/radix/#/acesso' if base else ''
    html = emails_html.montar(
        'Seu novo token de acesso',
        [f"Olá, {perfil.get('nome_completo') or perfil.get('login')}.",
         'Um administrador gerou um novo token de acesso ao AstraJus para você. O token anterior deixou de funcionar.'],
        codigo=token, botao=('Abrir a tela de Acesso', acesso),
        notas=['Cole este token na tela de Acesso e guarde-o em um local seguro: ele funciona como uma senha.'],
        preheader='Um administrador gerou um novo token de acesso para você.',
        rodape='AstraJus · Mensagem automática, não é preciso responder.')
    try:
        await asyncio.to_thread(s._enviar_email_simples, cfg, email, 'Seu novo token de acesso ao AstraJus', corpo, html=html)
    except Exception as e:
        s.log.error('Falha ao enviar o novo token por e-mail para o usuário %s: %s: %s', perfil.get('login'), type(e).__name__, e)
        detalhe = f' ({type(e).__name__}: {str(e)[:120]})' if str(e) else f' ({type(e).__name__})'
        return {'enviado': False, 'destino': email, 'motivo': 'O servidor de e-mail recusou ou não respondeu' + detalhe + '. Entregue o token por outro canal seguro.'}
    return {'enviado': True, 'destino': email, 'motivo': None}


def registrar_acesso(registro, login):
    from db import _abrir
    with registro._trava, _abrir(registro.caminho) as c, c:
        data = agora()
        # No máximo uma escrita por minuto, mesmo com polling da interface.
        cursor = c.execute("""UPDATE usuarios SET ultimo_acesso_em=?,
            dados=json_set(dados, '$.ultimo_acesso_em', ?)
            WHERE nome=? AND (ultimo_acesso_em IS NULL OR substr(ultimo_acesso_em,1,16)<>substr(?,1,16))""",
                  (data, data, login, data))
        if cursor.rowcount:
            c.execute('INSERT INTO usuarios_acessos (ocorrido_em, usuario) VALUES (?, ?)', (data, login))
            # Limita a retenção sem guardar IP, credenciais ou o conteúdo consultado.
            c.execute("DELETE FROM usuarios_acessos WHERE ocorrido_em < strftime('%Y-%m-%dT%H:%M:%S', 'now', '-180 days')")


async def tratar(app, scope, receive, send, s):
    from db import _abrir
    enviar_original = send
    async def sem_cache(evento):
        if evento['type'] == 'http.response.start':
            evento = {**evento, 'headers': list(evento.get('headers', [])) + [(b'cache-control', b'no-store')]}
        await enviar_original(evento)
    send = sem_cache
    auth = dict(scope.get('headers', [])).get(b'authorization', b'').decode('latin-1')
    token = auth[7:] if auth.startswith('Bearer ') else ''
    chave = 'usuarios-admin:' + s._ip_cliente(scope)
    if app.falhas and app.falhas.ocupado(chave)[0]:
        await s._json(send, 429, {'mensagem': 'Muitas tentativas. Aguarde.'})
        return
    bootstrap = validar_token_admin(app.registro, token)
    login = app.registro.identificar(token) if token and not bootstrap else None
    if not login and not bootstrap and token and app.oauth:
        login = app.oauth.identificar(token)
    perfil = app.registro.carregar().get(login, {}) if login else {}
    if not bootstrap and not (perfil.get('nivel_acesso') == 'administrador' and perfil.get('status') == 'ativo'):
        if app.falhas:
            app.falhas.verificar(chave)
        await s._json(send, 403, {'mensagem': 'Acesso restrito a administradores.'})
        return
    ator = 'bootstrap' if bootstrap else 'usuario:' + login
    if login:
        registrar_acesso(app.registro, login)
    path, method = scope['path'], scope['method']
    try:
        if path == '/admin/usuarios/api' and method == 'GET':
            await s._json(send, 200, {'usuarios': [publico(n, r) for n, r in sorted(app.registro.carregar().items())]})
        elif path == '/admin/usuarios/historico' and method == 'GET':
            with _abrir(app.registro.caminho) as c:
                rows = c.execute('SELECT ocorrido_em, ator, usuario, acao, campos FROM usuarios_auditoria ORDER BY id DESC LIMIT 100').fetchall()
            await s._json(send, 200, {'historico': [dict(zip(('ocorrido_em', 'ator', 'usuario', 'acao', 'campos'), r)) for r in rows]})
        elif path == '/admin/usuarios/acessos' and method == 'GET':
            with _abrir(app.registro.caminho) as c:
                rows = c.execute('SELECT ocorrido_em, usuario FROM usuarios_acessos ORDER BY id DESC LIMIT 100').fetchall()
            await s._json(send, 200, {'acessos': [dict(zip(('ocorrido_em', 'usuario'), r)) for r in rows]})
        elif path == '/admin/banco/api' and method == 'GET':
            with _abrir(app.registro.caminho) as c:
                tamanho = c.execute('PRAGMA page_count').fetchone()[0] * c.execute('PRAGMA page_size').fetchone()[0]
                tabelas = c.execute("SELECT count(*) FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchone()[0]
            await s._json(send, 200, {'tipo': 'SQLite', 'tamanho_bytes': tamanho, 'tabelas': tabelas})
        elif path == '/admin/banco/integridade' and method == 'POST':
            with _abrir(app.registro.caminho) as c:
                resultado = [r[0] for r in c.execute('PRAGMA quick_check')]
            await s._json(send, 200, {'integro': resultado == ['ok'], 'verificado_em': agora()})
        elif path == '/admin/banco/limpar' and method == 'POST':
            raw = await s._ler_corpo(receive)
            if raw is None:
                await s._json(send, 413, {'mensagem': 'Corpo da requisição grande demais.'})
                return
            dados = json.loads(raw) if raw else {}
            categorias = dados.get('categorias')
            if not isinstance(categorias, list) or not categorias or not set(categorias) <= set(CATEGORIAS_LIMPEZA):
                await s._json(send, 400, {'mensagem': 'Informe ao menos uma categoria válida: ' + ', '.join(CATEGORIAS_LIMPEZA)})
                return
            apagados = {}
            with _abrir(app.registro.caminho) as c, c:
                for categoria in categorias:
                    total = 0
                    for tabela in CATEGORIAS_LIMPEZA[categoria]:
                        total += c.execute(f'DELETE FROM {tabela}').rowcount
                    apagados[categoria] = total
                c.execute('INSERT INTO usuarios_auditoria (ocorrido_em, ator, usuario, acao, campos) VALUES (?, ?, ?, ?, ?)',
                          (agora(), ator, '(sistema)', 'limpar_banco', json.dumps(apagados, ensure_ascii=False)))
            await s._json(send, 200, {'apagados': apagados})
        elif path == '/admin/banco/recapturar-formatacao' and method == 'POST':
            resultado = await _recapturar_formatacao(app.registro.caminho, s)
            if resultado['atualizadas'] or resultado['sem_formatacao'] or resultado['nao_encontradas']:
                with _abrir(app.registro.caminho) as c, c:
                    c.execute('INSERT INTO usuarios_auditoria (ocorrido_em, ator, usuario, acao, campos) VALUES (?, ?, ?, ?, ?)',
                              (agora(), ator, '(sistema)', 'recapturar_formatacao', json.dumps(resultado, ensure_ascii=False)))
            await s._json(send, 200, resultado)
        elif path == '/admin/banco/baixa-geral' and method == 'POST':
            # Baixa geral: marca como cumpridos todos os prazos e tarefas em aberto do escritório. Não há desfazer.
            with _abrir(app.registro.caminho) as c, c:
                baixados = c.execute("UPDATE caso_atividades SET status = 'concluida' WHERE status IN ('pendente', 'em_andamento', 'aguardando')").rowcount
                c.execute('INSERT INTO usuarios_auditoria (ocorrido_em, ator, usuario, acao, campos) VALUES (?, ?, ?, ?, ?)',
                          (agora(), ator, '(sistema)', 'baixa_geral', json.dumps({'baixados': baixados})))
            await s._json(send, 200, {'baixados': baixados})
        elif path == '/admin/banco/backup' and method == 'POST':
            with tempfile.TemporaryDirectory() as tmp:
                destino = Path(tmp) / 'cnj-backup.db'
                with _abrir(app.registro.caminho) as origem, closing(sqlite3.connect(destino)) as copia:
                    origem.backup(copia)
                await s._responder(send, 200, destino.read_bytes(), tipo='application/octet-stream',
                    cabecalhos_extra=[(b'content-disposition', b'attachment; filename="cnj-backup.db"'), (b'cache-control', b'no-store')])
        elif path.startswith('/admin/automacoes/autocadastro/'):
            if app.gestao is None or getattr(app, 'publicacoes', None) is None:
                await s._json(send, 503, {'mensagem': 'Cadastro de processos indisponível.'})
                return
            acao = path[len('/admin/automacoes/autocadastro/'):]
            auto = autocadastro.Autocadastro(app.registro.caminho)
            if acao == 'estado' and method == 'GET':
                await s._json(send, 200, {'simulou_em': auto.simulou_em(), 'criados_hoje': auto.criados_hoje(datetime.now(timezone.utc))})
            elif acao == 'simular' and method == 'POST':
                limite = automacoes.Repositorio(app.registro.caminho).estado('autocadastro_rascunho')['parametros']['limite_dia']
                await s._json(send, 200, auto.simular(app.gestao, app.publicacoes, app.registro_monitoramentos, limite, datetime.now(timezone.utc)))
            else:
                await s._json(send, 405, {'mensagem': 'Método ou rota não permitido.'})
        elif path.startswith('/admin/automacoes/responsavel/'):
            if app.gestao is None:
                await s._json(send, 503, {'mensagem': 'Cadastro de processos indisponível.'})
                return
            acao = path[len('/admin/automacoes/responsavel/'):]
            regras = regras_responsavel.Regras(app.registro.caminho)
            ativos = set(app.registro.ativos())
            config = automacoes.Repositorio(app.registro.caminho)
            if acao == 'regras' and method in ('GET', 'PUT'):
                if method == 'PUT':
                    raw = await s._ler_corpo(receive)
                    if raw is None:
                        await s._json(send, 413, {'mensagem': 'Corpo da requisição grande demais.'})
                        return
                    pedido = json.loads(raw or b'{}')
                    if not isinstance(pedido, dict):
                        raise ValueError('Informe um objeto JSON.')
                    regras.salvar(pedido.get('regras'), ativos, ator, config.ativa('responsavel_regras'))
                lista = regras.listar()
                await s._json(send, 200, {
                    'regras': [{**r, 'invalida': bool(r['responsavel']) and r['responsavel'] not in ativos} for r in lista],
                    'ativa': config.ativa('responsavel_regras'), 'sem_responsavel': len(regras_responsavel.sem_responsavel(app.gestao))})
            elif acao == 'simular' and method == 'POST':
                itens = regras_responsavel.simular(app.gestao, app.registro_monitoramentos, regras.listar(), ativos)
                await s._json(send, 200, {'itens': itens[:200], 'total': len(itens)})
            elif acao == 'aplicar' and method == 'POST':
                await s._json(send, 200, regras_responsavel.aplicar(app.gestao, app.registro_monitoramentos, regras.listar(), ativos, ator))
            else:
                await s._json(send, 405, {'mensagem': 'Método ou rota não permitido.'})
        elif path.startswith('/admin/nomes/'):
            acao = path[len('/admin/nomes/'):]
            repo = nomes.Nomes(app.registro.caminho)
            pedido = {}
            if method in ('PUT', 'POST'):
                raw = await s._ler_corpo(receive)
                if raw is None:
                    await s._json(send, 413, {'mensagem': 'Corpo da requisição grande demais.'})
                    return
                pedido = json.loads(raw or b'{}')
                if not isinstance(pedido, dict):
                    raise ValueError('Informe um objeto JSON.')
            def auditar(acao_log, campos):
                with _abrir(app.registro.caminho) as c, c:
                    c.execute('INSERT INTO usuarios_auditoria (ocorrido_em, ator, usuario, acao, campos) VALUES (?, ?, ?, ?, ?)',
                              (agora(), ator, '(sistema)', acao_log, json.dumps(campos, ensure_ascii=False)))
            if acao == 'verificar' and method == 'GET':
                await s._json(send, 200, {**repo.verificar(), 'aplicados': repo.aplicados()})
            elif acao == 'aplicar' and method == 'POST':
                resultado = repo.aplicar(ator, pedido.get('itens'), bool(pedido.get('todos')))
                if resultado['aplicados']:
                    auditar('normalizar_nomes', resultado)
                await s._json(send, 200, resultado)
            elif acao == 'desfazer' and method == 'POST':
                ids = pedido.get('ids')
                if not isinstance(ids, list):
                    raise ValueError('Informe a lista de alterações a desfazer.')
                resultado = repo.desfazer(ids, ator)
                if resultado['desfeitos']:
                    auditar('desfazer_normalizar_nomes', resultado)
                await s._json(send, 200, resultado)
            elif acao == 'excecoes' and method in ('GET', 'PUT'):
                if method == 'PUT':
                    repo.salvar_excecoes(pedido.get('excecoes'))
                await s._json(send, 200, {'excecoes': repo.excecoes()})
            else:
                await s._json(send, 405, {'mensagem': 'Método ou rota não permitido.'})
        elif path == '/admin/automacoes/api' and method == 'GET':
            repo_auto = automacoes.Repositorio(app.registro.caminho)
            execucoes = monitoramento_runtime.Repositorio(app.registro.caminho).historico
            await s._json(send, 200, {'rotinas': repo_auto.listar(lambda chave: execucoes(chave, 1)),
                                      'historico': repo_auto.historico()})
        elif path.startswith('/admin/automacoes/api/') and method == 'PUT':
            chave = unquote(path[len('/admin/automacoes/api/'):])
            raw = await s._ler_corpo(receive)
            if raw is None:
                await s._json(send, 413, {'mensagem': 'Corpo da requisição grande demais.'})
                return
            pedido = json.loads(raw or b'{}')
            if not isinstance(pedido, dict):
                raise ValueError('Informe um objeto JSON.')
            repo_auto = automacoes.Repositorio(app.registro.caminho)
            if chave == 'autocadastro_rascunho' and pedido.get('ativo') is True and not repo_auto.ativa(chave) \
                    and not autocadastro.Autocadastro(app.registro.caminho).simulou_em():
                raise ValueError('Antes de ligar, rode a simulação para ver quais rascunhos seriam criados.')
            estado = repo_auto.definir(chave, ator, ativo=pedido.get('ativo'), parametros=pedido.get('parametros'))
            await s._json(send, 200, {'chave': chave, **estado})
        elif path == '/admin/escritorio/api' and method == 'GET':
            await s._json(send, 200, {'escritorio': escritorio.obter(app.registro.caminho)})
        elif path == '/admin/escritorio/api' and method == 'PUT':
            raw = await s._ler_corpo(receive)
            if raw is None:
                await s._json(send, 413, {'mensagem': 'Corpo da requisição grande demais.'})
                return
            perfil_novo = escritorio.salvar(app.registro.caminho, json.loads(raw), ator, set(app.registro.ativos()))
            await s._json(send, 200, {'escritorio': perfil_novo})
        elif path == '/admin/escritorio/logo' and method == 'GET':
            logo = escritorio.obter_logo(app.registro.caminho)
            if logo is None:
                await s._json(send, 404, {'mensagem': 'O escritório ainda não tem logo.'})
                return
            await s._responder(send, 200, logo[1], tipo=logo[0],
                               cabecalhos_extra=[(b'x-content-type-options', b'nosniff')])
        elif path == '/admin/escritorio/logo' and method == 'PUT':
            # O corpo é a imagem crua (PNG ou JPG); o tipo vem do conteúdo, não do cabeçalho.
            imagem = await s._ler_corpo(receive, limite=escritorio.LOGO_MAX_BYTES + 1)
            if imagem is None:
                await s._json(send, 413, {'mensagem': 'A logo passa de 1 MB. Escolha uma imagem menor.'})
                return
            await s._json(send, 200, {'escritorio': escritorio.salvar_logo(app.registro.caminho, imagem, ator)})
        elif path == '/admin/escritorio/logo' and method == 'DELETE':
            await s._json(send, 200, {'escritorio': escritorio.remover_logo(app.registro.caminho, ator)})
        elif path.startswith('/admin/usuarios/api/') and path.endswith('/vinculos') and method == 'GET':
            alvo = unquote(path[len('/admin/usuarios/api/'):-len('/vinculos')])
            await s._json(send, 200, {'usuario': alvo, 'vinculos': vinculos(app.registro, alvo)})
        elif path.startswith('/admin/usuarios/api/') and path.endswith('/token') and method == 'POST':
            alvo = unquote(path[len('/admin/usuarios/api/'):-len('/token')])
            raw = await s._ler_corpo(receive)
            if raw is None:
                await s._json(send, 413, {'mensagem': 'Corpo da requisição grande demais.'})
                return
            pedido = json.loads(raw or b'{}')
            if not isinstance(pedido, dict):
                raise ValueError('Informe um objeto JSON.')
            token_novo, perfil = novo_token(app.registro, alvo, ator)
            resposta = {'token': token_novo, 'usuario': perfil, 'encerra_sessao_atual': ator == 'usuario:' + alvo, 'email': None}
            if pedido.get('enviar_email') is True:
                resposta['email'] = await _enviar_token_por_email(s, perfil, token_novo)
            await s._json(send, 200, resposta)
        elif path.startswith('/admin/usuarios/api/') and method == 'DELETE':
            alvo = unquote(path[len('/admin/usuarios/api/'):])
            await s._json(send, 200, {'apagado': True, 'usuario': alvo, 'resumo': apagar(app.registro, alvo, ator)})
        elif (path == '/admin/usuarios/api' and method == 'POST') or (path.startswith('/admin/usuarios/api/') and method == 'PATCH'):
            raw = await s._ler_corpo(receive)
            if raw is None:
                await s._json(send, 413, {'mensagem': 'Corpo da requisição grande demais.'})
                return
            dados = json.loads(raw)
            alvo = unquote(path[len('/admin/usuarios/api/'):]) if method == 'PATCH' else None
            resultado = alterar(app.registro, dados, ator, alvo)
            await s._json(send, 201 if method == 'POST' else 200, resultado)
        else:
            await s._json(send, 405, {'mensagem': 'Método ou rota não permitido.'})
    except LookupError as e:
        await s._json(send, 404, {'mensagem': str(e)})
    except (ValueError, UnicodeDecodeError) as e:
        await s._json(send, 400, {'mensagem': str(e) if not isinstance(e, json.JSONDecodeError) else 'JSON inválido.'})


FERRAMENTAS_CONSULTA = frozenset({'status_apis', 'consultar_processo_datajud',
    'consultar_publicacoes_djen', 'consultar_processo_unificado', 'buscar_feriados_forenses',
    'baixar_certidao_djen', 'listar_monitoramentos'})


def ferramentas_consulta():
    """Ferramentas liberadas a quem só consulta: as do núcleo mais as que os módulos declaram."""
    from modulos.registro import modulos as registro_modulos
    return FERRAMENTAS_CONSULTA | registro_modulos.ferramentas_consulta()


def mcp_consulta_permitido(payload):
    if isinstance(payload, list):
        return all(mcp_consulta_permitido(p) for p in payload)
    if not isinstance(payload, dict):
        return False
    return payload.get('method') != 'tools/call' or (
        isinstance(payload.get('params'), dict) and payload['params'].get('name') in ferramentas_consulta())
