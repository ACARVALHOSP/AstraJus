"""Camada SQLite do cnj-processual: usuários, monitoramentos, clientes, casos.

Fase 0 da gestão de escritório: substitui o armazenamento em arquivos JSON soltos
(usuarios.json, monitoramentos.json) por um único banco SQLite, e acrescenta o
esquema de clientes/casos que as fases seguintes (CRUD, linha do tempo, captura por
OAB, integrações Google) vão usar.

RegistroUsuarios e RegistroMonitoramentos mantêm exatamente a mesma interface pública
que já tinham quando eram baseadas em arquivo (carregar/atualizar/salvar/identificar/
ativos/do_usuario), para que o resto do server.py (CadastroPublico, ServidorOAuth,
página admin, CLI, agendador de monitoramento) continue funcionando sem alteração.

Cada operação abre e fecha sua própria conexão (como o acesso a arquivo original: abre,
lê/grava, fecha) em vez de manter uma conexão viva por toda a vida do objeto. Isso evita
ficar com um handle do arquivo .db aberto indefinidamente, que no Windows impediria
remover/renomear o arquivo enquanto o processo estivesse de pé.
"""

import calendar
import hashlib
import cnj as _cnj
import polos as _polos
import json
import re
import sqlite3
import threading
import uuid
import unicodedata
from contextlib import contextmanager
from pathlib import Path
from datetime import date, datetime, timezone
from notificacoes import registrar_evento as _registrar_notificacao

from _util import _hash_token, origem_djen_legada


_ORIGEM_NAO_INFORMADA = object()
# caso_id das atividades sem processo (não existe em `casos`).
CASO_SEM_PROCESSO = "sem-processo"


class ConflitoAgenda(ValueError):
    """Mudança incompatível com um vínculo de agenda ativo."""


class ConflitoCaso(ConflitoAgenda):
    """O processo não pode ser excluído porque ainda tem registros que dependem dele (HTTP 409).
    Herda de ConflitoAgenda para entrar no tratamento que já devolve 409 com a mensagem."""


class ConflitoClientesLote(ValueError):
    """Os dados mudaram após a revisão de uma operação em massa."""


def normalizar_etiquetas(valores):
    if not isinstance(valores, list) or not 1 <= len(valores) <= 20:
        raise ValueError("Escolha entre 1 e 20 etiquetas.")
    etiquetas = {}
    for valor in valores:
        if not isinstance(valor, str):
            raise ValueError("Etiqueta inválida.")
        nome = unicodedata.normalize("NFC", " ".join(valor.split()))
        if not nome or len(nome) > 40 or any(unicodedata.category(c).startswith("C") for c in nome):
            raise ValueError("Cada etiqueta deve ter de 1 a 40 caracteres, sem caracteres de controle.")
        etiquetas.setdefault(nome.casefold(), nome)
    return etiquetas


def validar_data_atividade_agenda(data, hora=None) -> None:
    try:
        if not isinstance(data, str) or len(data) != 10 or date.fromisoformat(data).isoformat() != data or hora:
            raise ValueError
        if data == "9999-12-31":
            raise ValueError
    except (ValueError, TypeError):
        raise ConflitoAgenda("Para vincular à agenda, informe uma data válida e deixe a hora vazia. O evento será de dia inteiro.")


def conectar(caminho: Path) -> sqlite3.Connection:
    """Abre uma conexão ao banco (criando o arquivo e o esquema se preciso).

    Quem chama é responsável por fechar (`.close()`) quando terminar. Usado para
    operações pontuais (migração, CLI) — as classes abaixo abrem e fecham suas próprias
    conexões efêmeras a cada operação, por isso não guardam uma conexão feita aqui.
    """
    caminho.parent.mkdir(parents=True, exist_ok=True)
    conexao = sqlite3.connect(caminho, check_same_thread=False)
    conexao.execute("PRAGMA foreign_keys = ON")
    _criar_schema(conexao)
    from usuarios_admin import migrar
    migrar(conexao)
    return conexao


@contextmanager
def _abrir(caminho: Path):
    conexao = conectar(caminho)
    try:
        yield conexao
    finally:
        conexao.close()


def _criar_schema(conexao: sqlite3.Connection) -> None:
    with conexao:
        conexao.executescript(
            """
            -- usuarios/monitoramentos guardam o registro inteiro como JSON (coluna `dados`),
            -- não colunas tipadas: o chamador (CadastroPublico, ServidorOAuth, página admin)
            -- lia e gravava dicionários com formato livre no arquivo JSON original (ex.: um
            -- campo extra "revogado_por"), e precisa continuar podendo fazer isso.
            CREATE TABLE IF NOT EXISTS usuarios (
                nome TEXT PRIMARY KEY,
                dados TEXT NOT NULL
            );

            -- Sugestões da triagem de publicações (classificador simulado ou Jev). Só apoio à leitura.
            CREATE TABLE IF NOT EXISTS publicacao_triagem (
                triagem_hash TEXT PRIMARY KEY, triagem_modelo TEXT NOT NULL,
                triagem_resultado TEXT NOT NULL, triagem_em TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS publicacao_revisoes (
                id INTEGER PRIMARY KEY AUTOINCREMENT, hash TEXT NOT NULL,
                usuario TEXT, status TEXT NOT NULL, acao TEXT NOT NULL, criado_em TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS publicacao_revisoes_hash ON publicacao_revisoes(hash, id);

            CREATE TABLE IF NOT EXISTS monitoramentos (
                id TEXT PRIMARY KEY,
                dados TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS clientes (
                id TEXT PRIMARY KEY,
                nome TEXT NOT NULL,
                cpf_cnpj TEXT,
                telefone TEXT,
                email TEXT,
                observacoes TEXT,
                criado_em TEXT NOT NULL,
                asaas_customer_id TEXT,
                tipo_pessoa TEXT NOT NULL DEFAULT 'fisica',
                perfil TEXT NOT NULL DEFAULT 'cliente',
                site TEXT,
                endereco_rua TEXT,
                endereco_numero TEXT,
                endereco_bairro TEXT,
                endereco_complemento TEXT,
                endereco_cidade TEXT,
                endereco_estado TEXT,
                endereco_pais TEXT,
                rg_numero TEXT,
                rg_emissao TEXT,
                rg_emissor TEXT,
                ctps_numero TEXT,
                ctps_serie TEXT,
                ctps_emissao TEXT,
                ctps_uf TEXT,
                pis TEXT,
                estado_civil TEXT,
                nacionalidade TEXT,
                profissao TEXT,
                emails_json TEXT NOT NULL DEFAULT '[]',
                sites_json TEXT NOT NULL DEFAULT '[]',
                enderecos_json TEXT NOT NULL DEFAULT '[]'
            );

            -- Telefones de um cliente/contato (Fase 1 do cadastro completo): um cliente pode ter
            -- vários. clientes.telefone continua existindo, sincronizado com o primeiro telefone
            -- desta lista, para não quebrar a listagem e a integração Asaas (ver _salvar_telefones).
            CREATE TABLE IF NOT EXISTS cliente_telefones (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                cliente_id TEXT NOT NULL REFERENCES clientes(id) ON DELETE CASCADE,
                telefone TEXT NOT NULL,
                tipo TEXT,
                operadora TEXT,
                ordem INTEGER NOT NULL DEFAULT 0
            );

            CREATE INDEX IF NOT EXISTS idx_cliente_telefones_cliente ON cliente_telefones (cliente_id);

            CREATE TABLE IF NOT EXISTS etiquetas_clientes (
                chave TEXT PRIMARY KEY,
                nome TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS cliente_etiquetas (
                cliente_id TEXT NOT NULL REFERENCES clientes(id) ON DELETE CASCADE,
                etiqueta_chave TEXT NOT NULL REFERENCES etiquetas_clientes(chave),
                PRIMARY KEY (cliente_id, etiqueta_chave)
            );

            CREATE TABLE IF NOT EXISTS casos (
                id TEXT PRIMARY KEY,
                cliente_id TEXT NOT NULL REFERENCES clientes(id),
                titulo TEXT,
                responsavel TEXT,
                acao TEXT,
                foro TEXT,
                status TEXT NOT NULL DEFAULT 'ativo',
                drive_pasta_id TEXT,
                criado_em TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS caso_processos (
                caso_id TEXT NOT NULL REFERENCES casos(id),
                numero_processo TEXT NOT NULL,
                PRIMARY KEY (caso_id, numero_processo)
            );

            -- Clientes adicionais de um caso (ex.: mais de uma parte da mesma publicação vira
            -- cliente do escritório). casos.cliente_id continua sendo o cliente principal; esta
            -- tabela só guarda os extras, então um caso sem nenhum aqui segue igual a antes.
            CREATE TABLE IF NOT EXISTS caso_clientes (
                caso_id TEXT NOT NULL REFERENCES casos(id),
                cliente_id TEXT NOT NULL REFERENCES clientes(id),
                PRIMARY KEY (caso_id, cliente_id)
            );
            -- Polo do cliente no processo (ativo, passivo ou terceiro) corrigido à mão. Sem linha aqui,
            -- vale o polo deduzido da capa e das publicações (ver polos.py).
            CREATE TABLE IF NOT EXISTS caso_polos (
                caso_id TEXT NOT NULL REFERENCES casos(id),
                cliente_id TEXT NOT NULL REFERENCES clientes(id),
                polo TEXT NOT NULL, atualizado_em TEXT NOT NULL,
                PRIMARY KEY (caso_id, cliente_id)
            );

            -- Linha do tempo do caso (fase 2): publicações/movimentações já
            -- monitoradas, ligadas ao caso quando o processo está vinculado a um.
            CREATE TABLE IF NOT EXISTS caso_eventos (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                caso_id TEXT NOT NULL REFERENCES casos(id),
                numero_processo TEXT,
                tipo TEXT NOT NULL,
                conteudo TEXT NOT NULL,
                criado_em TEXT NOT NULL
            );

            -- Integração Google (fase 4): uma linha só (id=1) - conta institucional única do
            -- escritório, não por usuário (ver Q13). sync_token_calendar é o cursor da
            -- sincronização incremental Calendar -> sistema (ver listar_eventos_de_casos).
            CREATE TABLE IF NOT EXISTS integracao_google (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                refresh_token TEXT NOT NULL,
                conectado_em TEXT NOT NULL,
                sync_token_calendar TEXT
            );

            -- Triagem (fase 3): processo novo achado pela busca periódica por OAB, ainda sem
            -- caso cadastrado. Não vira caso sozinho (decisão explícita: homônimos/erro de
            -- grafia tornam a associação automática por nome arriscada) - fica à espera de
            -- confirmação manual no painel, ou de ser descartado.
            CREATE TABLE IF NOT EXISTS triagem_processos (
                numero_processo TEXT PRIMARY KEY,
                usuario TEXT NOT NULL,
                dados TEXT NOT NULL,
                criado_em TEXT NOT NULL,
                descartado INTEGER NOT NULL DEFAULT 0
            );

            -- Log geral de publicações capturadas por monitoramento de OAB (aba "Publicações por
            -- OAB"), diferente de triagem_processos: aqui entra TODA publicação achada (tenha ou
            -- não caso já cadastrado), com status de tratamento manual. Captura roda a cada 24h,
            -- separada do ciclo de 6h que manda e-mail.
            CREATE TABLE IF NOT EXISTS publicacoes_capturadas (
                hash TEXT PRIMARY KEY,
                monitoramento_id TEXT,
                nome_pesquisado TEXT,
                numero_processo TEXT,
                dados TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'nao_tratada',
                caso_id TEXT REFERENCES casos(id) ON DELETE SET NULL,
                criado_em TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS caso_atividades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                caso_id TEXT NOT NULL,  -- CASO_SEM_PROCESSO para atividade avulsa; sem FK por isso
                tipo TEXT NOT NULL DEFAULT 'tarefa',
                titulo TEXT NOT NULL,
                data TEXT,
                hora TEXT,
                status TEXT NOT NULL DEFAULT 'pendente',
                observacoes TEXT,
                responsavel TEXT,
                criado_em TEXT NOT NULL,
                meet_url TEXT
            );

            -- Histórico e operações sobrevivem à exclusão de atividade/processo já cancelados.
            CREATE TABLE IF NOT EXISTS notificacao_eventos (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                usuario TEXT NOT NULL, tipo TEXT NOT NULL, chave TEXT NOT NULL,
                caso_id TEXT, atividade_id INTEGER, publicacao_hash TEXT,
                criado_em TEXT NOT NULL, processado_em TEXT, pendencia TEXT,
                UNIQUE(usuario, tipo, chave)
            );
            CREATE INDEX IF NOT EXISTS notificacao_eventos_usuario
                ON notificacao_eventos(usuario, criado_em DESC, id DESC);
            CREATE INDEX IF NOT EXISTS notificacao_eventos_pendentes
                ON notificacao_eventos(usuario, criado_em) WHERE processado_em IS NULL;
            CREATE TABLE IF NOT EXISTS notificacoes (
                evento_id INTEGER PRIMARY KEY REFERENCES notificacao_eventos(id), lida_em TEXT
            );

            -- Ciência de prazo: quem confirmou estar ciente e para qual data. Se a data do prazo muda,
            -- a confirmação antiga deixa de valer (o escalonamento volta a olhar o prazo).
            CREATE TABLE IF NOT EXISTS atividade_ciencia (
                atividade_id INTEGER PRIMARY KEY, caso_id TEXT NOT NULL,
                usuario TEXT NOT NULL, data_prazo TEXT, confirmado_em TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS atividade_agenda (
                id TEXT PRIMARY KEY, caso_id TEXT NOT NULL, atividade_id INTEGER NOT NULL,
                calendario_id TEXT NOT NULL, evento_id TEXT NOT NULL,
                estado TEXT NOT NULL, operacao TEXT, versao INTEGER NOT NULL DEFAULT 1,
                titulo TEXT NOT NULL, data TEXT NOT NULL,
                remoto TEXT, aplicado TEXT, forcar_etag TEXT, erro TEXT,
                execucao TEXT, execucao_ate REAL, criado_em TEXT NOT NULL,
                UNIQUE(calendario_id, evento_id)
            );
            CREATE UNIQUE INDEX IF NOT EXISTS atividade_agenda_ativa
                ON atividade_agenda(caso_id, atividade_id) WHERE estado <> 'cancelado';
            CREATE TABLE IF NOT EXISTS atividade_agenda_chaves (
                usuario TEXT NOT NULL, chave TEXT NOT NULL, pedido TEXT NOT NULL,
                vinculo_id TEXT NOT NULL REFERENCES atividade_agenda(id), PRIMARY KEY(usuario, chave)
            );

            CREATE TABLE IF NOT EXISTS origem_djen_migracao_pendencias (
                atividade_id INTEGER PRIMARY KEY REFERENCES caso_atividades(id) ON DELETE CASCADE,
                motivo TEXT NOT NULL
            );

            -- Subtarefas de uma atividade (lista única de verificação por atividade, sem
            -- agrupamento em múltiplas checklists - a demanda é "progresso da tarefa", não
            -- organizar várias listas dentro da mesma atividade).
            CREATE TABLE IF NOT EXISTS atividade_checklist_itens (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                atividade_id INTEGER NOT NULL REFERENCES caso_atividades(id) ON DELETE CASCADE,
                texto TEXT NOT NULL,
                concluido INTEGER NOT NULL DEFAULT 0,
                ordem INTEGER NOT NULL,
                criado_em TEXT NOT NULL
            );

            -- Vínculos entre casos: recurso, apenso, execução de sentença, etc.
            -- A relação é simétrica: uma linha (A, B, tipo) é visível de ambos os lados.
            CREATE TABLE IF NOT EXISTS caso_vinculos (
                caso_id TEXT NOT NULL REFERENCES casos(id) ON DELETE CASCADE,
                caso_vinculado_id TEXT NOT NULL REFERENCES casos(id) ON DELETE CASCADE,
                tipo TEXT NOT NULL DEFAULT 'relacionado',
                criado_em TEXT NOT NULL,
                PRIMARY KEY (caso_id, caso_vinculado_id),
                CHECK (caso_id != caso_vinculado_id)
            );

            -- Capa de cada processo vinculado a um caso: campos auto-preenchíveis a partir de
            -- consultar_processo_unificado (tribunal, classe, assuntos, grau, data_distribuicao,
            -- nivel_sigilo, nome_processo) e campos sem fonte pública, editáveis manualmente
            -- (area_direito, magistrado, tipo_justica, cidade, uf, valor_causa, fase,
            -- status_processo). Comarca não existe aqui de propósito - casos.foro já cobre isso.
            CREATE TABLE IF NOT EXISTS caso_processo_capa (
                caso_id TEXT NOT NULL,
                numero_processo TEXT NOT NULL,
                tribunal TEXT,
                classe TEXT,
                assuntos TEXT,
                grau TEXT,
                data_distribuicao TEXT,
                nivel_sigilo INTEGER,
                nome_processo TEXT,
                area_direito TEXT,
                magistrado TEXT,
                tipo_justica TEXT,
                cidade TEXT,
                uf TEXT,
                valor_causa REAL,
                fase TEXT,
                status_processo TEXT,
                atualizado_em TEXT,
                PRIMARY KEY (caso_id, numero_processo),
                FOREIGN KEY (caso_id, numero_processo)
                    REFERENCES caso_processos (caso_id, numero_processo) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_caso_processos_numero ON caso_processos (numero_processo);
            CREATE INDEX IF NOT EXISTS idx_casos_cliente ON casos (cliente_id);
            CREATE INDEX IF NOT EXISTS idx_caso_eventos_caso ON caso_eventos (caso_id);
            CREATE INDEX IF NOT EXISTS idx_publicacoes_status ON publicacoes_capturadas (status);
            CREATE INDEX IF NOT EXISTS idx_caso_atividades_caso ON caso_atividades (caso_id);
            CREATE INDEX IF NOT EXISTS idx_checklist_atividade ON atividade_checklist_itens (atividade_id);
            CREATE INDEX IF NOT EXISTS idx_caso_vinculos_vinculado ON caso_vinculos (caso_vinculado_id);

            -- Módulo Financeiro - Lançamentos (fase 1: só o tipo Honorário é criado pela tela;
            -- os demais tipos de lançamento seguem sem telas mapeadas ainda).
            CREATE TABLE IF NOT EXISTS lancamentos_financeiros (
                id TEXT PRIMARY KEY,
                tipo TEXT NOT NULL DEFAULT 'HONORARIO',
                vencimento TEXT NOT NULL,
                valor REAL NOT NULL,
                descricao TEXT NOT NULL,
                recorrente INTEGER NOT NULL DEFAULT 0,
                caso_id TEXT REFERENCES casos(id),
                cliente_id TEXT NOT NULL REFERENCES clientes(id),
                responsavel TEXT NOT NULL,
                criado_em TEXT NOT NULL,
                direcao TEXT NOT NULL DEFAULT 'RECEITA',
                pago INTEGER NOT NULL DEFAULT 0,
                contrato_id TEXT
            );

            CREATE INDEX IF NOT EXISTS idx_lancamentos_caso ON lancamentos_financeiros (caso_id);
            CREATE INDEX IF NOT EXISTS idx_lancamentos_cliente ON lancamentos_financeiros (cliente_id);

            -- Cache de resultados do DataJud: evita re-consultar a API lenta para o mesmo processo
            -- num curto intervalo. TTL verificado na leitura (criado_em + TTL_S > now).
            CREATE TABLE IF NOT EXISTS cache_datajud (
                chave TEXT PRIMARY KEY,
                resultado TEXT NOT NULL,
                criado_em REAL NOT NULL
            );

            -- Preferências por usuário guardadas no servidor (favoritos e histórico de consultas),
            -- para valerem em qualquer navegador. `valor` é JSON.
            CREATE TABLE IF NOT EXISTS preferencias_usuario (
                usuario TEXT NOT NULL,
                chave TEXT NOT NULL,
                valor TEXT NOT NULL,
                atualizado_em TEXT NOT NULL,
                PRIMARY KEY (usuario, chave)
            );

            -- Views salvas de tabelas (filtros, ordenação e visibilidade de colunas por tela).
            CREATE TABLE IF NOT EXISTS views_salvas (
                id TEXT PRIMARY KEY,
                tela TEXT NOT NULL,
                nome TEXT NOT NULL,
                usuario TEXT NOT NULL,
                compartilhada INTEGER NOT NULL DEFAULT 0,
                estado TEXT NOT NULL,
                criado_em TEXT NOT NULL,
                atualizado_em TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_views_salvas_tela ON views_salvas (tela, usuario);

            -- Cópia local das cobranças do Asaas (por ambiente), atualizada pelo webhook e por
            -- sincronizações periódicas; a tela Pagamentos lê daqui.
            CREATE TABLE IF NOT EXISTS asaas_cobrancas (
                ambiente TEXT NOT NULL,
                id TEXT NOT NULL,
                dados TEXT NOT NULL,
                atualizado_em TEXT NOT NULL,
                PRIMARY KEY (ambiente, id)
            );
            CREATE TABLE IF NOT EXISTS asaas_sincronizacao (
                ambiente TEXT PRIMARY KEY,
                sincronizado_em TEXT NOT NULL
            );
            """
        )
        conexao.execute("""CREATE TABLE IF NOT EXISTS processos_datajud (
            numero_processo TEXT NOT NULL, tribunal TEXT NOT NULL,
            instancias TEXT NOT NULL, atualizado_em TEXT NOT NULL,
            PRIMARY KEY (numero_processo, tribunal))""")
        colunas_capa = {r[1] for r in conexao.execute("PRAGMA table_info(caso_processo_capa)")}
        for campo in ("movimentos", "partes", "advogados", "datajud", "origens", "valores_fonte", "consultado_em", "editado_em"):
            if campo not in colunas_capa:
                conexao.execute(f"ALTER TABLE caso_processo_capa ADD COLUMN {campo} TEXT")
        if "orgao_julgador" not in {c[1] for c in conexao.execute("PRAGMA table_info(caso_processo_capa)")}:
            conexao.execute("ALTER TABLE caso_processo_capa ADD COLUMN orgao_julgador TEXT")
        if "id_orgao" not in {c[1] for c in conexao.execute("PRAGMA table_info(caso_processo_capa)")}:
            conexao.execute("ALTER TABLE caso_processo_capa ADD COLUMN id_orgao TEXT")  # idOrgao do DJEN
        _migrar_colunas_casos(conexao)
        _migrar_colunas_caso_atividades(conexao)
        if 'usuario' not in {r[1] for r in conexao.execute('PRAGMA table_info(atividade_agenda)')}:
            conexao.execute('ALTER TABLE atividade_agenda ADD COLUMN usuario TEXT')
        _migrar_colunas_clientes(conexao)
        _migrar_funil_clientes(conexao)
        _migrar_colunas_lancamentos(conexao)
        _migrar_lancamentos_sem_processo(conexao)
        _migrar_remover_calendar_evento_id(conexao)
        _migrar_fk_publicacoes_capturadas(conexao)
        _migrar_atividades_sem_processo(conexao)
        _migrar_processos_individuais(conexao)
        _migrar_impressao_publicacoes(conexao)
        # Conservar último vínculo conhecido quando publicação é desvinculada.
        # Assim um evento antes ligado a processo não volta a expor destino global.
        conexao.execute("""CREATE TRIGGER IF NOT EXISTS notificacao_publicacao_vinculo
            AFTER UPDATE OF caso_id ON publicacoes_capturadas
            WHEN NEW.caso_id IS NOT NULL AND NEW.caso_id IS NOT OLD.caso_id
            BEGIN
                UPDATE notificacao_eventos SET caso_id=NEW.caso_id
                WHERE tipo='publicacao_monitorada' AND publicacao_hash=NEW.hash;
            END""")
        conexao.execute("""CREATE TRIGGER IF NOT EXISTS notificacao_publicacao_inserida
            AFTER INSERT ON publicacoes_capturadas WHEN NEW.caso_id IS NOT NULL
            BEGIN
                UPDATE notificacao_eventos SET caso_id=NEW.caso_id
                WHERE tipo='publicacao_monitorada' AND publicacao_hash=NEW.hash;
            END""")
        # O contrato de honorários também garante o próprio schema quando é o primeiro a abrir o banco.
        from contratos_honorarios import criar_tabelas as _criar_tabelas_contratos
        _criar_tabelas_contratos(conexao)


def _migrar_processos_individuais(conexao: sqlite3.Connection) -> None:
    """Separa cadastros antigos e impõe um único número por entidade.

    O índice também é o marcador idempotente da migração. Dados sem número
    (atividades, financeiro e eventos genéricos) continuam no registro original.
    Nomes físicos legados são mantidos para compatibilidade com a API.
    """
    if conexao.execute("SELECT 1 FROM sqlite_master WHERE type='index' AND name='idx_processo_unico_por_cadastro'").fetchone():
        return
    with conexao:
        antigos = conexao.execute(
            "SELECT caso_id FROM caso_processos GROUP BY caso_id HAVING COUNT(*) > 1"
        ).fetchall()
        colunas = [r[1] for r in conexao.execute("PRAGMA table_info(casos)")]
        for (original,) in antigos:
            dados = dict(zip(colunas, conexao.execute("SELECT * FROM casos WHERE id=?", (original,)).fetchone()))
            numeros = [r[0] for r in conexao.execute(
                "SELECT numero_processo FROM caso_processos WHERE caso_id=? ORDER BY numero_processo", (original,)
            )]
            for numero in numeros[1:]:
                novo = uuid.uuid4().hex
                copia = {**dados, "id": novo, "numero": conexao.execute("SELECT COALESCE(MAX(numero),0)+1 FROM casos").fetchone()[0]}
                conexao.execute(
                    f"INSERT INTO casos ({', '.join(colunas)}) VALUES ({', '.join('?' for _ in colunas)})",
                    [copia[c] for c in colunas],
                )
                conexao.execute("INSERT INTO caso_processos VALUES (?, ?)", (novo, numero))
                # A capa referencia a chave composta: copiar antes de excluir o vínculo antigo.
                capa_colunas = [r[1] for r in conexao.execute("PRAGMA table_info(caso_processo_capa)") if r[1] != "caso_id"]
                campos = ', '.join(capa_colunas)
                conexao.execute(
                    f"INSERT INTO caso_processo_capa (caso_id, {campos}) SELECT ?, {campos} FROM caso_processo_capa WHERE caso_id=? AND numero_processo=?",
                    (novo, original, numero),
                )
                for tabela in ("caso_eventos", "publicacoes_capturadas"):
                    conexao.execute(f"UPDATE {tabela} SET caso_id=? WHERE caso_id=? AND numero_processo=?", (novo, original, numero))
                conexao.execute("INSERT INTO caso_clientes SELECT ?, cliente_id FROM caso_clientes WHERE caso_id=?", (novo, original))
                conexao.execute("INSERT INTO caso_vinculos VALUES (?, ?, 'relacionado', ?)", (original, novo, dados["criado_em"]))
                conexao.execute("DELETE FROM caso_processos WHERE caso_id=? AND numero_processo=?", (original, numero))
        conexao.execute("CREATE UNIQUE INDEX idx_processo_unico_por_cadastro ON caso_processos(caso_id)")


def normalizar_numero_processo(numeros: list[str]) -> list[str]:
    """Contrato legado em lista: zero ou um número CNJ, armazenado sem máscara."""
    if not isinstance(numeros, list) or len(numeros) > 1:
        raise ValueError("Informe apenas um número CNJ por processo.")
    resultado = []
    for numero in numeros:
        if not isinstance(numero, str):
            raise ValueError("O número CNJ deve ser um texto com 20 dígitos.")
        numero = numero.strip()
        if not numero:
            continue
        if any(c not in "0123456789.- " for c in numero):
            raise ValueError("Número CNJ inválido: informe 20 dígitos.")
        digitos, erro_cnj = _cnj.validar_cnj(numero)
        if erro_cnj:
            raise ValueError(erro_cnj)
        resultado.append(digitos)
    return resultado


_FUNIL_PADRAO = {
    "funil_estagios": [("lead", "Lead"), ("proposta", "Proposta enviada"), ("contrato", "Contrato"),
                       ("ativo", "Cliente ativo"), ("encerrado", "Encerrado"), ("perdido", "Perdido")],
    "funil_origens": [("indicacao", "Indicação"), ("whatsapp", "WhatsApp"), ("instagram", "Instagram"),
                      ("google", "Google"), ("evento", "Evento"), ("parceiro", "Parceiro"), ("outro", "Outro")],
}


def _migrar_funil_clientes(conexao: sqlite3.Connection) -> None:
    """Estágio e origem do contato, em tabela à parte (como as etiquetas), com listas editáveis.
    Na primeira criação, quem já tem processo vira 'ativo'; depois disso só a edição manual muda."""
    nova = not conexao.execute("SELECT 1 FROM sqlite_master WHERE name = 'funil_estagios'").fetchone()
    for tabela in _FUNIL_PADRAO:
        conexao.execute(f"CREATE TABLE IF NOT EXISTS {tabela} (chave TEXT PRIMARY KEY, nome TEXT NOT NULL, ordem INTEGER NOT NULL)")
    conexao.execute(
        "CREATE TABLE IF NOT EXISTS cliente_funil (cliente_id TEXT PRIMARY KEY REFERENCES clientes(id) ON DELETE CASCADE, "
        "estagio TEXT, origem TEXT, origem_detalhe TEXT)"
    )
    if not nova:
        return
    for tabela, itens in _FUNIL_PADRAO.items():
        conexao.executemany(f"INSERT INTO {tabela} (chave, nome, ordem) VALUES (?, ?, ?)", [(c, n, i) for i, (c, n) in enumerate(itens)])
    conexao.execute(
        "INSERT OR IGNORE INTO cliente_funil (cliente_id, estagio) SELECT id, 'ativo' FROM clientes WHERE id IN ("
        "SELECT c.cliente_id FROM casos c JOIN caso_processos p ON p.caso_id = c.id "
        "UNION SELECT cc.cliente_id FROM caso_clientes cc JOIN caso_processos p ON p.caso_id = cc.caso_id)"
    )


def _migrar_colunas_clientes(conexao: sqlite3.Connection) -> None:
    """Bancos criados antes da integração Asaas (ou antes do cadastro completo) não têm todas
    as colunas atuais de `clientes`."""
    colunas = {linha[1] for linha in conexao.execute("PRAGMA table_info(clientes)")}
    if "asaas_customer_id" not in colunas:
        with conexao:
            conexao.execute("ALTER TABLE clientes ADD COLUMN asaas_customer_id TEXT")
    if "drive_pasta_id" not in colunas:
        with conexao:
            conexao.execute("ALTER TABLE clientes ADD COLUMN drive_pasta_id TEXT")
    if "nome_fantasia" not in colunas:
        with conexao:
            conexao.execute("ALTER TABLE clientes ADD COLUMN nome_fantasia TEXT")
    conexao.execute("CREATE TABLE IF NOT EXISTS drive_config (chave TEXT PRIMARY KEY, valor TEXT NOT NULL)")
    novas_colunas = {
        "tipo_pessoa": "TEXT NOT NULL DEFAULT 'fisica'",
        "perfil": "TEXT NOT NULL DEFAULT 'cliente'",
        "site": "TEXT",
        "endereco_rua": "TEXT",
        "endereco_numero": "TEXT",
        "endereco_bairro": "TEXT",
        "endereco_complemento": "TEXT",
        "endereco_cidade": "TEXT",
        "endereco_estado": "TEXT",
        "endereco_pais": "TEXT",
        "rg_numero": "TEXT",
        "rg_emissao": "TEXT",
        "rg_emissor": "TEXT",
        "ctps_numero": "TEXT",
        "ctps_serie": "TEXT",
        "ctps_emissao": "TEXT",
        "ctps_uf": "TEXT",
        "pis": "TEXT",
        "estado_civil": "TEXT",
        "nacionalidade": "TEXT",
        "profissao": "TEXT",
        "emails_json": "TEXT NOT NULL DEFAULT '[]'",
        "sites_json": "TEXT NOT NULL DEFAULT '[]'",
        "enderecos_json": "TEXT NOT NULL DEFAULT '[]'",
    }
    for coluna, definicao in novas_colunas.items():
        if coluna not in colunas:
            with conexao:
                conexao.execute(f"ALTER TABLE clientes ADD COLUMN {coluna} {definicao}")
    colunas_telefones = {linha[1] for linha in conexao.execute("PRAGMA table_info(cliente_telefones)")}
    for coluna in ("tipo", "operadora"):
        if coluna not in colunas_telefones:
            with conexao:
                conexao.execute(f"ALTER TABLE cliente_telefones ADD COLUMN {coluna} TEXT")


def _migrar_colunas_lancamentos(conexao: sqlite3.Connection) -> None:
    """Bancos criados antes de `direcao`/`pago` existirem em `lancamentos_financeiros`
    precisam do ALTER TABLE manual (lançamentos antigos nascem RECEITA/não pago, que já era o
    comportamento implícito até aqui - só o tipo Honorário tinha tela, e é sempre a receber)."""
    colunas = {linha[1] for linha in conexao.execute("PRAGMA table_info(lancamentos_financeiros)")}
    with conexao:
        if "direcao" not in colunas:
            conexao.execute("ALTER TABLE lancamentos_financeiros ADD COLUMN direcao TEXT NOT NULL DEFAULT 'RECEITA'")
        if "pago" not in colunas:
            conexao.execute("ALTER TABLE lancamentos_financeiros ADD COLUMN pago INTEGER NOT NULL DEFAULT 0")
        if "asaas_cobranca_id" not in colunas:
            conexao.execute("ALTER TABLE lancamentos_financeiros ADD COLUMN asaas_cobranca_id TEXT")
        # Financeiro jurídico: data da baixa, grupo de parcelas, custas reembolsáveis e repasses.
        for coluna, definicao in (
            ("pago_em", "TEXT"), ("grupo_parcelas", "TEXT"), ("parcela_numero", "INTEGER"), ("parcela_total", "INTEGER"),
            ("reembolsavel", "INTEGER NOT NULL DEFAULT 0"), ("favorecido", "TEXT"), ("origem_id", "TEXT"),
            ("contrato_id", "TEXT"),
        ):
            if coluna not in colunas:
                conexao.execute(f"ALTER TABLE lancamentos_financeiros ADD COLUMN {coluna} {definicao}")


def _migrar_lancamentos_sem_processo(conexao: sqlite3.Connection) -> None:
    """Lançamentos podem existir sem processo (contratos de honorários sem caso vinculado).

    Bancos antigos nasceram com `caso_id TEXT NOT NULL`; ALTER TABLE não relaxa a restrição, então
    a tabela é recriada. Para não reescrever FKs de outras tabelas, a tabela antiga não é renomeada:
    cria-se a nova, copiam-se as colunas em comum, apaga-se a antiga e renomeia-se a nova."""
    colunas = conexao.execute("PRAGMA table_info(lancamentos_financeiros)").fetchall()
    caso_id = next((linha for linha in colunas if linha[1] == "caso_id"), None)
    if caso_id is None or not caso_id[3]:
        return  # já migrado (ou tabela ausente)
    antigas = [linha[1] for linha in colunas]
    novas = (
        "id", "tipo", "vencimento", "valor", "descricao", "recorrente", "caso_id", "cliente_id",
        "responsavel", "criado_em", "direcao", "pago", "asaas_cobranca_id", "pago_em",
        "grupo_parcelas", "parcela_numero", "parcela_total", "reembolsavel", "favorecido",
        "origem_id", "contrato_id",
    )
    comuns = [coluna for coluna in novas if coluna in antigas]
    with conexao:
        conexao.execute(
            """
            CREATE TABLE lancamentos_financeiros_novo (
                id TEXT PRIMARY KEY,
                tipo TEXT NOT NULL DEFAULT 'HONORARIO',
                vencimento TEXT NOT NULL,
                valor REAL NOT NULL,
                descricao TEXT NOT NULL,
                recorrente INTEGER NOT NULL DEFAULT 0,
                caso_id TEXT REFERENCES casos(id),
                cliente_id TEXT NOT NULL REFERENCES clientes(id),
                responsavel TEXT NOT NULL,
                criado_em TEXT NOT NULL,
                direcao TEXT NOT NULL DEFAULT 'RECEITA',
                pago INTEGER NOT NULL DEFAULT 0,
                asaas_cobranca_id TEXT,
                pago_em TEXT,
                grupo_parcelas TEXT,
                parcela_numero INTEGER,
                parcela_total INTEGER,
                reembolsavel INTEGER NOT NULL DEFAULT 0,
                favorecido TEXT,
                origem_id TEXT,
                contrato_id TEXT
            )
            """
        )
        conexao.execute(
            f"INSERT INTO lancamentos_financeiros_novo ({','.join(comuns)}) "
            f"SELECT {','.join(comuns)} FROM lancamentos_financeiros"
        )
        conexao.execute("DROP TABLE lancamentos_financeiros")
        conexao.execute("ALTER TABLE lancamentos_financeiros_novo RENAME TO lancamentos_financeiros")
        conexao.execute("CREATE INDEX IF NOT EXISTS idx_lancamentos_caso ON lancamentos_financeiros (caso_id)")
        conexao.execute("CREATE INDEX IF NOT EXISTS idx_lancamentos_cliente ON lancamentos_financeiros (cliente_id)")


def _migrar_impressao_publicacoes(conexao: sqlite3.Connection) -> None:
    """Coluna `impressao` (identidade pelo conteúdo) e preenchimento das publicações já guardadas."""
    colunas = {linha[1] for linha in conexao.execute("PRAGMA table_info(publicacoes_capturadas)")}
    if "impressao" not in colunas:
        with conexao:
            conexao.execute("ALTER TABLE publicacoes_capturadas ADD COLUMN impressao TEXT")
    with conexao:
        conexao.execute("CREATE INDEX IF NOT EXISTS publicacoes_capturadas_impressao ON publicacoes_capturadas(impressao)")
        for hash_, numero, dados in conexao.execute(
                "SELECT hash, numero_processo, dados FROM publicacoes_capturadas WHERE impressao IS NULL").fetchall():
            try:
                impressao = impressao_publicacao(numero, json.loads(dados))
            except ValueError:
                continue
            if impressao:
                conexao.execute("UPDATE publicacoes_capturadas SET impressao = ? WHERE hash = ?", (impressao, hash_))


def _migrar_colunas_caso_atividades(conexao: sqlite3.Connection) -> None:
    """Bancos criados antes do campo `responsavel` existir em `caso_atividades` precisam do
    ALTER TABLE manual - CREATE TABLE IF NOT EXISTS não adiciona coluna em tabela já existente."""
    colunas = {linha[1] for linha in conexao.execute("PRAGMA table_info(caso_atividades)")}
    with conexao:
        if "responsavel" not in colunas:
            conexao.execute("ALTER TABLE caso_atividades ADD COLUMN responsavel TEXT")
        if "meet_url" not in colunas:
            conexao.execute("ALTER TABLE caso_atividades ADD COLUMN meet_url TEXT")
        if "origem_djen_hash" not in colunas:
            conexao.execute("ALTER TABLE caso_atividades ADD COLUMN origem_djen_hash TEXT")
        if "atribuicao_revisao" not in colunas:
            conexao.execute("ALTER TABLE caso_atividades ADD COLUMN atribuicao_revisao INTEGER NOT NULL DEFAULT 0")
        if "origem_djen_versao" not in colunas:
            conexao.execute("ALTER TABLE caso_atividades ADD COLUMN origem_djen_versao INTEGER NOT NULL DEFAULT 0")
        antigas = conexao.execute(
            "SELECT id, observacoes FROM caso_atividades WHERE origem_djen_versao = 0"
        ).fetchall()
        for aid, observacoes in antigas:
            origem, motivo = origem_djen_legada(observacoes)
            if motivo:
                conexao.execute(
                    "INSERT OR IGNORE INTO origem_djen_migracao_pendencias VALUES (?, ?)", (aid, motivo),
                )
            conexao.execute(
                "UPDATE caso_atividades SET origem_djen_hash = ?, origem_djen_versao = 1 WHERE id = ?",
                (origem, aid),
            )


def _migrar_colunas_casos(conexao: sqlite3.Connection) -> None:
    """Bancos criados antes de certas colunas existirem na tabela `casos` precisam do ALTER
    TABLE manual - CREATE TABLE IF NOT EXISTS não adiciona coluna em tabela já existente."""
    colunas = {linha[1] for linha in conexao.execute("PRAGMA table_info(casos)")}
    with conexao:
        if "acao" not in colunas:
            conexao.execute("ALTER TABLE casos ADD COLUMN acao TEXT")
        if "foro" not in colunas:
            conexao.execute("ALTER TABLE casos ADD COLUMN foro TEXT")
        if "autor" not in colunas:
            conexao.execute("ALTER TABLE casos ADD COLUMN autor TEXT")
        if "reu" not in colunas:
            conexao.execute("ALTER TABLE casos ADD COLUMN reu TEXT")
        if "advogados" not in colunas:
            conexao.execute("ALTER TABLE casos ADD COLUMN advogados TEXT")
        if "desfecho" not in colunas:
            conexao.execute("ALTER TABLE casos ADD COLUMN desfecho TEXT")
        if "numero" not in colunas:
            conexao.execute("ALTER TABLE casos ADD COLUMN numero INTEGER")
        if "pasta" not in colunas:
            conexao.execute("ALTER TABLE casos ADD COLUMN pasta TEXT")
        if "acesso" not in colunas:
            conexao.execute("ALTER TABLE casos ADD COLUMN acesso TEXT NOT NULL DEFAULT 'equipe'")
    if "numero" not in colunas:
        _atribuir_numeros_casos_existentes(conexao)


def _atribuir_numeros_casos_existentes(conexao: sqlite3.Connection) -> None:
    """Bancos migrados ganham a coluna `numero` vazia - atribui sequencialmente por ordem de
    criação, pra cada caso existente ter um identificador único e estável desde já."""
    ids = [linha[0] for linha in conexao.execute("SELECT id FROM casos ORDER BY criado_em ASC")]
    with conexao:
        for indice, caso_id in enumerate(ids, start=1):
            conexao.execute("UPDATE casos SET numero = ? WHERE id = ?", (indice, caso_id))


def _migrar_remover_calendar_evento_id(conexao: sqlite3.Connection) -> None:
    """calendar_evento_id nunca foi escrita por nenhum código (o evento criado na agenda vai
    pra caso_eventos, a linha do tempo) - coluna morta desde sempre. Remove em bancos antigos
    que ainda a têm (precisa de SQLite 3.35+; python:3.12-slim já vem com uma bem mais nova)."""
    colunas = {linha[1] for linha in conexao.execute("PRAGMA table_info(casos)")}
    if "calendar_evento_id" not in colunas:
        return
    with conexao:
        conexao.execute("ALTER TABLE casos DROP COLUMN calendar_evento_id")


def _migrar_atividades_sem_processo(conexao: sqlite3.Connection) -> None:
    """Atividades sem processo guardam caso_id = CASO_SEM_PROCESSO, que não existe em `casos`:
    tira o REFERENCES casos(id) de caso_atividades.caso_id. ALTER TABLE não remove constraint,
    então recria a tabela com as FKs desligadas (senão o DROP apagaria checklist e ciência em cascata)."""
    if not any(fk[2] == "casos" for fk in conexao.execute("PRAGMA foreign_key_list(caso_atividades)")):
        return  # já migrado ou banco novo
    sql = conexao.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='caso_atividades'").fetchone()[0]
    novo = re.sub(r"\s+REFERENCES\s+casos\s*\(\s*id\s*\)", "", sql, count=1)
    novo = re.sub(r"^CREATE TABLE\s+\"?caso_atividades\"?", "CREATE TABLE caso_atividades_nova", novo)
    indices = [s for (s,) in conexao.execute(
        "SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name='caso_atividades' AND sql IS NOT NULL")]
    conexao.commit()
    conexao.execute("PRAGMA foreign_keys = OFF")
    try:
        with conexao:
            conexao.execute(novo)
            conexao.execute("INSERT INTO caso_atividades_nova SELECT * FROM caso_atividades")
            conexao.execute("DROP TABLE caso_atividades")
            conexao.execute("ALTER TABLE caso_atividades_nova RENAME TO caso_atividades")
            for s in indices:
                conexao.execute(s)
    finally:
        conexao.execute("PRAGMA foreign_keys = ON")


def _migrar_fk_publicacoes_capturadas(conexao: sqlite3.Connection) -> None:
    """publicacoes_capturadas.caso_id não tinha FOREIGN KEY declarado - a única referência a
    casos(id) no banco sem proteção nenhuma (se um caso fosse apagado por um caminho que não
    excluir_caso(), a publicação ficava órfã em silêncio). Reconstrói a tabela com REFERENCES
    casos(id) ON DELETE SET NULL - ALTER TABLE não adiciona constraint em coluna existente,
    então o jeito é recriar a tabela (procedimento padrão do próprio SQLite pra isso)."""
    fks = conexao.execute("PRAGMA foreign_key_list(publicacoes_capturadas)").fetchall()
    if any(fk[2] == "casos" for fk in fks):
        return  # já migrado
    with conexao:
        # zera caso_id que já estejam órfãos (apontando pra um caso que não existe mais),
        # senão o INSERT abaixo falha com violação da FK nova ao copiar os dados.
        conexao.execute(
            "UPDATE publicacoes_capturadas SET caso_id = NULL "
            "WHERE caso_id IS NOT NULL AND caso_id NOT IN (SELECT id FROM casos)"
        )
        conexao.execute(
            """
            CREATE TABLE publicacoes_capturadas_novo (
                hash TEXT PRIMARY KEY,
                monitoramento_id TEXT,
                nome_pesquisado TEXT,
                numero_processo TEXT,
                dados TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'nao_tratada',
                caso_id TEXT REFERENCES casos(id) ON DELETE SET NULL,
                criado_em TEXT NOT NULL
            )
            """
        )
        conexao.execute(
            "INSERT INTO publicacoes_capturadas_novo "
            "(hash, monitoramento_id, nome_pesquisado, numero_processo, dados, status, caso_id, criado_em) "
            "SELECT hash, monitoramento_id, nome_pesquisado, numero_processo, dados, status, caso_id, criado_em "
            "FROM publicacoes_capturadas"
        )
        conexao.execute("DROP TABLE publicacoes_capturadas")
        conexao.execute("ALTER TABLE publicacoes_capturadas_novo RENAME TO publicacoes_capturadas")
        conexao.execute("CREATE INDEX IF NOT EXISTS idx_publicacoes_status ON publicacoes_capturadas (status)")


def migrar_de_json_se_necessario(caminho_banco: Path, dados_dir: Path) -> None:
    """Importa usuarios.json/monitoramentos.json pré-existentes, uma única vez.

    Só importa se a tabela correspondente ainda estiver vazia: assim é seguro chamar
    isso em todo start do servidor. Os arquivos JSON originais não são apagados (ficam
    como backup), e passam a ser ignorados pelo servidor a partir da primeira migração.
    """
    with _abrir(caminho_banco) as conexao:
        _migrar_usuarios(conexao, dados_dir / "usuarios.json")
        _migrar_monitoramentos(conexao, dados_dir / "monitoramentos.json")


def _tabela_vazia(conexao: sqlite3.Connection, tabela: str) -> bool:
    (total,) = conexao.execute(f"SELECT COUNT(*) FROM {tabela}").fetchone()
    return total == 0


def _migrar_usuarios(conexao: sqlite3.Connection, caminho_json: Path) -> None:
    if not caminho_json.exists() or not _tabela_vazia(conexao, "usuarios"):
        return
    dados = json.loads(caminho_json.read_text(encoding="utf-8") or "{}")
    if not dados:
        return
    with conexao:
        conexao.executemany(
            "INSERT INTO usuarios (nome, dados) VALUES (?, ?)",
            [(nome, json.dumps(registro)) for nome, registro in dados.items()],
        )


def _migrar_monitoramentos(conexao: sqlite3.Connection, caminho_json: Path) -> None:
    if not caminho_json.exists() or not _tabela_vazia(conexao, "monitoramentos"):
        return
    dados = json.loads(caminho_json.read_text(encoding="utf-8") or "{}")
    if not dados:
        return
    with conexao:
        conexao.executemany(
            "INSERT INTO monitoramentos (id, dados) VALUES (?, ?)",
            [(i, json.dumps(registro)) for i, registro in dados.items()],
        )


class _RegistroJSON:
    """Base comum: tabela (chave TEXT PRIMARY KEY, dados TEXT NOT NULL), dados = JSON do
    registro inteiro, sem colunas tipadas. Replica o comportamento do arquivo JSON original
    (dicionário de formato livre por chave; abre, lê/grava, fecha), só troca onde é guardado.
    """

    _tabela: str
    _coluna_chave: str

    def __init__(self, caminho: str | Path) -> None:
        self.caminho = Path(caminho)
        self._trava = threading.Lock()

    def atualizar(self, alterar) -> None:
        """Lê o registro mais recente, aplica `alterar` e grava, tudo sob trava.

        `alterar` recebe o dicionário {chave: registro} e devolve False para cancelar a
        gravação (mesmo contrato de antes, com o arquivo JSON).
        """
        with self._trava:
            dados = self.carregar()
            if alterar(dados) is not False:
                self.salvar(dados)

    def carregar(self) -> dict:
        with _abrir(self.caminho) as conexao:
            cursor = conexao.execute(f"SELECT {self._coluna_chave}, dados FROM {self._tabela}")
            return {chave: json.loads(dados) for chave, dados in cursor.fetchall()}

    def salvar(self, dados: dict) -> None:
        with _abrir(self.caminho) as conexao, conexao:
            conexao.execute(f"DELETE FROM {self._tabela}")
            conexao.executemany(
                f"INSERT INTO {self._tabela} ({self._coluna_chave}, dados) VALUES (?, ?)",
                [(chave, json.dumps(registro)) for chave, registro in dados.items()],
            )


class RegistroUsuarios(_RegistroJSON):
    """Usuários (nome -> {hash, criado_em, revogado, ...}), agora em SQLite.

    Mesma interface pública que a versão baseada em arquivo: carregar/atualizar/salvar/
    identificar/ativos, e o atributo `caminho` para quem deriva caminhos de arquivos
    vizinhos a partir dele (ex.: o server.py monta oauth.json a partir de registro.caminho).
    """

    _tabela = "usuarios"
    _coluna_chave = "nome"

    def salvar(self, dados: dict) -> None:
        from usuarios_admin import gravar
        with _abrir(self.caminho) as conexao, conexao:
            conexao.execute("BEGIN IMMEDIATE")
            anteriores = {n: json.loads(r) for n, r in conexao.execute("SELECT nome, dados FROM usuarios")}
            for nome, registro in dados.items():
                # Preserva metadados quando um cliente legado envia apenas hash/status.
                anterior = anteriores.get(nome, {})
                from usuarios_admin import CAMPOS
                registro = {**{k: anterior[k] for k in CAMPOS if k in anterior}, **registro}
                gravar(conexao, nome, registro)
            for nome in anteriores.keys() - dados.keys():
                conexao.execute("DELETE FROM usuarios WHERE nome=?", (nome,))

    def identificar(self, token: str) -> str | None:
        """Devolve o nome do usuário dono do token, ou None se não existe ou foi revogado."""
        h = _hash_token(token)
        with _abrir(self.caminho) as conexao:
            row = conexao.execute(
                "SELECT nome FROM usuarios "
                "WHERE json_extract(dados, '$.hash') = ? AND status = 'ativo' "
                "AND (json_extract(dados, '$.revogado') IS NULL "
                "     OR json_extract(dados, '$.revogado') = 0)",
                (h,),
            ).fetchone()
        return row[0] if row else None

    def ativos(self) -> list[str]:
        return [nome for nome, r in self.carregar().items() if not r.get("revogado") and r.get("status", "ativo") == "ativo"]


class RegistroMonitoramentos(_RegistroJSON):
    """Monitoramentos (id -> {usuario, criterio, criado_em, hashes_notificados, expira_em}).

    Mesma interface pública que a versão baseada em arquivo: carregar/atualizar/salvar/do_usuario.
    """

    _tabela = "monitoramentos"
    _coluna_chave = "id"

    def atualizar(self, alterar) -> None:
        # Reserva escrita antes de ler: objetos/processos distintos compartilham o limite.
        with self._trava, _abrir(self.caminho) as conexao, conexao:
            conexao.execute('BEGIN IMMEDIATE')
            dados = {mid: json.loads(valor) for mid, valor in conexao.execute('SELECT id,dados FROM monitoramentos')}
            if alterar(dados) is False:
                return
            conexao.execute('DELETE FROM monitoramentos')
            conexao.executemany('INSERT INTO monitoramentos(id,dados) VALUES (?,?)',
                               [(mid, json.dumps(mon)) for mid, mon in dados.items()])

    def do_usuario(self, usuario: str) -> dict:
        return {i: m for i, m in self.carregar().items() if m.get("usuario") == usuario}


# --- Clientes e casos: fundação para as fases seguintes (CRUD, timeline, OAB, Google) -----


def _dobrar_nome(texto):
    import nomes
    return nomes.dobrar(texto)


class RegistroClientesCasos:
    """CRUD mínimo de clientes e casos/pastas, usado a partir da Fase 1.

    Um caso pertence a um cliente e pode abranger vários números de processo
    (caso_processos). Criado aqui, na Fase 0, só para o esquema já nascer completo;
    as telas do painel web que o usam vêm na Fase 1.
    """

    def __init__(self, caminho: str | Path) -> None:
        self.caminho = Path(caminho)
        self._trava = threading.Lock()

    # Clientes

    def criar_cliente(
        self, nome: str, cpf_cnpj: str | None, observacoes: str | None, agora, *,
        telefones: list[dict] | None = None, emails: list[dict] | None = None,
        sites: list[dict] | None = None, enderecos: list[dict] | None = None,
        detalhes: dict | None = None,
    ) -> dict:
        novo_id = uuid.uuid4().hex
        criado_em = agora().isoformat()
        detalhes = detalhes or {}
        emails_limpos = _limpar_lista_dicts(emails, ("tipo", "email"), campo_obrigatorio="email")
        sites_limpos = _limpar_lista_dicts(sites, ("site",), campo_obrigatorio="site")
        enderecos_limpos = _limpar_lista_dicts(
            enderecos, ("tipo", "cep", "rua", "numero", "bairro", "complemento", "cidade", "estado", "pais"),
        )
        primeiro_endereco = enderecos_limpos[0] if enderecos_limpos else {}
        with self._trava, _abrir(self.caminho) as conexao, conexao:
            conexao.execute(
                "INSERT INTO clientes ("
                "id, nome, cpf_cnpj, telefone, email, observacoes, criado_em, tipo_pessoa, perfil, "
                "site, endereco_rua, endereco_numero, endereco_bairro, endereco_complemento, "
                "endereco_cidade, endereco_estado, endereco_pais, rg_numero, rg_emissao, rg_emissor, "
                "ctps_numero, ctps_serie, ctps_emissao, ctps_uf, pis, estado_civil, nacionalidade, "
                "profissao, emails_json, sites_json, enderecos_json, nome_fantasia"
                ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    novo_id, nome, cpf_cnpj, None, emails_limpos[0]["email"] if emails_limpos else None,
                    observacoes, criado_em,
                    detalhes.get("tipo_pessoa") or "fisica", detalhes.get("perfil") or "cliente",
                    sites_limpos[0]["site"] if sites_limpos else None,
                    primeiro_endereco.get("rua"), primeiro_endereco.get("numero"),
                    primeiro_endereco.get("bairro"), primeiro_endereco.get("complemento"),
                    primeiro_endereco.get("cidade"), primeiro_endereco.get("estado"),
                    primeiro_endereco.get("pais"), detalhes.get("rg_numero"), detalhes.get("rg_emissao"),
                    detalhes.get("rg_emissor"), detalhes.get("ctps_numero"), detalhes.get("ctps_serie"),
                    detalhes.get("ctps_emissao"), detalhes.get("ctps_uf"), detalhes.get("pis"),
                    detalhes.get("estado_civil"), detalhes.get("nacionalidade"), detalhes.get("profissao"),
                    json.dumps(emails_limpos), json.dumps(sites_limpos), json.dumps(enderecos_limpos),
                    detalhes.get("nome_fantasia"),
                ),
            )
            self._salvar_telefones(conexao, novo_id, telefones)
        return self.obter_cliente(novo_id)

    @staticmethod
    def _salvar_telefones(conexao: sqlite3.Connection, cliente_id: str, telefones: list[dict] | None) -> None:
        """Substitui a lista de telefones do cliente e mantém clientes.telefone sincronizado com
        o primeiro item (usado pela listagem legada e pela integração Asaas)."""
        limpos = _limpar_lista_dicts(telefones, ("tipo", "telefone", "operadora"), campo_obrigatorio="telefone")
        conexao.execute("DELETE FROM cliente_telefones WHERE cliente_id = ?", (cliente_id,))
        for ordem, item in enumerate(limpos):
            conexao.execute(
                "INSERT INTO cliente_telefones (cliente_id, telefone, tipo, operadora, ordem) "
                "VALUES (?, ?, ?, ?, ?)",
                (cliente_id, item["telefone"], item.get("tipo") or None, item.get("operadora") or None, ordem),
            )
        conexao.execute(
            "UPDATE clientes SET telefone = ? WHERE id = ?",
            (limpos[0]["telefone"] if limpos else None, cliente_id),
        )

    def _telefones_do_cliente(self, conexao: sqlite3.Connection, cliente_id: str) -> list[dict]:
        cursor = conexao.execute(
            "SELECT telefone, tipo, operadora FROM cliente_telefones WHERE cliente_id = ? ORDER BY ordem",
            (cliente_id,),
        )
        return [
            {"telefone": telefone, "tipo": tipo, "operadora": operadora}
            for telefone, tipo, operadora in cursor.fetchall()
        ]

    def obter_cliente(self, cliente_id: str) -> dict | None:
        with _abrir(self.caminho) as conexao:
            linha = conexao.execute(
                "SELECT id, nome, cpf_cnpj, telefone, email, observacoes, criado_em, asaas_customer_id, "
                "tipo_pessoa, perfil, site, endereco_rua, endereco_numero, endereco_bairro, "
                "endereco_complemento, endereco_cidade, endereco_estado, endereco_pais, rg_numero, "
                "rg_emissao, rg_emissor, ctps_numero, ctps_serie, ctps_emissao, ctps_uf, pis, "
                "estado_civil, nacionalidade, profissao, emails_json, sites_json, enderecos_json "
                "FROM clientes WHERE id = ?",
                (cliente_id,),
            ).fetchone()
            if not linha:
                return None
            cliente = _linha_cliente(linha)
            cliente["nome_fantasia"] = (conexao.execute("SELECT nome_fantasia FROM clientes WHERE id = ?", (cliente_id,)).fetchone() or [None])[0]
            cliente["telefones"] = self._telefones_do_cliente(conexao, cliente_id)
            cliente["etiquetas"] = self._etiquetas_clientes(conexao).get(cliente_id, [])
            cliente.update(self._funil_clientes(conexao).get(cliente_id, self._FUNIL_VAZIO))
        return cliente

    def atualizar_cliente(
        self, cliente_id: str, nome: str, cpf_cnpj: str | None, observacoes: str | None, *,
        telefones: list[dict] | None = None, emails: list[dict] | None = None,
        sites: list[dict] | None = None, enderecos: list[dict] | None = None,
        detalhes: dict | None = None,
    ) -> dict | None:
        detalhes = detalhes or {}
        emails_limpos = _limpar_lista_dicts(emails, ("tipo", "email"), campo_obrigatorio="email")
        sites_limpos = _limpar_lista_dicts(sites, ("site",), campo_obrigatorio="site")
        enderecos_limpos = _limpar_lista_dicts(
            enderecos, ("tipo", "cep", "rua", "numero", "bairro", "complemento", "cidade", "estado", "pais"),
        )
        primeiro_endereco = enderecos_limpos[0] if enderecos_limpos else {}
        with self._trava, _abrir(self.caminho) as conexao, conexao:
            conexao.execute(
                "UPDATE clientes SET nome = ?, cpf_cnpj = ?, email = ?, observacoes = ?, "
                "tipo_pessoa = ?, perfil = ?, site = ?, endereco_rua = ?, endereco_numero = ?, "
                "endereco_bairro = ?, endereco_complemento = ?, endereco_cidade = ?, endereco_estado = ?, "
                "endereco_pais = ?, rg_numero = ?, rg_emissao = ?, rg_emissor = ?, ctps_numero = ?, "
                "ctps_serie = ?, ctps_emissao = ?, ctps_uf = ?, pis = ?, estado_civil = ?, "
                "nacionalidade = ?, profissao = ?, emails_json = ?, sites_json = ?, enderecos_json = ?, "
                "nome_fantasia = ? WHERE id = ?",
                (
                    nome, cpf_cnpj, emails_limpos[0]["email"] if emails_limpos else None, observacoes,
                    detalhes.get("tipo_pessoa") or "fisica", detalhes.get("perfil") or "cliente",
                    sites_limpos[0]["site"] if sites_limpos else None,
                    primeiro_endereco.get("rua"), primeiro_endereco.get("numero"),
                    primeiro_endereco.get("bairro"), primeiro_endereco.get("complemento"),
                    primeiro_endereco.get("cidade"), primeiro_endereco.get("estado"),
                    primeiro_endereco.get("pais"), detalhes.get("rg_numero"), detalhes.get("rg_emissao"),
                    detalhes.get("rg_emissor"), detalhes.get("ctps_numero"), detalhes.get("ctps_serie"),
                    detalhes.get("ctps_emissao"), detalhes.get("ctps_uf"), detalhes.get("pis"),
                    detalhes.get("estado_civil"), detalhes.get("nacionalidade"), detalhes.get("profissao"),
                    json.dumps(emails_limpos), json.dumps(sites_limpos), json.dumps(enderecos_limpos),
                    detalhes.get("nome_fantasia"), cliente_id,
                ),
            )
            self._salvar_telefones(conexao, cliente_id, telefones)
        return self.obter_cliente(cliente_id)

    def buscar_cliente_por_documento(self, digitos: str, exceto_id: str | None = None) -> dict | None:
        """Cliente com o mesmo CPF/CNPJ (comparando só os dígitos), para evitar cadastro duplicado."""
        if not digitos:
            return None
        with _abrir(self.caminho) as conexao:
            linha = conexao.execute(
                "SELECT id, nome FROM clientes WHERE replace(replace(replace(replace(coalesce(cpf_cnpj, ''), "
                "'.', ''), '-', ''), '/', ''), ' ', '') = ? AND id != ? LIMIT 1",
                (digitos, exceto_id or ""),
            ).fetchone()
        return {"id": linha[0], "nome": linha[1]} if linha else None

    def buscar_cliente_por_nome(self, nome: str) -> dict | None:
        """Casamento exato (sem diferenciar maiúsculas) - usado para não duplicar cliente quando
        a mesma parte aparece em casos/publicações diferentes."""
        with _abrir(self.caminho) as conexao:
            linha = conexao.execute(
                "SELECT id, nome, cpf_cnpj, telefone, email, observacoes, criado_em, asaas_customer_id, "
                "tipo_pessoa, perfil, site, endereco_rua, endereco_numero, endereco_bairro, "
                "endereco_complemento, endereco_cidade, endereco_estado, endereco_pais, rg_numero, "
                "rg_emissao, rg_emissor, ctps_numero, ctps_serie, ctps_emissao, ctps_uf, pis, "
                "estado_civil, nacionalidade, profissao, emails_json, sites_json, enderecos_json "
                "FROM clientes WHERE lower(nome) = lower(?) LIMIT 1",
                (nome,),
            ).fetchone()
            if not linha:
                # lower() do SQLite não trata acento ("JOSÉ" x "José"): compara de novo sem acento e sem caixa.
                chave = _dobrar_nome(nome)
                achado = next((i for i, n in conexao.execute("SELECT id, nome FROM clientes") if _dobrar_nome(n) == chave), None) if chave else None
                if achado:
                    return self.obter_cliente(achado)
        return _linha_cliente(linha) if linha else None

    def listar_clientes(self) -> list[dict]:
        with _abrir(self.caminho) as conexao:
            cursor = conexao.execute(
                "SELECT id, nome, cpf_cnpj, telefone, email, observacoes, criado_em, asaas_customer_id, "
                "tipo_pessoa, perfil, site, endereco_rua, endereco_numero, endereco_bairro, "
                "endereco_complemento, endereco_cidade, endereco_estado, endereco_pais, rg_numero, "
                "rg_emissao, rg_emissor, ctps_numero, ctps_serie, ctps_emissao, ctps_uf, pis, "
                "estado_civil, nacionalidade, profissao, emails_json, sites_json, enderecos_json "
                "FROM clientes ORDER BY nome"
            )
            etiquetas = self._etiquetas_clientes(conexao)
            funil = self._funil_clientes(conexao)
            return [{**_linha_cliente(linha), "etiquetas": etiquetas.get(linha[0], []), **funil.get(linha[0], self._FUNIL_VAZIO)} for linha in cursor.fetchall()]

    @staticmethod
    def _funil_clientes(conexao):
        return {
            i: {"estagio": e, "origem": o, "origem_detalhe": d}
            for i, e, o, d in conexao.execute("SELECT cliente_id, estagio, origem, origem_detalhe FROM cliente_funil")
        }

    _FUNIL_VAZIO = {"estagio": None, "origem": None, "origem_detalhe": None}

    def funil_catalogo(self) -> dict:
        with _abrir(self.caminho) as conexao:
            return {
                nome: [{"chave": c, "nome": n} for c, n in conexao.execute(f"SELECT chave, nome FROM funil_{nome} ORDER BY ordem")]
                for nome in ("estagios", "origens")
            }

    def salvar_funil_catalogo(self, dados) -> dict:
        """Substitui as listas de estágios e origens. Item sem chave (ou com chave desconhecida) é novo;
        não dá para remover um item que algum contato ainda usa."""
        if not isinstance(dados, dict):
            raise ValueError("Informe um objeto JSON.")
        with self._trava, _abrir(self.caminho) as conexao, conexao:
            for lista, coluna in (("estagios", "estagio"), ("origens", "origem")):
                if lista not in dados:
                    continue
                itens = dados[lista]
                if not isinstance(itens, list) or not 1 <= len(itens) <= 30:
                    raise ValueError(f"A lista de {lista} deve ter de 1 a 30 itens.")
                tabela = f"funil_{lista}"
                existentes = {c for (c,) in conexao.execute(f"SELECT chave FROM {tabela}")}
                novos, vistos = [], set()
                for item in itens:
                    nome = item.get("nome") if isinstance(item, dict) else None
                    nome = nome.strip() if isinstance(nome, str) else ""
                    if not 1 <= len(nome) <= 40 or any(ord(c) < 32 for c in nome):
                        raise ValueError("Cada nome deve ter de 1 a 40 caracteres.")
                    if nome.casefold() in vistos:
                        raise ValueError(f"Nome repetido: {nome}.")
                    vistos.add(nome.casefold())
                    chave = item.get("chave") if item.get("chave") in existentes else None
                    if chave is None:
                        base = re.sub(r"[^a-z0-9]+", "_", unicodedata.normalize("NFKD", nome).encode("ascii", "ignore").decode().lower()).strip("_") or "item"
                        chave, n = base, 2
                        while chave in existentes or chave in {c for c, _ in novos}:
                            chave, n = f"{base}_{n}", n + 1
                    novos.append((chave, nome))
                for chave in existentes - {c for c, _ in novos}:
                    (usos,) = conexao.execute(f"SELECT COUNT(*) FROM cliente_funil WHERE {coluna} = ?", (chave,)).fetchone()
                    if usos:
                        nome = conexao.execute(f"SELECT nome FROM {tabela} WHERE chave = ?", (chave,)).fetchone()[0]
                        raise ValueError(f"'{nome}' está em uso por {usos} contato(s). Troque o estágio/origem deles antes de remover.")
                conexao.execute(f"DELETE FROM {tabela}")
                conexao.executemany(f"INSERT INTO {tabela} (chave, nome, ordem) VALUES (?, ?, ?)", [(c, n, i) for i, (c, n) in enumerate(novos)])
        return self.funil_catalogo()

    def validar_funil(self, estagio, origem) -> None:
        with _abrir(self.caminho) as conexao:
            for valor, tabela, rotulo in ((estagio, "funil_estagios", "Estágio"), (origem, "funil_origens", "Origem")):
                if valor and not conexao.execute(f"SELECT 1 FROM {tabela} WHERE chave = ?", (valor,)).fetchone():
                    raise ValueError(f"{rotulo} inválido(a).")

    def definir_funil(self, cliente_id: str, estagio, origem, detalhe) -> None:
        estagio, origem = estagio or None, origem or None
        detalhe = (detalhe or "").strip()[:200] or None
        self.validar_funil(estagio, origem)
        with self._trava, _abrir(self.caminho) as conexao, conexao:
            conexao.execute(
                "INSERT INTO cliente_funil (cliente_id, estagio, origem, origem_detalhe) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(cliente_id) DO UPDATE SET estagio = excluded.estagio, origem = excluded.origem, "
                "origem_detalhe = excluded.origem_detalhe",
                (cliente_id, estagio, origem, detalhe),
            )

    @staticmethod
    def _etiquetas_clientes(conexao):
        resultado = {}
        for cliente_id, nome in conexao.execute(
            "SELECT ce.cliente_id, e.nome FROM cliente_etiquetas ce "
            "JOIN etiquetas_clientes e ON e.chave = ce.etiqueta_chave ORDER BY e.chave"
        ):
            resultado.setdefault(cliente_id, []).append(nome)
        return resultado

    def clientes_em_massa(self, dados):
        """Prévia ou confirmação atômica; nunca substitui o cadastro completo."""
        if not isinstance(dados, dict):
            raise ValueError("Informe um objeto JSON.")
        ids, acao = dados.get("ids"), dados.get("acao")
        if not isinstance(ids, list) or not 1 <= len(ids) <= 200 or any(not isinstance(i, str) or not i or len(i) > 128 for i in ids):
            raise ValueError("Selecione de 1 a 200 clientes.")
        if len(set(ids)) != len(ids):
            raise ValueError("A seleção contém clientes repetidos.")
        if acao not in ("perfil", "aplicar_etiquetas", "remover_etiquetas"):
            raise ValueError("Ação inválida.")
        confirmar = dados.get("confirmar", False)
        if not isinstance(confirmar, bool):
            raise ValueError("Confirmação inválida.")
        perfil = dados.get("perfil")
        if acao == "perfil" and perfil not in ("cliente", "contato"):
            raise ValueError("Escolha o perfil Contato ou Cliente.")
        etiquetas = normalizar_etiquetas(dados.get("etiquetas")) if acao != "perfil" else {}
        esperado = dados.get("esperado")
        if confirmar and (not isinstance(esperado, dict) or set(esperado) != set(ids)):
            raise ValueError("Revise os clientes antes de confirmar.")
        with self._trava, _abrir(self.caminho) as conexao, conexao:
            conexao.execute("BEGIN IMMEDIATE")
            catalogo = dict(conexao.execute("SELECT chave, nome FROM etiquetas_clientes"))
            etiquetas = {chave: catalogo.get(chave, nome) for chave, nome in etiquetas.items()}
            todas = self._etiquetas_clientes(conexao)
            mudancas, estado = [], {}
            for cliente_id in ids:
                linha = conexao.execute("SELECT nome, perfil FROM clientes WHERE id = ?", (cliente_id,)).fetchone()
                if not linha:
                    raise ValueError("Um ou mais clientes não estão disponíveis. Atualize a lista.")
                nome, perfil_atual = linha
                atuais = todas.get(cliente_id, [])
                atual = perfil_atual if acao == "perfil" else atuais
                if confirmar and esperado[cliente_id] != atual:
                    raise ConflitoClientesLote("Os dados mudaram desde a prévia. Volte e revise novamente; nenhuma alteração foi aplicada.")
                estado[cliente_id] = atual
                if acao == "perfil":
                    depois = perfil
                else:
                    mapa = {n.casefold(): n for n in atuais}
                    if acao == "aplicar_etiquetas":
                        mapa.update(etiquetas)
                    else:
                        mapa = {k: v for k, v in mapa.items() if k not in etiquetas}
                    if len(mapa) > 20:
                        raise ValueError("Um cliente excederia o limite de 20 etiquetas. Nenhuma alteração foi aplicada.")
                    depois = [mapa[k] for k in sorted(mapa)]
                mudancas.append({"id": cliente_id, "nome": nome, "atual": atual, "depois": depois, "alterado": atual != depois})
            if confirmar:
                for item in mudancas:
                    if not item["alterado"]:
                        continue
                    if acao == "perfil":
                        conexao.execute("UPDATE clientes SET perfil = ? WHERE id = ?", (perfil, item["id"]))
                    else:
                        conexao.execute("DELETE FROM cliente_etiquetas WHERE cliente_id = ?", (item["id"],))
                        for nome in item["depois"]:
                            chave = nome.casefold()
                            conexao.execute("INSERT OR IGNORE INTO etiquetas_clientes (chave, nome) VALUES (?, ?)", (chave, nome))
                            conexao.execute("INSERT INTO cliente_etiquetas (cliente_id, etiqueta_chave) VALUES (?, ?)", (item["id"], chave))
            alterados = sum(m["alterado"] for m in mudancas)
            return {"confirmado": confirmar, "alterados": alterados, "sem_alteracao": len(ids) - alterados,
                    "mudancas": mudancas, "esperado": estado}

    def definir_asaas_customer_id(self, cliente_id: str, asaas_customer_id: str) -> dict | None:
        """Guarda o customer_id devolvido pela Asaas ao cadastrar o cliente lá, pra não
        recriá-lo a cada cobrança nova."""
        with self._trava, _abrir(self.caminho) as conexao, conexao:
            cursor = conexao.execute(
                "UPDATE clientes SET asaas_customer_id = ? WHERE id = ?",
                (asaas_customer_id, cliente_id),
            )
            if cursor.rowcount == 0:
                return None
        return self.obter_cliente(cliente_id)

    def excluir_cliente(self, cliente_id: str) -> bool:
        """Devolve True se excluiu, False se o id não existia. Levanta sqlite3.IntegrityError
        (não tratado aqui) se o cliente ainda for cliente_id principal de algum caso ou estiver
        em caso_clientes - quem chama decide a mensagem (ver _cliente_detalhe em server.py)."""
        with self._trava, _abrir(self.caminho) as conexao, conexao:
            cursor = conexao.execute("DELETE FROM clientes WHERE id = ?", (cliente_id,))
            return cursor.rowcount > 0

    # Casos

    _ACESSOS_VALIDOS = ("equipe", "publico", "privado")

    def criar_caso(
        self, cliente_id: str, titulo: str | None, responsavel: str | None,
        numeros_processo: list[str], agora, clientes_adicionais: list[str] | None = None,
        acao: str | None = None, foro: str | None = None,
        pasta: str | None = None, acesso: str | None = None, status: str = "ativo",
    ) -> dict:
        numeros_processo = normalizar_numero_processo(numeros_processo)
        if status not in ("ativo", "rascunho"):
            raise ValueError("Situação inválida.")
        if acesso and acesso not in self._ACESSOS_VALIDOS:
            raise ValueError(f"Acesso inválido: use um entre {self._ACESSOS_VALIDOS}.")
        novo_id = uuid.uuid4().hex
        criado_em = agora().isoformat()
        with self._trava, _abrir(self.caminho) as conexao, conexao:
            proximo_numero = conexao.execute("SELECT COALESCE(MAX(numero), 0) + 1 FROM casos").fetchone()[0]
            conexao.execute(
                "INSERT INTO casos (id, cliente_id, titulo, responsavel, acao, foro, status, criado_em, numero, "
                "pasta, acesso) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (novo_id, cliente_id, titulo, responsavel, acao, foro, status, criado_em, proximo_numero,
                 pasta, acesso or "equipe"),
            )
            conexao.executemany(
                "INSERT OR IGNORE INTO caso_processos (caso_id, numero_processo) VALUES (?, ?)",
                [(novo_id, numero) for numero in numeros_processo],
            )
            if clientes_adicionais:
                conexao.executemany(
                    "INSERT OR IGNORE INTO caso_clientes (caso_id, cliente_id) VALUES (?, ?)",
                    [(novo_id, cid) for cid in clientes_adicionais if cid != cliente_id],
                )
        return self.obter_caso(novo_id)

    def caso_do_numero(self, numero_processo: str) -> str | None:
        """Id de um caso (inclusive rascunho) que já tem este número de processo."""
        numeros = normalizar_numero_processo([numero_processo])
        with _abrir(self.caminho) as conexao:
            linha = conexao.execute("SELECT caso_id FROM caso_processos WHERE numero_processo = ? LIMIT 1", (numeros[0],)).fetchone() if numeros else None
        return linha[0] if linha else None

    def confirmar_rascunho(self, caso_id: str) -> bool:
        with self._trava, _abrir(self.caminho) as conexao, conexao:
            return conexao.execute("UPDATE casos SET status='ativo' WHERE id=? AND status='rascunho'", (caso_id,)).rowcount > 0

    def adicionar_processo_ao_caso(self, caso_id: str, numero_processo: str) -> None:
        numeros = normalizar_numero_processo([numero_processo])
        if not numeros:
            raise ValueError("Informe o número CNJ.")
        numero_processo = numeros[0]
        with self._trava, _abrir(self.caminho) as conexao, conexao:
            conexao.execute(
                "INSERT OR IGNORE INTO caso_processos (caso_id, numero_processo) VALUES (?, ?)",
                (caso_id, numero_processo),
            )

    _CAMPOS_CAPA = (
        "tribunal", "classe", "assuntos", "grau", "data_distribuicao", "nivel_sigilo", "nome_processo", "orgao_julgador",
        "area_direito", "magistrado", "tipo_justica", "cidade", "uf", "valor_causa", "fase", "status_processo",
        "movimentos", "partes", "advogados", "datajud", "id_orgao", "origens", "valores_fonte",
    )

    def salvar_datajud(self, numero: str, tribunal: str, instancias: list[dict]) -> None:
        """Snapshot durável completo por processo/tribunal, independente do cache."""
        with self._trava, _abrir(self.caminho) as conexao, conexao:
            conexao.execute(
                "INSERT INTO processos_datajud VALUES (?, ?, ?, ?) "
                "ON CONFLICT(numero_processo, tribunal) DO UPDATE SET "
                "instancias=excluded.instancias, atualizado_em=excluded.atualizado_em",
                (numero, tribunal.lower(), json.dumps(instancias, ensure_ascii=False), datetime.now(timezone.utc).isoformat()),
            )

    def obter_datajud(self, numero: str, tribunal: str) -> list[dict]:
        with _abrir(self.caminho) as conexao:
            linha = conexao.execute("SELECT instancias FROM processos_datajud WHERE numero_processo=? AND tribunal=?",
                                    (numero, tribunal.lower())).fetchone()
            return json.loads(linha[0]) if linha else []

    def processos_datajud_pendentes(self) -> list[tuple[str, str | None]]:
        """Todos os CNJs cadastrados ou monitorados, inclusive os sem capa."""
        with _abrir(self.caminho) as conexao:
            itens = {(n, t) for n, t in conexao.execute(
                "SELECT p.numero_processo, c.tribunal FROM caso_processos p LEFT JOIN caso_processo_capa c "
                "ON c.caso_id=p.caso_id AND c.numero_processo=p.numero_processo WHERE c.tribunal IS NULL")}
            for (dados,) in conexao.execute("SELECT dados FROM monitoramentos"):
                criterio = json.loads(dados).get("criterio") or {}
                if criterio.get("numero_processo"):
                    itens.add((criterio["numero_processo"], criterio.get("sigla_tribunal")))
            return sorted(itens, key=lambda item: (item[0], item[1] or ""))

    def capas_vinculadas(self) -> list[dict]:
        """Processos cuja capa já foi preenchida ao menos uma vez a partir de um tribunal
        (coluna `tribunal` não nula) - são os candidatos ao job de atualização automática de
        movimentos (Fase 1 do roadmap de buscas), que precisa saber em qual tribunal consultar."""
        with _abrir(self.caminho) as conexao:
            cursor = conexao.execute(
                "SELECT caso_id, numero_processo, tribunal FROM caso_processo_capa WHERE tribunal IS NOT NULL"
            )
            return [
                {"caso_id": caso_id, "numero_processo": numero, "tribunal": tribunal}
                for caso_id, numero, tribunal in cursor.fetchall()
            ]

    def obter_capa_processo(self, caso_id: str, numero_processo: str) -> dict | None:
        with _abrir(self.caminho) as conexao:
            linha = conexao.execute(
                f"SELECT {', '.join(self._CAMPOS_CAPA)}, atualizado_em, consultado_em, editado_em FROM caso_processo_capa "
                "WHERE caso_id = ? AND numero_processo = ?",
                (caso_id, numero_processo),
            ).fetchone()
            if not linha:
                return None
            capa = dict(zip((*self._CAMPOS_CAPA, "atualizado_em", "consultado_em", "editado_em"), linha))
            for campo in ("assuntos", "movimentos", "partes", "advogados", "datajud"):
                capa[campo] = json.loads(capa[campo]) if capa[campo] else []
            for campo in ("origens", "valores_fonte"):
                capa[campo] = json.loads(capa[campo]) if capa[campo] else {}
            capa["movimentos"] = _sem_movimentos_repetidos(capa["movimentos"])  # capas gravadas antes da limpeza
            if capa.get("tribunal") and not capa["datajud"]:
                linha_datajud = conexao.execute(
                    "SELECT instancias FROM processos_datajud WHERE numero_processo=? AND tribunal=?",
                    (numero_processo, capa["tribunal"].lower())).fetchone()
                if linha_datajud:
                    capa["datajud"] = json.loads(linha_datajud[0])
            return capa

    def salvar_capa_processo(self, caso_id: str, numero_processo: str, agora, *, manual: bool = False, **campos) -> dict:
        """Upsert parcial: só grava os campos passados em `campos` (os demais mantêm o valor
        atual, ou ficam NULL na primeira gravação). Usado tanto pelo preenchimento automático
        (DataJud/DJEN, via consultar_processo_unificado) quanto pela edição manual."""
        invalidos = set(campos) - set(self._CAMPOS_CAPA)
        if invalidos:
            raise ValueError(f"Campos inválidos para capa de processo: {sorted(invalidos)}")
        atualizado_em = agora().isoformat()
        carimbo = "editado_em" if manual else "consultado_em"
        with self._trava, _abrir(self.caminho) as conexao, conexao:
            linha = conexao.execute(
                "SELECT origens, valores_fonte FROM caso_processo_capa WHERE caso_id = ? AND numero_processo = ?",
                (caso_id, numero_processo),
            ).fetchone()
            origens = json.loads(linha[0]) if linha and linha[0] else {}
            valores_fonte = json.loads(linha[1]) if linha and linha[1] else {}
            gravar = dict(campos)
            if manual:
                gravar.pop("origens", None)
                gravar.pop("valores_fonte", None)
                for campo, valor in list(gravar.items()):
                    if valor is None or valor == "":
                        origens.pop(campo, None)
                        if campo in valores_fonte:
                            vf = valores_fonte.pop(campo)
                            gravar[campo] = vf.get("valor")
                            if vf.get("origem"):
                                origens[campo] = vf["origem"]
                    else:
                        origens[campo] = "manual"
            else:
                novas = dict(gravar.pop("origens", None) or {})
                gravar.pop("valores_fonte", None)
                for campo, valor in list(gravar.items()):
                    if origens.get(campo) == "manual":
                        del gravar[campo]
                        valores_fonte[campo] = {"valor": valor, "origem": novas.get(campo)}
                    else:
                        if campo in novas:
                            origens[campo] = novas[campo]
                        valores_fonte.pop(campo, None)
            gravar["origens"] = origens
            gravar["valores_fonte"] = valores_fonte
            if gravar.get("movimentos") is not None:
                gravar["movimentos"] = _sem_movimentos_repetidos(gravar["movimentos"])
            for campo in ("assuntos", "movimentos", "partes", "advogados", "datajud", "origens", "valores_fonte"):
                if gravar.get(campo) is not None:
                    gravar[campo] = json.dumps(gravar[campo])
            conexao.execute(
                f"INSERT INTO caso_processo_capa (caso_id, numero_processo, atualizado_em, {carimbo}) VALUES (?, ?, ?, ?) "
                f"ON CONFLICT (caso_id, numero_processo) DO UPDATE SET atualizado_em = excluded.atualizado_em, {carimbo} = excluded.{carimbo}",
                (caso_id, numero_processo, atualizado_em, atualizado_em),
            )
            if gravar:
                sets = ", ".join(f"{campo} = ?" for campo in gravar)
                conexao.execute(
                    f"UPDATE caso_processo_capa SET {sets} WHERE caso_id = ? AND numero_processo = ?",
                    (*gravar.values(), caso_id, numero_processo),
                )
        return self.obter_capa_processo(caso_id, numero_processo)

    def obter_caso(self, caso_id: str) -> dict | None:
        with _abrir(self.caminho) as conexao:
            linha = conexao.execute(
                "SELECT id, cliente_id, titulo, responsavel, status, drive_pasta_id, "
                "criado_em, acao, foro, autor, reu, advogados, desfecho, numero, pasta, acesso "
                "FROM casos WHERE id = ?",
                (caso_id,),
            ).fetchone()
            if not linha:
                return None
            mov = _ultimas_movimentacoes(conexao, [str(caso_id)]).get(str(caso_id), (None, None))
            return {
                **_linha_caso(linha),
                "processos": self._processos_do_caso(conexao, caso_id),
                "clientes_adicionais": self._clientes_adicionais_do_caso(conexao, caso_id),
                "polos": self._polos_dos_casos(conexao, {caso_id: linha[1]}).get(caso_id, []),
                "ultima_movimentacao_data": mov[0],
                "ultima_movimentacao_descricao": mov[1] or None,
            }

    def atualizar_caso(
        self, caso_id: str, titulo: str | None, responsavel: str | None,
        acao: str | None, foro: str | None, autor: str | None, reu: str | None,
        advogados: str | None, numeros_processo: list[str] | None = None,
        desfecho: str | None = None, pasta: str | None = None, acesso: str | None = None,
    ) -> dict | None:
        if numeros_processo is not None:
            numeros_processo = normalizar_numero_processo(numeros_processo)
        if acesso and acesso not in self._ACESSOS_VALIDOS:
            raise ValueError(f"Acesso inválido: use um entre {self._ACESSOS_VALIDOS}.")
        with self._trava, _abrir(self.caminho) as conexao, conexao:
            cursor = conexao.execute("SELECT 1 FROM casos WHERE id = ?", (caso_id,))
            if cursor.fetchone() is None:
                return None
            conexao.execute(
                "UPDATE casos SET titulo=?, responsavel=?, acao=?, foro=?, autor=?, reu=?, advogados=?, desfecho=?, "
                "pasta=?, acesso=? WHERE id = ?",
                (titulo, responsavel, acao, foro, autor, reu, advogados, desfecho or None,
                 pasta, acesso or "equipe", caso_id),
            )
            if numeros_processo is not None:
                existentes = {r[0] for r in conexao.execute("SELECT numero_processo FROM caso_processos WHERE caso_id = ?", (caso_id,))}
                conexao.executemany(
                    "DELETE FROM caso_processos WHERE caso_id = ? AND numero_processo = ?",
                    [(caso_id, n) for n in existentes - set(numeros_processo)],
                )
                conexao.executemany(
                    "INSERT OR IGNORE INTO caso_processos (caso_id, numero_processo) VALUES (?, ?)",
                    [(caso_id, n) for n in numeros_processo],
                )
        return self.obter_caso(caso_id)

    def listar_casos(self, situacao: str = "ativos") -> list[dict]:
        """"ativos" (padrão): tudo menos rascunhos do autocadastro, que ficam fora de listas, buscas e alertas até
        alguém confirmar; "rascunhos": só eles; "todos": os dois."""
        filtro = {"ativos": "WHERE status <> 'rascunho' ", "rascunhos": "WHERE status = 'rascunho' ", "todos": ""}[situacao]
        with _abrir(self.caminho) as conexao:
            linhas = conexao.execute(
                "SELECT id, cliente_id, titulo, responsavel, status, drive_pasta_id, "
                "criado_em, acao, foro, autor, reu, advogados, desfecho, numero, pasta, acesso "
                "FROM casos " + filtro + "ORDER BY criado_em DESC"
            ).fetchall()
            if not linhas:
                return []

            ids = [str(linha[0]) for linha in linhas]
            ph = ",".join("?" * len(ids))

            processos_map: dict[str, list[str]] = {i: [] for i in ids}
            for caso_id, numero in conexao.execute(
                f"SELECT caso_id, numero_processo FROM caso_processos WHERE caso_id IN ({ph})", ids
            ):
                processos_map[str(caso_id)].append(numero)

            clientes_add_map: dict[str, list[str]] = {i: [] for i in ids}
            for caso_id, cliente_id in conexao.execute(
                f"SELECT caso_id, cliente_id FROM caso_clientes WHERE caso_id IN ({ph})", ids
            ):
                clientes_add_map[str(caso_id)].append(str(cliente_id))

            ultima_mov_map: dict[str, str] = {}
            for caso_id, max_criado in conexao.execute(
                f"SELECT caso_id, MAX(criado_em) FROM caso_eventos WHERE caso_id IN ({ph}) GROUP BY caso_id",
                ids,
            ):
                if max_criado:
                    ultima_mov_map[str(caso_id)] = max_criado

            monitorado_set: set[str] = set()
            for (caso_id,) in conexao.execute(
                f"SELECT DISTINCT caso_id FROM publicacoes_capturadas WHERE caso_id IN ({ph})", ids
            ):
                monitorado_set.add(str(caso_id))

            # Resumos para a lista de Processos: próximo compromisso, publicações a revisar e a
            # última movimentação conhecida (DataJud na capa ou publicação vinculada).
            proximo_map: dict[str, dict] = {}
            for caso_id, aid, tipo, titulo, data, hora in conexao.execute(
                f"SELECT caso_id, id, tipo, titulo, data, hora FROM caso_atividades WHERE caso_id IN ({ph}) "
                "AND status != 'concluida' AND coalesce(data, '') != '' "
                "ORDER BY data ASC, hora IS NULL, hora ASC, id ASC", ids,
            ):
                proximo_map.setdefault(str(caso_id), {"id": aid, "tipo": tipo, "titulo": titulo, "data": data, "hora": hora})

            revisar_map: dict[str, int] = {
                str(caso_id): qtd for caso_id, qtd in conexao.execute(
                    f"SELECT caso_id, COUNT(*) FROM publicacoes_capturadas WHERE caso_id IN ({ph}) "
                    "AND status = 'nao_tratada' GROUP BY caso_id", ids)
            }

            movimento_map = _ultimas_movimentacoes(conexao, ids)

            polos_map = self._polos_dos_casos(conexao, {str(linha[0]): linha[1] for linha in linhas})
            return [
                {
                    **_linha_caso(linha),
                    "processos": processos_map[str(linha[0])],
                    "clientes_adicionais": clientes_add_map[str(linha[0])],
                    "polos": polos_map.get(str(linha[0]), []),
                    "ultima_movimentacao": ultima_mov_map.get(str(linha[0])) or linha[6],
                    "monitorado": str(linha[0]) in monitorado_set,
                    "proximo_compromisso": proximo_map.get(str(linha[0])),
                    "publicacoes_a_revisar": revisar_map.get(str(linha[0]), 0),
                    "ultima_movimentacao_data": movimento_map.get(str(linha[0]), (None, None))[0],
                    "ultima_movimentacao_descricao": movimento_map.get(str(linha[0]), (None, None))[1] or None,
                }
                for linha in linhas
            ]

    def definir_responsavel_se_vazio(self, caso_id: str, responsavel: str) -> bool:
        """Preenche o responsável só se o processo ainda não tem um (a checagem e a gravação são uma única instrução,
        então nada que alguém acabou de definir é sobrescrito). Devolve True se gravou."""
        with self._trava, _abrir(self.caminho) as conexao, conexao:
            cursor = conexao.execute(
                "UPDATE casos SET responsavel = ? WHERE id = ? AND (responsavel IS NULL OR trim(responsavel) = '')",
                (responsavel, caso_id))
            return cursor.rowcount > 0

    def excluir_caso(self, caso_id: str) -> bool:
        """Remove o caso e tudo que depende dele (processos, clientes adicionais, linha do
        tempo). Publicações já capturadas (aba "Publicações por OAB") que apontavam pra este
        caso voltam a "não tratada" em vez de serem apagadas - a publicação em si continua
        existindo, só perde o vínculo. Devolve True se excluiu, False se o id não existia."""
        with self._trava, _abrir(self.caminho) as conexao, conexao:
            conexao.execute("BEGIN IMMEDIATE")
            if conexao.execute("SELECT 1 FROM atividade_agenda WHERE caso_id = ? AND estado <> 'cancelado'", (caso_id,)).fetchone():
                raise ConflitoAgenda("Cancele os vínculos de agenda e aguarde a confirmação antes de excluir o processo.")
            cursor = conexao.execute("SELECT 1 FROM casos WHERE id = ?", (caso_id,))
            if cursor.fetchone() is None:
                return False
            # Registros que não se apagam em silêncio: lançamentos financeiros (a chave estrangeira os
            # protege, mas o erro virava um 500 genérico) e horas lançadas.
            def quantos(tabela: str) -> int:
                existe = conexao.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (tabela,)).fetchone()
                return conexao.execute(f"SELECT count(*) FROM {tabela} WHERE caso_id = ?", (caso_id,)).fetchone()[0] if existe else 0
            pendencias = []
            if (n := quantos("lancamentos_financeiros")):
                pendencias.append(f"{n} {'lançamento financeiro' if n == 1 else 'lançamentos financeiros'} (em Financeiro)")
            if (n := quantos("horas_lancamentos")):
                pendencias.append(f"{n} {'lançamento de horas' if n == 1 else 'lançamentos de horas'} (em Horas)")
            if pendencias:
                raise ConflitoCaso("Este processo ainda tem " + " e ".join(pendencias)
                                   + ". Exclua ou mova esses registros antes de excluir o processo.")
            # Dados derivados que não valem sem o processo: somem junto (as tabelas de horas e de regras
            # são criadas sob demanda, então só limpa as que existem).
            for tabela in ("atividade_ciencia", "horas_cronometro", "regra_prazo_decisoes"):
                if conexao.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (tabela,)).fetchone():
                    conexao.execute(f"DELETE FROM {tabela} WHERE caso_id = ?", (caso_id,))
            conexao.execute(
                "UPDATE publicacoes_capturadas SET caso_id = NULL, status = 'nao_tratada' "
                "WHERE caso_id = ?",
                (caso_id,),
            )
            conexao.execute("DELETE FROM caso_atividades WHERE caso_id = ?", (caso_id,))
            conexao.execute("DELETE FROM caso_eventos WHERE caso_id = ?", (caso_id,))
            conexao.execute("DELETE FROM caso_clientes WHERE caso_id = ?", (caso_id,))
            conexao.execute("DELETE FROM caso_polos WHERE caso_id = ?", (caso_id,))
            conexao.execute("DELETE FROM caso_processos WHERE caso_id = ?", (caso_id,))
            # caso_vinculos usa ON DELETE CASCADE, mas SQLite não executa CASCADE por padrão
            # sem PRAGMA foreign_keys=ON (que não ativamos globalmente). Remove manualmente.
            conexao.execute(
                "DELETE FROM caso_vinculos WHERE caso_id = ? OR caso_vinculado_id = ?",
                (caso_id, caso_id),
            )
            conexao.execute("DELETE FROM casos WHERE id = ?", (caso_id,))
            return True

    # Vínculos entre casos

    def listar_vinculos_do_caso(self, caso_id: str) -> list[dict]:
        """Retorna todos os casos vinculados a `caso_id`, independente de qual lado da relação
        este caso ocupa. Cada item inclui dados básicos do caso vinculado e o tipo do vínculo."""
        with _abrir(self.caminho) as conexao:
            cursor = conexao.execute(
                """
                SELECT
                    CASE WHEN v.caso_id = ? THEN v.caso_vinculado_id ELSE v.caso_id END AS outro_id,
                    v.tipo,
                    c.titulo,
                    c.acao,
                    c.status,
                    cli.nome AS cliente_nome,
                    v.criado_em
                FROM caso_vinculos v
                JOIN casos c
                    ON c.id = CASE WHEN v.caso_id = ? THEN v.caso_vinculado_id ELSE v.caso_id END
                LEFT JOIN clientes cli ON cli.id = c.cliente_id
                WHERE v.caso_id = ? OR v.caso_vinculado_id = ?
                ORDER BY v.criado_em ASC
                """,
                (caso_id, caso_id, caso_id, caso_id),
            )
            return [
                {
                    "caso_id": linha[0],
                    "tipo": linha[1],
                    "titulo": linha[2],
                    "acao": linha[3],
                    "status": linha[4],
                    "cliente_nome": linha[5],
                    "criado_em": linha[6],
                }
                for linha in cursor.fetchall()
            ]

    def adicionar_vinculo(self, caso_id: str, caso_vinculado_id: str, tipo: str, agora) -> dict | None:
        """Cria o vínculo entre dois casos. Devolve o vínculo criado, ou None se algum dos
        casos não existe. Levanta ValueError se caso_id == caso_vinculado_id ou se o vínculo
        já existe em qualquer direção."""
        if caso_id == caso_vinculado_id:
            raise ValueError("Um caso não pode ser vinculado a si mesmo.")
        with self._trava, _abrir(self.caminho) as conexao, conexao:
            ids = {
                r[0] for r in conexao.execute(
                    "SELECT id FROM casos WHERE id IN (?, ?)", (caso_id, caso_vinculado_id)
                )
            }
            if caso_id not in ids or caso_vinculado_id not in ids:
                return None
            # Impede duplicata em qualquer direção antes de tentar inserir.
            existe = conexao.execute(
                "SELECT 1 FROM caso_vinculos WHERE (caso_id=? AND caso_vinculado_id=?) "
                "OR (caso_id=? AND caso_vinculado_id=?)",
                (caso_id, caso_vinculado_id, caso_vinculado_id, caso_id),
            ).fetchone()
            if existe:
                raise ValueError("Este vínculo já existe.")
            conexao.execute(
                "INSERT INTO caso_vinculos (caso_id, caso_vinculado_id, tipo, criado_em) "
                "VALUES (?, ?, ?, ?)",
                (caso_id, caso_vinculado_id, tipo, agora().isoformat()),
            )
        vinculos = self.listar_vinculos_do_caso(caso_id)
        return next((v for v in vinculos if v["caso_id"] == caso_vinculado_id), None)

    def remover_vinculo(self, caso_id: str, caso_vinculado_id: str) -> bool:
        """Remove o vínculo entre dois casos (em qualquer direção). Devolve True se removeu."""
        with self._trava, _abrir(self.caminho) as conexao, conexao:
            cursor = conexao.execute(
                "DELETE FROM caso_vinculos WHERE (caso_id=? AND caso_vinculado_id=?) "
                "OR (caso_id=? AND caso_vinculado_id=?)",
                (caso_id, caso_vinculado_id, caso_vinculado_id, caso_id),
            )
            return cursor.rowcount > 0

    _COLUNAS_ATIVIDADE = "id, caso_id, tipo, titulo, data, hora, status, observacoes, responsavel, criado_em, origem_djen_hash, meet_url"

    def gravar_meet_atividade(self, caso_id: str, aid: int, url: str) -> None:
        with self._trava, _abrir(self.caminho) as conexao, conexao:
            conexao.execute("UPDATE caso_atividades SET meet_url = ? WHERE id = ? AND caso_id = ?", (url, aid, caso_id))

    def atividades_por_ids(self, ids: list[int]) -> list[dict]:
        """Prazos (atividades do tipo 'prazo') com esses ids, até 100, com as observações (memória do cálculo)."""
        ids = [int(i) for i in ids][:100]
        if not ids:
            return []
        with _abrir(self.caminho) as conexao:
            return [_linha_atividade(linha) for linha in conexao.execute(
                f"SELECT {self._COLUNAS_ATIVIDADE} FROM caso_atividades WHERE tipo = 'prazo' AND id IN ({','.join('?' * len(ids))})", ids)]

    def listar_atividades(self, caso_id: str) -> list[dict]:
        """Atividades do caso, cada uma com o resumo do checklist ({total, concluidos} ou None)."""
        with _abrir(self.caminho) as conexao:
            cursor = conexao.execute(
                f"SELECT {self._COLUNAS_ATIVIDADE} "
                "FROM caso_atividades WHERE caso_id = ? ORDER BY data ASC, criado_em ASC",
                (caso_id,),
            )
            atividades = [_linha_atividade(linha) for linha in cursor.fetchall()]
            resumo = {
                aid: {"total": total, "concluidos": concluidos or 0}
                for aid, total, concluidos in conexao.execute(
                    "SELECT i.atividade_id, COUNT(*), SUM(i.concluido) FROM atividade_checklist_itens i "
                    "JOIN caso_atividades a ON a.id = i.atividade_id WHERE a.caso_id = ? GROUP BY i.atividade_id",
                    (caso_id,),
                )
            }
        for atividade in atividades:
            atividade["checklist"] = resumo.get(atividade["id"])
        return atividades

    # ── Preferências por usuário (favoritos e histórico) ──
    CHAVES_PREFERENCIA = ("favoritos_casos", "favoritos_consultas", "historico_consultas")

    def obter_preferencias(self, usuario: str) -> dict:
        """Todas as preferências do usuário: {chave: valor}. Chaves sem registro ficam de fora."""
        with _abrir(self.caminho) as conexao:
            linhas = conexao.execute(
                "SELECT chave, valor FROM preferencias_usuario WHERE usuario = ?", (usuario,)).fetchall()
        resultado = {}
        for chave, valor in linhas:
            try:
                resultado[chave] = json.loads(valor)
            except ValueError:
                continue
        return resultado

    def salvar_preferencia(self, usuario: str, chave: str, valor, agora) -> None:
        if chave not in self.CHAVES_PREFERENCIA:
            raise ValueError("Preferência desconhecida.")
        with _abrir(self.caminho) as conexao, conexao:
            conexao.execute(
                "INSERT INTO preferencias_usuario (usuario, chave, valor, atualizado_em) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(usuario, chave) DO UPDATE SET valor = excluded.valor, atualizado_em = excluded.atualizado_em",
                (usuario, chave, json.dumps(valor, ensure_ascii=False), agora().isoformat()))

    # ── Views salvas de tabelas ──
    def listar_views_salvas(self, tela: str, usuario: str) -> list[dict]:
        """Views salvas de uma tela visíveis para o usuário (próprias ou compartilhadas)."""
        with _abrir(self.caminho) as conexao:
            linhas = conexao.execute(
                "SELECT id, tela, nome, usuario, compartilhada, estado, criado_em, atualizado_em "
                "FROM views_salvas WHERE tela = ? AND (usuario = ? OR compartilhada = 1) "
                "ORDER BY criado_em ASC, nome ASC",
                (tela, usuario),
            ).fetchall()
        resultado = []
        for vid, v_tela, nome, dono, comp, estado_raw, criado, atualizado in linhas:
            try:
                estado = json.loads(estado_raw)
            except (ValueError, TypeError):
                estado = {}
            resultado.append({
                "id": vid,
                "tela": v_tela,
                "nome": nome,
                "usuario": dono,
                "compartilhada": bool(comp),
                "propria": dono == usuario,
                "estado": estado if isinstance(estado, dict) else {},
                "criado_em": criado,
                "atualizado_em": atualizado,
            })
        return resultado

    def criar_view_salva(
        self, tela: str, nome: str, usuario: str, compartilhada: bool, estado: dict, agora
    ) -> dict:
        view_id = uuid.uuid4().hex[:12]
        momento = agora().isoformat()
        estado_seguro = estado if isinstance(estado, dict) else {}
        with _abrir(self.caminho) as conexao, conexao:
            conexao.execute(
                "INSERT INTO views_salvas (id, tela, nome, usuario, compartilhada, estado, criado_em, atualizado_em) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    view_id,
                    tela,
                    nome,
                    usuario,
                    1 if compartilhada else 0,
                    json.dumps(estado_seguro, ensure_ascii=False),
                    momento,
                    momento,
                ),
            )
        return {
            "id": view_id,
            "tela": tela,
            "nome": nome,
            "usuario": usuario,
            "compartilhada": bool(compartilhada),
            "propria": True,
            "estado": estado_seguro,
            "criado_em": momento,
            "atualizado_em": momento,
        }

    def atualizar_view_salva(
        self, view_id: str, usuario: str, dados: dict, agora, *, admin: bool = False
    ) -> dict | None:
        with _abrir(self.caminho) as conexao, conexao:
            atual = conexao.execute(
                "SELECT id, tela, nome, usuario, compartilhada, estado, criado_em, atualizado_em "
                "FROM views_salvas WHERE id = ?",
                (view_id,),
            ).fetchone()
            if not atual:
                return None
            vid, v_tela, nome_atual, dono, comp_atual, estado_raw, criado, _ = atual
            if dono != usuario and not admin:
                raise PermissionError("Apenas quem criou a view ou um administrador pode alterá-la.")
            novo_nome = str(dados.get("nome") or nome_atual).strip() or nome_atual
            nova_comp = bool(dados["compartilhada"]) if "compartilhada" in dados else bool(comp_atual)
            if "estado" in dados and isinstance(dados["estado"], dict):
                novo_estado = dados["estado"]
            else:
                try:
                    novo_estado = json.loads(estado_raw)
                except (ValueError, TypeError):
                    novo_estado = {}
            momento = agora().isoformat()
            conexao.execute(
                "UPDATE views_salvas SET nome = ?, compartilhada = ?, estado = ?, atualizado_em = ? WHERE id = ?",
                (novo_nome, 1 if nova_comp else 0, json.dumps(novo_estado, ensure_ascii=False), momento, view_id),
            )
        return {
            "id": vid,
            "tela": v_tela,
            "nome": novo_nome,
            "usuario": dono,
            "compartilhada": nova_comp,
            "propria": dono == usuario,
            "estado": novo_estado,
            "criado_em": criado,
            "atualizado_em": momento,
        }

    def excluir_view_salva(self, view_id: str, usuario: str, *, admin: bool = False) -> bool:
        with _abrir(self.caminho) as conexao, conexao:
            atual = conexao.execute(
                "SELECT usuario FROM views_salvas WHERE id = ?", (view_id,)
            ).fetchone()
            if not atual:
                return False
            if atual[0] != usuario and not admin:
                raise PermissionError("Apenas quem criou a view ou um administrador pode excluí-la.")
            conexao.execute("DELETE FROM views_salvas WHERE id = ?", (view_id,))
        return True

    # ── Cópia local das cobranças do Asaas ──
    def salvar_cobrancas_asaas(self, ambiente: str, cobrancas: list[dict], agora, *, completa: bool = False) -> None:
        """Grava (ou atualiza) cobranças. Com `completa=True`, a lista é o retrato inteiro do
        Asaas: apaga as que sumiram e registra o horário da sincronização."""
        momento = agora().isoformat()
        with _abrir(self.caminho) as conexao, conexao:
            if completa:
                conexao.execute("DELETE FROM asaas_cobrancas WHERE ambiente = ?", (ambiente,))
            conexao.executemany(
                "INSERT INTO asaas_cobrancas (ambiente, id, dados, atualizado_em) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(ambiente, id) DO UPDATE SET dados = excluded.dados, atualizado_em = excluded.atualizado_em",
                [(ambiente, c["id"], json.dumps(c, ensure_ascii=False), momento) for c in cobrancas if c.get("id")])
            if completa:
                conexao.execute(
                    "INSERT INTO asaas_sincronizacao (ambiente, sincronizado_em) VALUES (?, ?) "
                    "ON CONFLICT(ambiente) DO UPDATE SET sincronizado_em = excluded.sincronizado_em",
                    (ambiente, momento))

    def remover_cobranca_asaas(self, ambiente: str, cobranca_id: str) -> None:
        with _abrir(self.caminho) as conexao, conexao:
            conexao.execute("DELETE FROM asaas_cobrancas WHERE ambiente = ? AND id = ?", (ambiente, cobranca_id))

    def listar_cobrancas_asaas(self, ambiente: str, customer_id: str | None = None) -> tuple[list[dict], str | None]:
        """Cobranças guardadas e o horário da última sincronização completa (ou None)."""
        with _abrir(self.caminho) as conexao:
            linhas = conexao.execute("SELECT dados FROM asaas_cobrancas WHERE ambiente = ?", (ambiente,)).fetchall()
            sinc = conexao.execute(
                "SELECT sincronizado_em FROM asaas_sincronizacao WHERE ambiente = ?", (ambiente,)).fetchone()
        cobrancas = [json.loads(l[0]) for l in linhas]
        if customer_id:
            cobrancas = [c for c in cobrancas if c.get("customer") == customer_id]
        return cobrancas, (sinc[0] if sinc else None)

    def contagens_caso(self, caso_id: str) -> dict:
        """Números exibidos nas abas do processo: atividades abertas e publicações não tratadas."""
        with _abrir(self.caminho) as conexao:
            abertas = conexao.execute(
                "SELECT COUNT(*) FROM caso_atividades WHERE caso_id = ? AND status != 'concluida'", (caso_id,)
            ).fetchone()[0]
            revisar = conexao.execute(
                "SELECT COUNT(*) FROM publicacoes_capturadas WHERE caso_id = ? AND status = 'nao_tratada'", (caso_id,)
            ).fetchone()[0]
        return {"atividades_abertas": abertas, "publicacoes_a_revisar": revisar}

    _STATUS_ATIVIDADE_ABERTOS = ("pendente", "em_andamento", "aguardando")

    def atividades_para_alerta(self, hoje: str, ate: str, atrasadas_desde: str) -> list[dict]:
        """Prazos e audiências em aberto que merecem aviso: de hoje até `ate` e, só para prazos, os
        que venceram desde `atrasadas_desde` (para não avisar de tudo que já estava vencido há meses)."""
        abertos = ",".join("?" * len(self._STATUS_ATIVIDADE_ABERTOS))
        with _abrir(self.caminho) as conexao:
            linhas = conexao.execute(
                "SELECT a.id, a.caso_id, a.tipo, a.titulo, a.data, a.hora, a.responsavel, "
                "CASE WHEN c.id IS NULL THEN 'Sem processo' ELSE c.titulo END, c.responsavel, "
                "ci.usuario, ci.confirmado_em, a.criado_em "
                "FROM caso_atividades a LEFT JOIN casos c ON c.id = a.caso_id "
                "LEFT JOIN atividade_ciencia ci ON ci.atividade_id = a.id AND ci.data_prazo = substr(a.data, 1, 10) "
                f"WHERE a.tipo IN ('prazo', 'audiencia') AND a.status IN ({abertos}) AND a.data IS NOT NULL "
                "AND substr(a.data, 1, 10) <= ? "
                "AND (substr(a.data, 1, 10) >= ? OR (a.tipo = 'prazo' AND substr(a.data, 1, 10) >= ?)) "
                "ORDER BY a.data",
                (*self._STATUS_ATIVIDADE_ABERTOS, ate, hoje, atrasadas_desde),
            ).fetchall()
        chaves = ("id", "caso_id", "tipo", "titulo", "data", "hora", "responsavel", "caso_titulo", "caso_responsavel",
                  "ciencia_por", "ciencia_em", "criado_em")
        return [dict(zip(chaves, linha)) for linha in linhas]

    def confirmar_ciencia(self, caso_id: str, atividade_id: int, usuario: str, agora) -> dict | None:
        """Registra que `usuario` está ciente do prazo, para a data que ele tem agora. Só prazos
        pedem ciência. A primeira confirmação de uma data vale; repetir devolve a mesma. Devolve
        None se a atividade não existe nesse processo ou não é um prazo."""
        confirmado_em = agora().astimezone(timezone.utc).isoformat(timespec="seconds")
        with self._trava, _abrir(self.caminho) as conexao, conexao:
            conexao.execute("BEGIN IMMEDIATE")
            linha = conexao.execute("SELECT tipo, data FROM caso_atividades WHERE id = ? AND caso_id = ?",
                                    (atividade_id, caso_id)).fetchone()
            if not linha or linha[0] != "prazo":
                return None
            data_prazo = (linha[1] or "")[:10] or None
            conexao.execute(
                "INSERT INTO atividade_ciencia (atividade_id, caso_id, usuario, data_prazo, confirmado_em) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(atividade_id) DO UPDATE SET caso_id = excluded.caso_id, usuario = excluded.usuario, "
                "data_prazo = excluded.data_prazo, confirmado_em = excluded.confirmado_em "
                "WHERE atividade_ciencia.data_prazo IS NOT excluded.data_prazo",
                (atividade_id, caso_id, usuario, data_prazo, confirmado_em),
            )
            atual = conexao.execute("SELECT usuario, confirmado_em FROM atividade_ciencia WHERE atividade_id = ?",
                                    (atividade_id,)).fetchone()
        return {"usuario": atual[0], "confirmado_em": atual[1]}

    def listar_atividades_globais(
        self, *, situacao: str = "abertas", tipo: str | None = None, responsavel: str | None = None,
        sem_responsavel: bool = False, responsavel_processo: str | None = None, busca: str | None = None,
        limite: int = 1000, de: str | None = None, ate: str | None = None,
    ) -> list[dict]:
        """Atividades de todos os processos, com título, responsável e números do processo.
        `situacao`: "abertas" (pendente, em andamento, aguardando), "concluidas" ou "todas".
        Cada atividade traz o resumo do checklist ({total, concluidos} ou None).
        Ordem: com data primeiro (data, hora), depois as sem data, pela criação.
        `busca` procura no título da atividade, no título do processo e no número CNJ."""
        filtros, valores = ["1 = 1"], []
        if situacao == "concluidas":
            filtros.append("a.status = 'concluida'")
        elif situacao == "todas":
            pass
        else:
            filtros.append("a.status IN (%s)" % ",".join("?" * len(self._STATUS_ATIVIDADE_ABERTOS)))
            valores.extend(self._STATUS_ATIVIDADE_ABERTOS)
        if tipo:
            filtros.append("a.tipo = ?")
            valores.append(tipo)
        if de:  # período (datas AAAA-MM-DD, inclusive): só atividades com data dentro dele
            filtros.append("substr(a.data, 1, 10) >= ?")
            valores.append(de)
        if ate:
            filtros.append("substr(a.data, 1, 10) <= ?")
            valores.append(ate)
        if sem_responsavel:
            filtros.append("coalesce(a.responsavel, '') = ''")
        elif responsavel:
            filtros.append("a.responsavel = ?")
            valores.append(responsavel)
        if responsavel_processo:
            filtros.append("c.responsavel = ?")
            valores.append(responsavel_processo)
        if busca:
            termo = busca.strip()
            escapado = termo.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            condicoes = ["lower(a.titulo) LIKE lower(?) ESCAPE '\\'", "lower(coalesce(c.titulo, '')) LIKE lower(?) ESCAPE '\\'"]
            valores_busca = [f"%{escapado}%", f"%{escapado}%"]
            digitos = "".join(ch for ch in termo if ch.isdigit())
            if len(digitos) >= 4:
                condicoes.append("EXISTS (SELECT 1 FROM caso_processos p WHERE p.caso_id = a.caso_id AND p.numero_processo LIKE ?)")
                valores_busca.append(f"%{digitos}%")
            filtros.append("(" + " OR ".join(condicoes) + ")")
            valores.extend(valores_busca)
        ordem = ("a.data IS NULL, a.data ASC, a.hora IS NULL, a.hora ASC, a.criado_em ASC"
                 if situacao != "concluidas" else "a.data IS NULL, a.data DESC, a.criado_em DESC")
        colunas = ", ".join(f"a.{c.strip()}" for c in self._COLUNAS_ATIVIDADE.split(","))
        with _abrir(self.caminho) as conexao:
            linhas = conexao.execute(
                f"SELECT {colunas}, c.titulo, c.responsavel FROM caso_atividades a LEFT JOIN casos c ON c.id = a.caso_id "
                f"WHERE {' AND '.join(filtros)} ORDER BY {ordem} LIMIT ?",
                (*valores, limite),
            ).fetchall()
            ids = sorted({linha[1] for linha in linhas})
            processos: dict[str, list[str]] = {i: [] for i in ids}
            if ids:
                ph = ",".join("?" * len(ids))
                for caso_id, numero in conexao.execute(
                        f"SELECT caso_id, numero_processo FROM caso_processos WHERE caso_id IN ({ph}) ORDER BY rowid", ids):
                    processos[caso_id].append(numero)
            ids_atividades = [linha[0] for linha in linhas]
            resumo: dict = {}
            for inicio in range(0, len(ids_atividades), 500):
                lote = ids_atividades[inicio:inicio + 500]
                for aid, total, concluidos in conexao.execute(
                        "SELECT atividade_id, COUNT(*), SUM(concluido) FROM atividade_checklist_itens "
                        f"WHERE atividade_id IN ({','.join('?' * len(lote))}) GROUP BY atividade_id", lote):
                    resumo[aid] = {"total": total, "concluidos": concluidos or 0}
        resultado = []
        for linha in linhas:
            atividade = _linha_atividade(linha[:12])
            atividade["caso"] = {"id": linha[1], "titulo": linha[12], "responsavel": linha[13],
                                 "processos": processos.get(linha[1], [])}
            atividade["checklist"] = resumo.get(atividade["id"])
            resultado.append(atividade)
        return resultado

    def criar_atividade(
        self, caso_id: str, tipo: str, titulo: str,
        data: str | None, hora: str | None, observacoes: str | None, agora,
        responsavel: str | None = None,
        origem_djen_hash: str | None = None,
        ator: str | None = None,
    ) -> dict:
        criado_em = agora().isoformat()
        with self._trava, _abrir(self.caminho) as conexao, conexao:
            conexao.execute("BEGIN IMMEDIATE")
            self._validar_origem_djen(conexao, caso_id, origem_djen_hash)
            cursor = conexao.execute(
                "INSERT INTO caso_atividades (caso_id, tipo, titulo, data, hora, status, observacoes, responsavel, criado_em, origem_djen_hash, origem_djen_versao, atribuicao_revisao) "
                "VALUES (?, ?, ?, ?, ?, 'pendente', ?, ?, ?, ?, 1, 1) RETURNING id",
                (caso_id, tipo, titulo, data or None, hora or None, observacoes or None, responsavel or None, criado_em, origem_djen_hash),
            )
            aid = cursor.fetchone()[0]
            if ator and responsavel and ator != responsavel:
                _registrar_notificacao(conexao, responsavel, "atividade_delegada", f"{aid}:1", caso_id=caso_id, atividade_id=aid, agora=agora())
        with _abrir(self.caminho) as conexao:
            linha = conexao.execute(
                f"SELECT {self._COLUNAS_ATIVIDADE} FROM caso_atividades WHERE id = ?", (aid,)
            ).fetchone()
        return _linha_atividade(linha)

    def atualizar_atividade(
        self, caso_id: str, aid: int, titulo: str | None = None,
        tipo: str | None = None, data: str | None = None, hora: str | None = None,
        status: str | None = None, observacoes: str | None = None, responsavel: str | None = None,
        origem_djen_hash=_ORIGEM_NAO_INFORMADA,
        ator: str | None = None,
        agora=None,
    ) -> dict | None:
        with self._trava, _abrir(self.caminho) as conexao, conexao:
            conexao.execute("BEGIN IMMEDIATE")
            linha = conexao.execute(
                f"SELECT {self._COLUNAS_ATIVIDADE} FROM caso_atividades WHERE id = ? AND caso_id = ?", (aid, caso_id)
            ).fetchone()
            if linha is None:
                return None
            atual = _linha_atividade(linha)
            nova_origem = atual["origem_djen_hash"] if origem_djen_hash is _ORIGEM_NAO_INFORMADA else origem_djen_hash
            if nova_origem != atual["origem_djen_hash"]:
                self._validar_origem_djen(conexao, caso_id, nova_origem)
            novo_titulo = titulo if titulo is not None else atual["titulo"]
            novo_tipo = tipo if tipo is not None else atual["tipo"]
            nova_data = data if data is not None else atual["data"]
            nova_hora = hora if hora is not None else atual["hora"]
            novo_status = status if status is not None else atual["status"]
            novas_obs = observacoes if observacoes is not None else atual["observacoes"]
            novo_responsavel = responsavel if responsavel is not None else atual["responsavel"]
            vinculo = conexao.execute(
                "SELECT id, estado, operacao FROM atividade_agenda WHERE caso_id = ? AND atividade_id = ? AND estado <> 'cancelado'",
                (caso_id, aid),
            ).fetchone()
            if vinculo and (novo_titulo, nova_data, nova_hora) != (atual["titulo"], atual["data"], atual["hora"]):
                validar_data_atividade_agenda(nova_data, nova_hora)
                if not isinstance(novo_titulo, str) or not novo_titulo.strip():
                    raise ConflitoAgenda("Informe um título para a atividade vinculada à agenda.")
                estado, operacao = vinculo[1:]
                if operacao != "cancelar" and estado != "divergente":
                    estado, operacao = "pendente", "criar" if operacao == "criar" else "atualizar"
                conexao.execute(
                    "UPDATE atividade_agenda SET titulo=?, data=?, estado=?, operacao=?, versao=versao+1, forcar_etag=NULL WHERE id=?",
                    (novo_titulo, nova_data, estado, operacao, vinculo[0]),
                )
            conexao.execute(
                "UPDATE caso_atividades SET titulo=?, tipo=?, data=?, hora=?, status=?, observacoes=?, responsavel=?, origem_djen_hash=?, "
                "atribuicao_revisao=atribuicao_revisao+? WHERE id=? AND caso_id=? RETURNING atribuicao_revisao",
                (novo_titulo, novo_tipo, nova_data or None, nova_hora or None, novo_status, novas_obs or None,
                 novo_responsavel or None, nova_origem, int(novo_responsavel != atual["responsavel"]), aid, caso_id),
            ).fetchone()
            if ator and novo_responsavel and ator != novo_responsavel and novo_responsavel != atual["responsavel"]:
                revisao = conexao.execute("SELECT atribuicao_revisao FROM caso_atividades WHERE id=?", (aid,)).fetchone()[0]
                _registrar_notificacao(conexao, novo_responsavel, "atividade_delegada", f"{aid}:{revisao}", caso_id=caso_id,
                                      atividade_id=aid, agora=agora() if agora else None)
            if origem_djen_hash is not _ORIGEM_NAO_INFORMADA:
                conexao.execute("DELETE FROM origem_djen_migracao_pendencias WHERE atividade_id = ?", (aid,))
        with _abrir(self.caminho) as conexao:
            linha = conexao.execute(
                f"SELECT {self._COLUNAS_ATIVIDADE} FROM caso_atividades WHERE id = ?", (aid,)
            ).fetchone()
        return _linha_atividade(linha)

    @staticmethod
    def _validar_origem_djen(conexao, caso_id: str, origem: str | None) -> None:
        if origem is not None and not conexao.execute(
            "SELECT 1 FROM publicacoes_capturadas WHERE hash = ? AND caso_id = ?", (origem, caso_id),
        ).fetchone():
            raise ValueError("Publicação de origem indisponível neste processo.")

    # Financeiro - Lançamentos

    _COLUNAS_LANCAMENTO = (
        "id, tipo, vencimento, valor, descricao, recorrente, caso_id, cliente_id, responsavel, "
        "criado_em, direcao, pago, asaas_cobranca_id, pago_em, grupo_parcelas, parcela_numero, parcela_total, "
        "reembolsavel, favorecido, origem_id, contrato_id"
    )
    TIPOS_LANCAMENTO = ("HONORARIO", "EXITO", "CUSTAS", "REPASSE", "OUTRO")

    def criar_lancamento(
        self, tipo: str, vencimento: str, valor: float, descricao: str, recorrente: bool,
        caso_id: str | None, cliente_id: str, responsavel: str, agora, direcao: str = "RECEITA",
        *, parcelas: int = 1, reembolsavel: bool = False, favorecido: str | None = None,
        origem_id: str | None = None, contrato_id: str | None = None,
    ) -> dict:
        """Cria um lançamento. Com `parcelas` > 1 cria o grupo inteiro numa transação (valor total
        dividido em centavos, sobra na última; vencimentos mensais) e devolve a primeira parcela,
        com a lista completa em "parcelas". `caso_id` vazio/None cria um lançamento sem processo."""
        if tipo not in self.TIPOS_LANCAMENTO:
            raise ValueError("Tipo de lançamento inválido.")
        if not 1 <= parcelas <= 120:
            raise ValueError("Informe de 1 a 120 parcelas.")
        caso_id = (caso_id or "").strip() or None
        contrato_id = (contrato_id or "").strip() or None
        total_centavos = round(valor * 100)
        criado_em = agora().isoformat()
        with self._trava, _abrir(self.caminho) as conexao, conexao:
            if caso_id and not conexao.execute("SELECT 1 FROM casos WHERE id = ?", (caso_id,)).fetchone():
                raise ValueError("Processo/caso não encontrado.")
            if origem_id and not conexao.execute("SELECT 1 FROM lancamentos_financeiros WHERE id = ?", (origem_id,)).fetchone():
                raise ValueError("Lançamento de origem do repasse não encontrado.")
            ids = inserir_lancamentos(
                conexao, tipo=tipo, vencimento=vencimento, total_centavos=total_centavos,
                descricao=descricao, recorrente=recorrente, caso_id=caso_id, cliente_id=cliente_id,
                responsavel=responsavel, criado_em=criado_em, direcao=direcao, parcelas=parcelas,
                reembolsavel=reembolsavel, favorecido=favorecido, origem_id=origem_id,
                contrato_id=contrato_id,
            )
        with _abrir(self.caminho) as conexao:
            linhas = conexao.execute(
                f"SELECT {self._COLUNAS_LANCAMENTO} FROM lancamentos_financeiros WHERE id IN ({','.join('?' * len(ids))}) "
                "ORDER BY vencimento, parcela_numero", ids,
            ).fetchall()
        criados = [_linha_lancamento(linha) for linha in linhas]
        resultado = dict(criados[0])
        if parcelas > 1:
            resultado["parcelas"] = criados
        return resultado

    def listar_lancamentos(self) -> list[dict]:
        with _abrir(self.caminho) as conexao:
            cursor = conexao.execute(
                f"SELECT {self._COLUNAS_LANCAMENTO} "
                "FROM lancamentos_financeiros ORDER BY vencimento ASC, criado_em ASC"
            )
            return [_linha_lancamento(linha) for linha in cursor.fetchall()]

    def obter_lancamento(self, lancamento_id: str) -> dict | None:
        with _abrir(self.caminho) as conexao:
            linha = conexao.execute(
                f"SELECT {self._COLUNAS_LANCAMENTO} FROM lancamentos_financeiros WHERE id = ?",
                (lancamento_id,),
            ).fetchone()
        if not linha:
            return None
        return _linha_lancamento(linha)

    def atualizar_lancamento_pago(self, lancamento_id: str, pago: bool, pago_em: str | None = None) -> dict | None:
        """Marca como pago/recebido (guardando a data da baixa; hoje, se não informada) ou volta para em aberto."""
        with self._trava, _abrir(self.caminho) as conexao, conexao:
            cursor = conexao.execute(
                "UPDATE lancamentos_financeiros SET pago = ?, pago_em = ? WHERE id = ?",
                (int(pago), (pago_em or date.today().isoformat()) if pago else None, lancamento_id),
            )
            if cursor.rowcount == 0:
                return None
        with _abrir(self.caminho) as conexao:
            linha = conexao.execute(
                f"SELECT {self._COLUNAS_LANCAMENTO} FROM lancamentos_financeiros WHERE id = ?", (lancamento_id,)
            ).fetchone()
        return _linha_lancamento(linha)

    def definir_cobranca_lancamento(self, lancamento_id: str, asaas_cobranca_id: str) -> dict | None:
        """Guarda o id da cobrança criada no Asaas, pra não emitir uma segunda para o mesmo
        lançamento."""
        with self._trava, _abrir(self.caminho) as conexao, conexao:
            cursor = conexao.execute(
                "UPDATE lancamentos_financeiros SET asaas_cobranca_id = ? WHERE id = ?",
                (asaas_cobranca_id, lancamento_id),
            )
            if cursor.rowcount == 0:
                return None
        with _abrir(self.caminho) as conexao:
            linha = conexao.execute(
                f"SELECT {self._COLUNAS_LANCAMENTO} FROM lancamentos_financeiros WHERE id = ?", (lancamento_id,)
            ).fetchone()
        return _linha_lancamento(linha)

    def excluir_lancamento(self, lancamento_id: str) -> bool:
        with self._trava, _abrir(self.caminho) as conexao, conexao:
            cursor = conexao.execute(
                "DELETE FROM lancamentos_financeiros WHERE id = ?", (lancamento_id,)
            )
            return cursor.rowcount > 0

    def excluir_atividade(self, caso_id: str, aid: int) -> bool:
        with self._trava, _abrir(self.caminho) as conexao, conexao:
            conexao.execute("BEGIN IMMEDIATE")
            if conexao.execute(
                "SELECT 1 FROM atividade_agenda WHERE caso_id=? AND atividade_id=? AND estado <> 'cancelado'", (caso_id, aid),
            ).fetchone():
                raise ConflitoAgenda("Cancele o vínculo de agenda e aguarde a confirmação antes de excluir a atividade.")
            cursor = conexao.execute(
                "DELETE FROM caso_atividades WHERE id = ? AND caso_id = ?", (aid, caso_id)
            )
            return cursor.rowcount > 0

    # Checklist (subtarefas) de uma atividade

    _COLUNAS_CHECKLIST_ITEM = "id, atividade_id, texto, concluido, ordem, criado_em"

    def _atividade_do_caso(self, conexao, caso_id: str, aid: int) -> bool:
        linha = conexao.execute(
            "SELECT 1 FROM caso_atividades WHERE id = ? AND caso_id = ?", (aid, caso_id)
        ).fetchone()
        return linha is not None

    def listar_checklist(self, caso_id: str, aid: int) -> list[dict] | None:
        with _abrir(self.caminho) as conexao:
            if not self._atividade_do_caso(conexao, caso_id, aid):
                return None
            cursor = conexao.execute(
                f"SELECT {self._COLUNAS_CHECKLIST_ITEM} FROM atividade_checklist_itens "
                "WHERE atividade_id = ? ORDER BY ordem ASC, id ASC", (aid,),
            )
            return [_linha_checklist_item(linha) for linha in cursor.fetchall()]

    def criar_item_checklist(self, caso_id: str, aid: int, texto: str, agora) -> dict | None:
        criado_em = agora().isoformat()
        with self._trava, _abrir(self.caminho) as conexao, conexao:
            if not self._atividade_do_caso(conexao, caso_id, aid):
                return None
            proxima_ordem = conexao.execute(
                "SELECT COALESCE(MAX(ordem) + 1, 0) FROM atividade_checklist_itens WHERE atividade_id = ?", (aid,),
            ).fetchone()[0]
            cursor = conexao.execute(
                "INSERT INTO atividade_checklist_itens (atividade_id, texto, concluido, ordem, criado_em) "
                "VALUES (?, ?, 0, ?, ?) RETURNING id",
                (aid, texto, proxima_ordem, criado_em),
            )
            item_id = cursor.fetchone()[0]
            linha = conexao.execute(
                f"SELECT {self._COLUNAS_CHECKLIST_ITEM} FROM atividade_checklist_itens WHERE id = ?", (item_id,),
            ).fetchone()
        return _linha_checklist_item(linha)

    def atualizar_item_checklist(
        self, caso_id: str, aid: int, item_id: int, texto: str | None = None, concluido: bool | None = None,
    ) -> dict | None:
        with self._trava, _abrir(self.caminho) as conexao, conexao:
            if not self._atividade_do_caso(conexao, caso_id, aid):
                return None
            linha = conexao.execute(
                f"SELECT {self._COLUNAS_CHECKLIST_ITEM} FROM atividade_checklist_itens "
                "WHERE id = ? AND atividade_id = ?", (item_id, aid),
            ).fetchone()
            if linha is None:
                return None
            atual = _linha_checklist_item(linha)
            novo_texto = texto if texto is not None else atual["texto"]
            novo_concluido = concluido if concluido is not None else atual["concluido"]
            conexao.execute(
                "UPDATE atividade_checklist_itens SET texto = ?, concluido = ? WHERE id = ?",
                (novo_texto, int(novo_concluido), item_id),
            )
            linha = conexao.execute(
                f"SELECT {self._COLUNAS_CHECKLIST_ITEM} FROM atividade_checklist_itens WHERE id = ?", (item_id,),
            ).fetchone()
        return _linha_checklist_item(linha)

    def excluir_item_checklist(self, caso_id: str, aid: int, item_id: int) -> bool:
        with self._trava, _abrir(self.caminho) as conexao, conexao:
            if not self._atividade_do_caso(conexao, caso_id, aid):
                return False
            cursor = conexao.execute(
                "DELETE FROM atividade_checklist_itens WHERE id = ? AND atividade_id = ?", (item_id, aid),
            )
            return cursor.rowcount > 0

    def casos_do_processo(self, numero_processo: str) -> list[str]:
        """IDs dos casos que incluem esse número de processo (0, 1 ou mais)."""
        with _abrir(self.caminho) as conexao:
            cursor = conexao.execute(
                "SELECT caso_id FROM caso_processos WHERE numero_processo = ?", (numero_processo,)
            )
            return [linha[0] for linha in cursor.fetchall()]

    @staticmethod
    def _processos_do_caso(conexao: sqlite3.Connection, caso_id: str) -> list[str]:
        cursor = conexao.execute(
            "SELECT numero_processo FROM caso_processos WHERE caso_id = ?", (caso_id,)
        )
        return [linha[0] for linha in cursor.fetchall()]

    POLOS_VALIDOS = _polos.POLOS

    @staticmethod
    def _polos_dos_casos(conexao: sqlite3.Connection, casos: dict[str, str]) -> dict[str, list[dict]]:
        """Polo de cada cliente de cada processo: o corrigido à mão, senão o deduzido da capa e das
        publicações vinculadas. `casos`: {caso_id: cliente principal}. Devolve, por processo,
        [{cliente_id, nome, polo, origem}] com origem 'manual', 'automatico' ou None (sem informação)."""
        if not casos:
            return {}
        ids = list(casos)
        ph = ",".join("?" * len(ids))
        extras: dict[str, list[str]] = {i: [] for i in ids}
        for caso_id, cliente_id in conexao.execute(f"SELECT caso_id, cliente_id FROM caso_clientes WHERE caso_id IN ({ph})", ids):
            extras[caso_id].append(cliente_id)
        membros = {i: list(dict.fromkeys([casos[i], *extras[i]])) for i in ids}
        todos = sorted({c for lista in membros.values() for c in lista})
        clientes = {r[0]: {"id": r[0], "nome": r[1], "cpf_cnpj": r[2], "perfil": r[3]} for r in conexao.execute(
            f"SELECT id, nome, cpf_cnpj, perfil FROM clientes WHERE id IN ({','.join('?' * len(todos))})", todos)} if todos else {}
        manuais = {(c, cl): polo for c, cl, polo in conexao.execute(f"SELECT caso_id, cliente_id, polo FROM caso_polos WHERE caso_id IN ({ph})", ids)}
        fontes: dict[str, list[list[dict]]] = {i: [] for i in ids}
        for caso_id, partes in conexao.execute(f"SELECT caso_id, partes FROM caso_processo_capa WHERE caso_id IN ({ph}) AND partes IS NOT NULL", ids):
            try:
                fontes[caso_id].append(json.loads(partes) or [])
            except ValueError:
                pass
        for caso_id, dados in conexao.execute(f"SELECT caso_id, dados FROM publicacoes_capturadas WHERE caso_id IN ({ph})", ids):
            try:
                fontes[caso_id].append(json.loads(dados).get("destinatarios") or [])
            except ValueError:
                pass
        resultado = {}
        for caso_id in ids:
            doCaso = [clientes[c] for c in membros[caso_id] if c in clientes]
            auto = _polos.polos_no_caso(doCaso, fontes[caso_id])
            linhas = []
            for c in doCaso:
                manual = manuais.get((caso_id, c["id"]))
                linhas.append({"cliente_id": c["id"], "nome": c["nome"], "polo": manual or auto.get(c["id"]),
                               "origem": "manual" if manual else ("automatico" if auto.get(c["id"]) else None)})
            resultado[caso_id] = linhas
        return resultado

    def definir_polo(self, caso_id: str, cliente_id: str, polo: str | None, agora) -> bool:
        """Corrige o polo do cliente no processo; `polo=None` volta ao automático.
        Devolve False se o cliente não pertence ao processo."""
        if polo is not None and polo not in self.POLOS_VALIDOS:
            raise ValueError(f"Polo inválido: use {', '.join(self.POLOS_VALIDOS)}.")
        with self._trava, _abrir(self.caminho) as conexao, conexao:
            caso = conexao.execute("SELECT cliente_id FROM casos WHERE id = ?", (caso_id,)).fetchone()
            if caso is None:
                return False
            membros = {caso[0], *self._clientes_adicionais_do_caso(conexao, caso_id)}
            if cliente_id not in membros:
                return False
            if polo is None:
                conexao.execute("DELETE FROM caso_polos WHERE caso_id = ? AND cliente_id = ?", (caso_id, cliente_id))
            else:
                conexao.execute(
                    "INSERT INTO caso_polos VALUES (?, ?, ?, ?) ON CONFLICT(caso_id, cliente_id) DO UPDATE SET "
                    "polo=excluded.polo, atualizado_em=excluded.atualizado_em", (caso_id, cliente_id, polo, agora().isoformat()))
        return True

    def substituir_cliente_do_caso(self, caso_id: str, antigo_id: str, novos: list[str]) -> bool:
        """Troca um cliente do processo por outros (o primeiro assume a vaga se o antigo era o principal)."""
        with self._trava, _abrir(self.caminho) as conexao, conexao:
            caso = conexao.execute("SELECT cliente_id FROM casos WHERE id = ?", (caso_id,)).fetchone()
            if caso is None or not novos:
                return False
            membros = [caso[0], *self._clientes_adicionais_do_caso(conexao, caso_id)]
            if antigo_id not in membros:
                return False
            final = list(dict.fromkeys([*(m for m in membros if m != antigo_id), *novos]))
            if caso[0] == antigo_id:
                conexao.execute("UPDATE casos SET cliente_id = ? WHERE id = ?", (novos[0], caso_id))
                final = [c for c in final if c != novos[0]]
            else:
                final = [c for c in final if c != caso[0]]
            conexao.execute("DELETE FROM caso_clientes WHERE caso_id = ?", (caso_id,))
            conexao.executemany("INSERT INTO caso_clientes (caso_id, cliente_id) VALUES (?, ?)", [(caso_id, c) for c in final])
            conexao.execute("DELETE FROM caso_polos WHERE caso_id = ? AND cliente_id = ?", (caso_id, antigo_id))
        return True

    @staticmethod
    def _clientes_adicionais_do_caso(conexao: sqlite3.Connection, caso_id: str) -> list[str]:
        cursor = conexao.execute(
            "SELECT cliente_id FROM caso_clientes WHERE caso_id = ?", (caso_id,)
        )
        return [linha[0] for linha in cursor.fetchall()]

    @staticmethod
    def _ultima_movimentacao_do_caso(conexao: sqlite3.Connection, caso_id: str, criado_em_caso: str) -> str:
        linha = conexao.execute(
            "SELECT MAX(criado_em) FROM caso_eventos WHERE caso_id = ?", (caso_id,)
        ).fetchone()
        return (linha[0] if linha and linha[0] else None) or criado_em_caso

    @staticmethod
    def _caso_tem_publicacao_monitorada(conexao: sqlite3.Connection, caso_id: str) -> bool:
        linha = conexao.execute(
            "SELECT 1 FROM publicacoes_capturadas WHERE caso_id = ? LIMIT 1", (caso_id,)
        ).fetchone()
        return linha is not None

    # Linha do tempo (Fase 2)

    def registrar_evento(self, numero_processo: str, tipo: str, conteudo: dict, agora) -> list[str]:
        """Grava `conteudo` (ex.: uma publicação do DJEN) na linha do tempo de cada caso que
        inclui `numero_processo` (pode ser 0, 1 ou mais casos). Devolve os IDs dos casos
        atualizados - vazio se nenhum caso cadastrado inclui esse processo.
        """
        casos = self.casos_do_processo(numero_processo)
        if not casos:
            return []
        criado_em = agora().isoformat()
        conteudo_json = json.dumps(conteudo, ensure_ascii=False)
        with self._trava, _abrir(self.caminho) as conexao, conexao:
            conexao.execute('BEGIN IMMEDIATE')
            for caso_id in casos:
                if tipo == 'publicacao' and conteudo.get('hash'):
                    existe = conexao.execute("SELECT 1 FROM caso_eventos WHERE caso_id=? AND tipo='publicacao' "
                        "AND json_extract(conteudo,'$.hash')=?", (caso_id, conteudo['hash'])).fetchone()
                    if existe:
                        continue
                conexao.execute('INSERT INTO caso_eventos (caso_id,numero_processo,tipo,conteudo,criado_em) VALUES (?,?,?,?,?)',
                                (caso_id, numero_processo, tipo, conteudo_json, criado_em))
        return casos

    def registrar_evento_no_caso(self, caso_id: str, numero_processo: str | None, tipo: str, conteudo: dict, agora) -> None:
        """Como registrar_evento, mas grava direto no `caso_id` dado - para quando quem chama já
        sabe exatamente em qual caso (ex.: evento de agenda criado a partir da tela do caso),
        em vez de descobrir o(s) caso(s) a partir do número do processo."""
        criado_em = agora().isoformat()
        with self._trava, _abrir(self.caminho) as conexao, conexao:
            conexao.execute(
                "INSERT INTO caso_eventos (caso_id, numero_processo, tipo, conteudo, criado_em) "
                "VALUES (?, ?, ?, ?, ?)",
                (caso_id, numero_processo, tipo, json.dumps(conteudo, ensure_ascii=False), criado_em),
            )

    def eventos_do_caso(self, caso_id: str) -> list[dict]:
        with _abrir(self.caminho) as conexao:
            cursor = conexao.execute(
                "SELECT numero_processo, tipo, conteudo, criado_em FROM caso_eventos "
                "WHERE caso_id = ? ORDER BY criado_em DESC",
                (caso_id,),
            )
            return [
                {
                    "numero_processo": numero_processo, "tipo": tipo,
                    "conteudo": json.loads(conteudo), "criado_em": criado_em,
                }
                for numero_processo, tipo, conteudo, criado_em in cursor.fetchall()
            ]

    def obter_evento_calendar(self, caso_id: str, evento_id: str) -> dict | None:
        """Último registro conhecido (criado ou de uma alteração detectada) de um evento do
        Google Calendar nesse caso, pelo id do evento - usado pela sincronização periódica
        (Fase 4) para saber se algo mudou desde a última vez que olhou."""
        for evento in self.eventos_do_caso(caso_id):
            if evento["tipo"] in ("prazo_agenda", "evento_agenda_alterado") and \
                    evento["conteudo"].get("evento_id") == evento_id:
                return evento["conteudo"]
        return None

    # Triagem de processo novo achado por OAB (Fase 3)

    def registrar_pendente(self, numero_processo: str, usuario: str, dados: dict, agora) -> None:
        """Enfileira `numero_processo` para triagem manual, a menos que já esteja na fila (ativo
        ou descartado): sinalizações repetidas do mesmo processo em ciclos de monitoramento
        seguintes não reabrem algo que a pessoa já descartou."""
        criado_em = agora().isoformat()
        with self._trava, _abrir(self.caminho) as conexao, conexao:
            conexao.execute(
                "INSERT OR IGNORE INTO triagem_processos (numero_processo, usuario, dados, criado_em, descartado) "
                "VALUES (?, ?, ?, ?, 0)",
                (numero_processo, usuario, json.dumps(dados, ensure_ascii=False), criado_em),
            )

    def listar_pendentes(self) -> list[dict]:
        """Processos aguardando triagem: não descartados e ainda sem nenhum caso cadastrado
        (criar um caso para o processo é o que tira ele desta lista, sem precisar de um passo
        extra de 'resolver')."""
        with _abrir(self.caminho) as conexao:
            cursor = conexao.execute(
                "SELECT numero_processo, usuario, dados, criado_em FROM triagem_processos "
                "WHERE descartado = 0 AND numero_processo NOT IN (SELECT numero_processo FROM caso_processos) "
                "ORDER BY criado_em DESC"
            )
            return [
                {"numero_processo": n, "usuario": u, "dados": json.loads(d), "criado_em": c}
                for n, u, d, c in cursor.fetchall()
            ]

    def descartar_pendente(self, numero_processo: str) -> bool:
        with self._trava, _abrir(self.caminho) as conexao, conexao:
            cursor = conexao.execute(
                "UPDATE triagem_processos SET descartado = 1 WHERE numero_processo = ?", (numero_processo,)
            )
            return cursor.rowcount > 0

    # Integração Google (Fase 4)

    def atualizar_drive_pasta(self, caso_id: str, drive_pasta_id: str) -> None:
        with self._trava, _abrir(self.caminho) as conexao, conexao:
            conexao.execute("UPDATE casos SET drive_pasta_id = ? WHERE id = ?", (drive_pasta_id, caso_id))


    def obter_drive_pasta_cliente(self, cliente_id: str) -> str | None:
        with _abrir(self.caminho) as conexao:
            linha = conexao.execute("SELECT drive_pasta_id FROM clientes WHERE id = ?", (cliente_id,)).fetchone()
        return linha[0] if linha and linha[0] else None

    def atualizar_drive_pasta_cliente(self, cliente_id: str, drive_pasta_id: str | None) -> None:
        with self._trava, _abrir(self.caminho) as conexao, conexao:
            conexao.execute("UPDATE clientes SET drive_pasta_id = ? WHERE id = ?", (drive_pasta_id, cliente_id))

    def obter_config_drive(self, chave: str) -> str | None:
        with _abrir(self.caminho) as conexao:
            linha = conexao.execute("SELECT valor FROM drive_config WHERE chave = ?", (chave,)).fetchone()
        return linha[0] if linha else None

    def salvar_config_drive(self, chave: str, valor: str) -> None:
        with self._trava, _abrir(self.caminho) as conexao, conexao:
            conexao.execute("INSERT INTO drive_config VALUES (?, ?) ON CONFLICT(chave) DO UPDATE SET valor=excluded.valor",
                            (chave, valor))


class RegistroIntegracaoGoogle:
    """Conexão Google institucional (uma linha só, id=1): refresh_token + cursor da
    sincronização incremental do Calendar. Mesmo padrão de conexão efêmera das outras classes."""

    def __init__(self, caminho: str | Path) -> None:
        self.caminho = Path(caminho)
        self._trava = threading.Lock()

    def salvar_conexao(self, refresh_token: str, agora) -> None:
        with self._trava, _abrir(self.caminho) as conexao, conexao:
            conexao.execute(
                "INSERT INTO integracao_google (id, refresh_token, conectado_em, sync_token_calendar) "
                "VALUES (1, ?, ?, NULL) "
                "ON CONFLICT(id) DO UPDATE SET refresh_token = excluded.refresh_token, "
                "conectado_em = excluded.conectado_em, sync_token_calendar = NULL",
                (refresh_token, agora().isoformat()),
            )

    def obter_conexao(self) -> dict | None:
        with _abrir(self.caminho) as conexao:
            linha = conexao.execute(
                "SELECT refresh_token, conectado_em, sync_token_calendar FROM integracao_google WHERE id = 1"
            ).fetchone()
            if not linha:
                return None
            refresh_token, conectado_em, sync_token = linha
            return {"refresh_token": refresh_token, "conectado_em": conectado_em, "sync_token_calendar": sync_token}

    def desconectar(self) -> None:
        with self._trava, _abrir(self.caminho) as conexao, conexao:
            conexao.execute("DELETE FROM integracao_google WHERE id = 1")

    def salvar_sync_token_calendar(self, sync_token: str | None) -> None:
        with self._trava, _abrir(self.caminho) as conexao, conexao:
            conexao.execute("UPDATE integracao_google SET sync_token_calendar = ? WHERE id = 1", (sync_token,))


def _linha_cliente(linha) -> dict:
    (
        id_, nome, cpf_cnpj, telefone, email, observacoes, criado_em, asaas_customer_id,
        tipo_pessoa, perfil, site, endereco_rua, endereco_numero, endereco_bairro,
        endereco_complemento, endereco_cidade, endereco_estado, endereco_pais, rg_numero,
        rg_emissao, rg_emissor, ctps_numero, ctps_serie, ctps_emissao, ctps_uf, pis,
        estado_civil, nacionalidade, profissao, emails_json, sites_json, enderecos_json,
    ) = linha
    return {
        "id": id_, "nome": nome, "cpf_cnpj": cpf_cnpj, "telefone": telefone,
        "email": email, "observacoes": observacoes, "criado_em": criado_em,
        "asaas_customer_id": asaas_customer_id,
        "tipo_pessoa": tipo_pessoa, "perfil": perfil, "site": site,
        "endereco_rua": endereco_rua, "endereco_numero": endereco_numero,
        "endereco_bairro": endereco_bairro, "endereco_complemento": endereco_complemento,
        "endereco_cidade": endereco_cidade, "endereco_estado": endereco_estado,
        "endereco_pais": endereco_pais, "rg_numero": rg_numero, "rg_emissao": rg_emissao,
        "rg_emissor": rg_emissor, "ctps_numero": ctps_numero, "ctps_serie": ctps_serie,
        "ctps_emissao": ctps_emissao, "ctps_uf": ctps_uf, "pis": pis,
        "estado_civil": estado_civil, "nacionalidade": nacionalidade, "profissao": profissao,
        "emails": json.loads(emails_json) if emails_json else [],
        "sites": json.loads(sites_json) if sites_json else [],
        "enderecos": json.loads(enderecos_json) if enderecos_json else [],
    }


def _limpar_lista_dicts(itens: list[dict] | None, campos: tuple, campo_obrigatorio: str | None = None) -> list[dict]:
    """Normaliza uma lista de dicts vinda da API (telefones/emails/sites/enderecos): mantém só
    os `campos` esperados, tira espaços e descarta itens vazios - sem o campo obrigatório
    preenchido (`campo_obrigatorio`), ou, se não for passado, sem nenhum campo preenchido (caso
    de endereços, onde nenhum campo isolado é sempre obrigatório)."""
    limpos = []
    for item in itens or []:
        if not isinstance(item, dict):
            continue
        limpo = {campo: str(item.get(campo) or "").strip() or None for campo in campos}
        valido = limpo.get(campo_obrigatorio) if campo_obrigatorio else any(limpo.values())
        if valido:
            limpos.append(limpo)
    return limpos


def inserir_lancamentos(
    conexao: sqlite3.Connection, *, tipo: str, vencimento: str, total_centavos: int, descricao: str,
    recorrente: bool, caso_id: str | None, cliente_id: str, responsavel: str, criado_em: str,
    direcao: str = "RECEITA", parcelas: int = 1, reembolsavel: bool = False,
    favorecido: str | None = None, origem_id: str | None = None, contrato_id: str | None = None,
    agrupar: bool | None = None,
) -> list[str]:
    """Insere um lançamento (ou o grupo de parcelas) na conexão já aberta, sem abrir transação.

    Usado por `criar_lancamento` e pelo contrato de honorários, que precisa criar as parcelas e
    mudar a situação do contrato atomicamente. Divide o total em centavos exatos (sobra na
    última parcela) e soma um mês a cada vencimento."""
    base = total_centavos // parcelas
    valores = [base] * parcelas
    valores[-1] += total_centavos - base * parcelas
    em_grupo = parcelas > 1 if agrupar is None else agrupar
    grupo = uuid.uuid4().hex if em_grupo else None
    ids = []
    for i, centavos in enumerate(valores):
        novo_id = uuid.uuid4().hex
        ids.append(novo_id)
        conexao.execute(
            "INSERT INTO lancamentos_financeiros "
            "(id, tipo, vencimento, valor, descricao, recorrente, caso_id, cliente_id, responsavel, criado_em, direcao, "
            "grupo_parcelas, parcela_numero, parcela_total, reembolsavel, favorecido, origem_id, contrato_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (novo_id, tipo, _somar_meses_iso(vencimento, i), centavos / 100,
             descricao if not em_grupo else f"{descricao} (parcela {i + 1}/{parcelas})",
             int(recorrente), caso_id, cliente_id, responsavel, criado_em, direcao,
             grupo, i + 1 if grupo else None, parcelas if grupo else None,
             int(reembolsavel), favorecido, origem_id, contrato_id),
        )
    return ids


def _linha_lancamento(linha) -> dict:
    (id_, tipo, vencimento, valor, descricao, recorrente, caso_id, cliente_id, responsavel, criado_em, direcao, pago,
     asaas_cobranca_id, pago_em, grupo_parcelas, parcela_numero, parcela_total, reembolsavel, favorecido, origem_id,
     contrato_id) = linha
    return {
        "id": id_, "tipo": tipo, "vencimento": vencimento, "valor": valor,
        "descricao": descricao, "recorrente": bool(recorrente), "caso_id": caso_id,
        "cliente_id": cliente_id, "responsavel": responsavel, "criado_em": criado_em,
        "direcao": direcao, "pago": bool(pago), "asaas_cobranca_id": asaas_cobranca_id,
        "pago_em": pago_em, "grupo_parcelas": grupo_parcelas, "parcela_numero": parcela_numero,
        "parcela_total": parcela_total, "reembolsavel": bool(reembolsavel), "favorecido": favorecido,
        "origem_id": origem_id, "contrato_id": contrato_id,
    }


def _somar_meses_iso(data_iso: str, meses: int) -> str:
    """Soma meses a AAAA-MM-DD, preso ao último dia do mês quando o dia não existe nele."""
    ano, mes, dia = (int(p) for p in data_iso[:10].split("-"))
    total = mes - 1 + meses
    ano += total // 12
    mes = total % 12 + 1
    return f"{ano:04d}-{mes:02d}-{min(dia, calendar.monthrange(ano, mes)[1]):02d}"


def _linha_caso(linha) -> dict:
    (id_, cliente_id, titulo, responsavel, status, drive_pasta_id, criado_em, acao, foro, autor, reu,
     advogados, desfecho, numero, pasta, acesso) = linha
    return {
        "id": id_, "cliente_id": cliente_id, "titulo": titulo, "responsavel": responsavel,
        "status": status, "drive_pasta_id": drive_pasta_id,
        "criado_em": criado_em, "acao": acao, "foro": foro,
        "autor": autor, "reu": reu, "advogados": advogados, "desfecho": desfecho, "numero": numero,
        "pasta": pasta, "acesso": acesso,
    }


def _linha_atividade(linha) -> dict:
    id_, caso_id, tipo, titulo, data, hora, status, observacoes, responsavel, criado_em, origem_djen_hash, meet_url = linha
    return {
        "id": id_, "caso_id": caso_id, "tipo": tipo, "titulo": titulo,
        "data": data, "hora": hora, "status": status, "observacoes": observacoes,
        "responsavel": responsavel, "criado_em": criado_em, "origem_djen_hash": origem_djen_hash,
        "meet_url": meet_url,
    }


def _linha_checklist_item(linha) -> dict:
    id_, atividade_id, texto, concluido, ordem, criado_em = linha
    return {
        "id": id_, "atividade_id": atividade_id, "texto": texto,
        "concluido": bool(concluido), "ordem": ordem, "criado_em": criado_em,
    }


_STATUS_PUBLICACAO_VALIDOS = {"nao_tratada", "tratada", "arquivada"}


class RegistroPublicacoesOAB:
    """Log geral de publicações capturadas por monitoramento de OAB (aba "Publicações por OAB").
    Mesmo padrão de conexão efêmera das outras classes."""

    def __init__(self, caminho: str | Path) -> None:
        self.caminho = Path(caminho)
        self._trava = threading.Lock()

    def registrar(
        self, hash_publicacao: str, monitoramento_id: str | None, nome_pesquisado: str | None,
        numero_processo: str | None, dados: dict, status: str, caso_id: str | None, agora,
        usuario_notificacao: str | None = None,
    ) -> bool:
        """Uma publicação já vista não aparece de novo, nem na captura manual nem na automática: vale o
        mesmo hash do DJEN e também o mesmo conteúdo com hash diferente (ver `impressao_publicacao`).
        Devolve True se inseriu (publicação nova), False se já existia."""
        impressao = impressao_publicacao(numero_processo, dados)
        with self._trava, _abrir(self.caminho) as conexao, conexao:
            conexao.execute("BEGIN IMMEDIATE")
            if impressao and not conexao.execute("SELECT 1 FROM publicacoes_capturadas WHERE hash = ?", (hash_publicacao,)).fetchone():
                igual = conexao.execute("SELECT hash, caso_id FROM publicacoes_capturadas WHERE impressao = ? LIMIT 1", (impressao,)).fetchone()
                if igual:
                    # A mesma publicação (mesmo conteúdo) já está guardada com outro hash: não duplica.
                    # Se esta chegada traz um processo e a existente não tem vínculo, completa o vínculo.
                    if caso_id and not igual[1]:
                        conexao.execute("UPDATE publicacoes_capturadas SET caso_id = ? WHERE hash = ?", (caso_id, igual[0]))
                    return False
            cursor = conexao.execute(
                "INSERT OR IGNORE INTO publicacoes_capturadas "
                "(hash, monitoramento_id, nome_pesquisado, numero_processo, dados, status, caso_id, criado_em, impressao) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    hash_publicacao, monitoramento_id, nome_pesquisado, numero_processo,
                    json.dumps(dados, ensure_ascii=False), status, caso_id, agora().isoformat(), impressao,
                ),
            )
            inseriu = cursor.rowcount > 0
            if usuario_notificacao:
                destino = conexao.execute("SELECT caso_id FROM publicacoes_capturadas WHERE hash=?", (hash_publicacao,)).fetchone()
                _registrar_notificacao(conexao, usuario_notificacao, "publicacao_monitorada", hash_publicacao,
                                      caso_id=destino[0], publicacao_hash=hash_publicacao, agora=agora())
            return inseriu

    @staticmethod
    def _filtro_data(status=None, data=None, tipo=None, desde=None, ate=None, busca=None, referencias=None):
        """Filtros da listagem. `data`, `desde` e `ate` comparam a data de disponibilização
        (AAAA-MM-DD); `tipo` é o tipoComunicacao do DJEN (sem diferenciar maiúsculas); `busca`
        procura no número do processo (só dígitos), na referência pesquisada e nas partes,
        advogados, órgão, classe e texto da publicação, sem diferenciar maiúsculas ASCII."""
        filtros, valores = [], []
        dia = "substr(json_extract(dados, '$.data_disponibilizacao'), 1, 10)"
        if status:
            filtros.append("status = ?")
            valores.append(status)
        if data:
            filtros.append(f"{dia} = ?")
            valores.append(data)
        if desde:
            filtros.append(f"{dia} >= ?")
            valores.append(desde)
        if ate:
            filtros.append(f"{dia} <= ?")
            valores.append(ate)
        if tipo:
            filtros.append("lower(json_extract(dados, '$.tipoComunicacao')) = lower(?)")
            valores.append(tipo)
        if referencias:
            filtros.append(f"lower(coalesce(nome_pesquisado, '')) IN ({','.join('lower(?)' for _ in referencias)})")
            valores.extend(referencias)
        if busca:
            termo = busca.strip()
            escapado = termo.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            campos = " || ' ' || ".join(
                f"coalesce(json_extract(dados, '$.{c}'), '')"
                for c in ("destinatarios", "destinatarioadvogados", "nomeOrgao", "nomeClasse", "texto"))
            condicoes = [f"lower({campos}) LIKE lower(?) ESCAPE '\\'", "lower(coalesce(nome_pesquisado, '')) LIKE lower(?) ESCAPE '\\'"]
            valores_busca = [f"%{escapado}%", f"%{escapado}%"]
            digitos = "".join(c for c in termo if c.isdigit())
            if len(digitos) >= 4:
                condicoes.append("numero_processo LIKE ?")
                valores_busca.append(f"%{digitos}%")
            filtros.append("(" + " OR ".join(condicoes) + ")")
            valores.extend(valores_busca)
        return (" WHERE " + " AND ".join(filtros) if filtros else ""), valores

    _ORDENS = {
        "divulgado_desc": "coalesce(nullif(substr(json_extract(dados, '$.data_disponibilizacao'), 1, 10), ''), "
                          "substr(criado_em, 1, 10)) DESC, criado_em DESC, hash DESC",
        "divulgado_asc": "coalesce(nullif(substr(json_extract(dados, '$.data_disponibilizacao'), 1, 10), ''), "
                         "substr(criado_em, 1, 10)) ASC, criado_em ASC, hash ASC",
        "capturado_desc": "criado_em DESC, hash DESC",
        "capturado_asc": "criado_em ASC, hash ASC",
        # Mais urgentes primeiro (sem triagem por último); empata pela data de divulgação.
        # Montada em `listar`: publicações destinadas a clientes primeiro, depois urgência e data.
        "prioridade": "",
        "urgencia_desc": "coalesce((SELECT json_extract(triagem_resultado, '$.urgencia.nota') FROM publicacao_triagem "
                         "WHERE triagem_hash = publicacoes_capturadas.hash), -1) DESC, "
                         "coalesce(nullif(substr(json_extract(dados, '$.data_disponibilizacao'), 1, 10), ''), "
                         "substr(criado_em, 1, 10)) DESC, hash DESC",
    }

    def listar(self, status: str | None = None, limite: int = 300, deslocamento: int = 0,
               data: str | None = None, *, tipo: str | None = None, desde: str | None = None,
               ate: str | None = None, busca: str | None = None, referencias: list[str] | None = None, ordem: str = "divulgado_desc") -> list[dict]:
        filtro, valores = self._filtro_data(status, data, tipo, desde, ate, busca, referencias)
        ordenacao = self._ORDENS.get(ordem, self._ORDENS["divulgado_desc"])
        parametros_ordem: list[str] = []
        if ordem == "prioridade":
            de_clientes = list(self.hashes_para_clientes(status, data, tipo=tipo, desde=desde, ate=ate, busca=busca, referencias=referencias))
            ordenacao = ((f"(CASE WHEN hash IN ({','.join('?' * len(de_clientes))}) THEN 1 ELSE 0 END) DESC, " if de_clientes else "")
                         + self._ORDENS["urgencia_desc"])
            parametros_ordem = de_clientes
        with _abrir(self.caminho) as conexao:
            cursor = conexao.execute(
                "SELECT hash, monitoramento_id, nome_pesquisado, numero_processo, dados, status, "
                "caso_id, criado_em FROM publicacoes_capturadas" + filtro +
                " ORDER BY " + ordenacao + " LIMIT ? OFFSET ?",
                (*valores, *parametros_ordem, limite, deslocamento),
            )
            linhas = [_linha_publicacao(linha) for linha in cursor.fetchall()]
            ids = sorted({p["caso_id"] for p in linhas if p["caso_id"]})
            titulos = {}
            if ids:
                marcadores = ",".join("?" * len(ids))
                titulos = dict(conexao.execute(f"SELECT id, titulo FROM casos WHERE id IN ({marcadores})", ids).fetchall())
        triagens = self.obter_triagens([p["hash"] for p in linhas])
        destinos = self.destinos(linhas)
        for p in linhas:
            p["caso_titulo"] = titulos.get(p["caso_id"]) if p["caso_id"] else None
            p["triagem"] = triagens.get(p["hash"])
            p["destino"] = destinos.get(p["hash"])
        return linhas

    def destinos(self, publicacoes: list[dict]) -> dict[str, dict | None]:
        """Para quem é cada publicação: {'tipo': 'cliente', 'clientes': [...]}, {'tipo': 'contraria'} ou None.
        Em publicação vinculada a processo, só vale cliente desse processo; sem vínculo, qualquer cliente."""
        if not publicacoes:
            return {}
        with _abrir(self.caminho) as conexao:
            clientes = [{"id": r[0], "nome": r[1], "cpf_cnpj": r[2], "perfil": r[3]}
                        for r in conexao.execute("SELECT id, nome, cpf_cnpj, perfil FROM clientes")]
            geral = _polos.montar_indice(clientes)
            casos = {c: p for c, p in conexao.execute(
                f"SELECT id, cliente_id FROM casos WHERE id IN ({','.join('?' * len({q['caso_id'] for q in publicacoes if q['caso_id']}))})",
                list({q["caso_id"] for q in publicacoes if q["caso_id"]}))} if any(q["caso_id"] for q in publicacoes) else {}
            polos_por_caso = RegistroClientesCasos._polos_dos_casos(conexao, casos)
        indices, resultado = {}, {}
        for pub in publicacoes:
            destinatarios = (pub.get("dados") or {}).get("destinatarios") or []
            caso_id = pub.get("caso_id")
            if caso_id and caso_id in polos_por_caso:
                if caso_id not in indices:
                    membros = {x["cliente_id"] for x in polos_por_caso[caso_id]}
                    indices[caso_id] = (_polos.montar_indice(clientes, limitar_a=membros), {x["cliente_id"]: x["polo"] for x in polos_por_caso[caso_id]})
                indice, polos_caso = indices[caso_id]
            else:
                indice, polos_caso = geral, None
            resultado[pub["hash"]] = _polos.destino_da_publicacao(destinatarios, indice, polos_caso)
        return resultado

    def hashes_para_clientes(self, status: str | None = None, data: str | None = None, *, tipo: str | None = None,
                             desde: str | None = None, ate: str | None = None, busca: str | None = None,
                             referencias: list[str] | None = None, limite: int = 5000) -> list[str]:
        """Hashes das publicações (com os mesmos filtros da lista) destinadas a clientes."""
        filtro, valores = self._filtro_data(status, data, tipo, desde, ate, busca, referencias)
        with _abrir(self.caminho) as conexao:
            linhas = [_linha_publicacao(r) for r in conexao.execute(
                "SELECT hash, monitoramento_id, nome_pesquisado, numero_processo, dados, status, caso_id, criado_em "
                "FROM publicacoes_capturadas" + filtro + " LIMIT ?", (*valores, limite))]
        return [h for h, d in self.destinos(linhas).items() if d and d["tipo"] == "cliente"]

    def unificar_duplicadas(self, aplicar: bool = False) -> dict:
        """Junta publicações já guardadas em duplicidade (mesmo conteúdo, hashes diferentes). Fica a
        mais "trabalhada" (tratada/arquivada, vinculada a processo, com atividade) ou, no empate, a mais
        antiga; ela herda vínculo e situação das outras, e atividades e histórico passam a apontar para
        ela. Sem `aplicar`, só informa o que seria feito."""
        with self._trava, _abrir(self.caminho) as conexao, conexao:
            conexao.execute("BEGIN IMMEDIATE")
            grupos = conexao.execute(
                "SELECT impressao FROM publicacoes_capturadas WHERE impressao IS NOT NULL "
                "GROUP BY impressao HAVING COUNT(*) > 1").fetchall()
            removidas, exemplos = 0, []
            for (impressao,) in grupos:
                linhas = conexao.execute(
                    "SELECT hash, status, caso_id, criado_em, numero_processo FROM publicacoes_capturadas WHERE impressao = ?", (impressao,)).fetchall()
                def pontos(l):
                    atividade = conexao.execute("SELECT 1 FROM caso_atividades WHERE origem_djen_hash = ?", (l[0],)).fetchone()
                    return 2 * (l[1] != "nao_tratada") + 2 * bool(l[2]) + bool(atividade)
                # Maior pontuação; no empate vence a mais antiga (data ISO maior = mais nova, por isso o sinal negativo).
                sobrevivente = max(linhas, key=lambda l: (pontos(l), [-ord(c) for c in (l[3] or "")]))
                outras = [l for l in linhas if l[0] != sobrevivente[0]]
                exemplos.append({"numero_processo": sobrevivente[4], "mantida": sobrevivente[0], "removidas": [l[0] for l in outras]})
                removidas += len(outras)
                if not aplicar:
                    continue
                destino = sobrevivente[0]
                caso = sobrevivente[2] or next((l[2] for l in outras if l[2]), None)
                status = sobrevivente[1]
                if status == "nao_tratada":
                    status = next((l[1] for l in outras if l[1] == "tratada"), None) or next((l[1] for l in outras if l[1] == "arquivada"), "nao_tratada")
                conexao.execute("UPDATE publicacoes_capturadas SET caso_id = ?, status = ? WHERE hash = ?", (caso, status, destino))
                for (h,) in [(l[0],) for l in outras]:
                    conexao.execute("UPDATE caso_atividades SET origem_djen_hash = ? WHERE origem_djen_hash = ?", (destino, h))
                    conexao.execute("UPDATE publicacao_revisoes SET hash = ? WHERE hash = ?", (destino, h))
                    conexao.execute("DELETE FROM publicacao_triagem WHERE triagem_hash = ?", (h,))
                    conexao.execute("DELETE FROM notificacoes WHERE evento_id IN (SELECT id FROM notificacao_eventos WHERE publicacao_hash = ?)", (h,))
                    conexao.execute("DELETE FROM notificacao_eventos WHERE publicacao_hash = ?", (h,))
                    conexao.execute("DELETE FROM caso_eventos WHERE tipo = 'publicacao' AND json_extract(conteudo, '$.hash') = ?", (h,))
                    conexao.execute("DELETE FROM publicacoes_capturadas WHERE hash = ?", (h,))
        return {"grupos": len(grupos), "removidas": removidas, "aplicado": aplicar, "exemplos": exemplos[:20]}

    def obter_triagens(self, hashes: list[str]) -> dict[str, dict]:
        if not hashes:
            return {}
        with _abrir(self.caminho) as conexao:
            return {h: json.loads(r) for h, r in conexao.execute(
                f"SELECT triagem_hash, triagem_resultado FROM publicacao_triagem WHERE triagem_hash IN ({','.join('?' * len(hashes))})", hashes)}

    def salvar_triagem(self, hash_publicacao: str, resultado: dict, agora) -> None:
        with self._trava, _abrir(self.caminho) as conexao, conexao:
            conexao.execute(
                "INSERT INTO publicacao_triagem VALUES (?, ?, ?, ?) ON CONFLICT(triagem_hash) DO UPDATE SET "
                "triagem_modelo=excluded.triagem_modelo, triagem_resultado=excluded.triagem_resultado, triagem_em=excluded.triagem_em",
                (hash_publicacao, resultado.get("modelo") or "", json.dumps(resultado, ensure_ascii=False), agora().isoformat()))

    def hashes_sem_triagem(self, limite: int = 100) -> list[str]:
        """Publicações ainda não tratadas e sem triagem, as mais recentes primeiro."""
        with _abrir(self.caminho) as conexao:
            return [r[0] for r in conexao.execute(
                "SELECT hash FROM publicacoes_capturadas WHERE status = 'nao_tratada' AND hash NOT IN "
                "(SELECT triagem_hash FROM publicacao_triagem) ORDER BY criado_em DESC LIMIT ?", (limite,))]

    def contar_por_status(self, data: str | None = None, *, tipo: str | None = None, desde: str | None = None,
                          ate: str | None = None, busca: str | None = None,
               referencias: list[str] | None = None) -> dict[str, int]:
        """Quantidade por situação com os demais filtros aplicados (atalhos da tela)."""
        filtro, valores = self._filtro_data(None, data, tipo, desde, ate, busca, referencias)
        contagem = {s: 0 for s in sorted(_STATUS_PUBLICACAO_VALIDOS)}
        with _abrir(self.caminho) as conexao:
            for status, quantidade in conexao.execute(
                    "SELECT status, COUNT(*) FROM publicacoes_capturadas" + filtro + " GROUP BY status", valores):
                contagem[status] = quantidade
        return contagem

    def tipos_disponiveis(self) -> list[str]:
        """Tipos de comunicação já capturados (opções do filtro Tipo)."""
        with _abrir(self.caminho) as conexao:
            return [r[0] for r in conexao.execute(
                "SELECT DISTINCT json_extract(dados, '$.tipoComunicacao') AS t FROM publicacoes_capturadas "
                "WHERE t IS NOT NULL AND t != '' ORDER BY t")]

    def referencias_disponiveis(self) -> list[str]:
        """Referências pesquisadas já capturadas (opções do filtro Referência)."""
        with _abrir(self.caminho) as conexao:
            return [r[0] for r in conexao.execute(
                "SELECT DISTINCT nome_pesquisado FROM publicacoes_capturadas "
                "WHERE nome_pesquisado IS NOT NULL AND nome_pesquisado != '' ORDER BY nome_pesquisado COLLATE NOCASE")]

    def datas_disponiveis(self, status: str | None = None) -> dict[str, int]:
        filtro, valores = self._filtro_data(status)
        with _abrir(self.caminho) as conexao:
            return {data: quantidade for data, quantidade in conexao.execute(
                "SELECT substr(json_extract(dados, '$.data_disponibilizacao'), 1, 10) AS dia, COUNT(*) "
                "FROM publicacoes_capturadas" + filtro + " GROUP BY dia", valores
            ) if data}

    def campos_djen(self) -> list[str]:
        """Catálogo completo, independente da página e do filtro atuais."""
        with _abrir(self.caminho) as conexao:
            return [r[0] for r in conexao.execute(
                "SELECT DISTINCT campo.key FROM publicacoes_capturadas, "
                "json_each(publicacoes_capturadas.dados) AS campo ORDER BY campo.key"
            )]

    def hashes_disponiveis(self, status: str | None = None, data: str | None = None, *, tipo: str | None = None,
                           desde: str | None = None, ate: str | None = None, busca: str | None = None,
                           referencias: list[str] | None = None) -> list[str]:
        filtro, valores = self._filtro_data(status, data, tipo, desde, ate, busca, referencias)
        with _abrir(self.caminho) as conexao:
            return [r[0] for r in conexao.execute(
                "SELECT hash FROM publicacoes_capturadas" + filtro, valores)]

    def atualizar_status_detalhado(self, hashes: list[str], status: str, usuario: str | None = None) -> dict:
        """Atualização atômica com identificação dos registros ausentes."""
        if status not in _STATUS_PUBLICACAO_VALIDOS:
            raise ValueError(f"status inválido: {status}")
        hashes = list(dict.fromkeys(hashes))
        with self._trava, _abrir(self.caminho) as conexao, conexao:
            # Reserva a escrita antes de verificar os IDs, evitando corrida com remoções.
            conexao.execute("BEGIN IMMEDIATE")
            existentes = []
            for hash_publicacao in hashes:
                cursor = conexao.execute(
                    "UPDATE publicacoes_capturadas SET status = ? WHERE hash = ?", (status, hash_publicacao))
                if cursor.rowcount:
                    existentes.append(hash_publicacao)
                    conexao.execute('INSERT INTO publicacao_revisoes(hash,usuario,status,acao,criado_em) VALUES (?,?,?,?,?)',
                        (hash_publicacao, usuario, status, 'alteracao_status', datetime.now(timezone.utc).isoformat()))
        encontrados = set(existentes)
        return {"atualizadas": len(existentes), "hashes_atualizados": existentes,
                "hashes_falharam": [h for h in hashes if h not in encontrados]}

    def contar(self, status: str | None = None, data: str | None = None, *, tipo: str | None = None,
               desde: str | None = None, ate: str | None = None, busca: str | None = None,
                           referencias: list[str] | None = None) -> int:
        filtro, valores = self._filtro_data(status, data, tipo, desde, ate, busca, referencias)
        with _abrir(self.caminho) as conexao:
            return conexao.execute("SELECT COUNT(*) FROM publicacoes_capturadas" + filtro, valores).fetchone()[0]

    def obter(self, hash_publicacao: str) -> dict | None:
        with _abrir(self.caminho) as conexao:
            linha = conexao.execute(
                "SELECT hash, monitoramento_id, nome_pesquisado, numero_processo, dados, status, "
                "caso_id, criado_em FROM publicacoes_capturadas WHERE hash = ?",
                (hash_publicacao,),
            ).fetchone()
        return _linha_publicacao(linha) if linha else None

    def atualizar_status(self, hashes: list[str], status: str, caso_id: str | None = None) -> int:
        """Atualiza o status (em lote) de uma lista de hashes. `caso_id`, se dado, também é
        gravado (uso: ao criar um caso a partir da publicação). Devolve quantas linhas mudaram."""
        if status not in _STATUS_PUBLICACAO_VALIDOS:
            raise ValueError(f"status inválido: {status}")
        if not hashes:
            return 0
        with self._trava, _abrir(self.caminho) as conexao, conexao:
            marcadores = ",".join("?" for _ in hashes)
            if caso_id is not None:
                cursor = conexao.execute(
                    f"UPDATE publicacoes_capturadas SET status = ?, caso_id = ? WHERE hash IN ({marcadores})",
                    (status, caso_id, *hashes),
                )
            else:
                cursor = conexao.execute(
                    f"UPDATE publicacoes_capturadas SET status = ? WHERE hash IN ({marcadores})",
                    (status, *hashes),
                )
            return cursor.rowcount

    def marcar_tratada_por_processo(self, numero_processo: str, caso_id: str) -> int:
        """Nome legado: apenas vincula ao processo; revisão permanece independente."""
        with self._trava, _abrir(self.caminho) as conexao, conexao:
            cursor = conexao.execute('UPDATE publicacoes_capturadas SET caso_id=? WHERE numero_processo=?',
                                     (caso_id, numero_processo))
            return cursor.rowcount

    def listar_por_caso(self, caso_id: str) -> list[dict]:
        """Publicações vinculadas a um caso específico, mais recentes primeiro."""
        with _abrir(self.caminho) as conexao:
            cursor = conexao.execute(
                "SELECT hash, monitoramento_id, nome_pesquisado, numero_processo, dados, status, "
                "caso_id, criado_em FROM publicacoes_capturadas WHERE caso_id = ? "
                "ORDER BY criado_em DESC",
                (caso_id,),
            )
            return [_linha_publicacao(linha) for linha in cursor.fetchall()]

    def vincular_caso(self, hash_publicacao: str, caso_id: str | None) -> bool:
        """Vincula ou desvincula (caso_id=None) uma publicação de um caso. Retorna True se achou."""
        with self._trava, _abrir(self.caminho) as conexao, conexao:
            cursor = conexao.execute(
                "UPDATE publicacoes_capturadas SET caso_id = ? WHERE hash = ?",
                (caso_id, hash_publicacao),
            )
            return cursor.rowcount > 0

    def desvincular_do_caso(self, hash_publicacao: str, caso_id: str) -> bool:
        """Remoção condicionada ao vínculo atual, no mesmo UPDATE."""
        with self._trava, _abrir(self.caminho) as conexao, conexao:
            cursor = conexao.execute(
                "UPDATE publicacoes_capturadas SET caso_id = NULL WHERE hash = ? AND caso_id = ?",
                (hash_publicacao, caso_id),
            )
            return cursor.rowcount > 0


def impressao_publicacao(numero_processo: str | None, dados: dict) -> str | None:
    """Identidade pelo CONTEÚDO de uma publicação (processo, data, tribunal, tipo e texto), independente
    do `hash` do DJEN. Pega a mesma intimação que chega duas vezes com hashes diferentes (captura
    manual e automática, busca avulsa, monitoramento por processo). A data de disponibilização entra
    na conta: uma republicação em outro dia continua sendo outra publicação, com prazo próprio."""
    texto = unicodedata.normalize("NFD", str(dados.get("texto") or "")).encode("ascii", "ignore").decode()
    texto = " ".join(texto.lower().split())[:3000]
    if not texto:
        return None
    numero = "".join(ch for ch in str(numero_processo or dados.get("numeroprocessocommascara") or "") if ch.isdigit())
    base = "|".join([numero, str(dados.get("data_disponibilizacao") or "")[:10], str(dados.get("siglaTribunal") or "").upper(),
                     str(dados.get("tipoComunicacao") or "").lower(), str(dados.get("tipoDocumento") or "").lower(), texto])
    return hashlib.sha256(base.encode()).hexdigest()


_DATA_COMPACTA = re.compile(r"^(\d{4})(\d{2})(\d{2})(?:(\d{2})(\d{2})(\d{2}))?$")


def _data_ordenavel(valor: str | None) -> str:
    """Converte datas compactas YYYYMMDD[HHMMSS] para ISO antes de comparar."""
    if not valor:
        return ""
    s = str(valor).strip()
    m = _DATA_COMPACTA.match(s)
    if not m:
        return s
    data = f"{m[1]}-{m[2]}-{m[3]}"
    return f"{data}T{m[4]}:{m[5]}:{m[6]}" if m[4] else data


def _ultimas_movimentacoes(conexao, ids: list[str]) -> dict[str, tuple[str, str]]:
    """Última movimentação conhecida de cada caso (DataJud na capa ou publicação vinculada)."""
    if not ids:
        return {}
    ph = ",".join("?" * len(ids))
    movimento_map: dict[str, tuple[str, str]] = {}

    def _considerar(caso_id: str, data: str | None, descricao: str | None) -> None:
        norm = _data_ordenavel(data)
        if not norm:
            return
        atual = movimento_map.get(caso_id)
        if atual is None or norm > atual[0]:
            movimento_map[caso_id] = (norm, (descricao or "").strip())

    for caso_id, movimentos in conexao.execute(
        f"SELECT caso_id, movimentos FROM caso_processo_capa WHERE caso_id IN ({ph}) AND movimentos IS NOT NULL", ids,
    ):
        try:
            lista = json.loads(movimentos) or []
        except (TypeError, ValueError):
            continue
        for mov in lista if isinstance(lista, list) else []:
            if isinstance(mov, dict):
                _considerar(str(caso_id), mov.get("dataHora"), mov.get("nome"))
    for caso_id, criado_em, disponibilizacao, tipo_comunicacao in conexao.execute(
        "SELECT e.caso_id, e.criado_em, json_extract(e.conteudo, '$.data_disponibilizacao'), "
        "json_extract(e.conteudo, '$.tipoComunicacao') FROM caso_eventos e "
        f"JOIN (SELECT caso_id, MAX(criado_em) AS ultimo FROM caso_eventos WHERE caso_id IN ({ph}) GROUP BY caso_id) u "
        "ON u.caso_id = e.caso_id AND u.ultimo = e.criado_em", ids,
    ):
        _considerar(str(caso_id), disponibilizacao or criado_em,
                    f"Publicação: {tipo_comunicacao}" if tipo_comunicacao else "Publicação no DJEN")
    return movimento_map


def _sem_movimentos_repetidos(movimentos):
    """Remove movimentos idênticos (todos os campos iguais, inclusive grau e complementos) que o
    DataJud ou a junção de instâncias repetem; a ordem original é preservada."""
    if not isinstance(movimentos, list):
        return movimentos
    vistos, unicos = set(), []
    for mov in movimentos:
        chave = json.dumps(mov, sort_keys=True, ensure_ascii=False, default=str)
        if chave not in vistos:
            vistos.add(chave)
            unicos.append(mov)
    return unicos


def _linha_publicacao(linha) -> dict:
    hash_, monitoramento_id, nome_pesquisado, numero_processo, dados, status, caso_id, criado_em = linha
    return {
        "hash": hash_, "monitoramento_id": monitoramento_id, "nome_pesquisado": nome_pesquisado,
        "numero_processo": numero_processo, "dados": json.loads(dados), "status": status,
        "caso_id": caso_id, "criado_em": criado_em,
    }


class CacheDataJud:
    """Cache SQLite para resultados do DataJud. Cada entrada expira após `ttl_s` segundos.

    `obter` devolve o dict gravado ou None (ausente/expirado).
    `gravar` persiste o resultado; `limpar_expirados` é chamado de tempos em tempos para
    evitar acúmulo de entradas velhas.
    """

    def __init__(self, caminho: str | Path, ttl_s: float = 3600.0) -> None:
        self.caminho = Path(caminho)
        self.ttl_s = ttl_s
        self._trava = threading.Lock()

    def obter(self, chave: str) -> dict | None:
        import time as _time
        with self._trava, _abrir(self.caminho) as conexao:
            linha = conexao.execute(
                "SELECT resultado, criado_em FROM cache_datajud WHERE chave = ?", (chave,)
            ).fetchone()
        if linha is None:
            return None
        resultado_json, criado_em = linha
        if _time.time() - criado_em > self.ttl_s:
            return None  # expirado; não remove aqui para evitar write sob lock de leitura
        return json.loads(resultado_json)

    def obter_expirado(self, chave: str) -> tuple[dict, float] | None:
        """Retorna (resultado, criado_em) mesmo quando o TTL expirou, para fallback stale-on-error."""
        with self._trava, _abrir(self.caminho) as conexao:
            linha = conexao.execute(
                "SELECT resultado, criado_em FROM cache_datajud WHERE chave = ?", (chave,)
            ).fetchone()
        if linha is None:
            return None
        resultado_json, criado_em = linha
        return json.loads(resultado_json), float(criado_em)

    def gravar(self, chave: str, resultado: dict) -> None:
        import time as _time
        with self._trava, _abrir(self.caminho) as conexao, conexao:
            conexao.execute(
                "INSERT OR REPLACE INTO cache_datajud (chave, resultado, criado_em) VALUES (?, ?, ?)",
                (chave, json.dumps(resultado), _time.time()),
            )

    def limpar_expirados(self) -> int:
        import time as _time
        corte = _time.time() - self.ttl_s
        with self._trava, _abrir(self.caminho) as conexao, conexao:
            cursor = conexao.execute("DELETE FROM cache_datajud WHERE criado_em < ?", (corte,))
            return cursor.rowcount

    def stats(self) -> dict:
        """Retorna {"total": N, "validos": M} sem remover entradas expiradas."""
        import time as _time
        corte = _time.time() - self.ttl_s
        with self._trava, _abrir(self.caminho) as conexao:
            (total,) = conexao.execute("SELECT COUNT(*) FROM cache_datajud").fetchone()
            (validos,) = conexao.execute(
                "SELECT COUNT(*) FROM cache_datajud WHERE criado_em >= ?", (corte,)
            ).fetchone()
        return {"total": total, "validos": validos}
