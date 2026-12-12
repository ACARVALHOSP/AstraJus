"""Servidor MCP "cnj-processual": consulta processual judicial brasileira via APIs públicas do CNJ.

Tools expostas:
- consultar_processo_datajud: metadados e movimentações de processo (API Pública DataJud).
- consultar_publicacoes_djen: publicações/intimações no DJEN (API Comunica PJe).
- baixar_certidao_djen: baixa a certidão PDF de uma publicação e salva em arquivo temporário.
- buscar_feriados_forenses: feriados forenses por município/comarca, ano e tribunal (TJSP via API oficial; demais tribunais calculado por UF).

Transporte: stdio. Atenção: nada deve ser impresso em stdout (ele é o canal do protocolo);
logs vão para stderr.
"""

import argparse
import asyncio
import base64
import contextvars
import hashlib
import hmac
import json
import logging
import math
import os
import random
import re
import secrets
import smtplib
import sqlite3
import ssl
import sys
import tempfile
import threading
import time
import unicodedata
from collections import deque
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from html import escape as _escapar
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit
from zoneinfo import ZoneInfo

import cnj
import tpu
import asaas_integracao
import automacoes
import autocadastro
import nomes as nomes_mod
import polos as polos_mod
import regras_responsavel
import agenda_atividades
import financeiro_juridico
import triagem
import emails_html
import notificacoes
import regras_prazo
import horas
import documentos
import prazos_contraprova
import dossie_prazo
import contratos_honorarios
import monitoramento_runtime
import db as _db
import google_integracao
import integracoes
import integracoes_http
import escritorio
import usuarios_admin
from _util import _hash_token, hash_origem_djen_valido, origem_djen_legada
from db import (
    CacheDataJud, ConflitoClientesLote, RegistroClientesCasos, RegistroIntegracaoGoogle, RegistroMonitoramentos,
    RegistroPublicacoesOAB, RegistroUsuarios,
)

import httpx
from mcp.server.fastmcp import Context, FastMCP
from mcp.server.transport_security import TransportSecuritySettings

logging.basicConfig(stream=sys.stderr, level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
log = logging.getLogger("cnj-processual")

mcp = FastMCP("cnj-processual")

# --- Configuração -----------------------------------------------------------

DATAJUD_BASE_URL = "https://api-publica.datajud.cnj.jus.br"
# Chave pública oficial divulgada pelo CNJ em https://datajud-wiki.cnj.jus.br/api-publica/.
# O CNJ pode rotacioná-la a qualquer momento: se as consultas começarem a retornar 401/403,
# verifique a wiki e defina a variável de ambiente DATAJUD_API_KEY com a chave atual.
DATAJUD_API_KEY_PADRAO = "cDZHYzlZa0JadVREZDJCendQbXY6SkJlTzNjLV9TRENyQk1RdnFKZGRQdw=="

DJEN_BASE_URL = "https://comunicaapi.pje.jus.br/api/v1/comunicacao"

# A API DataJud é frequentemente lenta e o balanceador (NSX LB) corta conexões aos 60s com HTTP 504.
# Em consultas interativas (tela/MCP), usamos 62s de timeout e 2 tentativas (<= ~130s, cabendo com folga
# no limite de 170s do frontend). Retentativas mais longas ficam reservadas ao job em segundo plano.
DATAJUD_TIMEOUT_S = 62.0
DATAJUD_TIMEOUT_PARCIAL_RETRY_S = 20.0  # teto do retry único de refinamento quando já há hits válidos
DATAJUD_TIMEOUT_SONDA_INTERATIVA_S = 20.0  # tentativa rápida única em clique manual quando o circuito está aberto
try:
    DATAJUD_CIRCUIT_COOLDOWN_S = max(30.0, float(os.environ.get("CNJ_DATAJUD_COOLDOWN_S", "180")))
except ValueError:
    DATAJUD_CIRCUIT_COOLDOWN_S = 180.0
DATAJUD_TENTATIVAS = 2  # interativo (tela/MCP)
try:
    DATAJUD_TENTATIVAS_FUNDO = max(1, int(os.environ.get("CNJ_DATAJUD_TENTATIVAS_FUNDO", "4")))
except ValueError:
    DATAJUD_TENTATIVAS_FUNDO = 4
DATAJUD_BACKOFF_S = 3.0

DJEN_TIMEOUT_S = 30.0
DJEN_TENTATIVAS = 2  # 1 tentativa inicial + 1 retry para falhas transitórias
DJEN_BACKOFF_S = 2.0
DJEN_STATUS_TRANSITORIOS = {500, 502, 503, 504}
# O DJEN limita ~20 requisições/min por IP (X-RateLimit-Limit): no 429 espera a janela reabrir e repete.
DJEN_ESPERAS_429 = 3
DJEN_ESPERA_429_S = 60.0

CERTIDAO_DIR = Path(tempfile.gettempdir()) / "cnj-processual" / "certidoes"
CERTIDAO_RETENCAO_DIAS = 7
# Links de download de certidão valem por este tempo. O segredo assina os links; sem
# CNJ_MCP_SEGREDO, um segredo aleatório é gerado a cada inicialização (os links antigos deixam de valer).
CERTIDAO_LINK_VALIDADE_S = 15 * 60
_SEGREDO_CERTIDAO = os.environ.get("CNJ_MCP_SEGREDO", "").strip() or secrets.token_hex(32)
_NOME_CERTIDAO = re.compile(r"certidao_[A-Za-z0-9]+\.pdf")

# Monitoramento: acompanhamento recorrente de um processo/OAB, com aviso por e-mail quando sai
# publicação nova. Só existe em modo HTTP (precisa de SMTP e de um usuário com e-mail como nome).
MONITORAMENTO_MAX_POR_USUARIO = 5
MONITORAMENTO_INTERVALO_HORAS = 6
MONITORAMENTO_EXPIRACAO_DIAS = 180
MONITORAMENTO_RETROATIVO_DIAS = 90
MONITORAMENTO_MAX_HASHES_LEMBRADOS = 50

DATAJUD_CACHE_TTL_S = 3600.0  # resultados do DataJud ficam em cache por 1 hora

# Limitador global de tráfego ao DataJud: a API pública devolve 429/504 quando várias consultas
# chegam juntas. Um semáforo limita as requisições em voo e um intervalo mínimo espaça os inícios.
try:
    DATAJUD_MAX_CONCORRENTES = max(1, int(os.environ.get("CNJ_DATAJUD_MAX_CONCORRENTES", "3")))
except ValueError:
    DATAJUD_MAX_CONCORRENTES = 3
try:
    DATAJUD_INTERVALO_S = max(0.0, float(os.environ.get("CNJ_DATAJUD_INTERVALO_S", "0.5")))
except ValueError:
    DATAJUD_INTERVALO_S = 0.5
DATAJUD_BACKOFFS_S = (2.0, 5.0, 12.0)  # espera após a 1ª, 2ª e 3ª falha (4 tentativas)
DATAJUD_BACKOFF_JITTER = 0.25          # acréscimo aleatório de até 25%
DATAJUD_RETRY_AFTER_MAX_S = 30.0       # teto para o cabeçalho Retry-After

# Job de movimentos: cada rodada reprocessa só os processos que falharam por instabilidade do
# DataJud (resposta parcial vazia, 429/502/503/504, timeout), com backoff exponencial entre rodadas.
# Padrão de 3 rodadas evita loop infinito quando o cluster do CNJ fica degradado (0 = sem limite).
try:
    DATAJUD_RODADA_INTERVALO_S = max(0.0, float(os.environ.get("CNJ_DATAJUD_RODADA_S", "60")))
except ValueError:
    DATAJUD_RODADA_INTERVALO_S = 60.0
DATAJUD_RODADA_BACKOFF_MAX_S = 600.0
try:
    DATAJUD_RODADAS_MAX = max(0, int(os.environ.get("CNJ_DATAJUD_RODADAS_MAX", "3")))
except ValueError:
    DATAJUD_RODADAS_MAX = 3

# Contexto de execução em segundo plano (ex.: job de movimentos): usado para reduzir prioridade na fila,
# usar mais tentativas e não aceitar cache expirado como se fosse atualização nova.
_DATAJUD_CONTEXTO_FUNDO: contextvars.ContextVar[bool] = contextvars.ContextVar("datajud_fundo", default=False)

# Semáforo/lock criados sob demanda, dentro do loop em execução (ver _limitador_datajud).
_LOOP_DATAJUD = None
_SEM_DATAJUD = None
_SEM_DATAJUD_FUNDO = None
_COND_DATAJUD = None
_INTERATIVAS_AGUARDANDO_DATAJUD = 0
_LOCK_INTERVALO_DATAJUD = None
_ULTIMO_INICIO_DATAJUD = 0.0


def _limitador_datajud():
    """Devolve (semáforo, lock) do limitador global, criando-os na primeira chamada.

    asyncio.Semaphore/Lock ficam presos ao loop em que foram criados; por isso são criados
    sob demanda e recriados quando a chamada vem de outro loop (comum em testes com asyncio.run).
    """
    global _LOOP_DATAJUD, _SEM_DATAJUD, _SEM_DATAJUD_FUNDO, _COND_DATAJUD
    global _INTERATIVAS_AGUARDANDO_DATAJUD, _LOCK_INTERVALO_DATAJUD, _ULTIMO_INICIO_DATAJUD
    loop = asyncio.get_running_loop()
    if _SEM_DATAJUD is None or _LOOP_DATAJUD is not loop:
        _LOOP_DATAJUD = loop
        _SEM_DATAJUD = asyncio.Semaphore(DATAJUD_MAX_CONCORRENTES)
        # Job em segundo plano ocupa no máximo 1 vaga, preservando vagas para consultas interativas.
        _SEM_DATAJUD_FUNDO = asyncio.Semaphore(1)
        _COND_DATAJUD = asyncio.Condition()
        _INTERATIVAS_AGUARDANDO_DATAJUD = 0
        _LOCK_INTERVALO_DATAJUD = asyncio.Lock()
        _ULTIMO_INICIO_DATAJUD = 0.0
    return _SEM_DATAJUD, _LOCK_INTERVALO_DATAJUD


@asynccontextmanager
async def _vaga_datajud(em_fundo: bool):
    """Adquire vaga no limitador global dando prioridade a consultas interativas sobre o background."""
    global _INTERATIVAS_AGUARDANDO_DATAJUD, _ULTIMO_INICIO_DATAJUD
    semaforo, lock_intervalo = _limitador_datajud()
    cond = _COND_DATAJUD
    sem_fundo = _SEM_DATAJUD_FUNDO

    if em_fundo:
        async with sem_fundo:
            async with cond:
                await cond.wait_for(lambda: _INTERATIVAS_AGUARDANDO_DATAJUD == 0)
            async with semaforo:
                async with lock_intervalo:
                    espera_intervalo = _ULTIMO_INICIO_DATAJUD + DATAJUD_INTERVALO_S - time.monotonic()
                    if espera_intervalo > 0:
                        await asyncio.sleep(espera_intervalo)
                    _ULTIMO_INICIO_DATAJUD = time.monotonic()
                yield
    else:
        decrementado = False
        async with cond:
            _INTERATIVAS_AGUARDANDO_DATAJUD += 1
        try:
            async with semaforo:
                async with cond:
                    _INTERATIVAS_AGUARDANDO_DATAJUD = max(0, _INTERATIVAS_AGUARDANDO_DATAJUD - 1)
                    decrementado = True
                    if _INTERATIVAS_AGUARDANDO_DATAJUD == 0:
                        cond.notify_all()
                async with lock_intervalo:
                    espera_intervalo = _ULTIMO_INICIO_DATAJUD + DATAJUD_INTERVALO_S - time.monotonic()
                    if espera_intervalo > 0:
                        await asyncio.sleep(espera_intervalo)
                    _ULTIMO_INICIO_DATAJUD = time.monotonic()
                yield
        finally:
            if not decrementado:
                async with cond:
                    _INTERATIVAS_AGUARDANDO_DATAJUD = max(0, _INTERATIVAS_AGUARDANDO_DATAJUD - 1)
                    if _INTERATIVAS_AGUARDANDO_DATAJUD == 0:
                        cond.notify_all()


MONITORAMENTO_AVISO_EXPIRACAO_DIAS = 30  # avisa por e-mail N dias antes de expirar
MONITORAMENTO_BACKOFF_MAX_HORAS = 48.0   # teto do backoff exponencial por monitoramento
MONITORAMENTO_MAX_CONCORRENTES = 3       # semáforo para o loop de verificação/captura

# Graus de jurisdição usados pelo DataJud no campo "grau".
_DESCRICAO_GRAU = {
    "G1": "1º grau (primeira instância)",
    "G2": "2º grau (recurso ao tribunal de justiça ou TRF)",
    "JE": "juizado especial",
    "TR": "turma recursal",
    "STJ": "Superior Tribunal de Justiça",
    "STF": "Supremo Tribunal Federal",
    "TST": "Tribunal Superior do Trabalho",
    "TSE": "Tribunal Superior Eleitoral",
    "STM": "Superior Tribunal Militar",
}

# Transporte HTTP injetável para testes (httpx.MockTransport). Em produção fica None,
# e o httpx usa a rede normalmente.
_TRANSPORTE_HTTP: httpx.AsyncBaseTransport | None = None
_COFRE_INTEGRACOES = None


def _config_integracao(nome, padrao=''):
    return _COFRE_INTEGRACOES.valor(nome, padrao) if _COFRE_INTEGRACOES else os.environ.get(nome, padrao)


def _cliente(timeout: float, **kwargs) -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=httpx.Timeout(timeout), transport=_TRANSPORTE_HTTP, **kwargs)


def _datajud_api_key() -> str:
    # Chave vazia no cofre (ex.: env DATAJUD_API_KEY= vazia) geraria "APIKey " e erro de header.
    return _config_integracao("DATAJUD_API_KEY", "").strip() or DATAJUD_API_KEY_PADRAO


def _asaas_config() -> tuple[str, str] | None:
    """URL base + API key do Asaas para o ambiente configurado em ASAAS_AMBIENTE
    ('sandbox', padrão, ou 'producao'). None se a chave do ambiente atual não estiver definida
    no servidor (ASAAS_API_KEY_SANDBOX ou ASAAS_API_KEY)."""
    if (_config_integracao("ASAAS_AMBIENTE") or "sandbox").strip().lower() == "producao":
        chave = _config_integracao("ASAAS_API_KEY", "").strip()
        return (asaas_integracao.URL_BASE_PRODUCAO, chave) if chave else None
    chave = _config_integracao("ASAAS_API_KEY_SANDBOX", "").strip()
    return (asaas_integracao.URL_BASE_SANDBOX, chave) if chave else None


def _ambiente_asaas(url_base: str) -> str:
    return "producao" if url_base == asaas_integracao.URL_BASE_PRODUCAO else "sandbox"


def _agora_utc() -> datetime:
    return datetime.now(timezone.utc)


# A cópia local das cobranças é refeita por inteiro quando passa deste tempo; entre uma e outra,
# o webhook do Asaas mantém cada cobrança atualizada.
_ASAAS_SINCRONIZACAO_MAX_S = 30 * 60

# Quanto o cadastro de um processo espera pela pasta no Drive. Passado esse tempo, a criação continua
# em segundo plano (a pasta aparece no processo quando terminar) e o cadastro responde na hora.
PASTA_DRIVE_ESPERA_S = float(os.environ.get("CNJ_PASTA_DRIVE_ESPERA_S", "15"))


def _sincronizacao_vencida(sincronizado_em: str | None) -> bool:
    if not sincronizado_em:
        return True
    try:
        momento = datetime.fromisoformat(sincronizado_em)
    except ValueError:
        return True
    return (_agora_utc() - momento).total_seconds() > _ASAAS_SINCRONIZACAO_MAX_S


def _so_digitos(valor: str | None) -> str:
    """Remove máscara e qualquer caractere não numérico (ex: '1006314-27.2023.8.26.0005' -> '10063142720238260005')."""
    return re.sub(r"\D", "", valor or "")


def _erro(mensagem: str, **extra) -> dict:
    return {"erro": True, "mensagem": mensagem, **extra}


def _total_hits(hits: dict) -> int:
    """Lê o total do Elasticsearch, que pode vir como {"value": n} (ES 7+) ou como inteiro."""
    total = hits.get("total", 0)
    if isinstance(total, dict):
        total = total.get("value", 0)
    try:
        return int(total or 0)
    except (TypeError, ValueError):
        return 0


def _json_da_resposta(resp: httpx.Response) -> tuple[Any, dict | None]:
    """Devolve (dados, None) ou (None, erro) se o corpo não for JSON."""
    try:
        return resp.json(), None
    except ValueError:
        return None, _erro(f"Resposta não é JSON válido (HTTP {resp.status_code}): {resp.text[:300]}")


# --- Utilitários de texto (HTML do DJEN) -------------------------------------

class _ExtratorTexto(HTMLParser):
    """Extrai texto puro de HTML, ignorando o conteúdo de <style>, <script> e <head>."""

    _IGNORADAS = {"style", "script", "head"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._partes: list[str] = []
        self._ignorando = 0

    def handle_starttag(self, tag, attrs):
        if tag in self._IGNORADAS:
            self._ignorando += 1
        elif tag in {"br", "p", "div", "tr", "li", "section", "article", "header", "table"}:
            self._partes.append("\n")
        elif tag in {"td", "th"}:
            self._partes.append(" ")

    def handle_endtag(self, tag):
        if tag in self._IGNORADAS and self._ignorando:
            self._ignorando -= 1
        elif tag in {"p", "div", "tr", "li", "section", "article", "table"}:
            self._partes.append("\n")

    def handle_data(self, data):
        if not self._ignorando:
            self._partes.append(data)

    def texto(self) -> str:
        bruto = "".join(self._partes)
        linhas = [re.sub(r"[ \t\xa0]+", " ", linha).strip() for linha in bruto.splitlines()]
        # Colapsa sequências de linhas vazias em no máximo uma.
        saida: list[str] = []
        for linha in linhas:
            if linha or (saida and saida[-1]):
                saida.append(linha)
        return "\n".join(saida).strip()


def _html_para_texto(conteudo: str | None) -> str:
    """Decodifica entidades HTML (ex: &aacute;) e remove tags, devolvendo texto legível."""
    if not conteudo:
        return ""
    extrator = _ExtratorTexto()  # convert_charrefs=True já decodifica entidades (&aacute; -> á)
    extrator.feed(conteudo)
    extrator.close()
    return extrator.texto()


class _ExtratorTextoFormatado(_ExtratorTexto):
    """Como _ExtratorTexto, mas mantém negrito, itálico e sublinhado como <b>, <i> e <u> (sem atributos).
    Todo o resto é descartado e o texto sai escapado: o resultado só contém essas três tags e quebras de linha."""

    _INLINE = {"b": "b", "strong": "b", "i": "i", "em": "i", "u": "u", "ins": "u"}

    def __init__(self) -> None:
        super().__init__()
        self._abertas: list[str] = []

    def handle_starttag(self, tag, attrs):
        super().handle_starttag(tag, attrs)
        if not self._ignorando and tag in self._INLINE:
            self._abertas.append(self._INLINE[tag])
            self._partes.append(f"<{self._INLINE[tag]}>")

    def handle_endtag(self, tag):
        super().handle_endtag(tag)
        nome = self._INLINE.get(tag)
        if nome and not self._ignorando and nome in self._abertas:
            while self._abertas:   # fecha na ordem, mesmo que o HTML de origem esteja mal aninhado
                topo = self._abertas.pop()
                self._partes.append(f"</{topo}>")
                if topo == nome:
                    break

    def handle_data(self, data):
        if not self._ignorando:
            self._partes.append(_escapar(data, quote=False))

    def texto(self) -> str:
        while self._abertas:
            self._partes.append(f"</{self._abertas.pop()}>")
        bruto = "".join(self._partes)
        linhas = [re.sub(r"[ \t\xa0]+", " ", linha).strip() for linha in bruto.splitlines()]
        saida: list[str] = []
        for linha in linhas:
            vazia = not re.sub(r"</?[biu]>", "", linha)
            if not vazia or (saida and saida[-1]):
                saida.append("" if vazia else linha)
        return "\n".join(saida).strip()


def _html_sanitizado(conteudo: str | None) -> str | None:
    """Texto com negrito/itálico/sublinhado do HTML do DJEN, ou None se não houver nenhuma formatação."""
    if not conteudo:
        return None
    extrator = _ExtratorTextoFormatado()
    extrator.feed(conteudo)
    extrator.close()
    resultado = extrator.texto()
    return resultado if re.search(r"</?[biu]>", resultado) else None


# --- Circuit breaker (DJEN e DataJud) ----------------------------------------


class CircuitBreaker:
    """Evita chamadas a APIs com falha persistente: após N falhas consecutivas o circuito abre e
    permanece assim por cooldown_s segundos; depois vai a semi-aberto e uma única sonda confirma
    se a API voltou.

    Thread-safe via threading.Lock (asyncio + APScheduler podem correr em threads diferentes).
    """

    FECHADO = "fechado"
    ABERTO = "aberto"
    SEMI_ABERTO = "semi_aberto"

    def __init__(self, nome: str, falhas_para_abrir: int = 3, cooldown_s: float = 300.0, agora=time.time) -> None:
        self.nome = nome
        self.falhas_para_abrir = falhas_para_abrir
        self.cooldown_s = cooldown_s
        self._agora = agora
        self._estado = self.FECHADO
        self._falhas_consecutivas = 0
        self._aberto_em: float | None = None
        self._lock = threading.Lock()

    def pode_tentar(self) -> bool:
        """True se pode prosseguir. Circuito aberto retorna False até o cooldown expirar; então
        vai a semi-aberto e permite uma única tentativa de sonda."""
        with self._lock:
            if self._estado == self.FECHADO:
                return True
            if self._estado == self.ABERTO:
                if self._agora() - (self._aberto_em or 0) >= self.cooldown_s:
                    self._estado = self.SEMI_ABERTO
                    log.info("CircuitBreaker %s: semi-aberto — testando disponibilidade", self.nome)
                    return True
                return False
            return True  # SEMI_ABERTO: permite a sonda

    def registrar_sucesso(self) -> None:
        with self._lock:
            self._falhas_consecutivas = 0
            if self._estado != self.FECHADO:
                log.info("CircuitBreaker %s: fechado — API disponível novamente", self.nome)
            self._estado = self.FECHADO

    def registrar_falha(self) -> None:
        with self._lock:
            self._falhas_consecutivas += 1
            if self._estado == self.SEMI_ABERTO or self._falhas_consecutivas >= self.falhas_para_abrir:
                self._estado = self.ABERTO
                self._aberto_em = self._agora()
                log.warning(
                    "CircuitBreaker %s: aberto após %d falha(s) consecutiva(s) — próxima tentativa em %ds",
                    self.nome, self._falhas_consecutivas, int(self.cooldown_s),
                )

    @property
    def estado(self) -> str:
        with self._lock:
            return self._estado

    def cooldown_restante(self) -> float:
        with self._lock:
            if self._estado == self.ABERTO and self._aberto_em is not None:
                return max(0.0, self.cooldown_s - (self._agora() - self._aberto_em))
            return 0.0

    def esta_em_cooldown(self) -> bool:
        return self.cooldown_restante() > 0.0


# 3 falhas consecutivas abrem o circuito; DJEN reabre em 5 min, DataJud em 3 min (por tribunal).
_CIRCUIT_DJEN = CircuitBreaker("DJEN", falhas_para_abrir=3, cooldown_s=300.0)
_CIRCUIT_DATAJUD = CircuitBreaker("DataJud", falhas_para_abrir=3, cooldown_s=DATAJUD_CIRCUIT_COOLDOWN_S)
_CIRCUIT_DATAJUD_PADRAO = _CIRCUIT_DATAJUD
_CIRCUITS_DATAJUD: dict[str, CircuitBreaker] = {}
_LOCK_CIRCUITS_DATAJUD = threading.Lock()
_RE_TRIBUNAL_URL_DATAJUD = re.compile(r"/api_publica_([a-z0-9-]+?)/_search")


def _tribunal_da_url_datajud(url: str) -> str | None:
    m = _RE_TRIBUNAL_URL_DATAJUD.search(url or "")
    return m.group(1).lower() if m else None


def _circuito_datajud(tribunal: str | None = None) -> CircuitBreaker:
    """Retorna o CircuitBreaker do tribunal informado (ex.: tjsp, stj) para que a saturação de um
    índice não bloqueie outros tribunais. Se `_CIRCUIT_DATAJUD` tiver sido substituído (ex.: testes),
    usa a instância injetada."""
    if _CIRCUIT_DATAJUD is not _CIRCUIT_DATAJUD_PADRAO:
        return _CIRCUIT_DATAJUD
    sigla = (tribunal or "").strip().lower()
    if not sigla:
        return _CIRCUIT_DATAJUD
    with _LOCK_CIRCUITS_DATAJUD:
        cb = _CIRCUITS_DATAJUD.get(sigla)
        if cb is None:
            cb = CircuitBreaker(f"DataJud:{sigla}", falhas_para_abrir=3, cooldown_s=DATAJUD_CIRCUIT_COOLDOWN_S)
            _CIRCUITS_DATAJUD[sigla] = cb
        return cb


def _info_circuit_breaker(cb: CircuitBreaker, agora: float) -> dict:
    with cb._lock:
        estado = cb._estado
        falhas = cb._falhas_consecutivas
        if estado == CircuitBreaker.ABERTO and cb._aberto_em is not None:
            restante = max(0.0, cb.cooldown_s - (agora - cb._aberto_em))
        else:
            restante = 0.0
    return {"estado": estado, "falhas_consecutivas": falhas, "cooldown_restante_s": round(restante, 1)}


def _resumo_circuit_datajud(agora: float) -> dict:
    if _CIRCUIT_DATAJUD is not _CIRCUIT_DATAJUD_PADRAO:
        return _info_circuit_breaker(_CIRCUIT_DATAJUD, agora)
    with _LOCK_CIRCUITS_DATAJUD:
        por_tribunal = {t: _info_circuit_breaker(cb, agora) for t, cb in sorted(_CIRCUITS_DATAJUD.items())}
    if not por_tribunal:
        return _info_circuit_breaker(_CIRCUIT_DATAJUD, agora)
    abertos = [v for v in por_tribunal.values() if v["estado"] == CircuitBreaker.ABERTO]
    semi = [v for v in por_tribunal.values() if v["estado"] == CircuitBreaker.SEMI_ABERTO]
    estado = CircuitBreaker.ABERTO if abertos else (CircuitBreaker.SEMI_ABERTO if semi else CircuitBreaker.FECHADO)
    return {
        "estado": estado,
        "falhas_consecutivas": max((v["falhas_consecutivas"] for v in por_tribunal.values()), default=0),
        "cooldown_restante_s": min((v["cooldown_restante_s"] for v in abertos), default=0.0),
        "por_tribunal": por_tribunal,
    }

# Cache de resultados DataJud (inicializado em _principal quando o banco está disponível).
_CACHE_DATAJUD: "CacheDataJud | None" = None

# Semáforo: limita chamadas DJEN simultâneas nos ciclos de monitoramento/captura.
_SEM_MONITORAMENTO = asyncio.Semaphore(MONITORAMENTO_MAX_CONCORRENTES)

# Backoff por monitoramento: contadores em memória, não persistidos (resetam ao reiniciar o servidor).
# _FALHAS_MONITORAMENTO[id] = número de falhas consecutivas sem publicação acessível.
# _PROXIMA_TENTATIVA_MONITORAMENTO[id] = timestamp unix da próxima tentativa permitida.
_FALHAS_MONITORAMENTO: dict[str, int] = {}
_PROXIMA_TENTATIVA_MONITORAMENTO: dict[str, float] = {}

# Momento em que o processo subiu (usado para calcular uptime no /healthz).
_INICIO_SERVIDOR: float = time.time()


@mcp.tool()
async def status_apis() -> dict:
    """Retorna o estado atual dos circuit breakers do DataJud e do DJEN.

    Útil para diagnosticar lentidão ou indisponibilidade antes de acionar monitoramentos.
    Campos por API: estado (fechado / aberto / semi_aberto), falhas_consecutivas,
    cooldown_restante_s (segundos até próxima sonda; 0 se circuito fechado) e, no DataJud,
    por_tribunal quando houver circuitos por sigla.
    """
    agora = time.time()
    return {
        "datajud": _resumo_circuit_datajud(agora),
        "djen": _info_circuit_breaker(_CIRCUIT_DJEN, agora),
    }


# --- Tool 1: DataJud ---------------------------------------------------------

def _formatar_idade_cache(idade_s: float) -> str:
    """Formata a idade do cache de forma legível ('há 12 min', 'há 3 h', 'há 7 dias')."""
    minutos = max(1, int(max(0.0, idade_s) // 60))
    if minutos < 60:
        return f"há {minutos} min"
    horas = minutos // 60
    if horas < 24:
        return f"há {horas} h"
    dias = horas // 24
    return "há 1 dia" if dias == 1 else f"há {dias} dias"


def _fallback_cache_datajud(chave_cache: str, tribunal_norm: str, numero: str) -> dict | None:
    """Fallback stale-on-error: devolve a última resposta salva no cache expirado ou no snapshot
    durável `processos_datajud` quando o DataJud falha temporariamente ou está com circuito aberto."""
    if _CACHE_DATAJUD is None:
        return None
    expirado = _CACHE_DATAJUD.obter_expirado(chave_cache) if hasattr(_CACHE_DATAJUD, "obter_expirado") else None
    if expirado is not None:
        dados_cache, criado_em = expirado
        if isinstance(dados_cache, dict) and not (dados_cache.get("encontrado") and not dados_cache.get("processos")):
            idade_txt = _formatar_idade_cache(time.time() - criado_em)
            return {
                **dados_cache,
                "cache_expirado": True,
                "cache_criado_em": datetime.fromtimestamp(criado_em, timezone.utc).isoformat(),
                "aviso": (
                    f"DataJud indisponível no momento; exibindo a última consulta salva "
                    f"({idade_txt}, pode estar desatualizada)."
                ),
            }
    try:
        instancias_salvas = RegistroClientesCasos(_CACHE_DATAJUD.caminho).obter_datajud(numero, tribunal_norm)
    except Exception:
        instancias_salvas = []
    if instancias_salvas:
        processos = [_extrair_processo_datajud(f) for f in instancias_salvas if isinstance(f, dict)]
        if processos:
            return {
                "encontrado": True,
                "total": len(processos),
                "processos": processos,
                "cache_expirado": True,
                "aviso": (
                    "DataJud indisponível no momento; exibindo o último snapshot salvo no banco "
                    "(pode estar desatualizado)."
                ),
            }
    return None


@mcp.tool()
async def consultar_processo_datajud(tribunal: str, numero_processo: str) -> dict:
    """Consulta metadados de um processo judicial (classe, órgão julgador, data de ajuizamento,
    grau e lista de movimentações) na API Pública do DataJud (CNJ).

    Parâmetros:
    - tribunal: sigla minúscula do tribunal, como "tjsp", "trf1" ou "stj".
    - numero_processo: número do processo CNJ de 20 dígitos. Aceita com ou sem máscara
      (ex: "1006314-27.2023.8.26.0005" ou "10063142720238260005").

    Retorno: dicionário com "encontrado" (bool) e, quando encontrado, "processos", uma lista em
    que cada item traz classe, dataAjuizamento, orgaoJulgador, tribunal, grau, grau_descricao
    (ex.: "1º grau", "2º grau") e movimentos (codigo, nome, dataHora e, quando existir,
    complementosTabelados). Se o processo não existir nesse tribunal, retorna encontrado=False com
    mensagem explicativa (isso não é erro).

    Um mesmo número pode aparecer mais de uma vez na lista: cada item é um grau de jurisdição
    diferente (ex.: 1º grau e 2º grau). Ao apresentar o resultado, identifique o grau de cada item.

    Limitações:
    - A API DataJud NÃO expõe nomes de partes (política de proteção de dados), então o
      resultado nunca inclui partes, autores ou réus.
    - A API é lenta: esta tool usa timeout de 62s e até 2 tentativas automáticas em timeout,
      429 ou 502/503/504 (em segundo plano usa até 4 tentativas). Quando o DataJud está
      indisponível, devolve o último cache/snapshot salvo com aviso ("cache_expirado": True).
    - Consulta apenas o tribunal informado; se não sabe o tribunal, deduza pelo número CNJ
      (segmento J.TR, ex: ".8.26." = TJSP) ou tente o tribunal superior correspondente.
    """
    try:
        tribunal_norm = (tribunal or "").strip().lower()
        if not re.fullmatch(r"[a-z0-9]+(?:-[a-z]{2})?", tribunal_norm):
            return _erro("Tribunal inválido. Use a sigla minúscula, como 'tjsp', 'trf1' ou 'stj'.")

        numero, erro_cnj = cnj.validar_cnj(numero_processo)
        if erro_cnj:
            return _erro(erro_cnj)

        em_fundo = _DATAJUD_CONTEXTO_FUNDO.get()
        chave_cache = f"v2:{tribunal_norm}:{numero}"
        if _CACHE_DATAJUD is not None:
            resultado_cache = await asyncio.to_thread(_CACHE_DATAJUD.obter, chave_cache)
            if resultado_cache is not None:
                # Entradas antigas com "encontrado": True e "processos": [] são falso negativo
                # (resposta parcial do Elasticsearch): tratadas como cache miss para serem refeitas.
                if resultado_cache.get("encontrado") and not resultado_cache.get("processos"):
                    log.info("DataJud cache ignorado (entrada vazia): %s/%s", tribunal_norm, numero)
                else:
                    log.info("DataJud cache hit: %s/%s", tribunal_norm, numero)
                    return resultado_cache

        url = f"{DATAJUD_BASE_URL}/api_publica_{tribunal_norm}/_search"
        headers = {
            "Authorization": f"APIKey {_datajud_api_key()}",
            "Content-Type": "application/json",
        }
        corpo = {"_source": True, "size": 100, "query": {"match": {"numeroProcesso": numero}}}

        resposta = await _datajud_post_com_retry(url, headers, corpo)
        if isinstance(resposta, dict):  # erro estruturado já montado
            if resposta.get("temporario") and not em_fundo:
                stale = await asyncio.to_thread(_fallback_cache_datajud, chave_cache, tribunal_norm, numero)
                if stale is not None:
                    log.info("DataJud fallback stale-on-error: %s/%s (%s)",
                             tribunal_norm, numero, resposta.get("mensagem"))
                    return stale
            return resposta

        dados, erro_json = _json_da_resposta(resposta)
        if erro_json:
            return erro_json
        if not isinstance(dados, dict) or not isinstance(dados.get("hits"), dict):
            # Corpo sem "hits" não é "processo inexistente": é uma resposta de erro disfarçada.
            return _erro(f"Resposta inesperada da API DataJud (sem 'hits'): {str(dados)[:300]}")

        hits = dados["hits"]
        total = _total_hits(hits)
        if total == 0:
            return {
                "encontrado": False,
                "mensagem": (
                    f"Processo {numero} não encontrado no tribunal '{tribunal_norm}'. "
                    "Confira o número e a sigla do tribunal; o processo pode estar em outro tribunal."
                ),
            }

        processos = [_extrair_processo_datajud(h.get("_source") or {}) for h in hits.get("hits") or []]
        if not processos:
            # total > 0 sem hits é resposta parcial disfarçada (o Elasticsearch não devolve os
            # documentos): falha temporária, nunca "encontrado" vazio nem cache.
            if not em_fundo:
                stale = await asyncio.to_thread(_fallback_cache_datajud, chave_cache, tribunal_norm, numero)
                if stale is not None:
                    return stale
            return {**_erro(
                f"Resposta parcial da API DataJud para o processo {numero} no tribunal "
                f"'{tribunal_norm}' ({total} resultado(s) indicado(s), nenhum documento recebido). "
                "Tente novamente em alguns minutos."
            ), "temporario": True}

        meta_parcial = _metadados_parcial_datajud(dados)
        resultado = {"encontrado": True, "total": total, "processos": processos, **meta_parcial}
        # Resposta parcial com hits é entregue ao usuário, mas não sobrescreve o snapshot nem o cache
        # completo para que a próxima consulta possa recuperar eventuais graus ausentes.
        if not meta_parcial and _CACHE_DATAJUD is not None:
            await asyncio.to_thread(RegistroClientesCasos(_CACHE_DATAJUD.caminho).salvar_datajud,
                                    numero, tribunal_norm, [p["datajud"] for p in processos])
            await asyncio.to_thread(_CACHE_DATAJUD.gravar, chave_cache, resultado)
        return resultado

    except Exception as exc:  # nunca deixar exceção vazar para o protocolo MCP
        log.exception("Falha inesperada em consultar_processo_datajud")
        return _erro(f"Erro inesperado ao consultar o DataJud: {exc}")


def _metadados_parcial_datajud(dados: dict) -> dict:
    """Devolve metadados de aviso quando o Elasticsearch retornou documentos apesar de shards falhos
    ou `timed_out`. Vazio quando a resposta foi 100% íntegra."""
    if not isinstance(dados, dict):
        return {}
    shards = dados.get("_shards") if isinstance(dados.get("_shards"), dict) else {}
    try:
        shards_falhos = int(shards.get("failed") or 0)
    except (TypeError, ValueError):
        shards_falhos = 0
    timed_out = bool(dados.get("timed_out"))
    if not timed_out and shards_falhos <= 0:
        return {}
    detalhe = f"{shards_falhos} shard(s) indisponível(is)" if shards_falhos > 0 else "tempo excedido em parte dos shards"
    return {
        "parcial": True,
        "shards_falhos": shards_falhos,
        "aviso": (
            f"Resposta parcial do DataJud ({detalhe}); "
            "os dados retornados são válidos, mas outras instâncias ou itens podem estar ausentes."
        ),
    }


def _classificar_resposta_datajud(resp: httpx.Response, corpo: dict) -> tuple[str, int, int]:
    """Classifica uma resposta HTTP 200 do Elasticsearch do DataJud em:
    - ('completa', 0, n_hits): todos os shards responderam sem timeout nem hits vazios com total > 0.
    - ('parcial_com_hits', shards_falhos, n_hits): há documentos úteis apesar de shards falhos/timed_out.
    - ('parcial_vazia', shards_falhos, 0): nenhum documento retornado com shards falhos, timed_out ou
      hits.total > 0 — falso negativo temporário que deve ser retentado e nunca cacheado.
    Corpo que não é JSON fica como ('completa', 0, 0) para o chamador reportar erro de JSON.
    """
    try:
        dados = resp.json()
    except ValueError:
        return "completa", 0, 0
    if not isinstance(dados, dict):
        return "completa", 0, 0
    shards = dados.get("_shards") if isinstance(dados.get("_shards"), dict) else {}
    try:
        shards_falhos = int(shards.get("failed") or 0)
    except (TypeError, ValueError):
        shards_falhos = 0
    timed_out = bool(dados.get("timed_out"))
    hits = dados.get("hits") if isinstance(dados.get("hits"), dict) else {}
    n_hits = len(hits.get("hits") or [])
    try:
        tamanho = int(corpo.get("size", 10))
    except (TypeError, ValueError):
        tamanho = 10

    if n_hits > 0:
        if timed_out or shards_falhos > 0:
            return "parcial_com_hits", shards_falhos, n_hits
        return "completa", 0, n_hits

    if timed_out or shards_falhos > 0:
        return "parcial_vazia", shards_falhos, 0
    if tamanho > 0 and _total_hits(hits) > 0:
        return "parcial_vazia", shards_falhos, 0
    return "completa", 0, 0


def _datajud_resposta_parcial(resp: httpx.Response, corpo: dict) -> tuple[bool, int]:
    """True apenas quando a resposta é parcial SEM hits (inconclusiva / falso negativo)."""
    estado, shards_falhos, _ = _classificar_resposta_datajud(resp, corpo)
    return estado == "parcial_vazia", shards_falhos


async def _datajud_post_com_retry(
    url: str,
    headers: dict,
    corpo: dict,
    *,
    tentativas: int | None = None,
    em_fundo: bool | None = None,
):
    """Faz o POST ao DataJud respeitando circuit breaker, limitador prioritário e retentativas.

    - Interativo (padrão): até `DATAJUD_TENTATIVAS` (2) tentativas com timeout de `DATAJUD_TIMEOUT_S` (62s),
      prioridade sobre chamadas de fundo.
    - Segundo plano (`em_fundo=True` ou `_DATAJUD_CONTEXTO_FUNDO`): até `DATAJUD_TENTATIVAS_FUNDO` (4)
      tentativas, cedendo vagas na fila para chamadas interativas.
    - Resposta HTTP 200 com `hits` preenchidos e `shards.failed > 0`: tenta no máximo 1 retry curto
      (`DATAJUD_TIMEOUT_PARCIAL_RETRY_S`) para buscar resposta completa; se falhar ou seguir parcial,
      devolve o melhor resultado obtido em vez de erro.
    - Resposta HTTP 200 com `hits` vazio e `shards.failed > 0` ou `timed_out`: rejeita e retenta.
    """
    fundo = _DATAJUD_CONTEXTO_FUNDO.get() if em_fundo is None else em_fundo
    tribunal_url = _tribunal_da_url_datajud(url)
    cb = _circuito_datajud(tribunal_url)
    sonda_interativa = False
    if not cb.pode_tentar():
        if fundo:
            restante = cb.cooldown_restante()
            return {**_erro(
                f"API DataJud temporariamente em pausa após falhas consecutivas "
                f"(nova tentativa automática em {int(round(restante))}s)."
            ), "temporario": True, "circuito_aberto": True}
        # Clique manual com circuito aberto: permite 1 tentativa rápida (20s) antes de cair no cache.
        sonda_interativa = True

    if sonda_interativa:
        max_tentativas = 1
    elif tentativas is not None:
        max_tentativas = max(1, tentativas)
    else:
        max_tentativas = DATAJUD_TENTATIVAS_FUNDO if fundo else DATAJUD_TENTATIVAS
    if not sonda_interativa and cb.estado == CircuitBreaker.SEMI_ABERTO:
        max_tentativas = 1  # sonda única no estado semi-aberto

    ultimo_problema = "sem detalhes"
    melhor_parcial: tuple[httpx.Response, int, int] | None = None  # (resp, n_hits, shards_falhos)
    retries_parcial_com_hits = 0

    async with _cliente(DATAJUD_TIMEOUT_S) as cliente:
        for tentativa in range(1, max_tentativas + 1):
            resp = None
            if sonda_interativa:
                timeout_req = DATAJUD_TIMEOUT_SONDA_INTERATIVA_S
            elif melhor_parcial is not None:
                timeout_req = DATAJUD_TIMEOUT_PARCIAL_RETRY_S
            else:
                timeout_req = DATAJUD_TIMEOUT_S
            async with _vaga_datajud(fundo):
                try:
                    resp = await cliente.post(url, headers=headers, json=corpo, timeout=httpx.Timeout(timeout_req))
                except httpx.TimeoutException:
                    ultimo_problema = f"timeout após {timeout_req:.0f}s"
                except httpx.HTTPError as exc:
                    ultimo_problema = f"erro de conexão: {exc}"
                else:
                    if resp.status_code in (429, 502, 503, 504):
                        ultimo_problema = f"HTTP {resp.status_code} da API DataJud (sobrecarga ou gateway lento)"
                    elif resp.status_code in (401, 403):
                        cb.registrar_sucesso()  # API respondeu; erro é de autenticação
                        return _erro(
                            f"HTTP {resp.status_code} da API DataJud: chave de API rejeitada. "
                            "O CNJ pode ter rotacionado a chave pública; consulte "
                            "https://datajud-wiki.cnj.jus.br/api-publica/ e defina DATAJUD_API_KEY."
                        )
                    elif resp.status_code == 404:
                        cb.registrar_sucesso()  # API respondeu; tribunal inválido
                        return _erro("HTTP 404 da API DataJud: sigla de tribunal provavelmente inválida.")
                    elif resp.status_code >= 400:
                        cb.registrar_sucesso()  # API respondeu com erro de cliente
                        return _erro(f"HTTP {resp.status_code} da API DataJud: {resp.text[:300]}")
                    else:
                        estado, shards_falhos, n_hits = _classificar_resposta_datajud(resp, corpo)
                        if estado == "completa":
                            cb.registrar_sucesso()
                            return resp
                        if estado == "parcial_com_hits":
                            if (
                                melhor_parcial is None
                                or n_hits > melhor_parcial[1]
                                or (n_hits == melhor_parcial[1] and shards_falhos < melhor_parcial[2])
                            ):
                                melhor_parcial = (resp, n_hits, shards_falhos)
                            ultimo_problema = (
                                f"resposta parcial com {n_hits} resultado(s) ({shards_falhos} shards falhos)"
                            )
                            # Já temos hits úteis: faz no máximo 1 tentativa extra de refinamento.
                            if retries_parcial_com_hits >= 1 or tentativa >= max_tentativas:
                                log.warning(
                                    "DataJud devolvendo resposta parcial válida (%d hit(s), %d shards falhos)",
                                    melhor_parcial[1], melhor_parcial[2],
                                )
                                cb.registrar_sucesso()
                                return melhor_parcial[0]
                            retries_parcial_com_hits += 1
                        else:
                            ultimo_problema = f"resposta parcial ({shards_falhos} shards falhos)"

            log.warning("DataJud tentativa %d/%d falhou: %s", tentativa, max_tentativas, ultimo_problema)
            # Se esta foi a tentativa de refinamento após já termos hits válidos, devolve o melhor parcial.
            if melhor_parcial is not None and (
                retries_parcial_com_hits >= 1 and resp is not melhor_parcial[0]
            ):
                log.warning(
                    "DataJud refinamento falhou (%s); devolvendo resposta parcial anterior (%d hit(s), %d shards falhos)",
                    ultimo_problema, melhor_parcial[1], melhor_parcial[2],
                )
                cb.registrar_sucesso()
                return melhor_parcial[0]

            if tentativa < max_tentativas:
                espera = None
                if resp is not None:
                    retry_after = (resp.headers.get("Retry-After") or "").strip()
                    if retry_after:
                        try:
                            espera = min(max(0.0, float(retry_after)), DATAJUD_RETRY_AFTER_MAX_S)
                        except ValueError:
                            espera = None
                if espera is None:
                    base = DATAJUD_BACKOFFS_S[min(tentativa - 1, len(DATAJUD_BACKOFFS_S) - 1)]
                    espera = base * (1.0 + random.uniform(0.0, DATAJUD_BACKOFF_JITTER))
                await asyncio.sleep(espera)

    if melhor_parcial is not None:
        cb.registrar_sucesso()
        return melhor_parcial[0]

    if sonda_interativa:
        return {**_erro(
            f"DataJud segue indisponível nesta tentativa rápida ({ultimo_problema}). "
            "Tente novamente em alguns instantes."
        ), "temporario": True, "circuito_aberto": True}

    cb.registrar_falha()
    return {**_erro(
        f"Falha ao consultar o DataJud após {max_tentativas} tentativas ({ultimo_problema}). "
        "A API é instável em horários de pico; tente novamente em alguns minutos."
    ), "temporario": True}


def _extrair_processo_datajud(fonte: dict) -> dict:
    movimentos = []
    for mov in fonte.get("movimentos") or []:
        item = dict(mov)
        movimentos.append(item)

    assuntos = [(a.get("nome") or "") for a in (fonte.get("assuntos") or []) if a.get("nome")]

    return {
        # Estrutura original completa, inclusive códigos e objetos aninhados.
        # Os campos de apresentação abaixo preservam o contrato da interface.
        "datajud": {**{campo: fonte.get(campo) for campo in (
            "tribunal", "numeroProcesso", "dataAjuizamento", "grau", "nivelSigilo",
            "formato", "sistema", "classe", "assuntos", "orgaoJulgador", "movimentos",
        )}, **fonte},
        "nivelSigilo": fonte.get("nivelSigilo"),
        "formato": fonte.get("formato"),
        "sistema": fonte.get("sistema"),
        "numeroProcesso": fonte.get("numeroProcesso"),
        "tribunal": fonte.get("tribunal"),
        "grau": fonte.get("grau"),
        "grau_descricao": _DESCRICAO_GRAU.get(fonte.get("grau") or "", fonte.get("grau")),
        "classe": (fonte.get("classe") or {}).get("nome"),
        "assuntos": assuntos,
        "dataAjuizamento": fonte.get("dataAjuizamento"),
        "orgaoJulgador": (fonte.get("orgaoJulgador") or {}).get("nome"),
        "codigoMunicipioIBGE": (fonte.get("orgaoJulgador") or {}).get("codigoMunicipioIBGE"),
        "totalMovimentos": len(movimentos),
        "movimentos": movimentos,
    }


# --- Busca por classe/órgão/assunto e movimentos incrementais (DataJud) ------

_TAMANHO_BUSCA_MAX = 100
_CAMPOS_BUSCA = [
    "numeroProcesso", "tribunal", "grau", "classe", "assuntos", "orgaoJulgador",
    "dataAjuizamento", "dataHoraUltimaAtualizacao", "nivelSigilo",
]
_CAMPOS_MOVIMENTOS = ["numeroProcesso", "tribunal", "grau", "movimentos", "dataHoraUltimaAtualizacao"]


def _tribunal_valido(tribunal: str | None) -> tuple[str | None, dict | None]:
    sigla = (tribunal or "").strip().lower()
    if not re.fullmatch(r"[a-z0-9]+(?:-[a-z]{2})?", sigla):
        return None, _erro("Tribunal inválido. Use a sigla minúscula, como 'tjsp', 'trf1' ou 'stj'.")
    return sigla, None


def _codigo_positivo(nome: str, valor: Any) -> tuple[int | None, str | None]:
    if valor is None or valor == "":
        return None, None
    try:
        codigo = int(str(valor).strip())
    except ValueError:
        codigo = 0
    if codigo <= 0:
        return None, f"{nome} inválido: informe o código numérico da tabela do CNJ (recebido '{valor}')."
    return codigo, None


def _corpo_busca_datajud(*, classe_codigo: int | None = None, orgao_julgador_codigo: int | None = None,
                         assunto_codigo: int | None = None, ajuizamento_inicio: str | None = None,
                         ajuizamento_fim: str | None = None, grau: str | None = None, tamanho: int = 20,
                         search_after: list | None = None, mais_recentes_primeiro: bool = True) -> dict:
    """Corpo Elasticsearch da busca paginada. A ordem é por data de ajuizamento com @timestamp como
    desempate, que é o que torna o `search_after` estável entre as páginas."""
    filtros: list[dict] = []
    if classe_codigo is not None:
        filtros.append({"match": {"classe.codigo": classe_codigo}})
    if orgao_julgador_codigo is not None:
        filtros.append({"match": {"orgaoJulgador.codigo": orgao_julgador_codigo}})
    if assunto_codigo is not None:
        filtros.append({"match": {"assuntos.codigo": assunto_codigo}})
    if grau:
        filtros.append({"match": {"grau": grau}})
    if ajuizamento_inicio or ajuizamento_fim:
        faixa = {}
        if ajuizamento_inicio:
            faixa["gte"] = f"{ajuizamento_inicio}T00:00:00"
        if ajuizamento_fim:
            faixa["lte"] = f"{ajuizamento_fim}T23:59:59"
        filtros.append({"range": {"dataAjuizamento": faixa}})
    corpo: dict = {
        "size": tamanho,
        "_source": _CAMPOS_BUSCA,
        "track_total_hits": True,
        "query": {"bool": {"filter": filtros}},
        "sort": [{"dataAjuizamento": {"order": "desc" if mais_recentes_primeiro else "asc"}},
                 {"@timestamp": {"order": "asc"}}],
    }
    if search_after:
        corpo["search_after"] = search_after
    return corpo


def _resumo_processo_busca(fonte: dict) -> dict:
    return {
        "numeroProcesso": fonte.get("numeroProcesso"),
        "tribunal": fonte.get("tribunal"),
        "grau": fonte.get("grau"),
        "grau_descricao": _DESCRICAO_GRAU.get(fonte.get("grau") or "", fonte.get("grau")),
        "classe": (fonte.get("classe") or {}).get("nome"),
        "classe_codigo": (fonte.get("classe") or {}).get("codigo"),
        # Hierarquia pela TPU (ex.: "Processo de Conhecimento > Procedimento de Conhecimento"); o DataJud só traz o nível do código.
        "classe_caminho": [i["nome"] for i in tpu.caminho("classes", (fonte.get("classe") or {}).get("codigo"))[:-1]],
        "assuntos": [{"codigo": a.get("codigo"), "nome": a.get("nome"),
                      "area": tpu.grupo("assuntos", a.get("codigo"), 0)} for a in fonte.get("assuntos") or [] if a],
        "orgaoJulgador": (fonte.get("orgaoJulgador") or {}).get("nome"),
        "orgao_julgador_codigo": (fonte.get("orgaoJulgador") or {}).get("codigo"),
        "dataAjuizamento": fonte.get("dataAjuizamento"),
        "dataHoraUltimaAtualizacao": fonte.get("dataHoraUltimaAtualizacao"),
        "nivelSigilo": fonte.get("nivelSigilo"),
    }


@mcp.tool()
async def buscar_processos_datajud(
    tribunal: str,
    classe_codigo: int | None = None,
    orgao_julgador_codigo: int | None = None,
    assunto_codigo: int | None = None,
    ajuizamento_inicio: str | None = None,
    ajuizamento_fim: str | None = None,
    grau: str | None = None,
    tamanho: int = 20,
    search_after: list | None = None,
    mais_recentes_primeiro: bool = True,
) -> dict:
    """Busca processos no DataJud por classe, órgão julgador e/ou assunto (códigos das Tabelas
    Processuais Unificadas do CNJ), em UM tribunal, com paginação estável por `search_after`.

    Parâmetros (informe ao menos um filtro):
    - tribunal: sigla minúscula ("tjsp", "trf1", "stj"...). A busca nacional não existe no DataJud.
    - classe_codigo / orgao_julgador_codigo / assunto_codigo: códigos numéricos (ex.: classe 7 =
      Procedimento Comum Cível). Não aceita nomes.
    - ajuizamento_inicio / ajuizamento_fim: YYYY-MM-DD, limites inclusivos da data de ajuizamento.
    - grau: "G1", "G2", "JE", "TR"... (opcional).
    - tamanho: itens por página, de 1 a 100 (padrão 20).
    - search_after: o `proximo_cursor` devolvido pela página anterior (passe a lista como veio).
    - mais_recentes_primeiro: ordem por data de ajuizamento (padrão: mais recentes primeiro).

    Retorno: "total" (total que casa com o filtro), "processos" (resumo: número, classe, assuntos,
    órgão julgador, grau, datas; sem movimentações, use consultar_processo_datajud para o detalhe),
    "proximo_cursor" (None na última página) e "tem_mais".

    Limitações: a API não expõe partes; é lenta (timeout 70s com nova tentativa); processos em
    segredo de justiça não aparecem.
    """
    try:
        sigla, erro = _tribunal_valido(tribunal)
        if erro:
            return erro
        classe, e1 = _codigo_positivo("classe_codigo", classe_codigo)
        orgao, e2 = _codigo_positivo("orgao_julgador_codigo", orgao_julgador_codigo)
        assunto, e3 = _codigo_positivo("assunto_codigo", assunto_codigo)
        for mensagem in (e1, e2, e3, _validar_data("ajuizamento_inicio", ajuizamento_inicio),
                         _validar_data("ajuizamento_fim", ajuizamento_fim)):
            if mensagem:
                return _erro(mensagem)
        if (ajuizamento_inicio and ajuizamento_fim) and ajuizamento_inicio > ajuizamento_fim:
            return _erro("ajuizamento_inicio não pode ser posterior a ajuizamento_fim.")
        if not any([classe, orgao, assunto, ajuizamento_inicio, ajuizamento_fim]):
            return _erro("Informe ao menos um filtro: classe_codigo, orgao_julgador_codigo, assunto_codigo ou datas de ajuizamento.")
        grau_norm = (grau or "").strip().upper() or None
        if grau_norm and not re.fullmatch(r"[A-Z0-9]{1,4}", grau_norm):
            return _erro("grau inválido: use códigos como G1, G2, JE ou TR.")
        if not isinstance(tamanho, int) or not 1 <= tamanho <= _TAMANHO_BUSCA_MAX:
            return _erro(f"tamanho inválido: use um inteiro de 1 a {_TAMANHO_BUSCA_MAX}.")
        if search_after is not None and (
                not isinstance(search_after, list) or not 1 <= len(search_after) <= 4
                or any(isinstance(v, (dict, list, bool)) or v is None for v in search_after)):
            return _erro("search_after inválido: passe o 'proximo_cursor' da página anterior, sem alterar.")

        corpo = _corpo_busca_datajud(
            classe_codigo=classe, orgao_julgador_codigo=orgao, assunto_codigo=assunto,
            ajuizamento_inicio=ajuizamento_inicio, ajuizamento_fim=ajuizamento_fim, grau=grau_norm,
            tamanho=tamanho, search_after=search_after, mais_recentes_primeiro=mais_recentes_primeiro)
        url = f"{DATAJUD_BASE_URL}/api_publica_{sigla}/_search"
        headers = {"Authorization": f"APIKey {_datajud_api_key()}", "Content-Type": "application/json"}
        resposta = await _datajud_post_com_retry(url, headers, corpo)
        if isinstance(resposta, dict):
            return resposta
        dados, erro_json = _json_da_resposta(resposta)
        if erro_json:
            return erro_json
        if not isinstance(dados, dict) or not isinstance(dados.get("hits"), dict):
            return _erro(f"Resposta inesperada da API DataJud (sem 'hits'): {str(dados)[:300]}")
        hits = dados["hits"]
        itens = hits.get("hits") or []
        processos = [_resumo_processo_busca(h.get("_source") or {}) for h in itens]
        cursor = itens[-1].get("sort") if itens and len(itens) == tamanho else None
        return {
            "encontrado": bool(processos),
            "total": _total_hits(hits),
            "processos": processos,
            "proximo_cursor": cursor,
            "tem_mais": cursor is not None,
            **_metadados_parcial_datajud(dados),
        }
    except Exception as exc:
        log.exception("Falha inesperada em buscar_processos_datajud")
        return _erro(f"Erro inesperado ao buscar no DataJud: {exc}")


def _datahora(valor: Any) -> datetime | None:
    """ISO 8601 do DataJud ("...Z", com ou sem fração, ou sem fuso) em datetime UTC; None se inválido."""
    if not isinstance(valor, str) or not valor.strip():
        return None
    texto = valor.strip().replace("Z", "+00:00")
    try:
        momento = datetime.fromisoformat(texto)
    except ValueError:
        return None
    return momento if momento.tzinfo else momento.replace(tzinfo=timezone.utc)


def _movimentos_desde(movimentos: list[dict] | None, desde: datetime | None) -> list[dict]:
    """Movimentos com dataHora estritamente posterior a `desde`, em ordem cronológica.
    Sem `desde`, devolve todos; movimento sem data legível é mantido (melhor repetir que perder)."""
    itens = list(movimentos or [])
    if desde is not None:
        itens = [m for m in itens if (_datahora(m.get("dataHora")) or datetime.max.replace(tzinfo=timezone.utc)) > desde]
    return sorted(itens, key=lambda m: _datahora(m.get("dataHora")) or datetime.max.replace(tzinfo=timezone.utc))


@mcp.tool()
async def consultar_movimentos_datajud(tribunal: str, numero_processo: str, desde: str | None = None) -> dict:
    """Consulta só as movimentações de um processo no DataJud, opcionalmente apenas as POSTERIORES a
    uma data (para saber "tem algo novo?" sem trazer a capa inteira nem chamar o DJEN).

    Parâmetros:
    - tribunal: sigla minúscula ("tjsp", "trf1"...).
    - numero_processo: número CNJ com ou sem máscara; o dígito verificador é conferido.
    - desde: data ou data e hora ISO (ex.: "2026-11-01" ou "2026-11-01T10:30:00Z", UTC se sem fuso).
      Só movimentos com dataHora MAIOR que isso voltam. Sem `desde`, voltam todos.

    Retorno: "encontrado", "instancias" (uma por grau: grau, total_movimentos, novos, movimentos
    filtrados em ordem cronológica, ultima_atualizacao) e "total_novos". Não usa o cache: a resposta
    é sempre a do momento.
    """
    try:
        sigla, erro = _tribunal_valido(tribunal)
        if erro:
            return erro
        numero, erro_cnj = cnj.validar_cnj(numero_processo)
        if erro_cnj:
            return _erro(erro_cnj)
        limite = None
        if desde:
            limite = _datahora(desde if "T" in desde else f"{desde}T00:00:00")
            if limite is None:
                return _erro("desde inválido: use YYYY-MM-DD ou data e hora ISO 8601.")
        corpo = {"size": 10, "_source": _CAMPOS_MOVIMENTOS, "query": {"match": {"numeroProcesso": numero}}}
        url = f"{DATAJUD_BASE_URL}/api_publica_{sigla}/_search"
        headers = {"Authorization": f"APIKey {_datajud_api_key()}", "Content-Type": "application/json"}
        resposta = await _datajud_post_com_retry(url, headers, corpo)
        if isinstance(resposta, dict):
            return resposta
        dados, erro_json = _json_da_resposta(resposta)
        if erro_json:
            return erro_json
        if not isinstance(dados, dict) or not isinstance(dados.get("hits"), dict):
            return _erro(f"Resposta inesperada da API DataJud (sem 'hits'): {str(dados)[:300]}")
        instancias = []
        for hit in dados["hits"].get("hits") or []:
            fonte = hit.get("_source") or {}
            todos = fonte.get("movimentos") or []
            novos = [{**m, "categoria": " > ".join(i["nome"] for i in tpu.caminho("movimentos", m.get("codigo"))[:-1]) or None}
                     for m in _movimentos_desde(todos, limite)]
            instancias.append({
                "grau": fonte.get("grau"),
                "grau_descricao": _DESCRICAO_GRAU.get(fonte.get("grau") or "", fonte.get("grau")),
                "tribunal": fonte.get("tribunal"),
                "total_movimentos": len(todos),
                "novos": len(novos),
                "movimentos": novos,
                "ultima_atualizacao": fonte.get("dataHoraUltimaAtualizacao"),
            })
        if not instancias:
            return {"encontrado": False, "mensagem": f"Processo {numero} não encontrado no tribunal '{sigla}'."}
        return {
            "encontrado": True,
            "instancias": instancias,
            "total_novos": sum(i["novos"] for i in instancias),
            **_metadados_parcial_datajud(dados),
        }
    except Exception as exc:
        log.exception("Falha inesperada em consultar_movimentos_datajud")
        return _erro(f"Erro inesperado ao consultar movimentos no DataJud: {exc}")


async def _datajud_tem_movimento_novo(tribunal: str, numero: str, movimentos_conhecidos: list[dict]) -> bool | str | None:
    """Verificação barata antes de refazer a capa inteira (DataJud + DJEN):
    - True se há movimento posterior ao mais recente já guardado ou se a quantidade mudou (retroativo);
    - False se nada mudou;
    - "temporario" se houve falha transitória do DataJud (timeout/504/429/circuito aberto) ou resposta
      parcial sem movimentos novos: o job deve remarcar para a próxima rodada sem disparar nova consulta
      completa na mesma rodada;
    - None se houve erro permanente ou processo não encontrado (mantém o fluxo de fallback completo)."""
    datas = [d for d in (_datahora(m.get("dataHora")) for m in movimentos_conhecidos or []) if d]
    resposta = await consultar_movimentos_datajud(tribunal, numero, desde=max(datas).isoformat() if datas else None)
    if resposta.get("erro"):
        return "temporario" if resposta.get("temporario") else None
    if not resposta.get("encontrado"):
        return None
    if resposta.get("parcial"):
        return True if resposta["total_novos"] > 0 else "temporario"
    # `movimentos_conhecidos` junta todos os graus; compara com a soma dos graus devolvidos.
    total_remoto = sum(i["total_movimentos"] for i in resposta["instancias"])
    return resposta["total_novos"] > 0 or total_remoto != len(movimentos_conhecidos or [])


@mcp.tool()
async def consultar_tpu(tabela: str, busca: str | None = None, codigo: int | None = None, limite: int = 20) -> dict:
    """Consulta as Tabelas Processuais Unificadas (TPU) do CNJ, que dão código, nome e hierarquia padronizados
    de classes, assuntos e movimentos. Serve para descobrir o código a usar nos filtros de
    buscar_processos_datajud (classe_codigo, assunto_codigo) e para traduzir códigos em nomes.

    Parâmetros (informe `busca` OU `codigo`):
    - tabela: "classes", "assuntos" ou "movimentos".
    - busca: texto do nome, sem acento nem caixa ("procedimento comum", "dano moral"); todas as palavras
      precisam aparecer. Um número busca pelo código exato.
    - codigo: código exato; devolve o item e o caminho completo da raiz até ele.
    - limite: máximo de itens na busca (1 a 50, padrão 20).

    Retorno: "itens" (codigo, nome e "caminho" dos ancestrais) e "versao_tabelas" (data da versão do CNJ
    embutida no servidor, que não consulta o CNJ a cada chamada).
    """
    try:
        if tabela not in tpu.TABELAS:
            return _erro(f"tabela inválida: use {', '.join(tpu.TABELAS)}.")
        if not isinstance(limite, int) or not 1 <= limite <= 50:
            return _erro("limite inválido: use um inteiro de 1 a 50.")
        if codigo is not None:
            trilha = tpu.caminho(tabela, codigo)
            if not trilha:
                return {"encontrado": False, "itens": [], "versao_tabelas": tpu.versao(),
                        "mensagem": f"Código {codigo} não existe na tabela de {tabela} (versão {tpu.versao()})."}
            return {"encontrado": True, "versao_tabelas": tpu.versao(), "itens": [{
                "codigo": trilha[-1]["codigo"], "nome": trilha[-1]["nome"],
                "caminho": " > ".join(i["nome"] for i in trilha[:-1]), "hierarquia": trilha}]}
        if not (busca or "").strip():
            return _erro("Informe `busca` (texto ou número) ou `codigo`.")
        itens = tpu.buscar(tabela, busca or "", limite)
        return {"encontrado": bool(itens), "versao_tabelas": tpu.versao(), "itens": itens}
    except Exception as exc:
        log.exception("Falha inesperada em consultar_tpu")
        return _erro(f"Erro inesperado ao consultar a TPU: {exc}")


# --- Tool 2: DJEN ------------------------------------------------------------

_FORMATO_DATA = "%Y-%m-%d"


def _validar_data(nome: str, valor: str | None) -> str | None:
    """Retorna mensagem de erro se a data não estiver em YYYY-MM-DD; None se válida ou ausente."""
    if valor is None or valor == "":
        return None
    try:
        datetime.strptime(valor, _FORMATO_DATA)
    except ValueError:
        return f"{nome} inválida: use o formato YYYY-MM-DD (recebido '{valor}')."
    return None


@mcp.tool()
async def consultar_publicacoes_djen(
    numero_processo: str | None = None,
    sigla_tribunal: str | None = None,
    numero_oab: str | None = None,
    uf_oab: str | None = None,
    data_disponibilizacao_inicio: str | None = None,
    data_disponibilizacao_fim: str | None = None,
    pagina: int = 1,
    itens_por_pagina: int = 50,
) -> dict:
    """Consulta publicações e intimações no Diário de Justiça Eletrônico Nacional (DJEN), via
    API pública Comunica PJe. Não exige autenticação.

    Parâmetros (é obrigatório informar ao menos um entre numero_processo e numero_oab):
    - numero_processo: número CNJ de 20 dígitos; máscara é removida automaticamente.
    - sigla_tribunal: sigla do tribunal em maiúsculas, ex: "TJSP".
    - numero_oab: número da OAB do advogado, ex: "330659".
    - uf_oab: UF da OAB com 2 letras, ex: "SP".
    - data_disponibilizacao_inicio / data_disponibilizacao_fim: intervalo no formato YYYY-MM-DD
      (o início não pode ser posterior ao fim).
    - pagina: número da página (padrão 1).
    - itens_por_pagina: quantidade por página (padrão 50).

    Retorno: dicionário com "total" (quantidade informada pela API), "pagina" e "itens". Cada item
    traz data_disponibilizacao, siglaTribunal, nomeOrgao, tipoComunicacao, tipoDocumento,
    nomeClasse, numeroprocessocommascara, hash, link, destinatarios (nome e polo) e
    destinatarioadvogados (nome, numero_oab, uf_oab). O campo "texto" vem convertido de HTML
    para texto puro legível. O "hash" de cada item pode ser passado a baixar_certidao_djen.

    Limitações:
    - Busca por OAB: tribunais gravam a OAB com sufixos variados (ex: "123456", "123456-O",
      "123456-A"). A busca pode não encontrar tudo; não há tentativa automática com sufixos
      nesta versão.
    - Falhas transitórias (timeout, 500, 502, 503, 504) são repetidas uma vez antes de virar erro.
    - HTTP 429 (limite de ~20 consultas/min): espera até 1 min e repete, no máximo 3 vezes.
    - Se a API responder HTTP 403, o IP de saída está fora do Brasil (geo-bloqueio).
    """
    try:
        numero, erro_cnj = cnj.validar_cnj(numero_processo) if numero_processo else (None, None)
        if erro_cnj:
            return _erro(erro_cnj)

        oab = (numero_oab or "").strip() or None
        if not numero and not oab:
            return _erro("Informe ao menos um entre numero_processo e numero_oab.")

        uf = (uf_oab or "").strip().upper() or None
        if uf and not re.fullmatch(r"[A-Z]{2}", uf):
            return _erro("uf_oab inválida: use 2 letras, ex: 'SP'.")

        for nome, valor in (
            ("data_disponibilizacao_inicio", data_disponibilizacao_inicio),
            ("data_disponibilizacao_fim", data_disponibilizacao_fim),
        ):
            erro_data = _validar_data(nome, valor)
            if erro_data:
                return _erro(erro_data)

        if data_disponibilizacao_inicio and data_disponibilizacao_fim:
            inicio = datetime.strptime(data_disponibilizacao_inicio, _FORMATO_DATA)
            fim = datetime.strptime(data_disponibilizacao_fim, _FORMATO_DATA)
            if inicio > fim:
                return _erro("data_disponibilizacao_inicio não pode ser posterior a data_disponibilizacao_fim.")

        if pagina < 1 or itens_por_pagina < 1:
            return _erro("pagina e itens_por_pagina devem ser inteiros maiores ou iguais a 1.")

        params = {
            "numeroProcesso": numero,
            "siglaTribunal": (sigla_tribunal or "").strip().upper() or None,
            "numeroOab": oab,
            "ufOab": uf,
            "dataDisponibilizacaoInicio": data_disponibilizacao_inicio or None,
            "dataDisponibilizacaoFim": data_disponibilizacao_fim or None,
            "pagina": pagina,
            "itensPorPagina": itens_por_pagina,
        }
        params = {k: v for k, v in params.items() if v is not None}

        resposta = await _djen_get_com_retry(DJEN_BASE_URL, params=params)
        if isinstance(resposta, dict):
            return resposta

        dados, erro_json = _json_da_resposta(resposta)
        if erro_json:
            return erro_json
        if not isinstance(dados, dict):
            return _erro("Resposta inesperada da API do DJEN (não é um objeto JSON).")
        return {
            "total": dados.get("count", 0),
            "pagina": pagina,
            "itens": [_extrair_publicacao_djen(item) for item in dados.get("items") or []],
        }

    except Exception as exc:
        log.exception("Falha inesperada em consultar_publicacoes_djen")
        return _erro(f"Erro inesperado ao consultar o DJEN: {exc}")


async def _djen_debug_http(send, numero: str, query: str) -> None:
    """GET /debug/djen/<numero>[?pagina=N&itens=N] (só administrador): devolve a resposta BRUTA do
    DJEN para o processo, sem nenhuma transformação, para conferir o schema e depurar a capa."""
    digitos, erro_cnj = cnj.validar_cnj(numero)
    if erro_cnj:
        await _json(send, 400, _erro(erro_cnj))
        return
    q = dict(par.split("=", 1) for par in query.split("&") if "=" in par)
    try:
        pagina, itens = max(1, int(q.get("pagina", 1))), min(100, max(1, int(q.get("itens", 100))))
    except ValueError:
        await _json(send, 400, _erro("pagina e itens devem ser inteiros."))
        return
    params = {"numeroProcesso": digitos, "pagina": pagina, "itensPorPagina": itens}
    resposta = await _djen_get_com_retry(DJEN_BASE_URL, params=params)
    if isinstance(resposta, dict):  # erro já pronto (geo-bloqueio, timeout...)
        await _json(send, 502, {"requisicao": {"url": DJEN_BASE_URL, "params": params}, **resposta})
        return
    dados, erro_json = _json_da_resposta(resposta)
    await _json(send, 200, {"requisicao": {"url": DJEN_BASE_URL, "params": params, "http": resposta.status_code},
                            "djen_bruto": dados, **({"erro_json": erro_json} if erro_json else {})})


async def _djen_get_com_retry(url: str, params: dict | None = None):
    """GET no DJEN com timeout de 30s. Repete uma vez em timeout, erro de conexão ou HTTP
    500/502/503/504. HTTP 403 vira erro de geo-bloqueio.

    Retorna a resposta httpx em caso de sucesso, ou um dicionário de erro já pronto.
    """
    ultimo_problema = "sem detalhes"
    async with _cliente(DJEN_TIMEOUT_S, follow_redirects=True) as cliente:
        for tentativa in range(1, DJEN_TENTATIVAS + 1):
            try:
                resp = await cliente.get(url, params=params)
                for _ in range(DJEN_ESPERAS_429):
                    if resp.status_code != 429:
                        break
                    await asyncio.sleep(_espera_429(resp))
                    resp = await cliente.get(url, params=params)
            except httpx.TimeoutException:
                ultimo_problema = f"timeout após {DJEN_TIMEOUT_S:.0f}s"
            except httpx.HTTPError as exc:
                ultimo_problema = f"erro de conexão: {exc}"
            else:
                if resp.status_code == 403:
                    _CIRCUIT_DJEN.registrar_sucesso()  # API respondeu; geo-bloqueio não é falha da API
                    return _erro(_mensagem_geobloqueio())
                if resp.status_code == 429:
                    _CIRCUIT_DJEN.registrar_sucesso()  # API no ar, só limitando o ritmo
                    return _erro("O DJEN limitou as consultas (HTTP 429). Tente novamente em alguns minutos.")
                if resp.status_code in DJEN_STATUS_TRANSITORIOS:
                    ultimo_problema = f"HTTP {resp.status_code}"
                elif resp.status_code >= 400:
                    _CIRCUIT_DJEN.registrar_sucesso()  # API respondeu com erro de cliente
                    return _erro(f"HTTP {resp.status_code} da API do DJEN: {resp.text[:300]}")
                else:
                    _CIRCUIT_DJEN.registrar_sucesso()
                    return resp

            log.warning("DJEN tentativa %d/%d falhou: %s", tentativa, DJEN_TENTATIVAS, ultimo_problema)
            if tentativa < DJEN_TENTATIVAS:
                await asyncio.sleep(DJEN_BACKOFF_S)

    _CIRCUIT_DJEN.registrar_falha()
    return _erro(f"Falha ao consultar o DJEN após {DJEN_TENTATIVAS} tentativas ({ultimo_problema}).")


def _espera_429(resp) -> float:
    try:
        retry_after = float(resp.headers.get("Retry-After") or DJEN_ESPERA_429_S)
    except ValueError:  # Retry-After em formato de data
        retry_after = DJEN_ESPERA_429_S
    return max(0.0, min(DJEN_ESPERA_429_S, retry_after))


def _mensagem_geobloqueio() -> str:
    return (
        "HTTP 403 da API do DJEN. A API Comunica PJe bloqueia requisições de IPs fora do Brasil "
        "(geo-bloqueio). Verifique se a conexão de saída deste ambiente está no Brasil."
    )


def _extrair_publicacao_djen(item: dict) -> dict:
    return {
        **item,
        "data_disponibilizacao": item.get("data_disponibilizacao"),
        "siglaTribunal": item.get("siglaTribunal"),
        "nomeOrgao": item.get("nomeOrgao"),
        "tipoComunicacao": item.get("tipoComunicacao"),
        "tipoDocumento": item.get("tipoDocumento"),
        "nomeClasse": item.get("nomeClasse"),
        "numeroprocessocommascara": item.get("numeroprocessocommascara"),
        "hash": item.get("hash"),
        "link": item.get("link"),
        "destinatarios": [
            {**d, "nome": d.get("nome"), "polo": d.get("polo")} for d in item.get("destinatarios") or []
        ],
        "destinatarioadvogados": [
            {
                **da,
                "nome": (da.get("advogado") or da).get("nome"),
                "numero_oab": (da.get("advogado") or da).get("numero_oab"),
                "uf_oab": (da.get("advogado") or da).get("uf_oab"),
            }
            for da in item.get("destinatarioadvogados") or []
        ],
        "texto": _html_para_texto(item.get("texto")),
        "texto_html": _html_sanitizado(item.get("texto")),
    }


_PARTICULAS_NOME = {"de", "da", "do", "das", "dos", "e", "em", "a", "o", "na", "no", "para", "com"}


def _caixa_nome(nome: str | None) -> str | None:
    """"EXECUçãO DE TíTULO EXTRAJUDICIAL" (caixa quebrada do DJEN) -> "Execução de Título Extrajudicial"."""
    if not nome or not nome.strip():
        return nome
    letras = [c for c in nome if c.isalpha()]
    if sum(c.isupper() for c in letras) * 2 <= len(letras):  # já está em caixa mista: não mexe (siglas, nomes próprios)
        return nome
    palavras = nome.lower().split()
    return " ".join(w if (i and w in _PARTICULAS_NOME) else w[:1].upper() + w[1:] for i, w in enumerate(palavras))


def _assunto_da_publicacao(texto: str | None) -> str | None:
    """Assunto que alguns tribunais (ex.: eproc do TJSP) escrevem no corpo da comunicação, numa linha
    "Assunto: ...". Só devolve o que está escrito; não deduz nada."""
    m = re.search(r"(?im)^[ \t]*Assunto:[ \t]*(\S.*?)[ \t]*$", texto or "")
    return m.group(1) if m else None


def _valor_causa_da_publicacao(texto: str | None) -> float | None:
    """Valor da causa escrito no corpo da comunicação ("Valor da causa: R$ 1.234,56"). Só devolve o que
    está escrito."""
    m = re.search(r"(?i)valor\s+da\s+causa\s*[:\-]?\s*(?:R\$)?\s*(\d{1,3}(?:\.\d{3})*(?:,\d{1,2})?|\d+(?:,\d{1,2})?)", texto or "")
    if not m:
        return None
    try:
        return float(m.group(1).replace(".", "").replace(",", "."))
    except ValueError:
        return None


def _magistrado_da_publicacao(texto: str | None) -> str | None:
    """Magistrado citado no corpo da comunicação: linha "Magistrado: ...", "Juiz(a) de Direito: ..." ou
    "Juiz: ...". Só devolve o que está escrito."""
    m = re.search(r"(?im)^[ \t]*(?:Magistrad[oa](?:\(a\))?|Ju[ií]z(?:a)?(?:\(a\))?(?:\s+de\s+Direito)?|Relator(?:a)?(?:\(a\))?)[ \t]*:[ \t]*(\S.*?)[ \t]*$",
                  texto or "")
    return m.group(1) if m else None


def _valor_causa_do_datajud(fonte: dict) -> float | None:
    bruto = fonte.get("valorCausa") if fonte.get("valorCausa") is not None else fonte.get("valor_causa")
    try:
        return float(bruto) if bruto not in (None, "") else None
    except (TypeError, ValueError):
        return None


@mcp.tool()
async def consultar_processo_unificado(tribunal: str, numero_processo: str) -> dict:
    """Combina DataJud (capa + movimentos) e DJEN (partes e advogados) do mesmo processo em um
    único esquema JSON, para não precisar chamar as duas tools separadamente.

    Parâmetros: iguais a consultar_processo_datajud (tribunal, numero_processo).

    Retorno: dicionário com "numero_processo", "encontrado_datajud" (bool), "instancias" (lista de
    capa+movimentos por grau, igual a "processos" de consultar_processo_datajud), "partes"
    (nome e polo, deduplicadas por nome), "advogados" (nome, numero_oab e uf_oab, deduplicados
    por OAB) e "orgao_julgador_djen" (nomeOrgao da publicação do DJEN mais recente; serve de reserva
    quando o DataJud não traz órgão julgador). Para o texto das publicações, use
    consultar_publicacoes_djen separadamente.

    Limitações:
    - "partes" e "advogados" vêm do DJEN e só existem se já houve ao menos uma publicação desse
      processo; um processo sem publicações retorna essas listas vazias, mesmo que existam partes
      reais (DataJud não expõe nomes de partes — ver consultar_processo_datajud).
    - Erros de qualquer uma das duas fontes (DataJud ou DJEN) interrompem a combinação e são
      retornados como "erro", mesmo que a outra fonte tenha respondido com sucesso.
    """
    try:
        resultado_datajud, resultado_djen = await asyncio.gather(
            consultar_processo_datajud(tribunal=tribunal, numero_processo=numero_processo),
            consultar_publicacoes_djen(numero_processo=numero_processo),
        )
        if resultado_djen.get("erro"):
            return resultado_datajud if resultado_datajud.get("erro") else resultado_djen

        itens_djen = resultado_djen.get("itens") or []
        datajud_falhou = bool(resultado_datajud.get("erro"))
        if datajud_falhou and not itens_djen:
            return resultado_datajud

        partes: dict[str, dict] = {}
        advogados: dict[str, dict] = {}
        orgao_julgador_djen = None
        data_mais_recente = None
        for item in itens_djen:
            for parte in item.get("destinatarios") or []:
                chave = (parte.get("nome") or "").strip().upper()
                if chave:
                    partes[chave] = parte
            for advogado in item.get("destinatarioadvogados") or []:
                chave = advogado.get("numero_oab") or advogado.get("nome")
                if chave:
                    advogados[chave] = advogado
            data_item = item.get("data_disponibilizacao") or ""
            if item.get("nomeOrgao") and (data_mais_recente is None or data_item > data_mais_recente):
                orgao_julgador_djen = item.get("nomeOrgao")
                data_mais_recente = data_item

        # Cada campo usa a publicação mais recente que efetivamente o informa.
        capa_djen = {}
        for item in sorted(itens_djen,
                           key=lambda i: i.get("data_disponibilizacao") or "", reverse=True):
            for destino, origem in (("tribunal", "siglaTribunal"), ("orgao_julgador", "nomeOrgao"),
                                    ("classe", "nomeClasse")):
                if item.get(origem) and destino not in capa_djen:
                    capa_djen[destino] = item[origem]
            if item.get("idOrgao") and "id_orgao" not in capa_djen:
                capa_djen["id_orgao"] = str(item["idOrgao"])
            assunto = _assunto_da_publicacao(item.get("texto"))
            if assunto and "assuntos" not in capa_djen:
                capa_djen["assuntos"] = [assunto]
            valor = _valor_causa_da_publicacao(item.get("texto"))
            if valor is not None and "valor_causa" not in capa_djen:
                capa_djen["valor_causa"] = valor
            magistrado = _magistrado_da_publicacao(item.get("texto"))
            if magistrado and "magistrado" not in capa_djen:
                capa_djen["magistrado"] = magistrado

        extras: dict[str, Any] = {}
        if datajud_falhou:
            extras["datajud_indisponivel"] = True
            extras["datajud_erro"] = resultado_datajud.get("mensagem")
            if resultado_datajud.get("temporario"):
                extras["datajud_temporario"] = True
            extras["aviso"] = (
                "DataJud indisponível no momento; exibindo apenas os dados encontrados no DJEN."
            )
        else:
            if resultado_datajud.get("cache_expirado"):
                extras["cache_expirado"] = True
            if resultado_datajud.get("parcial"):
                extras["parcial"] = True
            if resultado_datajud.get("aviso"):
                extras["aviso"] = resultado_datajud["aviso"]

        return {
            "capa_djen": capa_djen,
            "numero_processo": _so_digitos(numero_processo),
            "encontrado_datajud": False if datajud_falhou else bool(resultado_datajud.get("encontrado")),
            "instancias": [] if datajud_falhou else (resultado_datajud.get("processos") or []),
            "partes": list(partes.values()),
            "advogados": list(advogados.values()),
            "orgao_julgador_djen": orgao_julgador_djen,
            **extras,
        }
    except Exception as exc:
        log.exception("Falha inesperada em consultar_processo_unificado")
        return _erro(f"Erro inesperado ao combinar DataJud e DJEN: {exc}")


# --- Feriados forenses (TJSP) -------------------------------------------------
#
# Usado para calcular prazos processuais em dias úteis: o TJSP publica, por município/comarca,
# a lista de feriados forenses que suspendem a contagem (além de sábados e domingos). A busca usa
# o mesmo endpoint JSON que alimenta a página pública
# https://www.tjsp.jus.br/CanaisComunicacao/Feriados/ExpedienteForense - sem API oficial documentada,
# mas estável (JSON direto, não scraping de HTML como o CJPG). Resultado fica em cache em disco por
# município normalizado + ano, porque o TJSP às vezes corrige datas ao longo do ano (ex.:
# "ALTERADO PELO PROVIMENTO CSM Nº ...").

TJSP_FERIADOS_BASE_URL = "https://www.tjsp.jus.br"
FERIADOS_TIMEOUT_S = 20.0
FERIADOS_CACHE_TTL_S = 24 * 60 * 60  # 1 dia: datas de feriado podem ser corrigidas pelo TJSP
FERIADOS_ANO_MIN = 2013  # mais antigo disponível no seletor da página do TJSP

_RE_DATA_MS_TJSP = re.compile(r"/Date\((\d+)\)")

# ── Feriados nacionais e estaduais (para tribunais além do TJSP) ──────────────

_FERIADOS_NACIONAIS_FIXOS: list[tuple[str, str]] = [
    ("01-01", "Confraternização Universal"),
    ("04-21", "Tiradentes"),
    ("05-01", "Dia do Trabalho"),
    ("09-07", "Independência do Brasil"),
    ("10-12", "Nossa Sra. Aparecida"),
    ("11-02", "Finados"),
    ("11-15", "Proclamação da República"),
    ("11-20", "Dia da Consciência Negra"),
    ("12-25", "Natal"),
]

# Feriados estaduais exclusivos (MM-DD, descrição) — não incluem os nacionais já listados acima.
# Fonte: legislações estaduais; lista conservadora (apenas feriados com lei estadual consolidada).
_FERIADOS_ESTADUAIS: dict[str, list[tuple[str, str]]] = {
    "AC": [("01-23", "Dia do Estado do Acre"), ("06-15", "Aniversário de Rio Branco"),
           ("09-05", "Dia da Amazônia"), ("11-17", "Tratado de Petrópolis")],
    "AL": [("09-16", "Emancipação Política de Alagoas")],
    "AM": [("09-05", "Elevação à Categoria de Província")],
    "AP": [("09-13", "Criação do Território Federal do Amapá")],
    "BA": [("07-02", "Independência da Bahia")],
    "CE": [("03-25", "Data Magna do Ceará")],
    "DF": [],
    "ES": [("05-23", "Colonização do Espírito Santo")],
    "GO": [("10-24", "Pedra Fundamental de Goiânia")],
    "MA": [("07-28", "Adesão do Maranhão à Independência do Brasil")],
    "MG": [("12-08", "Nossa Sra. da Imaculada Conceição")],
    "MS": [("10-11", "Criação do Estado de Mato Grosso do Sul")],
    "MT": [],
    "PA": [("08-15", "Adesão do Pará à Independência do Brasil")],
    "PB": [("08-05", "Fundação da Paraíba")],
    "PE": [("03-06", "Revolução Pernambucana")],
    "PI": [("10-19", "Dia do Piauí")],
    "PR": [("12-19", "Emancipação Política do Paraná")],
    "RJ": [("04-23", "Dia de São Jorge")],
    "RN": [("10-03", "Mártires de Cunhaú e Uruaçu")],
    "RO": [("01-04", "Criação do Estado de Rondônia"), ("06-18", "Dia do Evangélico")],
    "RR": [("10-05", "Criação do Território de Roraima")],
    "RS": [("09-20", "Revolução Farroupilha")],
    "SC": [("11-25", "Dia de Santa Catarina")],
    "SE": [("07-08", "Autonomia Política de Sergipe")],
    "SP": [("07-09", "Revolução Constitucionalista de 1932")],
    "TO": [("10-05", "Criação do Estado do Tocantins")],
}

# UF sede de cada TRT (usado quando o tribunal é TRT e não TJSP)
_TRT_UF: dict[str, str] = {
    "trt1": "RJ", "trt2": "SP", "trt3": "MG", "trt4": "RS", "trt5": "BA",
    "trt6": "PE", "trt7": "CE", "trt8": "PA", "trt9": "PR", "trt10": "DF",
    "trt11": "AM", "trt12": "SC", "trt13": "PB", "trt14": "RO", "trt15": "SP",
    "trt16": "MA", "trt17": "ES", "trt18": "GO", "trt19": "AL", "trt20": "SE",
    "trt21": "RN", "trt22": "PI", "trt23": "MT", "trt24": "MS",
}

# UF sede de cada TRF
_TRF_UF: dict[str, str] = {
    "trf1": "DF", "trf2": "RJ", "trf3": "SP", "trf4": "RS", "trf5": "PE", "trf6": "MG",
}


def _pascoa(ano: int) -> datetime:
    """Algoritmo de Meeus/Jones/Butcher — retorna a data da Páscoa como objeto date."""
    from datetime import date
    a = ano % 19
    b = ano // 100
    c = ano % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    l_ = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l_) // 451
    mes = (h + l_ - 7 * m + 114) // 31
    dia = ((h + l_ - 7 * m + 114) % 31) + 1
    return date(ano, mes, dia)


def _uf_do_tribunal(tribunal: str) -> str | None:
    """Retorna a UF sede do tribunal a partir da sigla (ex.: 'tjsp' → 'SP', 'trt15' → 'SP')."""
    t = (tribunal or "").lower().strip()
    if t.startswith("tj"):
        uf = t[2:]
        if uf == "dft":
            return "DF"
        if len(uf) == 2:
            return uf.upper()
        return {"mmg": "MG", "msp": "SP", "mrs": "RS"}.get(uf)
    if t in _TRT_UF:
        return _TRT_UF[t]
    if t in _TRF_UF:
        return _TRF_UF[t]
    if t in ("stj", "stf", "stm", "cnj"):
        return "DF"
    return None


def _calcular_feriados_nacionais_e_estaduais(uf: str | None, ano: int) -> dict:
    """Computa feriados nacionais + estaduais sem chamada de rede.
    Retorna o mesmo formato que buscar_feriados_forenses."""
    from datetime import date
    feriados: dict[str, str] = {}

    for mmdd, desc in _FERIADOS_NACIONAIS_FIXOS:
        feriados[f"{ano}-{mmdd}"] = desc

    pascoa = _pascoa(ano)
    for delta, desc in [
        (-48, "Segunda-feira de Carnaval"),
        (-47, "Terça-feira de Carnaval"),
        (-2,  "Sexta-feira Santa"),
        (0,   "Páscoa"),
        (60,  "Corpus Christi"),
    ]:
        feriados[(pascoa + timedelta(days=delta)).isoformat()] = desc

    uf_upper = (uf or "").upper()
    for mmdd, desc in _FERIADOS_ESTADUAIS.get(uf_upper, []):
        feriados.setdefault(f"{ano}-{mmdd}", desc)

    lista = sorted([{"data": d, "descricao": n} for d, n in feriados.items()], key=lambda x: x["data"])
    return {
        "municipio": uf_upper or "federal",
        "uf": uf_upper or None,
        "ano": ano,
        "fonte": "calculado",
        "feriados": lista,
    }


def _dir_feriados_forenses() -> Path:
    caminho = Path(os.environ.get("CNJ_MCP_FERIADOS_DIR", "feriados_forenses"))
    caminho.mkdir(parents=True, exist_ok=True)
    return caminho


def _chave_cache_feriados(municipio: str, ano: int, tribunal: str = "tjsp") -> str:
    normalizado = _sem_acento_cjpg(municipio).strip().replace(" ", "_")
    normalizado = re.sub(r"[^a-z0-9_]", "", normalizado) or "municipio"
    trib = re.sub(r"[^a-z0-9]", "", (tribunal or "tjsp").lower()) or "tjsp"
    return f"{trib}_{normalizado}_{ano}"


async def _tjsp_buscar_municipios(termo: str) -> list[dict]:
    async with _cliente(FERIADOS_TIMEOUT_S) as cliente_http:
        resp = await cliente_http.post(
            f"{TJSP_FERIADOS_BASE_URL}/AutoComplete/ListarMunicipios",
            data={"texto": termo},
            headers={"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8"},
        )
        resp.raise_for_status()
        dados = resp.json()
    if not isinstance(dados, list):
        return []
    return [
        {"codigo": item.get("Codigo"), "nome": item.get("Descricao")}
        for item in dados
        if item.get("Descricao")
    ]


async def _tjsp_buscar_feriados(nome_municipio: str, codigo_municipio: int, ano: int) -> list[dict]:
    async with _cliente(FERIADOS_TIMEOUT_S) as cliente_http:
        resp = await cliente_http.get(
            f"{TJSP_FERIADOS_BASE_URL}/CanaisComunicacao/Feriados/PesquisarFeriados",
            params={"nomeMunicipio": nome_municipio, "codigoMunicipio": codigo_municipio, "ano": ano},
        )
        resp.raise_for_status()
        dados = resp.json()
    feriados = []
    for item in (dados or {}).get("data") or []:
        m = _RE_DATA_MS_TJSP.search(item.get("DataFeriado") or "")
        if not m:
            continue
        data_iso = datetime.fromtimestamp(int(m.group(1)) / 1000, tz=timezone.utc).date().isoformat()
        feriados.append({"data": data_iso, "descricao": (item.get("Descricao") or "").strip()})
    feriados.sort(key=lambda f: f["data"])
    return feriados


def _feriados_do_cache(municipio: str, ano: int, tribunal: str = "tjsp") -> dict | None:
    arquivo = _dir_feriados_forenses() / f"{_chave_cache_feriados(municipio, ano, tribunal)}.json"
    if not arquivo.is_file():
        return None
    if time.time() - arquivo.stat().st_mtime > FERIADOS_CACHE_TTL_S:
        return None
    try:
        return json.loads(arquivo.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _salvar_feriados_no_cache(municipio: str, ano: int, resultado: dict, tribunal: str = "tjsp") -> None:
    arquivo = _dir_feriados_forenses() / f"{_chave_cache_feriados(municipio, ano, tribunal)}.json"
    arquivo.write_text(json.dumps(resultado, ensure_ascii=False), encoding="utf-8")


@mcp.tool()
async def buscar_feriados_forenses(municipio: str, ano: int, tribunal: str = "tjsp") -> dict:
    """Feriados forenses para um município/comarca e ano, usado para calcular prazos processuais
    em dias úteis (excluir sábados, domingos e feriados).

    Para TJSP (padrão), consulta a fonte oficial tjsp.jus.br.
    Para outros tribunais (ex: "tjrj", "trf3", "trt15"), calcula feriados nacionais +
    estaduais correspondentes ao tribunal informado, sem chamada de rede externa.

    Resultado fica em cache por até 1 dia."""
    municipio = (municipio or "").strip()
    tribunal = (tribunal or "tjsp").strip().lower()
    if not municipio:
        return _erro("informe o município/comarca.")
    ano_atual = datetime.now(timezone.utc).year
    if not (FERIADOS_ANO_MIN <= ano <= ano_atual + 1):
        return _erro(f"ano fora do intervalo suportado ({FERIADOS_ANO_MIN}-{ano_atual + 1}).")

    em_cache = _feriados_do_cache(municipio, ano, tribunal)
    if em_cache is not None:
        return em_cache

    # Tribunais não-TJSP: calcular sem rede
    if tribunal != "tjsp":
        uf = _uf_do_tribunal(tribunal)
        resultado = _calcular_feriados_nacionais_e_estaduais(uf, ano)
        resultado["municipio"] = municipio
        _salvar_feriados_no_cache(municipio, ano, resultado, tribunal)
        return resultado

    # TJSP: fonte oficial
    try:
        candidatos = await _tjsp_buscar_municipios(municipio)
    except httpx.HTTPError as exc:
        return _erro(f"falha ao consultar municípios no TJSP: {exc}")
    if not candidatos:
        return _erro(f"município/comarca não encontrado no TJSP: {municipio}")
    escolhido = candidatos[0]

    try:
        feriados = await _tjsp_buscar_feriados(escolhido["nome"], escolhido["codigo"], ano)
    except httpx.HTTPError as exc:
        return _erro(f"falha ao consultar feriados no TJSP: {exc}")

    resultado = {
        "municipio": escolhido["nome"],
        "codigo_municipio": escolhido["codigo"],
        "ano": ano,
        "feriados": feriados,
    }
    _salvar_feriados_no_cache(municipio, ano, resultado, tribunal)
    return resultado


def _sem_acento_cjpg(texto: str) -> str:
    nfkd = unicodedata.normalize("NFD", texto or "")
    return "".join(c for c in nfkd if unicodedata.category(c) != "Mn").lower()


async def _cep_http(send, cep: str) -> None:
    """GET /cep/<cep>: proxy para o ViaCEP usado pelo autopreenchimento de endereço. Existe
    porque o navegador do usuário às vezes não consegue chamar viacep.com.br direto - algumas
    hospedagens/proxies na frente do painel aplicam um Content-Security-Policy com
    connect-src 'self', que bloqueia fetch() para qualquer domínio de terceiro. Buscando aqui
    (same-origin) o problema desaparece, porque quem conversa com o ViaCEP é o servidor, não o
    navegador."""
    digitos = re.sub(r"\D", "", cep or "")
    if len(digitos) != 8:
        await _json(send, 400, _erro("CEP deve ter 8 dígitos."))
        return
    try:
        async with _cliente(8.0) as cliente_http:
            resp = await cliente_http.get(f"https://viacep.com.br/ws/{digitos}/json/")
        if resp.status_code != 200:
            await _json(send, 502, _erro("ViaCEP indisponível no momento."))
            return
        dados = resp.json()
    except (httpx.HTTPError, ValueError):
        await _json(send, 502, _erro("Não foi possível consultar o CEP agora."))
        return
    if dados.get("erro"):
        await _json(send, 404, _erro("CEP não encontrado."))
        return
    await _json(send, 200, dados)


_CACHE_CNPJ: dict[str, tuple[float, dict]] = {}
CNPJ_CACHE_TTL_S = 3600.0


def _dados_cnpj(brasilapi: dict) -> dict:
    """Recorta a resposta da BrasilAPI no que o cadastro usa (sem a lista de sócios nem dados
    que não vamos guardar)."""
    def texto(chave: str) -> str:
        valor = brasilapi.get(chave)
        return str(valor).strip() if valor not in (None, "") else ""
    logradouro = " ".join(p for p in (texto("descricao_tipo_de_logradouro"), texto("logradouro")) if p)
    telefones = [t for t in (texto("ddd_telefone_1"), texto("ddd_telefone_2")) if t]
    return {
        "cnpj": texto("cnpj"), "razao_social": texto("razao_social"), "nome_fantasia": texto("nome_fantasia"),
        "situacao": texto("descricao_situacao_cadastral"), "data_situacao": texto("data_situacao_cadastral"),
        "abertura": texto("data_inicio_atividade"), "atividade": texto("cnae_fiscal_descricao"),
        "natureza_juridica": texto("natureza_juridica"), "porte": texto("porte"),
        "telefones": telefones, "email": texto("email").lower(),
        "endereco": {
            "cep": texto("cep"), "rua": logradouro, "numero": texto("numero"), "complemento": texto("complemento"),
            "bairro": texto("bairro"), "cidade": texto("municipio"), "estado": texto("uf"),
        },
    }


async def _consulta_cnpj_http(send, cnpj: str) -> None:
    """GET /clientes/consulta-cnpj/<cnpj>: dados cadastrais da Receita Federal pela BrasilAPI, para o
    autopreenchimento do cadastro de pessoa jurídica. Passa pelo servidor pelo mesmo motivo do CEP
    (o navegador pode estar atrás de um CSP que bloqueia domínios de terceiros) e guarda a resposta
    por uma hora para não repetir a consulta ao digitar de novo."""
    digitos = re.sub(r"\D", "", cnpj or "")
    if len(digitos) != 14 or not _cnpj_valido(digitos):
        await _json(send, 400, _erro("CNPJ inválido. Confira os 14 números."))
        return
    em_cache = _CACHE_CNPJ.get(digitos)
    if em_cache and time.monotonic() - em_cache[0] < CNPJ_CACHE_TTL_S:
        await _json(send, 200, em_cache[1])
        return
    try:
        async with _cliente(10.0) as cliente_http:
            resp = await cliente_http.get(f"https://brasilapi.com.br/api/cnpj/v1/{digitos}")
    except httpx.HTTPError:
        await _json(send, 502, _erro("Não foi possível consultar a Receita Federal agora. Preencha os dados manualmente."))
        return
    if resp.status_code == 404:
        await _json(send, 404, _erro("CNPJ não encontrado na Receita Federal."))
        return
    if resp.status_code != 200:
        await _json(send, 502, _erro("A consulta de CNPJ está indisponível no momento. Preencha os dados manualmente."))
        return
    try:
        dados = _dados_cnpj(resp.json())
    except (ValueError, AttributeError):
        await _json(send, 502, _erro("Resposta inesperada da consulta de CNPJ."))
        return
    if len(_CACHE_CNPJ) > 500:
        _CACHE_CNPJ.clear()
    _CACHE_CNPJ[digitos] = (time.monotonic(), dados)
    await _json(send, 200, dados)


# --- Módulos plugáveis (Jurimetria, Jurisprudência...) ---------------------------
#
# O código de cada módulo vive em modulos/<id>/ com um manifest.json. Aqui ficam só os helpers
# compartilhados e a carga: ferramentas MCP, rotas, permissões e o liga/desliga vêm dos manifestos.

def _data_tjsp(valor: str | None) -> str:
    """Aceita dd/mm/aaaa ou AAAA-MM-DD e devolve dd/mm/aaaa (o formato das buscas do TJSP)."""
    texto = (valor or "").strip()
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})$", texto)
    return f"{m.group(3)}/{m.group(2)}/{m.group(1)}" if m else texto



from modulos.nucleo import nucleo as _nucleo_modulos  # noqa: E402
from modulos.registro import modulos as registro_modulos  # noqa: E402

_nucleo_modulos.vincular(sys.modules[__name__])
registro_modulos.carregar(mcp)
# Nomes que o resto do servidor, a CLI e os testes ainda usam.
from modulos.jurimetria.servico import _dir_arvores_cjpg, atualizar_arvores_cjpg  # noqa: E402,F401
from modulos.jurisprudencia.servico import _jurisprudencia_tjsp_epoch_ms  # noqa: E402,F401



# --- Tool 3 (bônus): certidão DJEN -------------------------------------------

@mcp.tool()
async def baixar_certidao_djen(hash: str) -> dict:
    """Baixa a certidão em PDF de uma publicação do DJEN e salva em arquivo temporário local.

    Parâmetro:
    - hash: valor do campo "hash" retornado por consultar_publicacoes_djen.

    Retorno: dicionário com "link_download" (URL que baixa o PDF direto no navegador, válida por 15
    minutos), "nome_arquivo", "bytes" e "validade_link". O caminho no servidor não é informado. Entregue o link ao usuário; não tente
    abri-lo como texto. Se "link_download" vier null, a resposta traz um campo "aviso".
    Certidões com mais de 7 dias são removidas do diretório temporário do servidor a cada novo download.
    """
    try:
        hash_limpo = (hash or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9]+", hash_limpo):
            return _erro("Hash inválido: deve conter apenas letras e números, como retornado por consultar_publicacoes_djen.")

        url = f"{DJEN_BASE_URL}/{hash_limpo}/certidao"
        resposta = await _djen_get_com_retry(url)
        if isinstance(resposta, dict):
            return resposta

        conteudo = resposta.content
        if not conteudo.startswith(b"%PDF"):
            return _erro("A API do DJEN não retornou um PDF válido para este hash.")

        CERTIDAO_DIR.mkdir(parents=True, exist_ok=True)
        _limpar_certidoes_antigas()
        caminho = CERTIDAO_DIR / f"certidao_{hash_limpo}.pdf"
        caminho.write_bytes(conteudo)
        resultado = {
            "nome_arquivo": caminho.name,
            "bytes": len(conteudo),
            "link_download": _link_certidao(caminho.name),
            "validade_link": f"{CERTIDAO_LINK_VALIDADE_S // 60} minutos",
        }
        if resultado["link_download"] is None:
            resultado["aviso"] = "Link de download indisponível: o administrador precisa definir CNJ_MCP_URL_PUBLICA."
        return resultado

    except Exception as exc:
        log.exception("Falha inesperada em baixar_certidao_djen")
        return _erro(f"Erro inesperado ao baixar a certidão: {exc}")


def _limpar_certidoes_antigas() -> None:
    """Remove certidões mais antigas que CERTIDAO_RETENCAO_DIAS. Falhas aqui não interrompem o download."""
    limite = time.time() - CERTIDAO_RETENCAO_DIAS * 86400
    try:
        for arquivo in CERTIDAO_DIR.glob("certidao_*.pdf"):
            if arquivo.stat().st_mtime < limite:
                arquivo.unlink(missing_ok=True)
    except OSError as exc:
        log.warning("Não foi possível limpar certidões antigas: %s", exc)


def _assinatura_certidao(nome: str, expira: int) -> str:
    return hmac.new(_SEGREDO_CERTIDAO.encode(), f"{nome}:{expira}".encode(), hashlib.sha256).hexdigest()


def _link_certidao(nome: str) -> str | None:
    """URL assinada e temporária para baixar a certidão. None se CNJ_MCP_URL_PUBLICA não estiver definida."""
    base = os.environ.get("CNJ_MCP_URL_PUBLICA", "").strip().rstrip("/")
    if not base:
        return None
    expira = int(time.time()) + CERTIDAO_LINK_VALIDADE_S
    return f"{base}/certidoes/{nome}?exp={expira}&sig={_assinatura_certidao(nome, expira)}"


def _verificar_link_certidao(nome: str, exp: str, sig: str) -> bool:
    if not _NOME_CERTIDAO.fullmatch(nome) or not exp.isdigit():
        return False
    if int(exp) < time.time():
        return False
    return hmac.compare_digest(sig, _assinatura_certidao(nome, int(exp)))


async def _servir_certidao(scope, send) -> None:
    from urllib.parse import parse_qs as _pq

    nome = Path(scope.get("path", "")).name
    query = _pq(scope.get("query_string", b"").decode("latin-1"))
    exp = (query.get("exp") or [""])[0]
    sig = (query.get("sig") or [""])[0]
    if not _verificar_link_certidao(nome, exp, sig):
        await _responder(send, 403, b"Link invalido ou expirado. Peca uma nova certidao.")
        return
    arquivo = CERTIDAO_DIR / nome
    if not arquivo.is_file():
        await _responder(send, 404, b"Certidao nao encontrada (talvez ja tenha sido removida).")
        return
    await _responder(send, 200, arquivo.read_bytes(), tipo="application/pdf",
                     cabecalhos_extra=[(b"content-disposition", f'attachment; filename="{nome}"'.encode())])


# --- Autenticação HTTP: um token por usuário ----------------------------------

_HOSTS_LOCAIS = {"127.0.0.1", "localhost", "::1"}
_NOME_USUARIO = re.compile(r"[a-z0-9][a-z0-9._+@-]{1,253}")
_EMAIL = re.compile(r"[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}")
_TAMANHO_MAX_FORM = 4096
# Cadastro de cliente: vários telefones, e-mails, endereços e observações passam fácil de 4 KB.
_TAMANHO_MAX_CADASTRO = 64 * 1024
# Rotas autenticadas da API: observações, descrições e checklists passam fácil de 4 KB.
_TAMANHO_MAX_API = 64 * 1024

MENSAGEM_CADASTRO_OK = (
    "Se o e-mail informado for válido, você receberá o seu token em instantes. "
    "O token chega somente nesse e-mail."
)
MENSAGEM_CADASTRO_LIMITADO = "Já enviamos um token há pouco. Aguarde alguns minutos antes de pedir outro."
MENSAGEM_CADASTRO_FALHA = "Não foi possível enviar o e-mail agora. Tente novamente mais tarde."
MENSAGEM_TERMOS_NECESSARIOS = "Leia e aceite os termos de uso para continuar."

# Versão dos termos. Mude o valor sempre que o texto mudar: o registro guarda a versão aceita.
TERMOS_VERSAO = "2026-10-05"
TERMOS_SECOES = [
    ("1. Natureza do serviço", [
        "O cnj-processual é uma ferramenta experimental, oferecida sem garantia de disponibilidade, "
        "precisão ou continuidade.",
        "Ela consulta APIs públicas do CNJ (DataJud e DJEN) e pode mostrar informações incompletas, "
        "desatualizadas ou diferentes dos sistemas oficiais dos tribunais.",
    ]),
    ("2. Isenção de responsabilidade", [
        "O criador e os mantenedores do serviço não se responsabilizam por prejuízos de qualquer natureza "
        "decorrentes do uso ou da impossibilidade de uso da ferramenta.",
        "Isso inclui perda de prazo, decisão tomada com base nas informações exibidas, falhas de consulta "
        "e indisponibilidade do serviço.",
    ]),
    ("3. Responsabilidade do usuário", [
        "Você é responsável pelo uso correto da ferramenta.",
        "Antes de qualquer providência, confira as informações no processo eletrônico do tribunal e no "
        "Diário de Justiça.",
        "Não use a ferramenta para fins ilícitos, para violar sigilo legal ou para sobrecarregar o serviço.",
    ]),
    ("4. Não é aconselhamento jurídico", [
        "As informações exibidas servem de apoio à consulta. Elas não substituem a análise de um "
        "profissional habilitado.",
    ]),
    ("5. Dados pessoais e sigilo", [
        "As publicações podem conter dados pessoais de partes e advogados.",
        "Trate esses dados conforme a legislação aplicável, incluindo a LGPD, e use-os apenas para a "
        "finalidade legítima da consulta.",
    ]),
    ("6. Token, limites e suspensão", [
        "O token é pessoal e intransferível. Você é responsável pela sua guarda.",
        "O uso pode sofrer limites de quantidade de requisições.",
        "O criador pode suspender ou revogar o acesso, a qualquer momento, em caso de uso indevido.",
    ]),
    ("7. Alterações", [
        "O serviço pode ser alterado, interrompido ou descontinuado a qualquer momento.",
        "Os termos podem ser atualizados. O registro guarda a versão que você aceitou.",
    ]),
    ("8. Registro do aceite", [
        "Ao aceitar, registramos a data e a versão dos termos junto ao seu e-mail, para comprovação.",
    ]),
    ("9. Lei aplicável", [
        "Estes termos são regidos pela lei brasileira.",
    ]),
]


def _mascarar_email(email: str) -> str:
    local, _, dominio = email.partition("@")
    return f"{local[:1]}***@{dominio}"


# RegistroUsuarios e RegistroMonitoramentos (SQLite, não mais arquivo JSON solto) vêm de db.py.
# Mantêm a mesma interface pública (carregar/atualizar/identificar/ativos/do_usuario) usada
# em todo este arquivo, então nenhum outro ponto do servidor precisou mudar.


class LimitadorUso:
    """Limite de uso por chave (usuário, IP ou e-mail): por minuto e por dia, em memória.

    Os limites ficam em 0 para desligar. Os contadores são por processo: com mais de uma
    instância, cada uma conta separadamente.
    """

    def __init__(self, por_minuto: int, por_dia: int, agora=time.time) -> None:
        self.por_minuto = por_minuto
        self.por_dia = por_dia
        self._agora = agora
        self._janela: dict[str, deque] = {}
        self._dia: dict[str, tuple[str, int]] = {}

    def verificar(self, chave: str) -> tuple[bool, int, str]:
        """Registra a requisição se houver cota. Devolve (permitido, segundos_ate_nova_tentativa, motivo)."""
        return self._avaliar(chave, registrar=True)

    def ocupado(self, chave: str) -> tuple[bool, int, str]:
        """Consulta sem registrar: devolve (bloqueado, segundos_ate_nova_tentativa, motivo)."""
        permitido, espera, motivo = self._avaliar(chave, registrar=False)
        return (not permitido), espera, motivo

    def _avaliar(self, chave: str, registrar: bool) -> tuple[bool, int, str]:
        agora = self._agora()

        janela = self._janela.setdefault(chave, deque())
        while janela and agora - janela[0] >= 60:
            janela.popleft()
        if self.por_minuto and len(janela) >= self.por_minuto:
            espera = math.ceil(60 - (agora - janela[0]))
            return False, max(1, espera), f"limite de {self.por_minuto} requisições por minuto"

        dia_atual = datetime.fromtimestamp(agora).date()
        dia_registrado, contagem = self._dia.get(chave, (dia_atual, 0))
        if dia_registrado != dia_atual:
            contagem = 0
        if self.por_dia and contagem >= self.por_dia:
            proxima_meia_noite = datetime.combine(dia_atual + timedelta(days=1), datetime.min.time())
            espera = math.ceil((proxima_meia_noite - datetime.fromtimestamp(agora)).total_seconds())
            return False, max(1, espera), f"limite de {self.por_dia} requisições por dia"

        if registrar:
            janela.append(agora)
            self._dia[chave] = (dia_atual, contagem + 1)
        return True, 0, ""


def _rotulo_usuario(nome: str) -> str:
    """Nome seguro para logs: e-mails são mascarados (a***@dominio), nomes simples ficam como estão."""
    return _mascarar_email(nome) if "@" in nome else nome


# --- Cadastro público: o próprio usuário pede o token pelo e-mail -----------

@dataclass
class ConfiguracaoSMTP:
    host: str
    porta: int
    usuario: str
    senha: str
    remetente: str


@dataclass
class ConfiguracaoBrevo:
    """E-mail pela API HTTPS do Brevo (porta 443), para servidores que bloqueiam a porta SMTP."""
    api_key: str
    remetente: str
    nome: str = ""


BREVO_URL_ENVIO = "https://api.brevo.com/v3/smtp/email"


def _motivo_brevo(r: "httpx.Response") -> str:
    """Motivo curto da recusa do Brevo, sem a chave nem o corpo da mensagem enviada."""
    try:
        texto = str(r.json().get("message") or "")
    except Exception:
        texto = ""
    dica = ""
    if r.status_code in (401, 403):
        dica = " Confira a chave e, se o Brevo exigir, autorize o IP deste servidor em Segurança › IPs autorizados."
    elif r.status_code == 400 and "sender" in texto.lower():
        dica = " O remetente precisa estar cadastrado e validado no Brevo."
    return f"Brevo recusou o envio (HTTP {r.status_code}){': ' + texto[:160] if texto else ''}.{dica}"


def _enviar_brevo(cfg: ConfiguracaoBrevo, mensagem: EmailMessage) -> str:
    """Devolve o messageId do Brevo, que é a chave para achar o envio em Transactional > Logs."""
    corpo = mensagem.get_body(preferencelist=("plain",))
    html = mensagem.get_body(preferencelist=("html",))
    carga = {
        "sender": {"email": cfg.remetente, **({"name": cfg.nome} if cfg.nome else {})},
        "to": [{"email": str(mensagem["To"])}],
        "subject": str(mensagem["Subject"]),
        "textContent": (corpo or mensagem).get_content(),
        **({"htmlContent": html.get_content()} if html is not None else {}),
    }
    r = httpx.post(BREVO_URL_ENVIO, json=carga, headers={"api-key": cfg.api_key, "accept": "application/json"}, timeout=30)
    if r.status_code not in (200, 201, 202):
        raise RuntimeError(_motivo_brevo(r))
    try:
        id_mensagem = str(r.json().get("messageId") or "")
    except Exception:
        id_mensagem = ""
    log.info("Brevo aceitou o e-mail para %s (messageId=%s)", mensagem["To"], id_mensagem or "ausente")
    return id_mensagem


def _entregar_email(cfg, mensagem: EmailMessage) -> str:
    """Único ponto de saída de e-mail: Brevo (API) quando configurado; senão SMTP (465 com SSL, as demais com STARTTLS)."""
    if isinstance(cfg, ConfiguracaoBrevo):
        return _enviar_brevo(cfg, mensagem)
    contexto = ssl.create_default_context()
    if cfg.porta == 465:
        with smtplib.SMTP_SSL(cfg.host, cfg.porta, context=contexto, timeout=30) as servidor:
            servidor.login(cfg.usuario, cfg.senha)
            servidor.send_message(mensagem)
    else:
        with smtplib.SMTP(cfg.host, cfg.porta, timeout=30) as servidor:
            servidor.starttls(context=contexto)
            servidor.login(cfg.usuario, cfg.senha)
            servidor.send_message(mensagem)
    return ""


def _enviar_token_por_email(cfg: ConfiguracaoSMTP, destino: str, token: str) -> None:
    """Envia o token ao e-mail do próprio usuário. Porta 465 usa SSL direto; as demais usam STARTTLS."""
    if _COFRE_INTEGRACOES:
        cfg = _smtp_do_ambiente()
        if cfg is None:
            raise ValueError("SMTP não configurado.")
    mensagem = EmailMessage()
    mensagem["Subject"] = "Seu token de acesso ao AstraJus"
    mensagem["From"] = cfg.remetente
    mensagem["To"] = destino
    mensagem.set_content(
        "Olá,\n\n"
        "Este é o seu token de acesso ao AstraJus:\n\n"
        f"{token}\n\n"
        "Anote o token agora. Ele não será mostrado novamente. Se perder, peça um novo em /cadastro,\n"
        "e o anterior deixa de valer.\n\n"
        "Use-o no cabeçalho Authorization: Bearer <token> da configuração do seu cliente MCP.\n"
        "Não compartilhe este token. Se você não pediu este e-mail, ignore-o: o token anterior\n"
        "só deixa de valer se você solicitar um novo.\n"
    )
    mensagem.add_alternative(emails_html.montar(
        "Seu token de acesso",
        ["Este é o seu token de acesso ao AstraJus. Anote-o agora: ele não será mostrado novamente."],
        codigo=token,
        notas=["Use-o no cabeçalho Authorization: Bearer <token> da configuração do seu cliente MCP. "
               "Se perder, peça um novo em /cadastro; o anterior deixa de valer.",
               "Não compartilhe este token. Se você não pediu este e-mail, ignore-o: o token anterior "
               "só deixa de valer se você solicitar um novo."],
        preheader="Seu token de acesso ao AstraJus está neste e-mail.",
        rodape="AstraJus · Mensagem automática, não é preciso responder.",
    ), subtype="html")
    _entregar_email(cfg, mensagem)


# --- Monitoramento: acompanhar processo/OAB e avisar por e-mail quando sai publicação nova -----

def _normalizar_criterio_monitoramento(
    numero_processo: str | None, sigla_tribunal: str | None, numero_oab: str | None, uf_oab: str | None,
    nome: str | None = None,
) -> tuple[dict | None, dict | None]:
    """Mesma validação de consultar_publicacoes_djen. Devolve (criterio, None) ou (None, erro)."""
    numero, erro_cnj = cnj.validar_cnj(numero_processo) if numero_processo else (None, None)
    if erro_cnj:
        return None, _erro(erro_cnj)

    oab = (numero_oab or "").strip() or None
    if not numero and not oab:
        return None, _erro("Informe ao menos um entre numero_processo e numero_oab.")

    uf = (uf_oab or "").strip().upper() or None
    if uf and not re.fullmatch(r"[A-Z]{2}", uf):
        return None, _erro("uf_oab inválida: use 2 letras, ex: 'SP'.")

    sigla = (sigla_tribunal or "").strip().upper() or None
    # "nome" é só um rótulo (ex.: o advogado/parte da OAB pesquisada), usado para identificar o
    # monitoramento na aba "Publicações por OAB" - não entra na busca ao DJEN.
    rotulo = (nome or "").strip() or None
    criterio = {k: v for k, v in {
        "numero_processo": numero, "sigla_tribunal": sigla, "numero_oab": oab, "uf_oab": uf, "nome": rotulo,
    }.items() if v is not None}
    return criterio, None


def _criar_monitoramento(
    registro: RegistroMonitoramentos, usuario: str, numero_processo: str | None, sigla_tribunal: str | None,
    numero_oab: str | None, uf_oab: str | None, agora, nome: str | None = None,
) -> dict:
    if not isinstance(usuario, str) or not usuario.strip():
        return _erro("Monitoramento exige um usuário autenticado.")

    criterio, erro = _normalizar_criterio_monitoramento(numero_processo, sigla_tribunal, numero_oab, uf_oab, nome)
    if erro:
        return erro

    agora_dt = monitoramento_runtime.utc(agora())
    resultado = {}
    def criar(dados):
        chave = lambda c: {k: v for k, v in c.items() if k != 'nome'}
        for mid, mon in dados.items():
            if mon.get('usuario') == usuario and chave(mon.get('criterio') or {}) == chave(criterio):
                resultado.update({'id': mid, **mon, 'existente': True})
                return False
        if sum(m.get('usuario') == usuario for m in dados.values()) >= MONITORAMENTO_MAX_POR_USUARIO:
            resultado.update(_erro(f'Limite de {MONITORAMENTO_MAX_POR_USUARIO} monitoramentos por usuário atingido.'))
            return False
        mid = secrets.token_hex(8)
        mon = {'usuario': usuario, 'criterio': criterio, 'criado_em': agora_dt.isoformat(),
               'hashes_notificados': [], 'expira_em': (agora_dt + timedelta(days=180)).isoformat()}
        dados[mid] = mon
        resultado.update({'id': mid, **mon})
    registro.atualizar(criar)
    return resultado


def _renovar_monitoramento(registro, usuario, mid, agora=None):
    resultado = {}
    def renovar(dados):
        mon = dados.get(mid)
        if not mon or mon.get('usuario') != usuario:
            resultado.update(_erro('Monitoramento não encontrado.'))
            return False
        mon['expira_em'] = (monitoramento_runtime.utc(agora) + timedelta(days=180)).isoformat()
        mon.pop('ultimo_aviso_expiracao', None)
        resultado.update({'id': mid, 'expira_em': mon['expira_em']})
    registro.atualizar(renovar)
    return resultado


def _email_do_monitoramento(registro, usuario):
    """A chave do proprietário não é o endereço de entrega. Resolve o perfil atual."""
    perfil = RegistroUsuarios(registro.caminho).carregar().get(usuario)
    email = perfil.get('email') if perfil is not None else usuario
    # Compatibilidade com registros antigos em que o próprio login era o e-mail.
    if isinstance(email, str) and re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', email.strip()):
        return email.strip()
    return None


def _listar_monitoramentos(registro: RegistroMonitoramentos, usuario: str) -> dict:
    itens = [
        {"id": i, **{k: v for k, v in m.items() if k != "hashes_notificados"}}
        for i, m in registro.do_usuario(usuario).items()
    ]
    repo = monitoramento_runtime.Repositorio(registro.caminho)
    for item in itens:
        item['verificacao'] = repo.estado(item['id'] + ':djen')
        item['captura_oab'] = repo.estado(item['id'] + ':oab')
    itens.sort(key=lambda m: m['criado_em'])
    return {'monitoramentos': itens, 'limite': MONITORAMENTO_MAX_POR_USUARIO,
            'email_configurado': _smtp_do_ambiente() is not None,
            'email_destinatario_configurado': _email_do_monitoramento(registro, usuario) is not None,
            'historico': {nome: repo.historico(nome) for nome in ('monitoramentos', 'captura_oab', 'movimentos')}}



def _remover_monitoramento(registro: RegistroMonitoramentos, usuario: str, id_monitoramento: str) -> dict:
    encontrado = {"ok": False}

    def alterar(dados: dict):
        atual = dados.get(id_monitoramento)
        if atual is None or atual.get("usuario") != usuario:
            return False
        del dados[id_monitoramento]
        encontrado["ok"] = True

    registro.atualizar(alterar)
    if not encontrado["ok"]:
        return _erro("Monitoramento não encontrado.")
    monitoramento_runtime.Repositorio(registro.caminho).remover(id_monitoramento)
    return {'removido': True}


def _enviar_aviso_monitoramento(cfg: ConfiguracaoSMTP, destino: str, criterio: dict, itens: list[dict]) -> None:
    """E-mail de resumo (não o texto completo) avisando sobre publicações novas de um Monitoramento."""
    descricao = criterio.get("numero_processo") or f"OAB {criterio.get('numero_oab')}/{criterio.get('uf_oab') or '?'}"
    url_base = os.environ.get("CNJ_MCP_URL_PUBLICA", "").strip().rstrip("/")
    link = f"{url_base}/radix/#/monitoramentos" if url_base else "/radix/#/monitoramentos"

    linhas = ["Olá,", "", f"Encontramos {len(itens)} publicação(ões) nova(s) para {descricao}:", ""]
    for item in itens[:10]:
        rotulo = item.get("tipoComunicacao") or item.get("tipoDocumento") or "Publicação"
        linhas.append(f"- {item.get('data_disponibilizacao', '?')} · {item.get('siglaTribunal', '?')} · {rotulo}")
    linhas += [
        "", f"Veja os detalhes completos em: {link}", "",
        'Para parar de receber estes avisos, remova o monitoramento em "Meus monitoramentos".',
    ]

    if _COFRE_INTEGRACOES:
        cfg = _smtp_do_ambiente()
        if cfg is None:
            raise ValueError("SMTP não configurado.")
    mensagem = EmailMessage()
    mensagem["Subject"] = f"AstraJus: {len(itens)} publicação(ões) nova(s) para {descricao}"
    mensagem["From"] = cfg.remetente
    mensagem["To"] = destino
    mensagem.set_content("\n".join(linhas))
    mensagem.add_alternative(emails_html.montar(
        f"{len(itens)} publicação(ões) nova(s) para {descricao}",
        ["Olá,", "O monitoramento encontrou o que segue. O texto completo está no painel."],
        linhas=[(emails_html.data_br(i.get("data_disponibilizacao", "?")),
                 f"{i.get('siglaTribunal', '?')} · {i.get('tipoComunicacao') or i.get('tipoDocumento') or 'Publicação'}")
                for i in itens[:10]],
        botao=("Abrir publicações", link),
        notas=([f"Mostrando 10 de {len(itens)}."] if len(itens) > 10 else [])
              + ['Para parar de receber estes avisos, remova o monitoramento em "Meus monitoramentos".'],
        preheader=f"{len(itens)} publicação(ões) nova(s) para {descricao}.",
        rodape="AstraJus · Aviso de monitoramento.",
    ), subtype="html")

    _entregar_email(cfg, mensagem)


def _enviar_aviso_expiracao(cfg: ConfiguracaoSMTP, destino: str, criterio: dict, dias_restantes: int) -> None:
    """E-mail avisando que o monitoramento expirará em breve."""
    descricao = criterio.get("numero_processo") or f"OAB {criterio.get('numero_oab')}/{criterio.get('uf_oab') or '?'}"
    url_base = os.environ.get("CNJ_MCP_URL_PUBLICA", "").strip().rstrip("/")
    link = f"{url_base}/radix/#/monitoramentos" if url_base else "/radix/#/monitoramentos"

    if _COFRE_INTEGRACOES:
        cfg = _smtp_do_ambiente()
        if cfg is None:
            raise ValueError("SMTP não configurado.")
    mensagem = EmailMessage()
    mensagem["Subject"] = f"AstraJus: monitoramento de {descricao} expira em {dias_restantes} dia(s)"
    mensagem["From"] = cfg.remetente
    mensagem["To"] = destino
    mensagem.set_content(
        f"Olá,\n\n"
        f"O seu monitoramento de {descricao} expirará em {dias_restantes} dia(s).\n\n"
        f"Para renová-lo, acesse: {link}\n\n"
        'Caso não queira mais receber estes avisos, remova o monitoramento em "Meus monitoramentos".\n'
    )
    mensagem.add_alternative(emails_html.montar(
        f"Monitoramento de {descricao} expira em {dias_restantes} dia(s)",
        ["Olá,", "Para continuar recebendo avisos de publicações novas, renove o monitoramento antes que ele expire."],
        linhas=[("Monitoramento", descricao), ("Expira em", f"{dias_restantes} dia(s)", "atencao")],
        botao=("Renovar monitoramento", link),
        notas=['Caso não queira mais receber estes avisos, remova o monitoramento em "Meus monitoramentos".'],
        preheader=f"O monitoramento de {descricao} expira em {dias_restantes} dia(s).",
        rodape="AstraJus · Aviso de monitoramento.",
    ), subtype="html")
    _entregar_email(cfg, mensagem)


def _enviar_aviso_atividade_delegada(cfg: ConfiguracaoSMTP, destino: str, atividade: dict) -> None:
    """E-mail avisando que uma atividade (tarefa/evento/prazo) foi delegada para este usuário."""
    url_base = os.environ.get("CNJ_MCP_URL_PUBLICA", "").strip().rstrip("/")
    link = f"{url_base}/radix/#/atividades" if url_base else "/radix/#/atividades"

    if _COFRE_INTEGRACOES:
        cfg = _smtp_do_ambiente()
        if cfg is None:
            raise ValueError("SMTP não configurado.")
    mensagem = EmailMessage()
    mensagem["Subject"] = f"AstraJus: nova atividade delegada - {atividade.get('titulo', '')}"
    mensagem["From"] = cfg.remetente
    mensagem["To"] = destino
    partes = ["Olá,", "", f"Uma atividade foi delegada para você: {atividade.get('titulo', '')}"]
    if atividade.get("data"):
        partes.append(f"Data: {atividade['data']}" + (f" {atividade['hora']}" if atividade.get("hora") else ""))
    partes += ["", f"Veja os detalhes em: {link}"]
    mensagem.set_content("\n".join(partes))
    quando = emails_html.data_br(atividade["data"]) + (f" às {atividade['hora'][:5]}" if atividade.get("hora") else "") if atividade.get("data") else ""
    mensagem.add_alternative(emails_html.montar(
        "Nova atividade delegada para você",
        ["Olá,", "Uma atividade foi delegada para você."],
        linhas=[("Atividade", atividade.get("titulo", ""))] + ([("Quando", quando)] if quando else []),
        botao=("Abrir atividade", link),
        preheader=f"Atividade delegada: {atividade.get('titulo', '')}",
        rodape="AstraJus · Aviso de atividade.",
    ), subtype="html")

    _entregar_email(cfg, mensagem)


def _marcar_aviso_expiracao(dados: dict, id_monitoramento: str, agora_iso: str):
    if id_monitoramento not in dados:
        return False
    dados[id_monitoramento]["ultimo_aviso_expiracao"] = agora_iso


def _calcular_proxima_tentativa(id_monitoramento: str) -> float:
    """Devolve o timestamp unix da próxima tentativa com backoff exponencial (6h→12h→24h→48h)."""
    falhas = _FALHAS_MONITORAMENTO.get(id_monitoramento, 0) + 1
    _FALHAS_MONITORAMENTO[id_monitoramento] = falhas
    horas = min(MONITORAMENTO_INTERVALO_HORAS * (2 ** (falhas - 1)), MONITORAMENTO_BACKOFF_MAX_HORAS)
    proximo = time.time() + horas * 3600
    _PROXIMA_TENTATIVA_MONITORAMENTO[id_monitoramento] = proximo
    log.info("Monitoramento %s: backoff %dh (falha %d)", id_monitoramento, int(horas), falhas)
    return proximo


async def _coletar_paginas_djen(params, receber):
    """Só confirma completude ao esgotar páginas; callback persiste cada página.

    Uma falha preserva os itens já ingeridos e não avança o checkpoint temporal.
    O limite defensivo é explícito, nunca interpretado como sucesso.
    """
    vistos, paginas, total, ignoradas = set(), 0, 0, 0
    for pagina in range(1, 1001):
        resposta = await _djen_get_com_retry(DJEN_BASE_URL, params={**params, 'pagina': pagina})
        if isinstance(resposta, dict):
            return None, resposta
        dados, erro = _json_da_resposta(resposta)
        if erro or not isinstance(dados, dict) or not isinstance(dados.get('items'), list):
            return None, erro or _erro('Resposta inesperada do DJEN durante a captura.')
        itens = dados['items']
        paginas += 1
        total += len(itens)
        validos = [i for i in itens if isinstance(i, dict) and _extrair_publicacao_djen(i).get('hash')]
        ignoradas += len(itens) - len(validos)
        assinatura = tuple(str(_extrair_publicacao_djen(i).get('hash')) for i in validos)
        if itens and assinatura in vistos:
            return None, _erro('O DJEN repetiu uma página. Captura parcial; tente novamente.')
        vistos.add(assinatura)
        receber(validos)
        quantidade = dados.get('count')
        if isinstance(quantidade, int) and quantidade >= 0:
            terminou = total >= quantidade
        else:
            terminou = len(itens) < params.get('itensPorPagina', 100)
        if terminou or not itens:
            if isinstance(quantidade, int) and total < quantidade:
                return None, _erro('O DJEN encerrou as páginas antes do total informado. Captura parcial.')
            if ignoradas:
                return None, _erro('Há publicações sem hash válido na resposta. Captura parcial; checkpoint preservado.')
            return {'paginas': paginas, 'encontradas': total, 'ignoradas': ignoradas, 'completa': True}, None
    return None, _erro('Limite de 1000 páginas atingido. Captura parcial; checkpoint preservado.')


def _parametros_coleta(criterio, estado, agora_dt, tamanho, historico_completo=False):
    params = {k: v for k, v in {
        'numeroProcesso': criterio.get('numero_processo'), 'siglaTribunal': criterio.get('sigla_tribunal'),
        'numeroOab': criterio.get('numero_oab'), 'ufOab': criterio.get('uf_oab'),
        'itensPorPagina': tamanho,
    }.items() if v is not None}
    # Coleta incremental: depois da primeira, só busca desde o último sucesso (sobrepondo dois dias).
    # A primeira por OAB (historico_completo) traz todo o histórico; a por processo, os últimos 90 dias.
    if historico_completo and not estado.get('historico_completo'):
        pass
    elif estado.get('checkpoint'):
        params['dataDisponibilizacaoInicio'] = (monitoramento_runtime.utc(estado['checkpoint']) - timedelta(days=2)).date().isoformat()
    else:
        params['dataDisponibilizacaoInicio'] = (monitoramento_runtime.utc(agora_dt) - timedelta(days=MONITORAMENTO_RETROATIVO_DIAS)).date().isoformat()
    params['dataDisponibilizacaoFim'] = monitoramento_runtime.utc(agora_dt).date().isoformat()
    return params


async def _entregar_monitoramento(repo, registro, mid, mon, gestao, enviar_fn, agora_dt):
    """Destinos locais e e-mail confirmam separadamente; falhas não apagam a fila."""
    if mid not in registro.carregar():
        return True
    falhou = False
    locais = repo.pendentes(mid, 'local')
    for item in locais:
        try:
            if gestao is None:
                continue
            notificacoes.Repositorio(gestao.caminho, agora=lambda: agora_dt).registrar_monitoramento(mon['usuario'], [item])
            numero = _so_digitos(item.get('numeroprocessocommascara'))
            if len(numero) == 20:
                gestao.registrar_evento(numero, 'publicacao', item, lambda: agora_dt)
            if (mon.get('criterio') or {}).get('numero_oab'):
                _registrar_itens_capturados([item], mid, (mon.get('criterio') or {}).get('nome'),
                    RegistroPublicacoesOAB(gestao.caminho), gestao, lambda: agora_dt, mon['usuario'])
            repo.confirmar(mid, 'local', [item['hash']])
        except Exception:
            falhou = True
            log.exception('Monitoramento %s: destino local pendente', mid)
    # Quem recebe só o resumo diário não recebe o e-mail de cada lote: os itens ficam retidos. Rede de segurança: o que o
    # resumo não levou em RETENCAO_RESUMO_HORAS sai pelo e-mail normal (rotina desligada, e-mail fora do ar...).
    modo = automacoes.modo_avisos_publicacao(registro.caminho, mon['usuario'])
    limite_retencao = agora_dt - timedelta(hours=automacoes.RETENCAO_RESUMO_HORAS)

    def retido(item) -> bool:
        return modo == 'resumo' and item['resumo'] == 0 and monitoramento_runtime.utc(item['criado_em']) > limite_retencao

    emails = [i['dados'] for i in repo.pendentes_detalhe(mid, 'email') if not retido(i)]
    destino = _email_do_monitoramento(registro, mon['usuario'])
    if emails and enviar_fn is not None and destino:
        try:
            await asyncio.to_thread(enviar_fn, destino, mon.get('criterio') or {}, emails)
            repo.confirmar(mid, 'email', [i['hash'] for i in emails])
            def confirmar(dados):
                if mid not in dados:
                    return False
                dados[mid]['hashes_notificados'] = list(dict.fromkeys(
                    (dados[mid].get('hashes_notificados') or []) + [i['hash'] for i in emails]))[-MONITORAMENTO_MAX_HASHES_LEMBRADOS:]
            registro.atualizar(confirmar)
        except Exception:
            falhou = True
            log.exception('Monitoramento %s: entrega de e-mail pendente', mid)
    repo.marcar(mid + ':djen', emails_pendentes=sum(1 for i in repo.pendentes_detalhe(mid, 'email') if not retido(i)),
                locais_pendentes=len(repo.pendentes(mid, 'local')),
                entrega_erro='Há entregas pendentes. Nova tentativa no próximo ciclo.' if falhou else None)
    return not falhou


async def _verificar_um_monitoramento(
    registro: RegistroMonitoramentos, id_monitoramento: str, monitoramento: dict, enviar_fn, agora_dt,
    gestao: 'RegistroClientesCasos | None' = None, smtp: 'ConfiguracaoSMTP | None' = None,
) -> bool:
    agora_dt = monitoramento_runtime.utc(agora_dt)
    repo = monitoramento_runtime.Repositorio(registro.caminho)
    chave = id_monitoramento + ':djen'
    estado = repo.estado(chave)
    if estado.get('ultimo_sucesso') and monitoramento_runtime.utc(estado['ultimo_sucesso']) + timedelta(hours=6) > agora_dt:
        return await _entregar_monitoramento(repo, registro, id_monitoramento, monitoramento, gestao, enviar_fn, agora_dt)
    proxima = max(_PROXIMA_TENTATIVA_MONITORAMENTO.get(id_monitoramento, 0), estado.get('tentar_apos', 0))
    if time.time() < proxima:
        await _entregar_monitoramento(repo, registro, id_monitoramento, monitoramento, gestao, enviar_fn, agora_dt)
        return False
    repo.marcar(chave, ultima_tentativa=agora_dt.isoformat(), estado='executando')
    novas = [0]
    aguarda_resumo = automacoes.modo_avisos_publicacao(registro.caminho, monitoramento.get('usuario')) in ('resumo', 'ambos')
    def receber(brutos):
        itens = [_extrair_publicacao_djen(i) for i in brutos]
        novas[0] += repo.ingerir(id_monitoramento, itens, agora_dt, monitoramento.get('hashes_notificados') or [],
                                 aguarda_resumo=aguarda_resumo)
    params = _parametros_coleta(monitoramento.get('criterio') or {}, estado, agora_dt, 20)
    resumo, erro = await _coletar_paginas_djen(params, receber)
    if novas[0]:
        def renovar(dados):
            if id_monitoramento in dados:
                dados[id_monitoramento]['expira_em'] = (agora_dt + timedelta(days=180)).isoformat()
                dados[id_monitoramento].pop('ultimo_aviso_expiracao', None)
        registro.atualizar(renovar)
    entrega_ok = await _entregar_monitoramento(repo, registro, id_monitoramento, monitoramento, gestao, enviar_fn, agora_dt)
    if erro:
        _FALHAS_MONITORAMENTO[id_monitoramento] = max(_FALHAS_MONITORAMENTO.get(id_monitoramento, 0), estado.get('falhas', 0))
        tentativa = _calcular_proxima_tentativa(id_monitoramento)
        repo.marcar(chave, estado='parcial', erro=erro.get('mensagem'), tentar_apos=tentativa, falhas=_FALHAS_MONITORAMENTO[id_monitoramento],
                    proxima_execucao=datetime.fromtimestamp(tentativa, timezone.utc).isoformat())
        return False
    _FALHAS_MONITORAMENTO.pop(id_monitoramento, None)
    _PROXIMA_TENTATIVA_MONITORAMENTO.pop(id_monitoramento, None)
    repo.marcar(chave, **resumo, estado='concluida', erro=None, tentar_apos=0, falhas=0,
                ultimo_sucesso=agora_dt.isoformat(), checkpoint=agora_dt.isoformat(),
                proxima_execucao=(agora_dt + timedelta(hours=6)).isoformat())
    atual = registro.carregar().get(id_monitoramento)
    if not atual:
        return entrega_ok
    expira = monitoramento_runtime.utc(atual['expira_em'])
    if (not novas[0] and expira <= agora_dt and not repo.pendentes(id_monitoramento, 'email')
            and not repo.pendentes(id_monitoramento, 'local') and not repo.pendentes(id_monitoramento, 'resumo')):
        registro.atualizar(lambda d: d.pop(id_monitoramento, None) if id_monitoramento in d else False)
        return entrega_ok
    dias = (expira - agora_dt).days
    ultimo = atual.get('ultimo_aviso_expiracao')
    destino = _email_do_monitoramento(registro, atual['usuario'])
    if smtp and destino and 0 < dias <= MONITORAMENTO_AVISO_EXPIRACAO_DIAS and (not ultimo or (agora_dt - monitoramento_runtime.utc(ultimo)).days >= 7):
        try:
            await asyncio.to_thread(_enviar_aviso_expiracao, smtp, destino, atual.get('criterio') or {}, dias)
            registro.atualizar(lambda d: _marcar_aviso_expiracao(d, id_monitoramento, agora_dt.isoformat()))
        except Exception:
            log.exception('Monitoramento %s: aviso de expiração pendente', id_monitoramento)
    return entrega_ok




# --- Captura de publicações por OAB a cada 24h (aba "Publicações por OAB") -------------------
#
# Separada do ciclo de 6h acima (que manda e-mail): essa captura só alimenta o log geral da aba,
# sem mandar aviso nenhum. Pega TODO monitoramento por OAB (ignora os por número de processo
# específico - esses já têm sua própria linha do tempo via caso_eventos) e grava cada publicação
# achada (dedupe por hash). Vincular ao processo não substitui a revisão humana.

def _registrar_itens_capturados(
    itens_brutos: list[dict], monitoramento_id: str | None, nome_pesquisado: str | None,
    publicacoes: "RegistroPublicacoesOAB", gestao: "RegistroClientesCasos", agora,
    usuario_monitoramento: str | None = None,
) -> int:
    """Extrai e grava cada item do DJEN no log de publicações por OAB (dedupe por hash via
    RegistroPublicacoesOAB.registrar). Devolve quantas eram novas (não estavam capturadas ainda).
    Usado tanto pela captura automática de 24h quanto pela captura manual (data/OAB na hora)."""
    novas = 0
    for bruto in itens_brutos:
        item = _extrair_publicacao_djen(bruto)
        hash_publicacao = item.get("hash")
        if not hash_publicacao:
            continue
        numero = _so_digitos(item.get("numeroprocessocommascara"))
        numero = numero if len(numero) == 20 else None
        casos_ligados = gestao.casos_do_processo(numero) if numero else []
        status_inicial = "nao_tratada"
        inseriu = publicacoes.registrar(
            hash_publicacao, monitoramento_id, nome_pesquisado, numero, item,
            status_inicial, casos_ligados[0] if casos_ligados else None, agora,
            usuario_notificacao=usuario_monitoramento,
        )
        if inseriu:
            novas += 1
    return novas


async def _capturar_um_monitoramento_oab(
    id_monitoramento: str, criterio: dict, publicacoes: 'RegistroPublicacoesOAB',
    gestao: 'RegistroClientesCasos', agora, usuario: str | None = None,
) -> bool:
    repo = monitoramento_runtime.Repositorio(publicacoes.caminho)
    chave, agora_dt = id_monitoramento + ':oab', monitoramento_runtime.utc(agora())
    estado = repo.estado(chave)
    if estado.get('ultimo_sucesso') and monitoramento_runtime.utc(estado['ultimo_sucesso']) + timedelta(hours=24) > agora_dt:
        return True
    params = _parametros_coleta(criterio, estado, agora_dt, 100, historico_completo=True)
    repo.marcar(chave, ultima_tentativa=agora_dt.isoformat(), estado='executando')
    resumo, erro = await _coletar_paginas_djen(params, lambda itens: _registrar_itens_capturados(
        itens, id_monitoramento, criterio.get('nome'), publicacoes, gestao, lambda: agora_dt, usuario))
    if erro:
        repo.marcar(chave, estado='parcial', erro=erro.get('mensagem'))
        return False
    repo.marcar(chave, **resumo, estado='concluida', erro=None, historico_completo=True, checkpoint=agora_dt.isoformat(),
                ultimo_sucesso=agora_dt.isoformat(), proxima_execucao=(agora_dt + timedelta(hours=24)).isoformat())
    return True


async def _capturar_publicacoes_oab(
    registro: RegistroMonitoramentos, publicacoes: "RegistroPublicacoesOAB", gestao: "RegistroClientesCasos",
    agora=lambda: datetime.now(timezone.utc),
) -> None:
    """Confere todo monitoramento por OAB e grava as publicações achadas no log da aba. Chamada
    pelo job do APScheduler a cada 24h; os testes chamam direto, com um relógio injetado."""
    def indisponivel():
        repo = monitoramento_runtime.Repositorio(registro.caminho)
        for mid, mon in registro.carregar().items():
            if (mon.get('criterio') or {}).get('numero_oab'):
                repo.marcar(mid + ':oab', estado='falha', ultima_tentativa=monitoramento_runtime.utc(agora()).isoformat(),
                            erro='DJEN indisponível. A coleta será tentada novamente.')
    if not _CIRCUIT_DJEN.pode_tentar():
        log.warning("CircuitBreaker DJEN: aberto — ciclo de captura OAB ignorado (cooldown ativo)")
        indisponivel()
        return False
    sonda = await _djen_get_com_retry(DJEN_BASE_URL, params={"pagina": 1, "itensPorPagina": 1})
    if isinstance(sonda, dict):
        log.warning("CircuitBreaker DJEN: API indisponível na sonda — ciclo de captura OAB ignorado")
        indisponivel()
        return False
    async def _capturar_com_sem(id_mon: str, criterio: dict, usuario: str | None) -> None:
        async with _SEM_MONITORAMENTO:
            try:
                return await _capturar_um_monitoramento_oab(id_mon, criterio, publicacoes, gestao, agora, usuario=usuario)
            except Exception:
                monitoramento_runtime.Repositorio(registro.caminho).marcar(id_mon + ':oab',
                    estado='falha', erro='Falha ao persistir a captura. O checkpoint foi preservado.')
                log.exception("Captura 24h (OAB): falha no monitoramento %s", id_mon)
                return False

    resultados = await asyncio.gather(*[
        _capturar_com_sem(id_mon, mon.get("criterio") or {}, mon.get("usuario"))
        for id_mon, mon in list(registro.carregar().items())
        if (mon.get("criterio") or {}).get("numero_oab")
    ])



    return all(r is not False for r in resultados)


async def _capturar_publicacoes_oab_manual(
    publicacoes: "RegistroPublicacoesOAB", gestao: "RegistroClientesCasos", dados: dict,
    agora=lambda: datetime.now(timezone.utc),
) -> tuple[dict | None, dict | None]:
    """Captura avulsa, disparada na hora pela pessoa (sem precisar de um monitoramento salvo):
    OAB + intervalo de datas obrigatórios. Mesma gravação/dedupe da captura automática de 24h -
    uma publicação já capturada antes (mesmo hash) não duplica. Devolve (resultado, None) ou
    (None, erro)."""
    numero_oab = (dados.get("numero_oab") or "").strip()
    if not numero_oab:
        return None, _erro("Informe numero_oab.")
    uf_oab = (dados.get("uf_oab") or "").strip().upper() or None
    if uf_oab and not re.fullmatch(r"[A-Z]{2}", uf_oab):
        return None, _erro("uf_oab inválida: use 2 letras, ex: 'SP'.")
    sigla_tribunal = (dados.get("sigla_tribunal") or "").strip().upper() or None
    data_inicio = (dados.get("data_inicio") or "").strip() or None
    data_fim = (dados.get("data_fim") or "").strip() or None
    if not data_inicio or not data_fim:
        return None, _erro("Informe data_inicio e data_fim (AAAA-MM-DD).")
    for rotulo, valor in (("data_inicio", data_inicio), ("data_fim", data_fim)):
        erro_data = _validar_data(rotulo, valor)
        if erro_data:
            return None, _erro(erro_data)
    if datetime.strptime(data_inicio, _FORMATO_DATA) > datetime.strptime(data_fim, _FORMATO_DATA):
        return None, _erro("data_inicio não pode ser posterior a data_fim.")
    nome = (dados.get("nome") or "").strip() or None

    params = {k: v for k, v in {
        "numeroOab": numero_oab, "ufOab": uf_oab, "siglaTribunal": sigla_tribunal,
        "dataDisponibilizacaoInicio": data_inicio, "dataDisponibilizacaoFim": data_fim,
        "pagina": 1, "itensPorPagina": 100,
    }.items() if v is not None}

    contagem = {'novas': 0, 'encontradas': 0}
    def receber(itens):
        contagem['encontradas'] += len(itens)
        contagem['novas'] += _registrar_itens_capturados(itens, None, nome, publicacoes, gestao, agora)
    resumo, erro = await _coletar_paginas_djen(params, receber)
    if erro:
        return None, {**erro, **contagem, 'completa': False, 'mensagem': f"{erro.get('mensagem', 'Falha na captura')} {contagem['encontradas']} publicações consultadas; {contagem['novas']} novas preservadas. Repita o período para completar a captura."}
    return {**resumo, **contagem}, None


async def _registrar_djen_indisponivel(registro, smtp, enviar, gestao, agora):
    repo = monitoramento_runtime.Repositorio(registro.caminho)
    dt = monitoramento_runtime.utc(agora())
    enviar_fn = enviar or ((lambda destino, criterio, itens: _enviar_aviso_monitoramento(smtp, destino, criterio, itens)) if smtp else None)
    for mid, mon in registro.carregar().items():
        await _entregar_monitoramento(repo, registro, mid, mon, gestao, enviar_fn, dt)
        repo.marcar(mid + ':djen', estado='falha', ultima_tentativa=dt.isoformat(),
                    erro='DJEN indisponível. Itens já coletados continuam na fila de entrega.')


async def _verificar_monitoramentos_pendentes(
    registro: RegistroMonitoramentos, smtp: ConfiguracaoSMTP | None, agora=lambda: datetime.now(timezone.utc), enviar=None,
    gestao: "RegistroClientesCasos | None" = None,
) -> None:
    """Confere todos os Monitoramentos ativos e avisa por e-mail quem tiver publicação nova.
    Chamada pelo job do APScheduler a cada MONITORAMENTO_INTERVALO_HORAS; os testes chamam direto,
    com um relógio e um 'enviar' injetados."""
    if _COFRE_INTEGRACOES:
        smtp = _smtp_do_ambiente()
    if not _CIRCUIT_DJEN.pode_tentar():
        log.warning("CircuitBreaker DJEN: aberto — ciclo de verificação de monitoramentos ignorado (cooldown ativo)")
        await _registrar_djen_indisponivel(registro, smtp, enviar, gestao, agora)
        return False
    sonda = await _djen_get_com_retry(DJEN_BASE_URL, params={"pagina": 1, "itensPorPagina": 1})
    if isinstance(sonda, dict):
        log.warning("CircuitBreaker DJEN: API indisponível na sonda — ciclo de verificação de monitoramentos ignorado")
        await _registrar_djen_indisponivel(registro, smtp, enviar, gestao, agora)
        return False
    enviar_fn = enviar or ((lambda destino, criterio, itens: _enviar_aviso_monitoramento(smtp, destino, criterio, itens)) if smtp else None)
    agora_dt = agora()

    async def _verificar_com_sem(id_mon: str, mon: dict) -> None:
        async with _SEM_MONITORAMENTO:
            try:
                return await _verificar_um_monitoramento(registro, id_mon, mon, enviar_fn, agora_dt, gestao, smtp)
            except Exception:
                monitoramento_runtime.Repositorio(registro.caminho).marcar(id_mon + ':djen',
                    estado='falha', erro='Falha de processamento; itens persistidos serão tentados novamente.')
                log.exception("Falha ao verificar monitoramento %s", id_mon)
                return False

    resultados = await asyncio.gather(*[
        _verificar_com_sem(id_mon, mon)
        for id_mon, mon in list(registro.carregar().items())
    ])



    return all(r is not False for r in resultados)


# --- Sincronização periódica do Google Calendar (Fase 4: metade "Calendar -> sistema" do ------
# sincronismo bidirecional; a outra metade, "sistema -> Calendar", é a criação do evento em
# POST /casos/<id>/evento-calendar). Eventos sem a marca cnj_caso_id em extendedProperties.private
# (criados direto na agenda, sem relação com nenhum caso) são ignorados - a API do Google já
# filtra a maior parte disso via sharedExtendedProperty, ver google_integracao.listar_eventos_de_casos.

async def _sincronizar_calendar_google(
    registro_google: "RegistroIntegracaoGoogle", gestao: "RegistroClientesCasos",
    client_id: str, client_secret: str, cliente_http: httpx.AsyncClient, agora=lambda: datetime.now(timezone.utc),
) -> None:
    conexao = registro_google.obter_conexao()
    if not conexao:
        return
    access_token = await google_integracao.obter_access_token(cliente_http, client_id, client_secret, conexao["refresh_token"])
    sync_token = conexao.get("sync_token_calendar")
    eventos, novo_sync_token = await google_integracao.listar_eventos_de_casos(cliente_http, access_token, sync_token)
    if sync_token and not novo_sync_token:
        # sync_token expirado (HTTP 410 do Google): a API manda refazer a sincronização do zero
        eventos, novo_sync_token = await google_integracao.listar_eventos_de_casos(cliente_http, access_token, None)

    for evento in eventos:
        caso_id = ((evento.get("extendedProperties") or {}).get("private") or {}).get("cnj_caso_id")
        if not caso_id:
            continue
        evento_id = evento.get("id")
        status = evento.get("status")
        nova_data = (evento.get("start") or {}).get("date") or (evento.get("start") or {}).get("dateTime")
        anterior = gestao.obter_evento_calendar(caso_id, evento_id)
        dono = getattr(registro_google, 'dono', None)
        if dono is not None and (not anterior or anterior.get('usuario') != dono):
            continue  # vínculos institucionais antigos não mudam de dono silenciosamente

        if status == "cancelled":
            if anterior and anterior.get("status") != "cancelled":
                gestao.registrar_evento_no_caso(
                    caso_id, None, "evento_agenda_alterado",
                    {"evento_id": evento_id, "status": "cancelled", **({'usuario': dono} if dono else {})}, agora,
                )
            continue

        if not anterior or anterior.get("data") != nova_data:
            gestao.registrar_evento_no_caso(
                caso_id, None, "evento_agenda_alterado",
                {"evento_id": evento_id, "data": nova_data, "titulo": evento.get("summary"), "status": status, **({'usuario': dono} if dono else {})}, agora,
            )

    if novo_sync_token:
        registro_google.salvar_sync_token_calendar(novo_sync_token)


async def _sincronizar_calendar_google_job(
    registro_google: "RegistroIntegracaoGoogle", gestao: "RegistroClientesCasos", client_id: str, client_secret: str,
) -> None:
    """Wrapper chamado pelo APScheduler: abre sua própria conexão HTTP (o job não recebe uma
    injetada, diferente de _sincronizar_calendar_google, que os testes chamam direto com mock)."""
    try:
        if _COFRE_INTEGRACOES:
            client_id = _COFRE_INTEGRACOES.valor('CNJ_GOOGLE_CLIENT_ID')
            client_secret = _COFRE_INTEGRACOES.valor('CNJ_GOOGLE_CLIENT_SECRET')
            with _COFRE_INTEGRACOES.abrir() as c:
                ativos = set(RegistroUsuarios(_COFRE_INTEGRACOES.caminho).ativos())
                donos = [r[0] for r in c.execute("SELECT dono FROM integracoes_google WHERE finalidade='calendar'") if r[0] in ativos]
            async with _cliente(20) as http_cliente:
                for dono in donos:
                    registro_pessoal = _COFRE_INTEGRACOES.google('calendar', dono)
                    try:
                        await agenda_atividades.sincronizar(registro_pessoal, gestao, client_id, client_secret, http_cliente)
                        await _sincronizar_calendar_google(registro_pessoal, gestao, client_id, client_secret, http_cliente)
                    except Exception:
                        log.warning('Conexão Calendar indisponível para %s; reconecte a conta.', _mascarar_email(dono))
            return
        async with _cliente(20) as http_cliente:
            await agenda_atividades.sincronizar(registro_google, gestao, client_id, client_secret, http_cliente)
            await _sincronizar_calendar_google(registro_google, gestao, client_id, client_secret, http_cliente)
    except Exception:
        log.exception("Falha na sincronização periódica do Google Calendar")


@dataclass
class _EstadoMonitoramento:
    """Estado compartilhado que as tools de Monitoramento leem. Só existe em modo HTTP: em modo
    stdio não há usuário autenticado nem SMTP, então _ESTADO_MONITORAMENTO fica None."""
    registro_usuarios: RegistroUsuarios
    oauth: "ServidorOAuth | None"
    registro_monitoramentos: RegistroMonitoramentos
    smtp: ConfiguracaoSMTP | None


_ESTADO_MONITORAMENTO: "_EstadoMonitoramento | None" = None


def _usuario_da_requisicao(ctx: Context) -> str | None:
    """Identifica o usuário autenticado dentro de uma tool, reaproveitando o Bearer token da
    requisição HTTP (mesma extração que _AutenticacaoBearer já faz). Em modo stdio não há
    requisição HTTP, então devolve None."""
    estado = _ESTADO_MONITORAMENTO
    if estado is None:
        return None
    request = getattr(ctx.request_context, "request", None)
    if request is None:
        return None
    autorizacao = request.headers.get("authorization", "")
    token = autorizacao[len("Bearer "):] if autorizacao.startswith("Bearer ") else ""
    if not token:
        return None
    usuario = estado.registro_usuarios.identificar(token)
    if usuario is None and estado.oauth is not None:
        usuario = estado.oauth.identificar(token)
    return usuario


def _estado_e_usuario_ou_erro(ctx: Context, exigir_smtp: bool = False) -> "tuple[_EstadoMonitoramento, str] | dict":
    """Guarda comum das 3 tools de Monitoramento: confere se o recurso está disponível (modo HTTP,
    com e-mail quando exigir_smtp) e identifica o usuário autenticado. Devolve (estado, usuario) em
    caso de sucesso, ou um dicionário de erro já pronto para a tool devolver direto."""
    estado = _ESTADO_MONITORAMENTO
    if estado is not None and _COFRE_INTEGRACOES:
        estado.smtp = _smtp_do_ambiente()
    if estado is None or (exigir_smtp and estado.smtp is None):
        mensagem = "Monitoramento só está disponível no servidor hospedado"
        mensagem += ", com e-mail configurado." if exigir_smtp else "."
        return _erro(mensagem)
    usuario = _usuario_da_requisicao(ctx)
    if usuario is None:
        return _erro("Não foi possível identificar o usuário autenticado.")
    return estado, usuario


@mcp.tool()
async def monitorar_publicacoes(
    ctx: Context,
    numero_processo: str | None = None,
    sigla_tribunal: str | None = None,
    numero_oab: str | None = None,
    uf_oab: str | None = None,
    nome: str | None = None,
) -> dict:
    """Cria um Monitoramento: acompanha um processo e/ou uma OAB e avisa por e-mail (resumo + link
    para o painel) quando sair uma publicação nova no DJEN, verificado a cada 6 horas. Monitoramentos
    por OAB também alimentam a aba "Publicações por OAB" do painel, capturada a cada 24h.

    Parâmetros (ao menos um entre numero_processo e numero_oab): os mesmos de
    consultar_publicacoes_djen (numero_processo, sigla_tribunal, numero_oab, uf_oab), mais um
    `nome` opcional (ex.: o advogado ou parte dono da OAB) só para identificar o monitoramento
    nas telas - não entra na busca em si.

    Limitações:
    - Só funciona no servidor hospedado (modo HTTP e autenticado). Sem SMTP, as publicações
      continuam sendo coletadas e os e-mails ficam pendentes. Em uso
      local (stdio) esta tool devolve erro.
    - Limite de 5 monitoramentos ativos por usuário.
    - Expira automaticamente após 180 dias sem nenhuma publicação nova (o prazo é renovado a cada
      publicação encontrada).
    """
    resultado = _estado_e_usuario_ou_erro(ctx)
    if isinstance(resultado, dict):
        return resultado
    estado, usuario = resultado
    return _criar_monitoramento(
        estado.registro_monitoramentos, usuario, numero_processo, sigla_tribunal, numero_oab, uf_oab,
        lambda: datetime.now(timezone.utc), nome,
    )


@mcp.tool()
async def listar_monitoramentos(ctx: Context) -> dict:
    """Lista os Monitoramentos ativos do usuário autenticado.

    Retorno: dicionário com "monitoramentos", uma lista de itens com id, criterio, criado_em e
    expira_em. O id pode ser passado a remover_monitoramento.
    """
    resultado = _estado_e_usuario_ou_erro(ctx)
    if isinstance(resultado, dict):
        return resultado
    estado, usuario = resultado
    return _listar_monitoramentos(estado.registro_monitoramentos, usuario)


@mcp.tool()
async def renovar_monitoramento(ctx: Context, id: str) -> dict:
    """Renova por 180 dias preservando ID, coleta e entregas do usuário autenticado."""
    resultado = _estado_e_usuario_ou_erro(ctx)
    if isinstance(resultado, dict):
        return resultado
    estado, usuario = resultado
    return _renovar_monitoramento(estado.registro_monitoramentos, usuario, id)


@mcp.tool()
async def remover_monitoramento(ctx: Context, id: str) -> dict:
    """Remove um Monitoramento do usuário autenticado.

    Parâmetro:
    - id: valor do campo "id" devolvido por listar_monitoramentos ou por monitorar_publicacoes.
    """
    resultado = _estado_e_usuario_ou_erro(ctx)
    if isinstance(resultado, dict):
        return resultado
    estado, usuario = resultado
    return _remover_monitoramento(estado.registro_monitoramentos, usuario, id)


MENSAGEM_CAPTCHA_FALHA = "Confirme que você não é um robô e tente de novo."


class VerificadorRecaptcha:
    """Valida no Google o resultado do reCAPTCHA. Em caso de falha de rede, recusa (fecha por padrão)."""

    URL_VERIFICACAO = "https://www.google.com/recaptcha/api/siteverify"

    def __init__(self, segredo: str, hostname_esperado: str | None = None) -> None:
        self._segredo = segredo
        # o Google informa o domínio onde o captcha foi resolvido; confere-se que é o do serviço
        self._hostname = hostname_esperado

    async def validar(self, resposta: str, ip: str) -> bool:
        if not resposta:
            return False
        try:
            async with httpx.AsyncClient(timeout=10, transport=_TRANSPORTE_HTTP) as cliente:
                r = await cliente.post(self.URL_VERIFICACAO,
                                       data={"secret": self._segredo, "response": resposta, "remoteip": ip})
            dados = r.json()
            if not dados.get("success"):
                return False
            if self._hostname and dados.get("hostname") != self._hostname:
                log.warning("reCAPTCHA emitido para outro domínio (%s); cadastro recusado", dados.get("hostname"))
                return False
            return True
        except (httpx.HTTPError, ValueError):
            log.exception("Falha ao validar o reCAPTCHA; cadastro recusado por segurança")
            return False


class CadastroPublico:
    """Emite um token para o e-mail informado e o envia por e-mail. A página nunca mostra o token.

    Regras:
    - A resposta é a mesma para qualquer e-mail válido, então não revela quem já tem acesso.
    - Pedir de novo gera um token novo e invalida o anterior (é o caminho para quem perdeu o token).
    - Um usuário revogado pelo administrador não recebe token novo por este caminho.
    - Limites por IP e por e-mail impedem o uso do servidor para enviar spam.
    """

    def __init__(self, registro: RegistroUsuarios, cfg: ConfiguracaoSMTP,
                 limitador_ip: LimitadorUso, limitador_email: LimitadorUso,
                 enviar=None) -> None:
        self.registro = registro
        self.cfg = cfg
        self.limitador_ip = limitador_ip
        self.limitador_email = limitador_email
        self._enviar = enviar or (lambda destino, token: _enviar_token_por_email(self.cfg, destino, token))

    async def solicitar(self, email_bruto: str, ip: str, aceite_termos: bool = False) -> str:
        if not aceite_termos:
            return MENSAGEM_TERMOS_NECESSARIOS
        email = (email_bruto or "").strip().lower()
        if len(email) > 254 or not _EMAIL.fullmatch(email):
            return "Informe um e-mail válido."

        permitido_ip, _, _ = self.limitador_ip.verificar(ip)
        permitido_email, _, _ = self.limitador_email.verificar(email)
        if not (permitido_ip and permitido_email):
            log.warning("Pedido de token limitado (ip=%s, e-mail=%s)", ip, _mascarar_email(email))
            return MENSAGEM_CADASTRO_LIMITADO

        dados = self.registro.carregar()
        existente = dados.get(email, {})
        if existente.get("revogado") and existente.get("revogado_por") == "admin":
            log.warning("Pedido de token recusado: acesso de %s revogado pelo administrador", _mascarar_email(email))
            return MENSAGEM_CADASTRO_OK  # mesma resposta: não revela o bloqueio

        token = secrets.token_urlsafe(32)
        try:
            await asyncio.to_thread(self._enviar, email, token)
        except Exception:
            log.exception("Falha ao enviar o token por e-mail para %s", _mascarar_email(email))
            return MENSAGEM_CADASTRO_FALHA

        # Só grava depois do envio: se o e-mail falhar, o token antigo continua valendo.
        # A gravação lê o registro de novo e não reativa um e-mail revogado pelo administrador
        # enquanto o envio acontecia.
        gravado = {"ok": False}

        def gravar(dados_atuais: dict):
            atual = dados_atuais.get(email, {})
            if atual.get("revogado") and atual.get("revogado_por") == "admin":
                return False
            agora = datetime.now(timezone.utc).isoformat(timespec="seconds")
            dados_atuais[email] = {
                "hash": _hash_token(token),
                "criado_em": agora,
                "revogado": False,
                "origem": "cadastro",
                **({'administrador_integracoes': True} if atual and atual.get('administrador_integracoes') is True else {}),
                "termos": {"versao": TERMOS_VERSAO, "aceito_em": agora},
            }
            gravado["ok"] = True

        self.registro.atualizar(gravar)
        if not gravado["ok"]:
            log.warning("Token não gravado: acesso de %s foi revogado durante o envio", _mascarar_email(email))
            return MENSAGEM_CADASTRO_OK  # mesma resposta: não revela o motivo
        log.info("Token emitido por cadastro público para %s", _mascarar_email(email))
        return MENSAGEM_CADASTRO_OK


# --- Middleware HTTP ---------------------------------------------------------

# --- OAuth 2.1 (PKCE) para conectores personalizados do Claude ---------------

_HOSTS_REDIRECT_CLAUDE = {"claude.ai", "claude.com", "chatgpt.com", "platform.openai.com"}
_HOSTS_REDIRECT_LOCAIS = {"localhost", "127.0.0.1"}
# Hosts que não constam no form-action do CSP do proxy: o retorno do OAuth vai por página, não por 302.
_HOSTS_REDIRECT_VIA_PAGINA = {"chatgpt.com", "platform.openai.com"}


def _redirect_permitido(uri: str) -> bool:
    """Aceita só o callback do Claude (https) e callbacks locais (usados pelo Claude Code)."""
    from urllib.parse import urlsplit

    partes = urlsplit(uri)
    if partes.scheme == "https" and partes.hostname in _HOSTS_REDIRECT_CLAUDE:
        return True
    return partes.scheme == "http" and partes.hostname in _HOSTS_REDIRECT_LOCAIS


def _s256(verificador: str) -> str:
    import base64

    digest = hashlib.sha256(verificador.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


class ServidorOAuth:
    """Authorization server mínimo para o conector do Claude.

    Fluxo: o Claude registra um cliente (/oauth/register), abre /oauth/authorize, e a pessoa
    cola o próprio token do cnj-processual (recebido por e-mail ou entregue pelo administrador).
    O servidor devolve um código de uso único (5 min), que o Claude troca em /oauth/token por um
    access token com validade de 30 dias. A troca exige PKCE (S256).

    Access tokens ficam guardados só pelo hash, em oauth.json. Revogar o usuário invalida também
    os access tokens dele.
    """

    CODIGO_VALIDADE_S = 300
    TOKEN_VALIDADE_S = 30 * 86400

    def __init__(self, registro: RegistroUsuarios, caminho: Path, agora=time.time,
                 limitador_registro: "LimitadorUso | None" = None) -> None:
        self.limitador_registro = limitador_registro
        self.registro = registro
        self.caminho = caminho
        self._agora = agora
        self._codigos: dict[str, dict] = {}

    # --- armazenamento -------------------------------------------------------

    def _carregar(self) -> dict:
        if not self.caminho.exists():
            return {"clientes": {}, "tokens": {}}
        dados = json.loads(self.caminho.read_text(encoding="utf-8") or "{}")
        dados.setdefault("clientes", {})
        dados.setdefault("tokens", {})
        return dados

    def _salvar(self, dados: dict) -> None:
        self.caminho.parent.mkdir(parents=True, exist_ok=True)
        temporario = self.caminho.with_suffix(".tmp")
        temporario.write_text(json.dumps(dados, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(temporario, self.caminho)

    # --- clientes ------------------------------------------------------------

    MAX_CLIENTES = 500
    PRAZO_CLIENTE_NAO_USADO_S = 30 * 86400

    def registrar_cliente(self, redirect_uris: list[str], nome: str) -> str | None:
        if not redirect_uris or not all(_redirect_permitido(u) for u in redirect_uris):
            return None
        client_id = secrets.token_urlsafe(16)
        dados = self._carregar()
        agora = self._agora()
        # remove clientes que nunca chegaram a gerar token e estão parados há mais do que o prazo
        dados["clientes"] = {
            cid: c for cid, c in dados["clientes"].items()
            if c.get("usado") or agora - c.get("criado_em", agora) < self.PRAZO_CLIENTE_NAO_USADO_S
        }
        if len(dados["clientes"]) >= self.MAX_CLIENTES:
            return None  # teto atingido: o registro é recusado até que clientes antigos sejam limpos
        dados["clientes"][client_id] = {
            "redirect_uris": redirect_uris, "nome": nome[:100], "criado_em": agora, "usado": False,
        }
        self._salvar(dados)
        return client_id

    def cliente_valido(self, client_id: str, redirect_uri: str) -> bool:
        cliente = self._carregar()["clientes"].get(client_id)
        return bool(cliente) and redirect_uri in cliente["redirect_uris"]

    # --- códigos e tokens ----------------------------------------------------

    def emitir_codigo(self, client_id: str, redirect_uri: str, desafio: str, usuario: str) -> str:
        codigo = secrets.token_urlsafe(32)
        self._codigos[_hash_token(codigo)] = {
            "client_id": client_id, "redirect_uri": redirect_uri, "desafio": desafio,
            "usuario": usuario, "expira_em": self._agora() + self.CODIGO_VALIDADE_S,
        }
        return codigo

    def trocar_codigo(self, codigo: str, client_id: str, redirect_uri: str, verificador: str) -> str | None:
        """Devolve o access token, ou None se o código, o cliente, o redirect ou o PKCE não baterem."""
        registro = self._codigos.pop(_hash_token(codigo), None)  # uso único
        if not registro or self._agora() > registro["expira_em"]:
            return None
        if registro["client_id"] != client_id or registro["redirect_uri"] != redirect_uri:
            return None
        if not hmac.compare_digest(registro["desafio"], _s256(verificador)):
            return None

        access = secrets.token_urlsafe(32)
        dados = self._carregar()
        if client_id in dados["clientes"]:
            dados["clientes"][client_id]["usado"] = True  # cliente em uso não é removido na limpeza
        dados["tokens"][_hash_token(access)] = {
            "usuario": registro["usuario"],
            "expira_em": self._agora() + self.TOKEN_VALIDADE_S,
        }
        # descarta access tokens vencidos ao emitir um novo
        agora = self._agora()
        dados["tokens"] = {h: t for h, t in dados["tokens"].items() if t["expira_em"] > agora}
        self._salvar(dados)
        return access

    def identificar(self, access: str) -> str | None:
        registro = self._carregar()["tokens"].get(_hash_token(access))
        if not registro or self._agora() > registro["expira_em"]:
            return None
        usuario = registro["usuario"]
        conta = self.registro.carregar().get(usuario)
        if not conta or conta.get("revogado") or conta.get("status", "ativo") != "ativo":
            return None
        return usuario

    # --- HTTP ----------------------------------------------------------------

    async def tratar(self, scope, receive, send) -> None:
        caminho = scope.get("path", "")
        metodo = scope.get("method")
        base = _base_publica(scope)

        if caminho == "/.well-known/oauth-protected-resource" and metodo == "GET":
            await _json(send, 200, {"resource": f"{base}/mcp", "authorization_servers": [base],
                                    "bearer_methods_supported": ["header"]})
        elif caminho == "/.well-known/oauth-authorization-server" and metodo == "GET":
            await _json(send, 200, {
                "issuer": base,
                "authorization_endpoint": f"{base}/oauth/authorize",
                "token_endpoint": f"{base}/oauth/token",
                "registration_endpoint": f"{base}/oauth/register",
                "response_types_supported": ["code"],
                "grant_types_supported": ["authorization_code"],
                "code_challenge_methods_supported": ["S256"],
                "token_endpoint_auth_methods_supported": ["none"],
            })
        elif caminho == "/oauth/register" and metodo == "POST":
            await self._registrar(scope, receive, send)
        elif caminho == "/oauth/authorize" and metodo == "GET":
            await self._autorizar_pagina(scope, send, dict(_query(scope)))
        elif caminho == "/oauth/authorize" and metodo == "POST":
            await self._autorizar_envio(receive, send)
        elif caminho == "/oauth/token" and metodo == "POST":
            await self._token(receive, send)
        else:
            await _responder(send, 404, b"Nao encontrado")

    async def _registrar(self, scope, receive, send) -> None:
        if self.limitador_registro is not None:
            permitido, espera, motivo = self.limitador_registro.verificar(f"oauth-registro:{_ip_cliente(scope)}")
            if not permitido:
                await _json(send, 429, {"error": "temporarily_unavailable", "error_description": motivo})
                return
        corpo = await _ler_corpo(receive, limite=_TAMANHO_MAX_FORM)
        try:
            dados = json.loads((corpo or b"").decode("utf-8") or "{}")
        except (ValueError, UnicodeDecodeError):
            dados = {}
        uris = dados.get("redirect_uris") or []
        if not isinstance(uris, list) or not all(isinstance(u, str) for u in uris):
            await _json(send, 400, {"error": "invalid_redirect_uri"})
            return
        client_id = self.registrar_cliente(uris, str(dados.get("client_name", "cliente MCP")))
        if client_id is None:
            await _json(send, 400, {"error": "invalid_redirect_uri",
                                    "error_description": "Use um redirect_uri https do claude.ai/claude.com ou localhost, "
                                                         "ou tente novamente mais tarde se o limite de clientes foi atingido."})
            return
        await _json(send, 201, {
            "client_id": client_id,
            "client_id_issued_at": int(self._agora()),
            "client_name": str(dados.get("client_name", "cliente MCP")),
            "redirect_uris": uris,
            "grant_types": ["authorization_code"],
            "response_types": ["code"],
            "token_endpoint_auth_method": "none",
        })

    def _parametros_validos(self, params: dict) -> str | None:
        """Devolve None se válidos; caso contrário, o motivo. Nunca redireciona para URI não validada."""
        if params.get("response_type") != "code":
            return "response_type deve ser 'code'."
        if params.get("code_challenge_method") != "S256" or not params.get("code_challenge"):
            return "PKCE (S256) é obrigatório."
        if not self.cliente_valido(params.get("client_id", ""), params.get("redirect_uri", "")):
            return "Cliente ou redirect_uri não registrados."
        return None

    async def _autorizar_pagina(self, scope, send, params: dict) -> None:
        erro = self._parametros_validos(params)
        if erro:
            await _responder(send, 400, erro.encode("utf-8"))
            return
        await _responder(send, 200, _pagina_autorizacao(params).encode("utf-8"),
                         tipo="text/html; charset=utf-8")

    async def _autorizar_envio(self, receive, send) -> None:
        corpo = await _ler_corpo(receive, limite=_TAMANHO_MAX_FORM)
        if corpo is None:
            await _responder(send, 413, b"Formulario grande demais")
            return
        params = {k: v[0] for k, v in parse_qs(corpo.decode("utf-8", "replace"), keep_blank_values=True).items()}
        erro = self._parametros_validos(params)
        if erro:
            await _responder(send, 400, erro.encode("utf-8"))
            return

        usuario = self.registro.identificar(params.get("token", "").strip())
        if usuario is None:
            log.warning("Autorização OAuth negada: token inválido ou revogado")
            await _responder(send, 401, _pagina_autorizacao(params, "Token inválido ou revogado.").encode("utf-8"),
                             tipo="text/html; charset=utf-8")
            return

        codigo = self.emitir_codigo(params["client_id"], params["redirect_uri"],
                                    params["code_challenge"], usuario)
        log.info("Autorização OAuth concedida para '%s'", _rotulo_usuario(usuario))
        from urllib.parse import urlencode

        separador = "&" if "?" in params["redirect_uri"] else "?"
        destino = params["redirect_uri"] + separador + urlencode(
            {"code": codigo, "state": params.get("state", "")})
        from urllib.parse import urlsplit

        if urlsplit(destino).hostname in _HOSTS_REDIRECT_VIA_PAGINA:
            # O CSP form-action do proxy só lista claude.ai/localhost; o navegador aplica essa regra também
            # ao 302 que sai de um formulário e trava a página. Navegação por meta refresh/link não é afetada.
            alvo = _escapar(destino)
            pagina = (f'<!doctype html><html lang="pt-BR"><head><meta charset="utf-8">'
                      f'<meta http-equiv="refresh" content="0;url={alvo}"><title>Autorizado</title></head>'
                      f'<body><p>Acesso autorizado. Voltando ao aplicativo…</p>'
                      f'<p><a href="{alvo}">Clique aqui se não for redirecionado automaticamente.</a></p></body></html>')
            await _responder(send, 200, pagina.encode("utf-8"), tipo="text/html; charset=utf-8",
                             cabecalhos_extra=[(b"referrer-policy", b"no-referrer")])
            return
        await _responder(send, 302, b"", cabecalhos_extra=[(b"location", destino.encode("utf-8"))])

    async def _token(self, receive, send) -> None:
        corpo = await _ler_corpo(receive, limite=_TAMANHO_MAX_FORM)
        if corpo is None:
            await _json(send, 413, {"error": "invalid_request"})
            return
        p = {k: v[0] for k, v in parse_qs(corpo.decode("utf-8", "replace"), keep_blank_values=True).items()}
        if p.get("grant_type") != "authorization_code":
            await _json(send, 400, {"error": "unsupported_grant_type"})
            return
        access = self.trocar_codigo(p.get("code", ""), p.get("client_id", ""),
                                    p.get("redirect_uri", ""), p.get("code_verifier", ""))
        if access is None:
            await _json(send, 400, {"error": "invalid_grant"})
            return
        await _json(send, 200, {"access_token": access, "token_type": "Bearer",
                                "expires_in": self.TOKEN_VALIDADE_S})


def _base_publica(scope) -> str:
    """URL pública do servidor, a partir do Host da requisição (o Caddy repassa o domínio)."""
    host = ""
    for nome, valor in scope.get("headers") or []:
        if nome == b"host":
            host = valor.decode("latin-1")
    local = host.split(":")[0] in _HOSTS_LOCAIS or host.startswith("[::1]")
    return f"{'http' if local else 'https'}://{host}"


def _feriados_com_cache():
    """Busca de feriados com cache dentro de UM pedido: o mesmo município, ano e tribunal é consultado uma vez."""
    calendarios: dict = {}

    async def feriados(municipio, ano, tribunal):
        chave = (municipio, ano, tribunal)
        if chave not in calendarios:
            calendarios[chave] = await buscar_feriados_forenses(municipio, ano, tribunal)
        return calendarios[chave]

    return feriados


def _query(scope):
    from urllib.parse import parse_qsl

    return parse_qsl(scope.get("query_string", b"").decode("latin-1"), keep_blank_values=True)


async def _json(send, status: int, corpo: dict) -> None:
    await _responder(send, status, json.dumps(corpo, ensure_ascii=False).encode("utf-8"),
                     tipo="application/json; charset=utf-8")


def _pagina_autorizacao(params: dict, erro: str | None = None) -> str:
    ocultos = "".join(
        f'<input type="hidden" name="{_escapar(k)}" value="{_escapar(params.get(k, ""))}">'
        for k in ("response_type", "client_id", "redirect_uri", "code_challenge",
                  "code_challenge_method", "state", "scope")
    )
    aviso = f"<p class='aviso'>{_escapar(erro)}</p>" if erro else ""
    return f"""<!doctype html>
<html lang="pt-BR"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>cnj-processual · autorizar acesso</title>
<link rel="stylesheet" href="/static/carbon/styles.min.css">
<style>{_ESTILO_PAGINAS}</style>{_RECURSOS_TEMA}</head><body>
<h1>Autorizar o Claude a usar o cnj-processual</h1>
<p>Cole o token que você recebeu por e-mail. Ele não fica salvo nesta página.</p>
{aviso}
<form method="post" action="/oauth/authorize">
{ocultos}
<label>Token<br><input type="password" name="token" required autocomplete="off"></label>
<button type="submit">Autorizar</button>
</form>
<p>Ainda não tem token? Peça em <a href="/cadastro">/cadastro</a>.</p>
{_RECURSOS_CONTROLES}
</body></html>"""


_CAMPOS_DETALHES_CLIENTE = (
    "tipo_pessoa", "perfil", "rg_numero", "rg_emissao", "rg_emissor", "ctps_numero", "ctps_serie",
    "ctps_emissao", "ctps_uf", "pis", "estado_civil", "nacionalidade", "profissao", "nome_fantasia",
)


def _detalhes_cliente_de(dados: dict) -> dict:
    """Extrai de `dados` os campos extras do cadastro completo (documentação, endereço,
    informações complementares) - usado tanto em POST /clientes quanto em PATCH /clientes/<id>."""
    return {campo: ((dados.get(campo) or "").strip() or None) if campo != "nome_fantasia" else ((dados.get(campo) or "").strip()[:200] or None)
            for campo in _CAMPOS_DETALHES_CLIENTE}


def _itens_de(dados: dict, chave_lista: str, chave_unica: str, campos: tuple) -> list[dict]:
    """Aceita uma lista de dicts em `chave_lista` (formato novo, multi-entrada) ou, por
    compatibilidade, um único valor escalar em `chave_unica` (formato antigo)."""
    brutos = dados.get(chave_lista)
    if isinstance(brutos, list):
        itens = []
        for item in brutos:
            if not isinstance(item, dict):
                continue
            itens.append({campo: str(item.get(campo) or "").strip() for campo in campos})
        return itens
    unico = (dados.get(chave_unica) or "").strip()
    return [{campos[0]: unico}] if unico else []


def _telefones_de(dados: dict) -> list[dict]:
    return _itens_de(dados, "telefones", "telefone", ("telefone", "tipo", "operadora"))


def _emails_de(dados: dict) -> list[dict]:
    return _itens_de(dados, "emails", "email", ("email", "tipo"))


def _sites_de(dados: dict) -> list[dict]:
    return _itens_de(dados, "sites", "site", ("site",))


_CAMPOS_ENDERECO = ("tipo", "cep", "rua", "numero", "bairro", "complemento", "cidade", "estado", "pais")


def _enderecos_de(dados: dict) -> list[dict]:
    brutos = dados.get("enderecos")
    if isinstance(brutos, list):
        return [
            {campo: str(item.get(campo) or "").strip() for campo in _CAMPOS_ENDERECO}
            for item in brutos if isinstance(item, dict)
        ]
    # Compatibilidade com o formato antigo (endereco_rua, endereco_numero, ... escalares).
    unico = {
        campo: (dados.get(f"endereco_{campo}") or "").strip()
        for campo in _CAMPOS_ENDERECO if campo not in ("cep", "tipo")
    }
    return [unico] if any(unico.values()) else []


def _origem_djen_da_atividade(dados: dict, criando: bool) -> dict:
    """Compatibilidade só na criação; PATCH omitido nunca reinterpreta observações."""
    if not criando and "origem_djen_hash" not in dados:
        return {}
    legada, motivo = origem_djen_legada(dados.get("observacoes"))
    if motivo:
        raise ValueError("Referência DJEN legada inválida ou ambígua. Informe uma única origem válida.")
    if "origem_djen_hash" in dados:
        origem = dados["origem_djen_hash"]
        if origem is not None and not hash_origem_djen_valido(origem):
            raise ValueError("Referência DJEN inválida.")
        if legada is not None and legada != origem:
            raise ValueError("A referência DJEN difere do marcador nas observações.")
    else:
        origem = legada
    return {"origem_djen_hash": origem}


def _cpf_valido(d: str) -> bool:
    if len(d) != 11 or d == d[0] * 11:
        return False
    for tamanho in (9, 10):
        soma = sum(int(d[i]) * (tamanho + 1 - i) for i in range(tamanho))
        if (soma * 10 % 11) % 10 != int(d[tamanho]):
            return False
    return True


def _cnpj_valido(d: str) -> bool:
    if len(d) != 14 or d == d[0] * 14:
        return False
    for tamanho in (12, 13):
        pesos = [6, 5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2][13 - tamanho:]
        resto = sum(int(d[i]) * pesos[i] for i in range(tamanho)) % 11
        if (0 if resto < 2 else 11 - resto) != int(d[tamanho]):
            return False
    return True


def _erro_documento_cliente(gestao: RegistroClientesCasos, cpf_cnpj: str, exceto_id: str | None = None):
    """Confere o CPF/CNPJ informado: dígitos verificadores e se já há outro cadastro com ele.
    Devolve (status, erro) ou None. Vazio é aceito (o documento é opcional)."""
    digitos = _so_digitos(cpf_cnpj)
    if not digitos:
        return None
    if len(digitos) == 11:
        if not _cpf_valido(digitos):
            return 400, _erro("CPF inválido. Confira os números digitados.")
    elif len(digitos) == 14:
        if not _cnpj_valido(digitos):
            return 400, _erro("CNPJ inválido. Confira os números digitados.")
    else:
        return 400, _erro("O CPF deve ter 11 dígitos e o CNPJ, 14.")
    existente = gestao.buscar_cliente_por_documento(digitos, exceto_id)
    if existente:
        erro = _erro(f"Já existe um cadastro com este {'CPF' if len(digitos) == 11 else 'CNPJ'}: {existente['nome']}.")
        erro["cliente_existente"] = existente
        return 409, erro
    return None


def _criar_cliente_validado(gestao: RegistroClientesCasos, dados: dict) -> tuple[dict | None, dict | None]:
    """Valida o corpo de POST /clientes. Devolve (cliente, None) ou (None, erro)."""
    nome = (dados.get("nome") or "").strip()
    if not nome:
        return None, _erro("Informe o nome do cliente.")
    problema = _erro_documento_cliente(gestao, dados.get("cpf_cnpj") or "")
    if problema:
        return None, problema[1]
    cliente = gestao.criar_cliente(
        nome=nome,
        cpf_cnpj=(dados.get("cpf_cnpj") or "").strip() or None,
        observacoes=(dados.get("observacoes") or "").strip() or None,
        agora=lambda: datetime.now(timezone.utc),
        telefones=_telefones_de(dados),
        emails=_emails_de(dados),
        sites=_sites_de(dados),
        enderecos=_enderecos_de(dados),
        detalhes=_detalhes_cliente_de(dados),
    )
    return cliente, None


def _resolver_cliente_id(gestao: RegistroClientesCasos, item: dict) -> tuple[str | None, dict | None]:
    """Resolve {cliente_id} ou {cliente_novo} para um id de cliente existente. Em cliente_novo,
    reaproveita um cliente já cadastrado com o mesmo nome em vez de duplicar - comum quando a
    mesma parte aparece em publicações diferentes."""
    cliente_id = (item.get("cliente_id") or "").strip() or None
    if cliente_id:
        if gestao.obter_cliente(cliente_id) is None:
            return None, _erro(f"Cliente '{cliente_id}' não encontrado.")
        return cliente_id, None
    cliente_novo = item.get("cliente_novo")
    if not isinstance(cliente_novo, dict):
        return None, _erro("Informe cliente_id ou cliente_novo.")
    nome = (cliente_novo.get("nome") or "").strip()
    if nome:
        existente = gestao.buscar_cliente_por_nome(nome)
        if existente:
            return existente["id"], None
    novo_cliente, erro = _criar_cliente_validado(gestao, cliente_novo)
    if erro:
        return None, erro
    return novo_cliente["id"], None


def _criar_caso_validado(
    gestao: RegistroClientesCasos, dados: dict, publicacoes: "RegistroPublicacoesOAB | None" = None,
    usuario_padrao: str | None = None, contexto_regras: dict | None = None, status: str = "ativo",
) -> tuple[dict | None, dict | None]:
    """Valida o corpo de POST /casos. Aceita cliente_id (existente) ou cliente_novo (cria na
    hora) - é o que permite o botão "cadastrar como caso" da consulta pontual de processo.
    clientes_adicionais (opcional) é uma lista de {cliente_id} ou {cliente_novo}: outras partes
    da mesma publicação/processo que também viram clientes do escritório, vinculadas a este
    mesmo caso (ex.: autor e réu, quando ambos interessam ao escritório).
    `publicacoes`, se dado, vincula qualquer publicação já capturada sem alterar o estado de revisão (aba
    "Publicações por OAB") desses mesmos processos (Q11: processo que já tem caso aparece
    tratado direto).
    Devolve (caso, None) ou (None, erro).
    """
    try:
        numeros = _db.normalizar_numero_processo(dados.get("numeros_processo", []))
    except ValueError as erro:
        return None, _erro(str(erro))

    cliente_id, erro = _resolver_cliente_id(gestao, dados)
    if erro:
        return None, erro

    adicionais_brutos = dados.get("clientes_adicionais") or []
    if not isinstance(adicionais_brutos, list):
        return None, _erro("clientes_adicionais deve ser uma lista.")
    clientes_adicionais = []
    for item in adicionais_brutos:
        if not isinstance(item, dict):
            return None, _erro("Cada item de clientes_adicionais deve ser um objeto.")
        cid, erro = _resolver_cliente_id(gestao, item)
        if erro:
            return None, erro
        clientes_adicionais.append(cid)


    acesso = (dados.get("acesso") or "").strip() or None
    if acesso and acesso not in RegistroClientesCasos._ACESSOS_VALIDOS:
        return None, _erro(f"Acesso inválido: use um entre {RegistroClientesCasos._ACESSOS_VALIDOS}.")
    responsavel = (dados.get("responsavel") or "").strip() or usuario_padrao or None
    por_regra = None
    if not responsavel and contexto_regras is not None and automacoes.Repositorio(gestao.caminho).ativa("responsavel_regras"):
        # Ninguém escolheu e ninguém está criando (automação): vale a regra de distribuição.
        nomes = {c["id"]: c.get("nome") for c in gestao.listar_clientes()}
        contexto_regras = {**contexto_regras, "cliente_ids": [cliente_id, *clientes_adicionais], "cliente_nomes": nomes}
        por_regra = regras_responsavel.resolver_responsavel(
            contexto_regras, regras_responsavel.Regras(gestao.caminho).listar(),
            set(RegistroUsuarios(gestao.caminho).ativos()))
        responsavel = (por_regra or {}).get("responsavel")
    caso = gestao.criar_caso(
        cliente_id=cliente_id,
        titulo=(dados.get("titulo") or "").strip() or None,
        responsavel=responsavel,
        numeros_processo=numeros,
        agora=lambda: datetime.now(timezone.utc),
        clientes_adicionais=clientes_adicionais,
        acao=(dados.get("acao") or "").strip() or None,
        foro=(dados.get("foro") or "").strip() or None,
        pasta=(dados.get("pasta") or "").strip() or None,
        acesso=acesso, status=status,
    )
    if por_regra:
        regras_responsavel.Regras(gestao.caminho).registrar_aplicacao(caso["id"], por_regra, regras_responsavel.ORIGEM)
    if publicacoes is not None:
        for numero in numeros:
            try:
                publicacoes.marcar_tratada_por_processo(numero, caso["id"])
            except Exception:
                log.exception("Caso %s: falha ao vincular publicações ao processo %s", caso["id"], numero)
    return caso, None


def _consultar_casos_para_vinculo(gestao, termo: str) -> list[dict]:
    """Consulta por número CNJ, parte (inclusive da capa) ou cliente."""
    def normalizar(valor):
        texto = unicodedata.normalize("NFD", str(valor or ""))
        return "".join(c.lower() for c in texto if c.isalnum())
    consulta = normalizar(termo)
    if not consulta:
        return []
    clientes = {c["id"]: c["nome"] for c in gestao.listar_clientes()}
    encontrados = []
    for caso in gestao.listar_casos():
        nomes_clientes = [clientes.get(cid, "") for cid in [caso["cliente_id"], *(caso.get("clientes_adicionais") or [])]]
        valores = [caso.get("titulo"), caso.get("autor"), caso.get("reu"), *(caso.get("processos") or []), *nomes_clientes]
        for numero in caso.get("processos") or []:
            capa = gestao.obter_capa_processo(caso["id"], numero) or {}
            valores.extend([capa.get("nome_processo"), *[p.get("nome") for p in capa.get("partes") or []]])
        if any(consulta in normalizar(v) for v in valores):
            encontrados.append({**caso, "nome_cliente": clientes.get(caso["cliente_id"], "")})
        if len(encontrados) >= 25:
            break
    return encontrados


def _oab_normalizada(valor) -> str:
    return polos_mod.so_digitos(valor).lstrip("0")


def _advogado_corresponde_oab(adv: dict, oab: str, uf: str) -> bool:
    interno = adv.get("advogado") if isinstance(adv.get("advogado"), dict) else {}
    num = _oab_normalizada(adv.get("numero_oab") or interno.get("numero_oab"))
    adv_uf = str(adv.get("uf_oab") or interno.get("uf_oab") or "").strip().upper()
    return bool(oab) and num == oab and (not uf or adv_uf == uf)


def _polo_do_advogado(adv: dict) -> str | None:
    interno = adv.get("advogado") if isinstance(adv.get("advogado"), dict) else {}
    return polos_mod.polo_da_parte(adv.get("polo") or interno.get("polo"))


def _oab_monitorada_da_publicacao(publicacao: dict, monitoramentos: dict, advogados: list[dict]) -> tuple[str, str]:
    """Devolve (oab_normalizada, uf) do monitoramento da publicação, ou do único monitoramento OAB
    que casa com os advogados da publicação quando a captura foi manual (sem monitoramento_id)."""
    mon_id = publicacao.get("monitoramento_id") or ""
    if mon_id:
        criterio = (monitoramentos.get(mon_id) or {}).get("criterio") or {}
        return _oab_normalizada(criterio.get("numero_oab")), str(criterio.get("uf_oab") or "").strip().upper()
    candidatas: set[tuple[str, str]] = set()
    for mon in monitoramentos.values():
        criterio = (mon or {}).get("criterio") or {}
        oab = _oab_normalizada(criterio.get("numero_oab"))
        uf = str(criterio.get("uf_oab") or "").strip().upper()
        if oab and any(_advogado_corresponde_oab(a, oab, uf) for a in advogados):
            candidatas.add((oab, uf))
    return next(iter(candidatas)) if len(candidatas) == 1 else ("", "")


def _partes_do_advogado_monitorado(publicacao, registro_monitoramentos, *, monitoramentos: dict | None = None) -> list[str]:
    """Nomes das partes representadas pelo advogado cuja OAB gerou a captura, ou [] se não der para afirmar.

    Regras:
    - A OAB monitorada precisa aparecer em `destinatarioadvogados`.
    - Se todos os destinatários são do mesmo polo válido (ativo ou passivo), retorna essas partes
      (exceto se o advogado monitorado informar `polo` explícito contraditório).
    - Se houver exatamente dois advogados, um da parte ativa e outro da parte passiva (pelo campo
      `polo` quando existir, ou pela ordem no JSON: 1º = ativo, 2º = passivo, havendo ambos os polos
      nos destinatários), retorna as partes do polo correspondente à OAB monitorada.
    - Nos demais casos, só retorna se o advogado monitorado informar campo `polo` explícito inequívoco."""
    if registro_monitoramentos is None and monitoramentos is None:
        return []
    mons = monitoramentos if monitoramentos is not None else registro_monitoramentos.carregar()
    d = publicacao.get("dados") or {}
    advogados = [a for a in (d.get("destinatarioadvogados") or []) if isinstance(a, dict)]
    oab, uf = _oab_monitorada_da_publicacao(publicacao, mons, advogados)
    if not oab:
        return []
    indices = [i for i, a in enumerate(advogados) if _advogado_corresponde_oab(a, oab, uf)]
    if not indices:
        return []

    destinatarios = [p for p in (d.get("destinatarios") or []) if isinstance(p, dict)]
    polos_dest = {polos_mod.polo_da_parte(p.get("polo")) for p in destinatarios}

    if len(polos_dest) == 1 and None not in polos_dest:
        polo_unico = next(iter(polos_dest))
        polos_adv = {_polo_do_advogado(advogados[i]) for i in indices} - {None}
        if polos_adv and polos_adv != {polo_unico}:
            return []
        return list(dict.fromkeys(
            p["nome"].strip() for p in destinatarios
            if (p.get("nome") or "").strip() and polos_mod.polo_da_parte(p.get("polo")) == polo_unico
        ))

    polo_alvo: str | None = None
    if len(advogados) == 2 and len(indices) == 1:
        p0, p1 = _polo_do_advogado(advogados[0]), _polo_do_advogado(advogados[1])
        if p0 and p1:
            if {p0, p1} == {"ativo", "passivo"}:
                polo_alvo = p0 if indices[0] == 0 else p1
        elif p0 or p1:
            if p0 in ("ativo", "passivo"):
                p1 = "passivo" if p0 == "ativo" else "ativo"
            elif p1 in ("ativo", "passivo"):
                p0 = "passivo" if p1 == "ativo" else "ativo"
            polo_alvo = p0 if indices[0] == 0 else p1
        elif {"ativo", "passivo"}.issubset(polos_dest):
            polo_alvo = "ativo" if indices[0] == 0 else "passivo"
    else:
        polos_adv = {_polo_do_advogado(advogados[i]) for i in indices} - {None}
        if len(polos_adv) == 1:
            polo_alvo = next(iter(polos_adv))

    if polo_alvo not in ("ativo", "passivo"):
        return []
    return list(dict.fromkeys(
        p["nome"].strip() for p in destinatarios
        if (p.get("nome") or "").strip() and polos_mod.polo_da_parte(p.get("polo")) == polo_alvo
    ))


def _criar_caso_de_publicacao(gestao, publicacoes, publicacao, dados, usuario_padrao=None, *, rascunho=False, contexto_regras=None,
                              registro_monitoramentos=None):
    """Cria usando dados já capturados; não consulta APIs externas."""
    numero = publicacao.get("numero_processo")
    if not numero:
        return None, _erro("Publicação sem número de processo identificado.")
    try:
        # Capturas antigas podem guardar o CNJ com máscara. A capa referencia
        # caso_processos, cuja chave usa sempre o número normalizado.
        numero = _db.normalizar_numero_processo([numero])[0]
    except (ValueError, IndexError):
        return None, _erro("Número de processo inválido na publicação; informe um CNJ com 20 dígitos.")
    d = publicacao.get("dados") or {}
    partes = d.get("destinatarios") or []
    autores = " / ".join(dict.fromkeys(p["nome"] for p in partes if p.get("nome") and str(p.get("polo") or "").upper() == "A"))
    reus = " / ".join(dict.fromkeys(p["nome"] for p in partes if p.get("nome") and str(p.get("polo") or "").upper() == "P"))
    # Título e cliente novo saem em caixa de título (o tribunal manda em maiúsculas); partes ficam como vieram.
    excecoes = nomes_mod.Nomes(gestao.caminho).excecoes()
    nome = (f"{nomes_mod.normalizar(autores, excecoes) or 'Parte Ativa Não Informada'} X "
            f"{nomes_mod.normalizar(reus, excecoes) or 'Parte Passiva Não Informada'}")
    cliente_id = dados.get("cliente_id")
    nome_cliente = nomes_mod.normalizar((dados.get("nome_cliente") or publicacao.get("nome_pesquisado") or "").strip(), excecoes)
    if not cliente_id and not nome_cliente:
        return None, _erro("Selecione um cliente ou informe nome_cliente.")
    # Cliente "Pendente": se o advogado monitorado representa uma parte da publicação, ela vira o cliente.
    pendente = (nome_cliente if not cliente_id else (gestao.obter_cliente(cliente_id) or {}).get("nome", "")).strip().lower() == "pendente"
    representadas = _partes_do_advogado_monitorado(publicacao, registro_monitoramentos) if pendente else []
    adicionais = []
    if representadas:
        cliente_id, nome_cliente = None, nomes_mod.normalizar(representadas[0], excecoes)
        adicionais = [{"cliente_novo": {"nome": nomes_mod.normalizar(n, excecoes)}} for n in representadas[1:]]
    corpo = {
        **({"cliente_id": cliente_id} if cliente_id else {"cliente_novo": {"nome": nome_cliente}}),
        **({"clientes_adicionais": adicionais} if adicionais else {}),
        "titulo": nome,
        "responsavel": dados.get("responsavel"),
        "numeros_processo": [numero],
        "acao": d.get("nomeClasse"), "foro": d.get("nomeOrgao"),
    }
    caso, erro = _criar_caso_validado(gestao, corpo, publicacoes, usuario_padrao=usuario_padrao, contexto_regras=contexto_regras,
                                      status="rascunho" if rascunho else "ativo")
    if erro:
        return None, erro
    advogados = d.get("destinatarioadvogados") or []
    gestao.atualizar_caso(caso["id"], nome, caso.get("responsavel"), corpo["acao"], corpo["foro"],
                         autores or None, reus or None, "; ".join(a.get("nome") or "" for a in advogados) or None)
    capa = {campo: d[campo] for campo in gestao._CAMPOS_CAPA if campo in d}
    capa.update({"tribunal": (d.get("siglaTribunal") or d.get("tribunal") or "").upper() or None,
                 "classe": _caixa_nome(d.get("nomeClasse")) or d.get("classe"), "nome_processo": nome,
                 **({"assuntos": [a]} if (a := _assunto_da_publicacao(d.get("texto"))) else {}),
                 **({"valor_causa": v} if (v := _valor_causa_da_publicacao(d.get("texto"))) is not None else {}),
                 **({"magistrado": m} if (m := _magistrado_da_publicacao(d.get("texto"))) else {}),
                 "orgao_julgador": d.get("nomeOrgao") or d.get("orgao_julgador"),
                 **({"id_orgao": str(d["idOrgao"])} if d.get("idOrgao") else {}),
                 "partes": partes, "advogados": advogados})
    capa["origens"] = {k: "djen" for k, v in capa.items() if v not in (None, "", [])}
    gestao.salvar_capa_processo(caso["id"], numero, agora=lambda: datetime.now(timezone.utc), **capa)
    publicacoes.vincular_caso(publicacao["hash"], caso["id"])
    return gestao.obter_caso(caso["id"]), None


_TIPO_JUSTICA_POR_SEGMENTO = {
    "1": "Supremo Tribunal Federal", "2": "Conselho Nacional de Justiça", "3": "Superior Tribunal de Justiça",
    "4": "Justiça Federal", "5": "Justiça do Trabalho", "6": "Justiça Eleitoral",
    "7": "Justiça Militar da União", "8": "Justiça Estadual", "9": "Justiça Militar Estadual",
}


_ORDEM_GRAU = {"G3": 0, "G2": 1, "JE": 1, "G1": 2}


def _dados_comuns_das_instancias(instancias: list[dict]) -> dict:
    """O mesmo processo pode ter várias instâncias no DataJud (1º e 2º grau), cada uma com seus
    próprios campos preenchidos. A principal é a mais avançada; assuntos, município e sigilo
    juntam o que todas informam: assuntos de todas (sem repetir), município da primeira instância
    (a comarca onde o processo foi ajuizado) e o maior nível de sigilo."""
    ordenadas = sorted(instancias, key=lambda i: _ORDEM_GRAU.get(i.get("grau"), 9))
    assuntos: list[str] = []
    for i in ordenadas:
        for nome in i.get("assuntos") or []:
            if nome and nome not in assuntos:
                assuntos.append(nome)
    codigo = next((str(i["codigoMunicipioIBGE"]) for i in reversed(ordenadas) if i.get("codigoMunicipioIBGE")), "")
    sigilos = [i["nivelSigilo"] for i in ordenadas if isinstance(i.get("nivelSigilo"), int)]
    return {
        "principal": ordenadas[0] if ordenadas else {}, "assuntos": assuntos, "codigo_municipio": codigo,
        "nivel_sigilo": max(sigilos) if sigilos else None,
    }


_MUNICIPIOS_IBGE: dict[str, dict] | None = None


def _localidade_por_codigo_ibge(codigo) -> dict:
    """Cidade e UF a partir do codigoMunicipioIBGE que o DataJud informa no órgão julgador."""
    global _MUNICIPIOS_IBGE
    if _MUNICIPIOS_IBGE is None:
        dados = json.loads((Path(__file__).parent / "static" / "municipios.json").read_text(encoding="utf-8"))["data"]
        _MUNICIPIOS_IBGE = {str(m["Codigo"]): {"cidade": m["Nome"], "uf": m["Uf"]} for m in dados}
    return dict(_MUNICIPIOS_IBGE.get(str(codigo or ""), {}))


# UFs de cada TRT e TRF (os TJs têm a UF no próprio nome: tjsp -> SP).
_UFS_TRT = {1: "RJ", 2: "SP", 3: "MG", 4: "RS", 5: "BA", 6: "PE", 7: "CE", 8: "PA AP", 9: "PR", 10: "DF TO", 11: "AM RR",
            12: "SC", 13: "PB", 14: "RO AC", 15: "SP", 16: "MA", 17: "ES", 18: "GO", 19: "AL", 20: "SE", 21: "RN", 22: "PI",
            23: "MT", 24: "MS"}
_UFS_TRF = {1: "AC AM AP BA DF GO MA MT PA PI RO RR TO", 2: "RJ ES", 3: "SP MS", 4: "RS SC PR", 5: "PE AL CE PB RN SE", 6: "MG"}


def _ufs_do_tribunal(tribunal) -> set[str]:
    t = str(tribunal or "").strip().lower()
    if t == "tjdft":
        return {"DF"}
    if m := re.fullmatch(r"tj([a-z]{2})", t):
        return {m.group(1).upper()}
    if m := re.fullmatch(r"tr([tf])(\d{1,2})", t):
        return set((_UFS_TRT if m.group(1) == "t" else _UFS_TRF).get(int(m.group(2)), "").split())
    return set()


def _localidade_por_orgao(orgao, tribunal) -> dict:
    """Cidade e UF pelo nome do órgão julgador ("Foro de Praia Grande - 1ª Vara Cível", "Vara do Trabalho de
    Sorocaba"), quando o DataJud não traz o código IBGE. Só aceita nome idêntico a um município de uma UF
    do tribunal e com resposta única; na dúvida, não preenche."""
    ufs = _ufs_do_tribunal(tribunal)
    texto = str(orgao or "").strip()
    if not ufs or not texto:
        return {}
    if ufs == {"SP"} and re.match(r"(?i)foro\s+(regional|central)", texto):
        return {"cidade": "São Paulo", "uf": "SP"}  # foros regionais e central do TJSP ficam na capital
    _localidade_por_codigo_ibge(None)  # garante a tabela carregada
    chave = lambda n: polos_mod.normalizar_nome(n)
    for trecho in re.split(r"\s+[-–—]\s+|,", texto):
        # o trecho inteiro ("Sorocaba") e o que vem depois de cada "de/do/da" ("Vara de Família de Santos" -> "Santos")
        for nome in [trecho, *(trecho[m.end():] for m in re.finditer(r"\s+d[aeo]s?\s+", trecho))]:
            achados = {(m["cidade"], m["uf"]) for m in _MUNICIPIOS_IBGE.values() if m["uf"] in ufs and chave(m["cidade"]) == chave(nome)}
            if len(achados) == 1:
                cidade, uf = achados.pop()
                return {"cidade": cidade, "uf": uf}
    return {}


def _completar_capa_com_datajud(capa: dict) -> dict:
    """Capas salvas antes (ou por outra fonte) podem ter assuntos, município e sigilo vazios, mas o
    snapshot bruto do DataJud guardado na própria capa os traz. Só preenche o que está vazio."""
    brutas = capa.get("datajud") or []
    if not brutas:
        return _completar_localidade_pelo_orgao(capa)
    instancias = [{
        "grau": b.get("grau"), "nivelSigilo": b.get("nivelSigilo"),
        "assuntos": [a.get("nome") for a in b.get("assuntos") or [] if isinstance(a, dict) and a.get("nome")],
        "codigoMunicipioIBGE": (b.get("orgaoJulgador") or {}).get("codigoMunicipioIBGE"),
    } for b in brutas if isinstance(b, dict)]
    comuns = _dados_comuns_das_instancias(instancias)
    candidatos = {"assuntos": comuns["assuntos"], "nivel_sigilo": comuns["nivel_sigilo"],
                  **_localidade_por_codigo_ibge(comuns["codigo_municipio"])}
    preenchidos = {k: v for k, v in candidatos.items() if capa.get(k) in (None, "", []) and v not in (None, "", [])}
    if not preenchidos:
        return _completar_localidade_pelo_orgao(capa)
    origens = {**(capa.get("origens") or {}), **{k: "datajud" for k in preenchidos if k not in (capa.get("origens") or {})}}
    return _completar_localidade_pelo_orgao({**capa, **preenchidos, "origens": origens})


def _completar_localidade_pelo_orgao(capa: dict) -> dict:
    """Município vazio: deduz do nome do órgão julgador (origem "orgao"). Não grava; só completa a resposta."""
    if capa.get("cidade"):
        return capa
    local = _localidade_por_orgao(capa.get("orgao_julgador"), capa.get("tribunal"))
    if not local:
        return capa
    return {**capa, **local, "origens": {**(capa.get("origens") or {}), "cidade": "orgao", "uf": "orgao"}}


async def _montar_capa_via_tribunal(
    numero: str, tribunal: str, *, aviso_out: list[str] | None = None,
) -> tuple[dict | None, dict | None]:
    """Consulta consultar_processo_unificado (DataJud + DJEN) e monta os campos de capa
    correspondentes. Usado tanto pelo botão "Atualizar capa" (acao=atualizar) quanto pelo job
    periódico de movimentos (Fase 1 do roadmap de buscas). Devolve (campos, None) ou
    (None, erro)."""
    resultado = await consultar_processo_unificado(tribunal=tribunal, numero_processo=numero)
    if resultado.get("erro"):
        return None, resultado
    if _DATAJUD_CONTEXTO_FUNDO.get() and resultado.get("datajud_indisponivel") and resultado.get("datajud_temporario"):
        return None, {
            **_erro(resultado.get("datajud_erro") or "DataJud temporariamente indisponível."),
            "temporario": True,
        }
    if aviso_out is not None:
        if resultado.get("datajud_indisponivel"):
            aviso_out.append(
                "Capa atualizada com os dados disponíveis no DJEN. "
                "O DataJud está indisponível no momento; os dados anteriores foram preservados."
            )
        elif (resultado.get("cache_expirado") or resultado.get("parcial")) and resultado.get("aviso"):
            aviso_out.append(resultado["aviso"])
    instancias = resultado.get("instancias") or []
    capa_djen = resultado.get("capa_djen") or {}
    if not instancias and not (capa_djen or resultado.get("partes") or resultado.get("advogados")):
        return None, _erro("Nenhum dado encontrado no DataJud ou no DJEN. A capa anterior foi preservada.")
    comuns = _dados_comuns_das_instancias(instancias)
    instancia = comuns["principal"]
    localidade = _localidade_por_codigo_ibge(comuns["codigo_municipio"])
    movimentos = [{**m, "numero": numero, "grau": i.get("grau_descricao") or i.get("grau")}
                  for i in resultado.get("instancias") or [] for m in i.get("movimentos") or []]
    nome_processo = None
    if resultado.get("partes"):
        autores = [p["nome"] for p in resultado["partes"] if p.get("polo") == "A"]
        reus = [p["nome"] for p in resultado["partes"] if p.get("polo") == "P"]
        if autores or reus:
            nome_processo = " x ".join(filter(None, [" / ".join(autores), " / ".join(reus)]))
    segmento = numero[13:14]
    automaticos = {
        "tipo_justica": _TIPO_JUSTICA_POR_SEGMENTO.get(segmento),
        "orgao_julgador": instancia.get("orgaoJulgador") or capa_djen.get("orgao_julgador") or resultado.get("orgao_julgador_djen"),
    }
    valor_causa_dj = next((v for i in instancias if (v := _valor_causa_do_datajud(i.get("datajud") or {})) is not None), None)
    origens = {
        "tipo_justica": "cnj",
        "tribunal": "datajud" if instancia.get("tribunal") else ("djen" if capa_djen.get("tribunal") else "cnj"),
        "orgao_julgador": "datajud" if instancia.get("orgaoJulgador") else "djen",
        "id_orgao": "djen",
        "classe": "datajud" if instancia.get("classe") else "djen",
        "assuntos": "datajud" if comuns["assuntos"] else "djen",
        "valor_causa": "datajud" if valor_causa_dj is not None else "djen",
        "magistrado": "djen",
        "grau": "datajud",
        "data_distribuicao": "datajud",
        "nivel_sigilo": "datajud",
        "cidade": "datajud",
        "uf": "datajud",
        "movimentos": "datajud",
        "nome_processo": "djen",
        "partes": "djen",
        "advogados": "djen",
    }
    campos = {
        **{k: v for k, v in automaticos.items() if v},
        "tribunal": instancia.get("tribunal") or capa_djen.get("tribunal") or tribunal.upper(),
        "id_orgao": capa_djen.get("id_orgao"),
        "classe": instancia.get("classe") or _caixa_nome(capa_djen.get("classe")),
        # Assunto do DataJud tem precedência; o do texto do DJEN só entra quando o DataJud não traz.
        "assuntos": comuns["assuntos"] or capa_djen.get("assuntos"), "grau": instancia.get("grau"),
        "valor_causa": valor_causa_dj if valor_causa_dj is not None else capa_djen.get("valor_causa"),
        "magistrado": capa_djen.get("magistrado"),
        "data_distribuicao": instancia.get("dataAjuizamento"), "nivel_sigilo": comuns["nivel_sigilo"],
        **({"nome_processo": nome_processo} if nome_processo else {}),
        **localidade, "movimentos": movimentos, "partes": resultado.get("partes") or [],
        "advogados": resultado.get("advogados") or [],
        **({"datajud": [i["datajud"] for i in instancias if "datajud" in i]} if instancias else {}),
    }
    # Uma fonte sem determinado campo não deve apagar o último valor conhecido.
    campos = {k: v for k, v in campos.items() if v is not None and v != [] and v != "" or k == "datajud"}
    campos["origens"] = {k: o for k, o in origens.items() if k in campos}
    return campos, None


def _classificador_triagem():
    """(classificador, modo). O interruptor é o módulo "Triagem por IA" (Configurações › Módulos, desligado por
    padrão). Ligado, usa só o Jev (typesafe/jev-router) pela integração OpenRouter ativa, sem troca de modelo.
    Modos devolvidos: desligado, sem_chave, openrouter."""
    if not registro_modulos.ativo("triagem"):
        return None, "desligado"
    chave = (_config_integracao("OPENROUTER_API_KEY", "") or "").strip()
    classificador = triagem.criar_classificador("openrouter", chave_openrouter=chave)
    return (classificador, "openrouter") if classificador else (None, "sem_chave")


async def _classificar_publicacoes(publicacoes: "RegistroPublicacoesOAB", hashes: list[str], refazer: bool = False,
                                   agora=lambda: datetime.now(timezone.utc)) -> tuple[dict, dict]:
    """Classifica (sem nomes) e grava a triagem. Devolve (resultados, falhas) por hash."""
    classificador, _ = _classificador_triagem()
    if classificador is None:
        return {}, {h: "Triagem desligada." for h in hashes}
    existentes = {} if refazer else publicacoes.obter_triagens(hashes)
    resultados, falhas = dict(existentes), {}
    trava = asyncio.Semaphore(4)

    async def um(h: str) -> None:
        publicacao = publicacoes.obter(h)
        if publicacao is None:
            falhas[h] = "Publicação não encontrada."
            return
        async with trava:
            try:
                resultado = await classificador.classificar(triagem.anonimizar(publicacao))
            except triagem.ErroTriagem as e:
                falhas[h] = str(e)
                return
        await asyncio.to_thread(publicacoes.salvar_triagem, h, resultado, agora)
        resultados[h] = resultado
    await asyncio.gather(*(um(h) for h in hashes if h not in existentes))
    return resultados, falhas


async def _triagem_automatica(publicacoes: "RegistroPublicacoesOAB", agora=lambda: datetime.now(timezone.utc)) -> bool:
    """Rotina horária: classifica as publicações novas (até 100 por rodada). Falhas não interrompem."""
    classificador, _ = _classificador_triagem()
    if classificador is None:
        return True
    _, falhas = await _classificar_publicacoes(publicacoes, publicacoes.hashes_sem_triagem(100), agora=agora)
    if falhas:
        log.warning("Triagem automática: %d publicação(ões) sem classificar (%s)", len(falhas), next(iter(falhas.values())))
    return not falhas


async def _enviar_resumos_publicacoes(registro: RegistroMonitoramentos, gestao: "RegistroClientesCasos",
                                      agora=lambda: datetime.now(timezone.utc)) -> bool:
    """Rotina "Resumo diário de publicações" (desligada até um administrador ligar em Administração › Automações)."""
    cfg = _smtp_do_ambiente()

    async def enviar(destino, assunto, corpo, html):
        await asyncio.to_thread(_enviar_email_simples, cfg, destino, assunto, corpo, html=html)

    return await automacoes.enviar_resumos_publicacoes(
        registro, gestao, agora=agora, enviar_email=enviar if cfg else None,
        base_url=(os.environ.get("CNJ_MCP_URL_PUBLICA") or "").rstrip("/"))


async def _avisar_processos_parados(gestao: "RegistroClientesCasos", agora=lambda: datetime.now(timezone.utc)) -> bool:
    """Rotina diária "Processo parado" (desligada até um administrador ligar em Administração › Automações)."""
    cfg = _smtp_do_ambiente()

    async def enviar(destino, assunto, corpo, html):
        await asyncio.to_thread(_enviar_email_simples, cfg, destino, assunto, corpo, html=html)

    return await automacoes.avisar_processos_parados(
        gestao, agora=agora, enviar_email=enviar if cfg else None,
        base_url=(os.environ.get("CNJ_MCP_URL_PUBLICA") or "").rstrip("/"))


async def _autocadastrar_rascunhos(registro_monitoramentos, publicacoes, gestao, agora=lambda: datetime.now(timezone.utc)) -> bool:
    """Rotina "Autocadastro de processos" (desligada até um administrador simular e ligar em Administração › Automações)."""
    limite = automacoes.Repositorio(gestao.caminho).estado("autocadastro_rascunho")["parametros"]["limite_dia"]

    def criar(publicacao, cliente_id):
        contexto = regras_responsavel.contexto_da_publicacao(
            registro_monitoramentos, publicacao, _assunto_da_publicacao((publicacao.get("dados") or {}).get("texto")), [cliente_id])
        return _criar_caso_de_publicacao(gestao, publicacoes, publicacao, {"cliente_id": cliente_id}, None, rascunho=True, contexto_regras=contexto)

    resultado = autocadastro.Autocadastro(gestao.caminho).executar(gestao, publicacoes, registro_monitoramentos, criar, limite, agora())
    return resultado["falhas"] == 0


ALERTAS_PRAZO_FAIXAS = (0, 1, 2, 5)  # dias que faltam: o aviso sai ao entrar em cada faixa


def _faixa_alerta_prazo(dias_faltando: int, faixas=ALERTAS_PRAZO_FAIXAS) -> str:
    """'atrasado' se já venceu; senão a menor faixa configurada que cobre o que falta (ou "" se falta mais
    que a maior faixa: ainda não é hora de avisar). `faixas` vem em ordem crescente."""
    if dias_faltando < 0:
        return "atrasado"
    return str(next((f for f in faixas if dias_faltando <= f), ""))


def _faixa_ainda_vale(faixa: str, data_alvo, criado_em: str | None, vigente_desde, brasilia) -> bool:
    """Sem aviso retroativo: uma faixa configurada depois só avisa atividades que ainda não a tinham ultrapassado
    quando a configuração mudou. A faixa F foi "entrada" em `data_alvo - F dias`; atividades criadas depois da
    mudança sempre recebem a faixa em que nascem. Sem mudança registrada (`vigente_desde` None), vale tudo."""
    if vigente_desde is None or faixa == "atrasado":
        return True
    desde = vigente_desde.astimezone(brasilia).date()
    entrada = data_alvo - timedelta(days=int(faixa))
    try:
        criada = datetime.fromisoformat(criado_em).astimezone(brasilia).date()
    except (TypeError, ValueError):
        criada = entrada  # sem data de criação: só a entrada na faixa conta
    return max(entrada, criada) >= desde


def _enviar_email_simples(cfg: "ConfiguracaoSMTP", destino: str, assunto: str, corpo: str, html: str | None = None) -> str:
    mensagem = EmailMessage()
    mensagem["Subject"], mensagem["From"], mensagem["To"] = assunto, cfg.remetente, destino
    mensagem.set_content(corpo)
    if html:
        mensagem.add_alternative(html, subtype="html")
    return _entregar_email(cfg, mensagem) or ""


async def _alertar_prazos(gestao: "RegistroClientesCasos", agora=lambda: datetime.now(timezone.utc), enviar=None) -> bool:
    """Avisa quem é responsável por prazos e audiências quando faltam os dias configurados (padrão: prazos 5, 2, 1
    e 0; audiências 15, 5, 1 e 0), e por prazos que venceram há até 3 dias. Cada pessoa recebe cada faixa uma vez, no sino e, havendo
    SMTP e e-mail cadastrado, também por e-mail. O aviso some quando a atividade é concluída.
    O destinatário é o responsável da atividade; sem ele, o do processo; sem ele, os administradores.

    Escalonamento (só prazos): se faltando 1 dia, no dia ou já vencido ninguém confirmou ciência até a
    execução seguinte ao primeiro aviso daquela faixa, os administradores que ainda não foram avisados
    recebem um aviso de "prazo sem confirmação de ciência", uma vez por prazo."""
    brasilia = timezone(timedelta(hours=-3))
    hoje = agora().astimezone(brasilia).date()  # data de Brasília
    # Faixas por tipo (Administração › Automações); em ordem crescente para achar "a menor que cobre o que falta".
    config = automacoes.Repositorio(gestao.caminho)
    parametros = config.estado("alertas_prazo")["parametros"]
    faixas = {"prazo": sorted(parametros["faixas_prazo"]), "audiencia": sorted(parametros["faixas_audiencia"])}
    vigencias = {"prazo": config.vigencia("alertas_prazo", "faixas_prazo"),
                 "audiencia": config.vigencia("alertas_prazo", "faixas_audiencia")}
    itens = gestao.atividades_para_alerta(hoje.isoformat(), (hoje + timedelta(days=max(max(f) for f in faixas.values()))).isoformat(),
                                          (hoje - timedelta(days=3)).isoformat())
    if not itens:
        return True
    registro = RegistroUsuarios(gestao.caminho)
    usuarios = registro.carregar()
    ativos = {nome for nome, dados in usuarios.items() if not dados.get("revogado") and dados.get("status", "ativo") == "ativo"}
    administradores = sorted(n for n in ativos if usuarios[n].get("nivel_acesso") == "administrador")
    repo = notificacoes.Repositorio(gestao.caminho, agora=agora)
    cfg = _smtp_do_ambiente()
    base = (os.environ.get("CNJ_MCP_URL_PUBLICA") or "").rstrip("/")
    falhou = False

    async def mandar_email(usuario, assunto, corpo, html=None):
        nonlocal falhou
        email = usuarios[usuario].get("email")
        if not (cfg and email):
            return
        try:
            await asyncio.to_thread((enviar or _enviar_email_simples), cfg, email, assunto, corpo, html=html)
        except Exception:
            falhou = True
            log.exception("Alerta de prazo: falha ao enviar e-mail para %s", usuario)

    for a in itens:
        destinatarios = [u for u in (a["responsavel"], a["caso_responsavel"]) if u in ativos][:1] or administradores
        tipo_faixa = "audiencia" if a["tipo"] == "audiencia" else "prazo"
        data_alvo = datetime.fromisoformat(a["data"][:10]).date()
        faixa = _faixa_alerta_prazo((data_alvo - hoje).days, faixas[tipo_faixa])
        if not faixa or not _faixa_ainda_vale(faixa, data_alvo, a.get("criado_em"), vigencias[tipo_faixa], brasilia):
            continue
        tipo = "Audiência" if a["tipo"] == "audiencia" else "Prazo"
        quando = {"atrasado": "VENCEU", "0": "vence HOJE", "1": "vence amanhã"}.get(faixa, f"vence em até {faixa} dias")
        tom = "urgente" if faixa in ("atrasado", "0") else "atencao" if faixa in ("1", "2") else ""
        detalhe = (f"Data: {a['data'][:10]}{' às ' + a['hora'][:5] if a.get('hora') else ''}\n"
                   f"Processo: {a['caso_titulo'] or '(sem título)'}\n")
        link = f"{base}/radix/#/casos?id={a['caso_id']}&aba=atividades&atividadeId={a['id']}" if base else ""
        novos = repo.registrar_alerta_prazo(a["caso_id"], a["id"], faixa, destinatarios)
        for usuario in novos:
            corpo = (f"{tipo} {quando}: {a['titulo']}\n{detalhe}"
                     + (f"\nAbrir o {tipo.lower()}"
                        f"{' e confirmar a ciência' if a['tipo'] == 'prazo' else ''}: {link}\n" if link else "")
                     + (f"Abrir a agenda: {base}/radix/#/agenda\n" if base else ""))
            html = emails_html.montar(
                f"{tipo} {quando}", [a["titulo"]],
                linhas=[("Data", emails_html.data_br(a["data"]) + (f" às {a['hora'][:5]}" if a.get("hora") else ""), tom),
                        ("Processo", a["caso_titulo"] or "(sem título)")],
                botao=(f"Abrir o {tipo.lower()}" + (" e confirmar a ciência" if a["tipo"] == "prazo" else ""), link),
                notas=[f"Ver a agenda: {base}/radix/#/agenda"] if base else [],
                preheader=f"{tipo} {quando}: {a['titulo']}",
                rodape="AstraJus · Alerta de prazos e audiências.")
            await mandar_email(usuario, f"{tipo} {quando}: {a['titulo']}", corpo, html)
        # Escalonamento: o primeiro aviso da faixa já saiu numa execução anterior e ninguém confirmou ciência.
        if a["tipo"] == "prazo" and (data_alvo - hoje).days <= 1 and not a.get("ciencia_em") and not novos:
            reserva = [u for u in administradores if u not in destinatarios]
            for usuario in repo.registrar_escalonamento(a["caso_id"], a["id"], reserva):
                corpo = (f"Prazo sem confirmação de ciência: {a['titulo']} ({quando})\n{detalhe}"
                         f"Responsável: {a['responsavel'] or a['caso_responsavel'] or 'não definido'}\n"
                         "Ninguém confirmou ciência deste prazo desde o primeiro aviso.\n"
                         + (f"\nAbrir o prazo: {link}\n" if link else ""))
                html = emails_html.montar(
                    "Prazo sem confirmação de ciência", [a["titulo"], "Ninguém confirmou ciência deste prazo desde o primeiro aviso."],
                    linhas=[("Situação", quando, tom),
                            ("Data", emails_html.data_br(a["data"]) + (f" às {a['hora'][:5]}" if a.get("hora") else "")),
                            ("Processo", a["caso_titulo"] or "(sem título)"),
                            ("Responsável", a["responsavel"] or a["caso_responsavel"] or "não definido")],
                    botao=("Abrir o prazo", link),
                    preheader=f"Prazo sem confirmação de ciência: {a['titulo']}",
                    rodape="AstraJus · Escalonamento para administradores.")
                await mandar_email(usuario, f"Prazo sem confirmação de ciência: {a['titulo']}", corpo, html)
    return not falhou


def _movimentos_novos(antigos: list[dict] | None, novos: list[dict] | None) -> list[dict]:
    """Movimentos presentes em `novos` que ainda não constavam em `antigos`, identificados por
    (codigo, dataHora) - usado pelo job periódico para saber se vale a pena avisar/registrar."""
    vistos = {(m.get("codigo"), m.get("dataHora")) for m in antigos or []}
    return [m for m in novos or [] if (m.get("codigo"), m.get("dataHora")) not in vistos]


def _tribunal_do_numero(numero: str) -> str | None:
    """Sigla do índice DataJud deduzida do J.TR do número (regra única em cnj.py); None se não houver."""
    return cnj.tribunal_do_numero(numero)


async def _atualizar_movimentos_processos(gestao: "RegistroClientesCasos", agora=lambda: datetime.now(timezone.utc)) -> None:
    """Preenche snapshots completos dos CNJs cadastrados ou monitorados e atualiza
    as capas vinculadas a um tribunal, preservando os campos manuais. Não manda e-mail: o caso não tem um "dono" único no modelo atual (é a conta
    institucional do escritório inteiro, ver google_integracao.py), só o Monitoramento tem
    usuário - o movimento novo aparece na capa do processo e na linha do tempo do caso.

    O DataJud às vezes responde HTTP 200 com resultado PARCIAL (cluster saturado): isso é falha
    temporária, não "processo sem movimentos". Por isso o job trabalha em rodadas: um processo que
    falhar por instabilidade (resposta parcial, 429/502/503/504, timeout ou erro de rede) volta para
    a próxima rodada, com DATAJUD_RODADA_INTERVALO_S de espera, até obter resposta válida. Sucesso,
    "não encontrado" legítimo e erro permanente (número inválido, 401/403, 404 de tribunal) saem da
    fila. DATAJUD_RODADAS_MAX > 0 limita as rodadas (0 = sem limite)."""
    falhou = False

    def _temporario(resultado) -> bool:
        """Erro estruturado que veio de instabilidade do DataJud (não de dado inválido)."""
        return isinstance(resultado, dict) and bool(resultado.get("erro")) and bool(resultado.get("temporario"))

    async def _processar_datajud(itens: list[tuple[str, str | None]]) -> tuple[list[tuple[str, str | None]], bool]:
        """Primeiro laço: preenche os snapshots. Devolve (pendentes, tentou_algum)."""
        pendentes: list[tuple[str, str | None]] = []
        tentou_algum = False
        nonlocal falhou
        for numero, tribunal in itens:
            try:
                tribunal = tribunal or _tribunal_do_numero(numero)
                if not tribunal:
                    continue
                sigla = tribunal.lower()
                if not _circuito_datajud(sigla).pode_tentar():
                    log.warning("DataJud: circuito de '%s' aberto — adiando processo %s", sigla, numero)
                    pendentes.append((numero, tribunal))
                    continue
                tentou_algum = True
                resultado = await consultar_processo_datajud(sigla, numero)
                if resultado.get("encontrado"):
                    if resultado.get("parcial"):
                        pendentes.append((numero, tribunal))
                        log.warning("DataJud: resposta parcial para %s (%s); mantendo na fila para resposta completa",
                                    numero, tribunal)
                    else:
                        gestao.salvar_datajud(numero, tribunal, [p["datajud"] for p in resultado["processos"]])
                elif _temporario(resultado):
                    pendentes.append((numero, tribunal))
                    log.warning("DataJud: processo %s (%s) pendente para a próxima rodada: %s",
                                numero, tribunal, resultado.get("mensagem"))
                elif resultado.get("erro"):
                    falhou = True
                    log.warning("DataJud: falha ao preencher processo %s (%s): %s",
                                numero, tribunal, resultado.get("mensagem"))
            except (httpx.HTTPError, asyncio.TimeoutError):
                pendentes.append((numero, tribunal))
                log.warning("DataJud: falha de rede ao preencher processo %s (%s); nova rodada", numero, tribunal)
            except Exception:
                falhou = True
                log.exception("DataJud: falha ao preencher processo %s", numero)
        return pendentes, tentou_algum

    async def _processar_capas(vinculos: list[dict]) -> tuple[list[dict], bool]:
        """Segundo laço: atualiza as capas vinculadas. Devolve (pendentes, tentou_algum)."""
        pendentes: list[dict] = []
        tentou_algum = False
        nonlocal falhou
        for vinculo in vinculos:
            caso_id, numero, tribunal = vinculo["caso_id"], vinculo["numero_processo"], vinculo["tribunal"]
            sigla = tribunal.lower()
            if not _circuito_datajud(sigla).pode_tentar():
                log.warning("Atualização de movimentos: circuito de '%s' aberto — adiando %s", sigla, numero)
                pendentes.append(vinculo)
                continue
            tentou_algum = True
            try:
                capa_atual = gestao.obter_capa_processo(caso_id, numero) or {}
                if capa_atual.get("movimentos"):
                    # Já há histórico: pergunta só pelos movimentos mais novos que o último guardado e
                    # pula a atualização completa (DataJud + DJEN) quando nada mudou. Em falha temporária
                    # do DataJud ("temporario"), não chama _montar_capa_via_tribunal na mesma rodada
                    # (evita dobrar o número de chamadas contra o cluster saturado).
                    status_mov = await _datajud_tem_movimento_novo(sigla, numero, capa_atual["movimentos"])
                    if status_mov is False:
                        continue
                    if status_mov == "temporario":
                        pendentes.append(vinculo)
                        log.warning("Atualização de movimentos: verificação de %s (%s) falhou temporariamente; nova rodada",
                                    numero, tribunal)
                        continue
                campos, erro = await _montar_capa_via_tribunal(numero, sigla)
                if erro:
                    if _temporario(erro):
                        pendentes.append(vinculo)
                        log.warning("Atualização de movimentos: processo %s (%s) pendente para a próxima rodada: %s",
                                    numero, tribunal, erro.get("mensagem"))
                    else:
                        falhou = True
                        log.warning("Atualização de movimentos: processo %s (%s): %s",
                                    numero, tribunal, erro.get("mensagem"))
                    continue
                novos = _movimentos_novos(capa_atual.get("movimentos"), campos.get("movimentos"))
                gestao.salvar_capa_processo(caso_id, numero, agora=agora, **campos)
                if campos.get("datajud"):
                    gestao.salvar_datajud(numero, tribunal, campos["datajud"])
                if novos:
                    gestao.registrar_evento_no_caso(
                        caso_id, numero, "movimento_processual",
                        {"quantidade": len(novos), "ultimo": novos[-1]}, agora,
                    )
                    # Só avisa quando já havia um histórico: na primeira carga tudo seria "novo".
                    if capa_atual.get("movimentos"):
                        ultimo = novos[-1]
                        notificacoes.Repositorio(gestao.caminho, agora=agora).registrar_movimento_processual(
                            caso_id, f"{numero}:{ultimo.get('codigo')}:{ultimo.get('dataHora')}")
            except (httpx.HTTPError, asyncio.TimeoutError):
                pendentes.append(vinculo)
                log.warning("Atualização de movimentos: falha de rede no processo %s (%s); nova rodada",
                            numero, tribunal)
            except Exception:
                falhou = True
                log.exception("Atualização de movimentos: falha ao processar processo %s", numero)
        return pendentes, tentou_algum

    def _todos_em_cooldown(itens_dj: list[tuple[str, str | None]], itens_cp: list[dict]) -> bool:
        tribunais: set[str] = set()
        for num, trib in itens_dj:
            s = (trib or _tribunal_do_numero(num) or "").lower()
            if s:
                tribunais.add(s)
        for v in itens_cp:
            if v.get("tribunal"):
                tribunais.add(v["tribunal"].lower())
        return bool(tribunais) and all(_circuito_datajud(s).esta_em_cooldown() for s in tribunais)

    # Inclui cadastros antigos sem capa e processos apenas monitorados.
    pendentes_datajud = list(gestao.processos_datajud_pendentes())
    pendentes_capas = list(gestao.capas_vinculadas())
    rodada = 0
    token_fundo = _DATAJUD_CONTEXTO_FUNDO.set(True)
    try:
        while pendentes_datajud or pendentes_capas:
            if _todos_em_cooldown(pendentes_datajud, pendentes_capas):
                log.warning("Atualização de movimentos: todos os tribunais pendentes estão com circuito aberto — encerrando")
                break
            rodada += 1
            if rodada > 1:
                espera_rodada = min(
                    DATAJUD_RODADA_BACKOFF_MAX_S,
                    DATAJUD_RODADA_INTERVALO_S * (2 ** (rodada - 2)),
                )
                log.info("Atualização de movimentos: %d pendente(s); rodada %d em %.0fs",
                         len(pendentes_datajud) + len(pendentes_capas), rodada, espera_rodada)
                await asyncio.sleep(espera_rodada)
                if _todos_em_cooldown(pendentes_datajud, pendentes_capas):
                    log.warning("Atualização de movimentos: circuitos seguiram abertos após a espera — encerrando")
                    break
            pendentes_datajud, tentou_dj = await _processar_datajud(pendentes_datajud)
            pendentes_capas, tentou_cp = await _processar_capas(pendentes_capas)
            if not tentou_dj and not tentou_cp:
                break
            if DATAJUD_RODADAS_MAX > 0 and rodada >= DATAJUD_RODADAS_MAX:
                break
    finally:
        _DATAJUD_CONTEXTO_FUNDO.reset(token_fundo)
    if pendentes_datajud or pendentes_capas:
        falhou = True
        log.warning("Atualização de movimentos: %d processo(s) seguem pendentes após %d rodada(s)",
                    len(pendentes_datajud) + len(pendentes_capas), rodada)

    return not falhou


class _AutenticacaoBearer:
    """Middleware ASGI.

    - /mcp exige 'Authorization: Bearer <token>' de um usuário ativo e aplica os limites de uso.
    - /cadastro (se houver SMTP configurado) permite pedir o token pelo e-mail.
    - /admin (se houver hash administrativo no SQLite) é a página administrativa.
    - /healthz é liberado para o health check da hospedagem.
    """

    def __init__(self, app, registro: RegistroUsuarios, limitador: LimitadorUso | None = None,
                 admin_token: str | None = None, cadastro: CadastroPublico | None = None,
                 oauth: "ServidorOAuth | None" = None, captcha: "VerificadorRecaptcha | None" = None,
                 captcha_site_key: str | None = None, falhas: LimitadorUso | None = None,
                 gestao: "RegistroClientesCasos | None" = None,
                 registro_google: "RegistroIntegracaoGoogle | None" = None,
                 google_client_id: str | None = None, google_client_secret: str | None = None,
                 publicacoes: "RegistroPublicacoesOAB | None" = None,
                 registro_monitoramentos: "RegistroMonitoramentos | None" = None) -> None:
        self.app = app
        self.registro = registro
        self.limitador = limitador
        if admin_token:
            usuarios_admin.configurar_token_admin(registro, admin_token, somente_se_ausente=True)
        self.cadastro = cadastro
        self.oauth = oauth
        self.captcha = captcha
        self.captcha_site_key = captcha_site_key
        # conta tentativas de autenticação falhas por IP (mcp e admin), para frear força bruta
        self.falhas = falhas
        self.gestao = gestao
        self.registro_google = registro_google
        self.publicacoes = publicacoes
        self.registro_monitoramentos = registro_monitoramentos
        self.google_client_id = google_client_id
        self.google_client_secret = google_client_secret
        # state do fluxo OAuth do Google em andamento: state -> prazo de validade (datetime).
        # Em memória só: perde-se num restart do servidor, o que só obriga a pessoa a clicar
        # "Conectar" de novo - sem risco de segurança.
        self._google_estados_pendentes: dict[str, datetime] = {}
        # Criações de pasta no Drive que passaram do tempo de espera e seguem rodando: guardadas aqui
        # só para não serem coletadas e para registrar erro no log.
        self._tarefas_fundo: set[asyncio.Task] = set()
        self.integracoes = _COFRE_INTEGRACOES
        self._google_fluxos = {}
        self._integracoes_google_candidatos = {}
        self._integracoes_limites = {}

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":  # lifespan e afins passam direto
            await self.app(scope, receive, send)
            return

        caminho = scope.get("path", "")
        if self.integracoes:
            self.google_client_id = self.integracoes.valor('CNJ_GOOGLE_CLIENT_ID') or None
            self.google_client_secret = self.integracoes.valor('CNJ_GOOGLE_CLIENT_SECRET') or None
            self.registro_google = self.integracoes.google()
            self.captcha_site_key = self.integracoes.valor('CNJ_RECAPTCHA_SITE_KEY') or None
            segredo = self.integracoes.valor('CNJ_RECAPTCHA_SECRET')
            self.captcha = VerificadorRecaptcha(segredo, urlsplit(os.environ.get('CNJ_MCP_URL_PUBLICA', '')).hostname) if segredo else None
            if self.cadastro:
                self.cadastro.cfg = _smtp_do_ambiente()
        if caminho.startswith('/admin/integracoes') or caminho == '/integracoes/google/callback':
            await integracoes_http.tratar(self, scope, receive, send)
            return
        if caminho in ('/static/integracoes.js', '/static/integracoes.css') and scope.get('method') == 'GET':
            arquivo = Path(__file__).parent / caminho.lstrip('/')
            await _responder(send, 200, arquivo.read_bytes(), tipo='text/css; charset=utf-8' if caminho.endswith('.css') else 'application/javascript; charset=utf-8', cabecalhos_extra=[(b'cache-control', b'no-store')])
            return
        if caminho == "/healthz":
            await _healthz(send)
            return
        if caminho == "/cadastro":
            if scope.get("method") == "POST":
                # tempo de resposta fixo: não revela se o e-mail foi enviado, recusado ou revogado
                await _com_tempo_minimo(self._cadastro_http, scope, receive, send)
            else:
                await self._cadastro_http(scope, receive, send)
            return
        if caminho == "/static/carbon/styles.min.css" and scope.get("method") == "GET":
            # folha de estilos do Carbon (Apache 2.0), servida pelo próprio servidor
            css = Path(__file__).resolve().parent / "static" / "carbon" / "styles.min.css"
            if css.is_file():
                await _responder(send, 200, css.read_bytes(), tipo="text/css; charset=utf-8")
            else:
                await _responder(send, 404, b"Nao encontrado")
            return
        if caminho == "/static/cadastro.js" and scope.get("method") == "GET":
            # script externo da página de cadastro (a CSP não permite script inline). Sem cache,
            # pelo mesmo motivo do /static/app.js (ver comentário lá).
            js = Path(__file__).resolve().parent / "static" / "cadastro.js"
            if js.is_file():
                await _responder(
                    send, 200, js.read_bytes(), tipo="application/javascript; charset=utf-8",
                    cabecalhos_extra=[(b"cache-control", b"no-store")],
                )
            else:
                await _responder(send, 404, b"Nao encontrado")
            return
        if caminho in ("/static/search-fields.js", "/static/search-fields.css", "/static/carbon/search-components.min.js",
                       "/static/ui-controls.js", "/static/ui-controls.css", "/static/carbon/ui-controls.min.js",
                       "/static/theme.js", "/static/theme.css", "/static/carbon/theme-components.min.js",
                       "/static/notificacoes.js") and scope.get("method") == "GET":
            arquivo = Path(__file__).resolve().parent / caminho.lstrip("/")
            tipo = "text/css; charset=utf-8" if caminho.endswith(".css") else "application/javascript; charset=utf-8"
            if arquivo.is_file():
                await _responder(send, 200, arquivo.read_bytes(), tipo=tipo,
                                 cabecalhos_extra=[(b"cache-control", b"no-store")])
            else:
                await _responder(send, 404, b"Nao encontrado")
            return
        if caminho == "/static/app.js" and scope.get("method") == "GET":
            # script externo do painel web (cliente MCP em JavaScript puro). Sem cache: o arquivo
            # muda a cada deploy e não tem ETag/Last-Modified - sem "no-store" o navegador pode
            # seguir usando uma versão antiga em cache depois do deploy (sem dar erro nenhum, só
            # rodando código velho silenciosamente).
            js = Path(__file__).resolve().parent / "static" / "app.js"
            if js.is_file():
                await _responder(
                    send, 200, js.read_bytes(), tipo="application/javascript; charset=utf-8",
                    cabecalhos_extra=[(b"cache-control", b"no-store")],
                )
            else:
                await _responder(send, 404, b"Nao encontrado")
            return
        if caminho in (
            "/static/carbon/flatpickr.min.js",
            "/static/carbon/flatpickr-l10n-pt.js",
            "/static/carbon/flatpickr-rangePlugin.js",
            "/static/carbon/oab-components.min.js",
        ) and scope.get("method") == "GET":
            # Bibliotecas de interface vendorizadas, sem dados sensíveis.
            js = Path(__file__).resolve().parent / caminho.lstrip("/")
            if js.is_file():
                await _responder(send, 200, js.read_bytes(), tipo="application/javascript; charset=utf-8")
            else:
                await _responder(send, 404, b"Nao encontrado")
            return
        if caminho.startswith("/static/icons/") and scope.get("method") == "GET":
            # ícones das integrações (marcas oficiais), sem dados sensíveis
            nome = caminho[len("/static/icons/"):]
            if "/" in nome or ".." in nome:
                await _responder(send, 404, b"Nao encontrado")
                return
            arquivo = Path(__file__).resolve().parent / "static" / "icons" / nome
            tipos = {".svg": "image/svg+xml", ".png": "image/png"}
            tipo = tipos.get(arquivo.suffix.lower())
            if tipo and arquivo.is_file():
                await _responder(send, 200, arquivo.read_bytes(), tipo=tipo)
            else:
                await _responder(send, 404, b"Nao encontrado")
            return
        if caminho == "/app" and scope.get("method") == "GET":
            # painel público: a pessoa cola o próprio token no navegador, o servidor não autentica a
            # página. Sem cache, pelo mesmo motivo do /static/app.js (muda a cada deploy).
            pagina = Path(__file__).resolve().parent / "static" / "app.html"
            if pagina.is_file():
                await _responder(
                    send, 200, pagina.read_bytes(), tipo="text/html; charset=utf-8",
                    cabecalhos_extra=[(b"cache-control", b"no-store")],
                )
            else:
                await _responder(send, 404, b"Nao encontrado")
            return
        if caminho == "/novo" and scope.get("method") == "GET":
            # nova interface (React + Carbon), em rota separada da /app original até a migração
            # ser validada em produção. Página pública, igual à /app: o token é colado no navegador.
            pagina = Path(__file__).resolve().parent / "frontend-dist" / "index.html"
            if pagina.is_file():
                await _responder(
                    send, 200, pagina.read_bytes(), tipo="text/html; charset=utf-8",
                    cabecalhos_extra=[(b"cache-control", b"no-store")],
                )
            else:
                await _responder(send, 404, b"Nao encontrado")
            return
        if caminho.startswith("/novo/assets/") and scope.get("method") == "GET":
            # JS/CSS do build do React (nomes com hash de conteúdo: cache longo é seguro)
            nome = caminho[len("/novo/assets/"):]
            if "/" in nome or ".." in nome:
                await _responder(send, 404, b"Nao encontrado")
                return
            arquivo = Path(__file__).resolve().parent / "frontend-dist" / "assets" / nome
            tipos = {".js": "application/javascript; charset=utf-8", ".css": "text/css; charset=utf-8"}
            tipo = tipos.get(arquivo.suffix.lower())
            if tipo and arquivo.is_file():
                await _responder(
                    send, 200, arquivo.read_bytes(), tipo=tipo,
                    cabecalhos_extra=[(b"cache-control", b"public, max-age=31536000, immutable")],
                )
            else:
                await _responder(send, 404, b"Nao encontrado")
            return
        if caminho == "/guia" and scope.get("method") == "GET":
            # guia público para usuários finais: não tem dados sensíveis, por isso não exige token
            guia = Path(__file__).resolve().parent / "guia-do-usuario.html"
            if guia.is_file():
                await _responder(send, 200, guia.read_bytes(), tipo="text/html; charset=utf-8")
            else:
                await _responder(send, 404, b"Guia nao encontrado")
            return
        if caminho.startswith("/cep/") and scope.get("method") == "GET":
            # proxy do ViaCEP (sem token: é só geocodificação pública, igual ao /guia) - ver
            # _cep_http para o porquê de não deixar o navegador chamar o ViaCEP direto.
            await _cep_http(send, caminho[len("/cep/"):])
            return
        if caminho.startswith("/certidoes/"):
            # acesso por link assinado e temporário (sem token de usuário)
            await _servir_certidao(scope, send)
            return
        if caminho.startswith('/admin/usuarios/') or caminho.startswith('/admin/banco/') or caminho.startswith('/admin/automacoes/') or caminho.startswith('/admin/nomes/') or caminho.startswith('/admin/escritorio/'):
            import usuarios_admin
            await usuarios_admin.tratar(self, scope, receive, send, sys.modules[__name__])
            return
        if caminho.startswith("/admin"):
            await self._admin(scope, receive, send)
            return
        if self.oauth and (caminho.startswith("/oauth/") or caminho.startswith("/.well-known/")):
            await self.oauth.tratar(scope, receive, send)
            return
        if caminho == "/zapsign/webhook":
            # Chamado pela ZapSign, sem token de usuário: autenticado pelo cabeçalho X-Webhook-Token.
            await self._zapsign_webhook(scope, receive, send)
            return
        if caminho == "/asaas/webhook":
            # Chamado pelo Asaas, sem token de usuário: autenticado pelo cabeçalho próprio.
            await self._asaas_webhook(scope, receive, send)
            return

        ip = _ip_cliente(scope)
        chave_falhas = f"mcp:{ip}"
        if self.falhas is not None:
            bloqueado, espera, motivo = self.falhas.ocupado(chave_falhas)
            if bloqueado:
                log.warning("Autenticação bloqueada para o IP %s: %s", ip, motivo)
                await _responder(send, 429, f"Muitas tentativas sem sucesso. Tente em {espera}s.".encode("utf-8"),
                                 cabecalhos_extra=[(b"retry-after", str(espera).encode())])
                return

        cabecalhos = dict(scope.get("headers") or [])
        autorizacao = cabecalhos.get(b"authorization", b"").decode("latin-1")
        token = autorizacao[len("Bearer "):] if autorizacao.startswith("Bearer ") else ""
        usuario = None
        if token:
            usuario = self.registro.identificar(token)
            if usuario is None and self.oauth is not None:
                usuario = self.oauth.identificar(token)
        if usuario is None:
            if self.falhas is not None:
                self.falhas.verificar(chave_falhas)
            log.warning("Requisição negada: token ausente, inválido ou revogado (%s %s)", scope.get("method"), caminho)
            desafio = b"Bearer"
            if self.oauth is not None:
                # o Claude usa este cabeçalho para descobrir onde autorizar (RFC 9728)
                desafio = f'Bearer resource_metadata="{_base_publica(scope)}/.well-known/oauth-protected-resource"'.encode()
            await _responder(send, 401, b"Token ausente, invalido ou revogado",
                             cabecalhos_extra=[(b"www-authenticate", desafio)])
            return

        scope["usuario"] = usuario
        import usuarios_admin
        usuarios_admin.registrar_acesso(self.registro, usuario)
        perfil = self.registro.carregar().get(usuario, {})
        scope["nivel_acesso"] = perfil.get("nivel_acesso") or "operador"
        recusa = usuarios_admin.liberar_rota(perfil, caminho, scope.get('method') or 'GET')
        if recusa:
            await _json(send, 403, _erro(recusa))
            return
        if perfil.get('nivel_acesso') == 'consulta' and scope.get('method') not in ('GET', 'HEAD', 'OPTIONS') \
                and caminho != '/responsaveis/me':  # o próprio perfil é pessoal, como favoritos
            # Favoritos e histórico são pessoais: quem só consulta também pode guardá-los.
            if (caminho != '/mcp' or scope.get('method') != 'POST') and not caminho.startswith('/preferencias/'):
                await _json(send, 403, _erro('Seu nível de acesso permite somente consulta.'))
                return
            corpo_consulta = await _ler_corpo(receive)
            if corpo_consulta is None:
                await _json(send, 413, _erro("O conteúdo enviado passou do limite de 64 KB. Encurte o texto e tente de novo."))
                return
            try:
                permitido = corpo_consulta is not None and usuarios_admin.mcp_consulta_permitido(json.loads(corpo_consulta))
            except (ValueError, UnicodeDecodeError):
                permitido = False
            if not permitido:
                await _json(send, 403, _erro('Seu nível de acesso permite somente consulta.'))
                return
            receive_original = receive
            entregue = False
            async def receber_consulta():
                nonlocal entregue
                if not entregue:
                    entregue = True
                    return {'type': 'http.request', 'body': corpo_consulta, 'more_body': False}
                return await receive_original()
            receive = receber_consulta

        if caminho.startswith('/integracoes/calendar') and self.integracoes:
            if caminho == '/integracoes/calendar/status' and scope.get('method') == 'GET':
                await _json(send, 200, {'conectado': bool(self.integracoes.google('calendar', usuario).obter_conexao())})
            elif caminho == '/integracoes/calendar/conectar' and scope.get('method') == 'POST':
                try:
                    await integracoes_http.iniciar_google(self, scope, send, sys.modules[__name__], 'calendar', usuario)
                except ValueError:
                    await _json(send, 400, _erro('O administrador precisa configurar o OAuth Google.'))
            elif caminho == '/integracoes/calendar/desconectar' and scope.get('method') == 'POST':
                self.integracoes.google('calendar', usuario).desconectar()
                await _json(send, 200, {'desconectado': True})
            else:
                await _json(send, 405, _erro('Método não permitido.'))
            return

        if caminho == "/notificacoes" or caminho.startswith("/notificacoes/"):
            await self._notificacoes(scope, receive, send, caminho)
            return

        if self.limitador and scope.get("method") == "POST" and caminho == "/mcp":
            permitido, espera, motivo = self.limitador.verificar(usuario)
            if not permitido:
                log.warning("Requisição de '%s' limitada: %s", _rotulo_usuario(usuario), motivo)
                await _responder(
                    send, 429, f"Limite de uso atingido: {motivo}. Tente em {espera}s.".encode("utf-8"),
                    cabecalhos_extra=[(b"retry-after", str(espera).encode())],
                )
                return

        # Rotas dos módulos plugáveis (manifestos em modulos/) e o gerenciador Configurações › Módulos.
        if await registro_modulos.despachar_http(scope, send, caminho, receive):
            return
        if (caminho == "/modulos" or caminho.startswith("/modulos/")) \
                and await registro_modulos.gerenciador_http(scope, receive, send, caminho, usuario):
            return

        if caminho == "/integracoes/status" and scope.get("method") == "GET":
            await _json(send, 200, {"google": self._google_configurado(), "asaas": _asaas_config() is not None,
                                   'zapsign': bool(self.integracoes and self.integracoes.ativo('zapsign', self.integracoes.ambiente_zapsign()))})
            return

        if caminho == "/responsaveis/me" and scope.get("method") in ("GET", "PATCH"):
            if scope.get("method") == "PATCH":
                raw = await _ler_corpo(receive, 200_000)  # a foto reduzida cabe em ~150 KB
                if raw is None:
                    await _json(send, 413, {"mensagem": "Foto grande demais. Escolha uma imagem menor."})
                    return
                try:
                    perfil = usuarios_admin.atualizar_perfil(self.registro, usuario, json.loads(raw))
                except LookupError as e:
                    await _json(send, 404, {"mensagem": str(e)})
                    return
                except (ValueError, UnicodeDecodeError) as e:
                    await _json(send, 400, {"mensagem": str(e) if not isinstance(e, json.JSONDecodeError) else "JSON inválido."})
                    return
            await _responder(send, 200, json.dumps({"usuario": {
                "login": usuario,
                "nome_completo": perfil.get("nome_completo") or usuario,
                "email": perfil.get("email") or "",
                "foto": perfil.get("foto") or "",
                "avisos_publicacao": automacoes.preferencia_avisos_publicacao(perfil),
                "nivel_acesso": perfil.get("nivel_acesso") or "operador",
                "permissoes": usuarios_admin.permissoes_efetivas(perfil),
                "cor_escritorio": escritorio.cor_principal(self.registro.caminho),
            }}, ensure_ascii=False).encode("utf-8"), tipo="application/json; charset=utf-8",
                cabecalhos_extra=[(b"cache-control", b"no-store")])
            return

        if caminho.startswith("/debug/djen/") and scope.get("method") == "GET":
            if scope.get("nivel_acesso") != "administrador":
                await _json(send, 403, _erro("Rota de depuração restrita a administradores."))
                return
            await _djen_debug_http(send, caminho[len("/debug/djen/"):], (scope.get("query_string") or b"").decode("latin-1"))
            return

        if (caminho == "/rascunhos" or caminho.startswith("/rascunhos/")) and self.gestao is not None:
            await self._rascunhos(scope, send, caminho)
            return
        if caminho == "/responsaveis/sugestao" and scope.get("method") == "GET" and self.gestao is not None:
            await self._sugestao_responsavel(scope, send)
            return
        if caminho == "/responsaveis" and scope.get("method") == "GET":
            perfis = self.registro.carregar()
            # "nomes" deixa a interface exibir o nome da pessoa em vez do login (e-mail).
            nomes = {l: p["nome_completo"] for l, p in perfis.items() if p.get("nome_completo")}
            await _json(send, 200, {"responsaveis": self.registro.ativos(), "nomes": nomes})
            return
        if caminho.startswith("/clientes/consulta-cnpj/") and scope.get("method") == "GET":
            await _consulta_cnpj_http(send, caminho[len("/clientes/consulta-cnpj/"):])
            return
        if caminho == "/clientes/acoes-em-massa" and self.gestao is not None:
            await self._clientes_em_massa(scope, receive, send)
            return
        if caminho == "/clientes/funil-catalogo" and self.gestao is not None:
            await self._funil_catalogo(scope, receive, send)
            return
        if caminho == "/clientes" and self.gestao is not None:
            await self._clientes(scope, receive, send)
            return
        if caminho.startswith("/clientes/") and self.gestao is not None:
            await self._cliente_detalhe(scope, receive, send, caminho[len("/clientes/"):])
            return
        if caminho == "/casos" and self.gestao is not None:
            await self._casos(scope, receive, send)
            return
        if caminho.endswith("/pasta-drive") and scope.get("method") == "POST" and self.gestao is not None \
                and caminho.startswith(("/casos/", "/clientes/")):
            alvo, _, resto = caminho[1:].partition("/")
            await self._pasta_drive_sob_demanda(send, alvo, resto[:-len("/pasta-drive")])
            return
        if (caminho == "/documentos" or caminho.startswith("/documentos/")) and self.gestao is not None:
            await self._documentos(scope, receive, send, caminho[len("/documentos"):].strip("/"))
            return
        if (caminho == "/horas" or caminho.startswith("/horas/")) and self.gestao is not None:
            await self._horas(scope, receive, send, caminho[len("/horas"):].strip("/"))
            return
        if (caminho == "/contratos-honorarios" or caminho.startswith("/contratos-honorarios/")) and self.gestao is not None:
            await self._contratos_honorarios(scope, receive, send, caminho[len("/contratos-honorarios"):].strip("/"))
            return
        if (caminho == "/tipos-prazo" or caminho.startswith("/tipos-prazo/")) and self.gestao is not None:
            await self._tipos_prazo(scope, receive, send, caminho[len("/tipos-prazo"):].strip("/"))
            return
        if (caminho == "/regras-prazo" or caminho.startswith("/regras-prazo/")) and self.gestao is not None:
            await self._regras_prazo(scope, receive, send, caminho[len("/regras-prazo"):].strip("/"))
            return
        rota_regras_prazo = re.fullmatch(r"/casos/([^/]+)/regras-prazo(?:/(.*))?", caminho)
        if rota_regras_prazo and self.gestao is not None:
            await self._regras_prazo_do_caso(scope, receive, send, rota_regras_prazo[1], (rota_regras_prazo[2] or "").strip("/"))
            return
        if caminho.startswith("/casos/") and caminho.endswith("/aviso-processo-parado") and self.gestao is not None:
            await self._aviso_processo_parado(scope, receive, send, caminho[len("/casos/"):-len("/aviso-processo-parado")].rstrip("/"), usuario)
            return
        if caminho.startswith("/casos/") and caminho.endswith("/polos") and self.gestao is not None:
            await self._caso_polos(scope, receive, send, caminho[len("/casos/"):-len("/polos")].rstrip("/"))
            return
        if caminho.startswith("/casos/") and caminho.endswith("/evento-calendar") and self.gestao is not None:
            caso_id = caminho[len("/casos/"):-len("/evento-calendar")].rstrip("/")
            await self._evento_calendar_do_caso(scope, receive, send, caso_id)
            return
        if caminho.startswith("/casos/") and "/atividades" in caminho and self.gestao is not None:
            rota_meet = re.fullmatch(r"/casos/([^/]+)/atividades/([0-9]+)/meet", caminho)
            if rota_meet:
                await self._meet_da_atividade(scope, send, rota_meet[1], int(rota_meet[2]))
                return
            rota_aviso = re.fullmatch(r"/casos/([^/]+)/atividades/([0-9]+)/aviso", caminho)
            if rota_aviso:
                await self._aviso_cliente_atividade(scope, receive, send, rota_aviso[1], int(rota_aviso[2]))
                return
            rota_agenda = re.fullmatch(r"/casos/([^/]+)/atividades/([0-9]+)/agenda", caminho)
            if rota_agenda:
                await self._agenda_da_atividade(scope, receive, send, rota_agenda[1], int(rota_agenda[2]))
                return
            rota_ciencia = re.fullmatch(r"/casos/([^/]+)/atividades/([0-9]+)/ciencia", caminho)
            if rota_ciencia:
                await self._ciencia_da_atividade(scope, send, rota_ciencia[1], int(rota_ciencia[2]))
                return
            partes = caminho[len("/casos/"):].split("/atividades")
            caso_id = partes[0].rstrip("/")
            rest = partes[1].strip("/") if len(partes) > 1 else ""
            if "/checklist" in rest:
                aid_parte, _, resto_item = rest.partition("/checklist")
                if not aid_parte.isdigit():
                    await _responder(send, 404, b"Nao encontrado")
                    return
                resto_item = resto_item.strip("/")
                item_id = int(resto_item) if resto_item.isdigit() else None
                await self._checklist_da_atividade(scope, receive, send, caso_id, int(aid_parte), item_id)
                return
            aid = int(rest) if rest.isdigit() else None
            if rest and aid is None:
                await _responder(send, 404, b"Nao encontrado")
                return
            await self._atividades_do_caso(scope, receive, send, caso_id, aid)
            return
        if caminho.startswith("/casos/") and "/publicacoes" in caminho \
                and self.publicacoes is not None and self.gestao is not None:
            partes = caminho[len("/casos/"):].split("/publicacoes")
            caso_id = partes[0].rstrip("/")
            pub_hash = partes[1].strip("/") if len(partes) > 1 else ""
            await self._publicacoes_do_caso(scope, receive, send, caso_id, pub_hash or None)
            return
        if caminho.startswith("/casos/") and "/vinculos" in caminho and self.gestao is not None:
            partes = caminho[len("/casos/"):].split("/vinculos")
            caso_id = partes[0].rstrip("/")
            vinculado_id = partes[1].strip("/") if len(partes) > 1 else ""
            await self._vinculos_do_caso(scope, receive, send, caso_id, vinculado_id or None)
            return
        if caminho.startswith("/casos/") and "/processos/" in caminho and "/capa" in caminho \
                and self.gestao is not None:
            resto = caminho[len("/casos/"):]
            caso_id, _, resto2 = resto.partition("/processos/")
            numero_processo, _, acao = resto2.partition("/capa")
            await self._capa_do_processo(
                scope, receive, send, caso_id.rstrip("/"), numero_processo.rstrip("/"), acao.strip("/") or None,
            )
            return
        if caminho.startswith("/casos/") and self.gestao is not None:
            await self._caso_detalhe(scope, receive, send, caminho[len("/casos/"):])
            return
        if caminho == "/atividades/contraprova" and self.gestao is not None:
            await self._contraprova_prazos(scope, send)
            return
        if caminho == "/atividades/dossie" and self.gestao is not None:
            await self._dossie_prazo(scope, receive, send)
            return
        if caminho == "/dossies/verificar" and self.gestao is not None:
            await self._verificar_dossie(scope, receive, send)
            return
        if caminho == "/atividades" and self.gestao is not None:
            await self._atividades_globais(scope, send)
            return
        if (caminho == "/preferencias" or caminho.startswith("/preferencias/")) and self.gestao is not None:
            await self._preferencias(scope, receive, send, caminho[len("/preferencias/"):] or None)
            return
        if (caminho == "/views" or caminho.startswith("/views/")) and self.gestao is not None:
            await self._views(scope, receive, send, caminho[len("/views/"):] or None)
            return
        if caminho == "/lancamentos" and self.gestao is not None:
            await self._lancamentos(scope, receive, send)
            return
        if caminho == "/lancamentos/resumo" and self.gestao is not None:
            await self._financeiro_resumo(scope, send)
            return
        if caminho.startswith("/lancamentos/") and caminho.endswith("/reembolso") and self.gestao is not None:
            await self._lancamento_reembolso(scope, receive, send, caminho[len("/lancamentos/"):-len("/reembolso")])
            return
        if caminho.startswith("/lancamentos/") and caminho.endswith("/cobranca") and self.gestao is not None:
            lancamento_id = caminho[len("/lancamentos/"):-len("/cobranca")].rstrip("/")
            await self._lancamento_cobranca(scope, receive, send, lancamento_id)
            return
        if caminho.startswith("/lancamentos/") and self.gestao is not None:
            await self._lancamento_detalhe(scope, receive, send, caminho[len("/lancamentos/"):])
            return
        if caminho == "/pagamentos" and self.gestao is not None:
            await self._pagamentos(scope, receive, send)
            return
        if caminho.startswith("/pagamentos/") and self.gestao is not None:
            await self._pagamento_detalhe(scope, receive, send, caminho[len("/pagamentos/"):])
            return
        if caminho == '/automacoes' and self.gestao is not None:
            if scope.get('method') != 'GET':
                await _responder(send, 405, b'Metodo nao permitido')
                return
            repo = monitoramento_runtime.Repositorio(self.gestao.caminho)
            await _json(send, 200, {'rotinas': {nome: repo.historico(nome) for nome in
                ('monitoramentos', 'captura_oab', 'movimentos')}})
            return
        if caminho == "/pendentes" and self.gestao is not None:
            await _json(send, 200, {"pendentes": self.gestao.listar_pendentes()})
            return
        if caminho.startswith("/pendentes/") and caminho.endswith("/descartar") and self.gestao is not None:
            if scope.get("method") != "POST":
                await _responder(send, 404, b"Nao encontrado")
                return
            numero = caminho[len("/pendentes/"):-len("/descartar")].rstrip("/")
            encontrado = self.gestao.descartar_pendente(numero)
            await _json(send, 200 if encontrado else 404, {"descartado": encontrado})
            return
        if caminho == "/publicacoes-oab" and self.publicacoes is not None:
            await self._publicacoes_oab(scope, send)
            return
        if caminho == "/publicacoes-oab/unificar-duplicadas" and self.publicacoes is not None:
            await self._publicacoes_oab_unificar(scope, receive, send)
            return
        if caminho == "/publicacoes-oab/triagem" and self.publicacoes is not None:
            await self._publicacoes_oab_triagem(scope, receive, send)
            return
        if caminho == "/publicacoes-oab/status" and self.publicacoes is not None:
            await self._publicacoes_oab_status(scope, receive, send)
            return
        if caminho == "/publicacoes-oab/capturar-manual" and self.publicacoes is not None and self.gestao is not None:
            await self._publicacoes_oab_capturar_manual(scope, receive, send)
            return
        if caminho.startswith("/publicacoes-oab/") and caminho.endswith("/criar-caso") \
                and self.publicacoes is not None and self.gestao is not None:
            hash_publicacao = caminho[len("/publicacoes-oab/"):-len("/criar-caso")].rstrip("/")
            await self._publicacao_oab_criar_caso(scope, receive, send, hash_publicacao)
            return

        log.info("Requisição de '%s': %s %s", _rotulo_usuario(usuario), scope.get("method"), caminho)
        await self.app(scope, receive, send)

    # --- Cadastro público ------------------------------------------------------

    async def _cadastro_http(self, scope, receive, send):
        if self.cadastro is None or (self.integracoes and _smtp_do_ambiente() is None):
            await _responder(send, 404, b"Nao encontrado")
            return
        if scope.get("method") == "GET":
            # Primeira tela: termos. A etapa de e-mail só abre com ?etapa=email (após o aceite).
            from urllib.parse import parse_qsl
            query = dict(parse_qsl(scope.get("query_string", b"").decode("latin-1")))
            if query.get("etapa") == "email" and query.get("aceite") == "sim":
                pagina = _pagina_cadastro(site_key=self.captcha_site_key)
            elif query.get("etapa") == "email":
                pagina = _pagina_termos(MENSAGEM_TERMOS_NECESSARIOS, erro=True)
            else:
                pagina = _pagina_termos()
            await _responder(send, 200, pagina.encode("utf-8"), tipo="text/html; charset=utf-8")
            return
        if scope.get("method") == "POST":
            corpo = await _ler_corpo(receive, limite=_TAMANHO_MAX_FORM)
            if corpo is None:
                await _responder(send, 413, b"Formulario grande demais")
                return
            campos = {k: v[0] for k, v in parse_qs(corpo.decode("utf-8", "replace"), keep_blank_values=True).items()}
            aceitou = campos.get("aceite") == "sim"
            if not aceitou:
                # sem aceite, o e-mail nem é lido: volta para a tela de termos
                await _responder(send, 200, _pagina_termos(MENSAGEM_TERMOS_NECESSARIOS, erro=True).encode("utf-8"),
                                 tipo="text/html; charset=utf-8")
                return
            if self.captcha is not None:
                humano = await self.captcha.validar(campos.get("g-recaptcha-response", ""), _ip_cliente(scope))
                if not humano:
                    log.warning("Cadastro recusado: reCAPTCHA inválido ou ausente")
                    await _responder(send, 200,
                                     _pagina_cadastro(MENSAGEM_CAPTCHA_FALHA, erro=True,
                                                      site_key=self.captcha_site_key).encode("utf-8"),
                                     tipo="text/html; charset=utf-8")
                    return
            mensagem = await self.cadastro.solicitar(campos.get("email", ""), _ip_cliente(scope), aceitou)
            erro = mensagem != MENSAGEM_CADASTRO_OK
            await _responder(send, 200, _pagina_cadastro(mensagem, erro=erro,
                                                         site_key=self.captcha_site_key).encode("utf-8"),
                             tipo="text/html; charset=utf-8")
            return
        await _responder(send, 404, b"Nao encontrado")

    # --- Página administrativa -------------------------------------------------

    async def _admin(self, scope, receive, send):
        if not usuarios_admin.token_admin_configurado(self.registro):
            await _responder(send, 404, b"Nao encontrado")
            return

        metodo = scope.get("method")
        caminho = scope.get("path")
        if metodo == "GET" and caminho == "/admin":
            # Sem token, a página só traz o formulário: a lista de usuários não é exibida.
            await _responder(send, 200,
                             _pagina_admin(self.registro, mensagem=None,
                                          google_conectado=self._google_conectado(),
                                          google_configurado=self._google_configurado()).encode("utf-8"),
                             tipo="text/html; charset=utf-8")
            return
        if metodo == "POST" and caminho == "/admin/google/iniciar":
            await self._google_iniciar(scope, receive, send)
            return
        if metodo == "GET" and caminho == "/admin/google/callback":
            await self._google_callback(scope, send)
            return
        if metodo == "POST" and caminho == "/admin/google/desconectar":
            await self._google_desconectar(scope, receive, send)
            return
        if metodo == "POST" and caminho == "/admin/acao":
            ip = _ip_cliente(scope)
            chave_admin = f"admin:{ip}"
            if self.falhas is not None:
                bloqueado, espera, motivo = self.falhas.ocupado(chave_admin)
                if bloqueado:
                    log.warning("Administração bloqueada para o IP %s: %s", ip, motivo)
                    await _responder(send, 429, _pagina_admin(self.registro,
                                                              f"Muitas tentativas. Tente em {espera}s.").encode("utf-8"),
                                     tipo="text/html; charset=utf-8",
                                     cabecalhos_extra=[(b"retry-after", str(espera).encode())])
                    return
            corpo = await _ler_corpo(receive, limite=_TAMANHO_MAX_FORM)
            if corpo is None:
                await _responder(send, 413, b"Formulario grande demais")
                return
            campos = {k: v[0] for k, v in parse_qs(corpo.decode("utf-8", "replace"), keep_blank_values=True).items()}
            if not usuarios_admin.validar_token_admin(self.registro, campos.get("token_admin", "")):
                if self.falhas is not None:
                    self.falhas.verificar(chave_admin)
                log.warning("Ação administrativa negada: token administrativo inválido")
                await _responder(send, 401, _pagina_admin(self.registro, "Token administrativo inválido.", erro=True).encode("utf-8"),
                                 tipo="text/html; charset=utf-8")
                return
            mensagem, token_novo = _executar_acao_admin(self.registro, campos.get("acao", ""), campos.get("nome", ""))
            log.info("Ação administrativa: %s '%s'", campos.get("acao"), _rotulo_usuario(campos.get("nome", "")))
            await _responder(send, 200,
                             _pagina_admin(self.registro, mensagem, token_novo, mostrar_lista=True,
                                          google_conectado=self._google_conectado(),
                                          google_configurado=self._google_configurado()).encode("utf-8"),
                             tipo="text/html; charset=utf-8")
            return

        await _responder(send, 404, b"Nao encontrado")

    # --- Integração Google (Fase 4): conta institucional única, conectada pelo admin ----------

    def _google_conectado(self) -> dict | None:
        if self.registro_google is None:
            return None
        return self.registro_google.obter_conexao()

    def _google_configurado(self) -> bool:
        return bool(self.registro_google and self.google_client_id and self.google_client_secret)

    def _limpar_estados_expirados(self) -> None:
        agora = datetime.now(timezone.utc)
        for state in [s for s, expira in self._google_estados_pendentes.items() if expira < agora]:
            del self._google_estados_pendentes[state]

    async def _google_iniciar(self, scope, receive, send) -> None:
        if not self._google_configurado():
            await _responder(send, 404, b"Integracao Google nao configurada (faltam credenciais no servidor).")
            return
        corpo = await _ler_corpo(receive)
        if corpo is None:
            await _json(send, 413, _erro("O conteúdo enviado passou do limite de 64 KB. Encurte o texto e tente de novo."))
            return
        campos = {k: v[0] for k, v in parse_qs((corpo or b"").decode("utf-8", "replace"), keep_blank_values=True).items()}
        if not usuarios_admin.validar_token_admin(self.registro, campos.get("token_admin", "")):
            await _responder(send, 401, b"Token administrativo invalido.")
            return
        self._limpar_estados_expirados()
        state = secrets.token_urlsafe(24)
        self._google_estados_pendentes[state] = datetime.now(timezone.utc) + timedelta(minutes=10)
        redirect_uri = f"{_base_publica(scope)}/admin/google/callback"
        url = google_integracao.url_autorizacao(self.google_client_id, redirect_uri, state, escopos=['https://www.googleapis.com/auth/drive.file'] if self.integracoes else None)
        await _responder(send, 302, b"", cabecalhos_extra=[(b"location", url.encode("utf-8"))])

    async def _google_callback(self, scope, send) -> None:
        if not self._google_configurado():
            await _responder(send, 404, b"Integracao Google nao configurada.")
            return
        query = dict(_query(scope))
        state = query.get("state", "")
        self._limpar_estados_expirados()
        if state not in self._google_estados_pendentes:
            await _responder(send, 400, b"Link de autorizacao invalido ou expirado. Volte em /admin e clique em Conectar de novo.")
            return
        del self._google_estados_pendentes[state]
        code = query.get("code", "")
        if not code:
            erro = query.get("error", "erro desconhecido")
            await _responder(send, 400, f"Google recusou a autorizacao: {erro}".encode("utf-8"))
            return
        redirect_uri = f"{_base_publica(scope)}/admin/google/callback"
        try:
            async with _cliente(20) as http_cliente:
                dados = await google_integracao.trocar_codigo_por_token(
                    http_cliente, self.google_client_id, self.google_client_secret, redirect_uri, code,
                )
        except google_integracao.ErroGoogle as erro:
            log.warning("Falha ao conectar Google: %s", erro)
            await _responder(send, 400, f"Falha ao conectar: {erro}".encode("utf-8"))
            return
        self.registro_google.salvar_conexao(dados["refresh_token"], lambda: datetime.now(timezone.utc))
        log.info("Integração Google conectada (conta institucional).")
        await _responder(
            send, 200,
            "<!doctype html><meta charset=utf-8><p>Google conectado. Pode fechar esta aba e voltar para /admin.</p>".encode("utf-8"),
            tipo="text/html; charset=utf-8",
        )

    async def _google_desconectar(self, scope, receive, send) -> None:
        corpo = await _ler_corpo(receive)
        if corpo is None:
            await _json(send, 413, _erro("O conteúdo enviado passou do limite de 64 KB. Encurte o texto e tente de novo."))
            return
        campos = {k: v[0] for k, v in parse_qs((corpo or b"").decode("utf-8", "replace"), keep_blank_values=True).items()}
        if not usuarios_admin.validar_token_admin(self.registro, campos.get("token_admin", "")):
            await _responder(send, 401, b"Token administrativo invalido.")
            return
        if self.registro_google is not None:
            self.registro_google.desconectar()
            log.info("Integração Google desconectada.")
        await _responder(send, 302, b"", cabecalhos_extra=[(b"location", b"/admin")])

    # --- Clientes e casos (Fase 1 da gestão de escritório) ---------------------
    #
    # Suporte de interface do painel (/app): CRUD mínimo, sem tool MCP equivalente, porque não
    # faz sentido um agente de IA cadastrar cliente/caso por conta própria. Mesmo token Bearer
    # do resto do app; "todos veem tudo" (sem filtro por usuário), conforme decidido para a
    # Fase 1 da gestão de escritório.

    async def _clientes_em_massa(self, scope, receive, send):
        if scope.get("method") != "POST":
            await _responder(send, 405, b"Metodo nao permitido")
            return
        corpo = await _ler_corpo(receive)
        if corpo is None:
            await _json(send, 413, _erro("O conteúdo enviado passou do limite de 64 KB. Encurte o texto e tente de novo."))
            return
        try:
            dados = json.loads(corpo.decode("utf-8") or "{}")
            resultado = self.gestao.clientes_em_massa(dados)
        except ConflitoClientesLote as erro:
            await _json(send, 409, _erro(str(erro)))
            return
        except (ValueError, UnicodeDecodeError) as erro:
            await _json(send, 400, _erro(str(erro)))
            return
        await _json(send, 200, resultado)

    async def _funil_catalogo(self, scope, receive, send):
        """GET /clientes/funil-catalogo: estágios e origens. PUT: substitui as listas (edição pelo usuário)."""
        metodo = scope.get("method")
        if metodo == "GET":
            await _json(send, 200, self.gestao.funil_catalogo())
            return
        if metodo != "PUT":
            await _responder(send, 405, b"Metodo nao permitido")
            return
        corpo = await _ler_corpo(receive)
        if corpo is None:
            await _json(send, 413, _erro("O conteúdo enviado passou do limite de 64 KB."))
            return
        try:
            await _json(send, 200, self.gestao.salvar_funil_catalogo(json.loads(corpo.decode("utf-8") or "{}")))
        except (ValueError, UnicodeDecodeError) as erro:
            await _json(send, 400, _erro(str(erro)))

    async def _clientes(self, scope, receive, send):
        metodo = scope.get("method")
        if metodo == "GET":
            await _json(send, 200, {"clientes": self.gestao.listar_clientes()})
            return
        if metodo == "POST":
            corpo = await _ler_corpo(receive, limite=_TAMANHO_MAX_CADASTRO)
            if corpo is None:
                await _json(send, 413, _erro("O cadastro ficou grande demais. Encurte as observações e tente de novo."))
                return
            try:
                dados = json.loads(corpo.decode("utf-8") or "{}")
            except (ValueError, UnicodeDecodeError):
                await _json(send, 400, _erro("JSON inválido."))
                return
            try:
                self.gestao.validar_funil(dados.get("estagio"), dados.get("origem"))
            except ValueError as erro:
                await _json(send, 400, _erro(str(erro)))
                return
            cliente, erro = _criar_cliente_validado(self.gestao, dados)
            if erro:
                await _json(send, 409 if erro.get("cliente_existente") else 400, erro)
                return
            if dados.get("estagio") or dados.get("origem"):
                self.gestao.definir_funil(cliente["id"], dados.get("estagio"), dados.get("origem"), dados.get("origem_detalhe"))
                cliente = self.gestao.obter_cliente(cliente["id"])
            await _json(send, 201, cliente)
            return
        await _responder(send, 404, b"Nao encontrado")

    async def _cliente_detalhe(self, scope, receive, send, cliente_id: str):
        """GET /clientes/<id>: o contato. PATCH /clientes/<id>: atualiza o cadastro (tela de
        contato, aba Cadastro). DELETE /clientes/<id>: exclui o contato - recusado se ele ainda
        for cliente principal ou adicional de algum caso (o caso tem que ser excluído ou
        reatribuído primeiro)."""
        metodo = scope.get("method")
        if not cliente_id or metodo not in ("GET", "PATCH", "DELETE"):
            await _responder(send, 404, b"Nao encontrado")
            return
        if metodo == "GET":
            cliente_registro = self.gestao.obter_cliente(cliente_id)
            if cliente_registro is None:
                await _json(send, 404, _erro("Cliente não encontrado."))
                return
            cliente_registro["drive_pasta_id"] = self.gestao.obter_drive_pasta_cliente(cliente_id)
            await _json(send, 200, cliente_registro)
            return
        if metodo == "DELETE":
            try:
                excluiu = self.gestao.excluir_cliente(cliente_id)
            except sqlite3.IntegrityError:
                await _json(send, 409, _erro(
                    "Não é possível excluir: há um ou mais casos vinculados a este contato. "
                    "Exclua ou reatribua esses casos primeiro."
                ))
                return
            if not excluiu:
                await _json(send, 404, _erro("Cliente não encontrado."))
                return
            await _json(send, 200, {"excluido": True})
            return
        corpo = await _ler_corpo(receive, limite=_TAMANHO_MAX_CADASTRO)
        if corpo is None:
            await _json(send, 413, _erro("O cadastro ficou grande demais. Encurte as observações e tente de novo."))
            return
        try:
            dados = json.loads(corpo.decode("utf-8") or "{}")
        except (ValueError, UnicodeDecodeError):
            await _json(send, 400, _erro("JSON inválido."))
            return
        nome = (dados.get("nome") or "").strip()
        if not nome:
            await _json(send, 400, _erro("Informe o nome do cliente."))
            return
        atual = self.gestao.obter_cliente(cliente_id)
        if atual is None:
            await _json(send, 404, _erro("Cliente não encontrado."))
            return
        try:
            self.gestao.validar_funil(dados.get("estagio"), dados.get("origem"))
        except ValueError as erro:
            await _json(send, 400, _erro(str(erro)))
            return
        # Só confere o documento quando ele muda: cadastros antigos com CPF fora do padrão
        # continuam editáveis.
        novo_documento = (dados.get("cpf_cnpj") or "").strip()
        if _so_digitos(novo_documento) != _so_digitos(atual.get("cpf_cnpj") or ""):
            problema = _erro_documento_cliente(self.gestao, novo_documento, exceto_id=cliente_id)
            if problema:
                await _json(send, *problema)
                return
        cliente_atualizado = self.gestao.atualizar_cliente(
            cliente_id, nome=nome,
            cpf_cnpj=(dados.get("cpf_cnpj") or "").strip() or None,
            observacoes=(dados.get("observacoes") or "").strip() or None,
            telefones=_telefones_de(dados),
            emails=_emails_de(dados),
            sites=_sites_de(dados),
            enderecos=_enderecos_de(dados),
            detalhes=_detalhes_cliente_de(dados),
        )
        if cliente_atualizado is None:
            await _json(send, 404, _erro("Cliente não encontrado."))
            return
        if "estagio" in dados or "origem" in dados:  # PATCH sem esses campos não mexe no funil
            self.gestao.definir_funil(cliente_id, dados.get("estagio"), dados.get("origem"), dados.get("origem_detalhe"))
            cliente_atualizado = self.gestao.obter_cliente(cliente_id)
        await _json(send, 200, cliente_atualizado)

    async def _asaas_customer_id(
        self, http_cliente: httpx.AsyncClient, url_base: str, api_key: str, cliente_registro: dict,
    ) -> str:
        """Devolve o customer_id Asaas do cliente, cadastrando-o lá na primeira cobrança
        (e guardando o id com db.definir_asaas_customer_id para não recriá-lo depois)."""
        ambiente = 'producao' if url_base == asaas_integracao.URL_BASE_PRODUCAO else 'sandbox'
        customer_id = self.integracoes.asaas_cliente(cliente_registro['id'], ambiente) if self.integracoes else cliente_registro.get('asaas_customer_id')
        if customer_id:
            return customer_id
        criado = await asaas_integracao.criar_cliente(
            http_cliente, url_base, api_key, nome=cliente_registro["nome"],
            cpf_cnpj=cliente_registro["cpf_cnpj"], email=cliente_registro.get("email"),
            telefone=cliente_registro.get("telefone"),
        )
        customer_id = criado["id"]
        if self.integracoes:
            self.integracoes.asaas_cliente(cliente_registro['id'], ambiente, customer_id)
        else:
            self.gestao.definir_asaas_customer_id(cliente_registro['id'], customer_id)
        return customer_id

    async def _pagamentos(self, scope, receive, send) -> None:
        """GET /pagamentos[?cliente_id=&status=&offset=]: lista cobranças Asaas, com o cliente
        local já associado (para a página Financeiro > Pagamentos). Com `situacao`
        (a_receber|vencidas|recebidas|todas) devolve o painel: resumo, contagens e a página
        filtrada por forma, vencimento_de/ate e busca. POST /pagamentos: cria uma
        cobrança (boleto ou Pix) para um cliente já cadastrado."""
        config = _asaas_config()
        if config is None:
            await _json(send, 404, _erro("Integração Asaas não configurada (falta a API key no servidor)."))
            return
        url_base, api_key = config
        metodo = scope.get("method")
        if metodo == "GET":
            await self._listar_pagamentos(scope, send, url_base, api_key)
            return
        if metodo != "POST":
            await _responder(send, 405, b"Metodo nao permitido")
            return
        corpo = await _ler_corpo(receive)
        if corpo is None:
            await _json(send, 413, _erro("O conteúdo enviado passou do limite de 64 KB. Encurte o texto e tente de novo."))
            return
        try:
            dados = json.loads((corpo or b"").decode("utf-8") or "{}")
        except (ValueError, UnicodeDecodeError):
            await _json(send, 400, _erro("JSON inválido."))
            return
        cliente_id = (dados.get("cliente_id") or "").strip()
        cliente_registro = self.gestao.obter_cliente(cliente_id)
        if cliente_registro is None:
            await _json(send, 400, _erro("Selecione um cliente válido."))
            return
        billing_type = (dados.get("billing_type") or "BOLETO").strip().upper()
        if billing_type not in ("BOLETO", "PIX"):
            await _json(send, 400, _erro("Tipo de cobrança inválido (use BOLETO ou PIX)."))
            return
        try:
            valor = float(dados.get("valor"))
        except (TypeError, ValueError):
            await _json(send, 400, _erro("Informe o valor da cobrança (número)."))
            return
        if valor <= 0:
            await _json(send, 400, _erro("O valor da cobrança deve ser maior que zero."))
            return
        parcelas_bruto = dados.get("parcelas")
        parcelas = None
        if parcelas_bruto not in (None, ""):
            try:
                parcelas = int(parcelas_bruto)
            except (TypeError, ValueError):
                await _json(send, 400, _erro("Quantidade de parcelas inválida."))
                return
            if parcelas < 2:
                parcelas = None  # 1 parcela é cobrança avulsa, não parcelamento
        vencimento = (dados.get("vencimento") or "").strip()
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", vencimento):
            await _json(send, 400, _erro("Informe a data de vencimento (AAAA-MM-DD)."))
            return
        if not cliente_registro.get("cpf_cnpj"):
            await _json(send, 400, _erro("Cadastre o CPF/CNPJ do cliente antes de emitir cobrança."))
            return
        descricao = (dados.get("descricao") or "").strip() or None
        try:
            async with _cliente(20) as http_cliente:
                customer_id = await self._asaas_customer_id(http_cliente, url_base, api_key, cliente_registro)
                if parcelas:
                    cobranca = await asaas_integracao.criar_cobranca(
                        http_cliente, url_base, api_key, customer_id, vencimento,
                        billing_type=billing_type, descricao=descricao, parcelas=parcelas, valor_total=valor,
                    )
                else:
                    cobranca = await asaas_integracao.criar_cobranca(
                        http_cliente, url_base, api_key, customer_id, vencimento,
                        billing_type=billing_type, descricao=descricao, valor=valor,
                    )
        except asaas_integracao.ErroAsaas as erro:
            log.warning("Falha ao criar cobrança Asaas para cliente %s: %s", cliente_id, erro)
            await _json(send, 400, _erro(f"Falha ao criar cobrança: {erro}"))
            return
        self.gestao.salvar_cobrancas_asaas(_ambiente_asaas(url_base), [cobranca], _agora_utc)
        cobranca["cliente_id"] = cliente_id
        cobranca["cliente_nome"] = cliente_registro["nome"]
        await _json(send, 201, cobranca)

    async def _listar_pagamentos(self, scope, send, url_base: str, api_key: str) -> None:
        query = dict(_query(scope))
        cliente_id = (query.get("cliente_id") or "").strip()
        customer_id = None
        if cliente_id:
            cliente_registro = self.gestao.obter_cliente(cliente_id)
            if cliente_registro is None:
                await _json(send, 400, _erro("Cliente não encontrado."))
                return
            customer_id = self.integracoes.asaas_cliente(cliente_registro['id'], 'producao' if url_base == asaas_integracao.URL_BASE_PRODUCAO else 'sandbox') if self.integracoes else cliente_registro.get('asaas_customer_id')
            if not customer_id:
                await _json(send, 200, {"cobrancas": [], "totalCount": 0, "hasMore": False})
                return
        status = (query.get("status") or "").strip().upper() or None
        try:
            offset = max(0, int(query.get("offset") or 0))
        except ValueError:
            offset = 0
        situacao = (query.get("situacao") or "").strip()
        truncado = False
        aviso_cache = None
        sincronizado = None
        try:
            async with _cliente(40 if situacao else 20) as http_cliente:
                if situacao:
                    # Painel: lê a cópia local (mantida pelo webhook do Asaas) e só busca tudo
                    # no Asaas quando a cópia está velha ou a pessoa pede "Atualizar".
                    ambiente = _ambiente_asaas(url_base)
                    _, sincronizado = self.gestao.listar_cobrancas_asaas(ambiente)
                    if query.get("atualizar") == "1" or _sincronizacao_vencida(sincronizado):
                        try:
                            todas, truncado = await asaas_integracao.listar_todas_cobrancas(
                                http_cliente, url_base, api_key, max_paginas=20)
                            self.gestao.salvar_cobrancas_asaas(ambiente, todas, _agora_utc, completa=not truncado)
                        except asaas_integracao.ErroAsaas:
                            if sincronizado is None:
                                raise
                            aviso_cache = "Não foi possível falar com o Asaas agora; mostrando a última cópia."
                    todas, sincronizado = self.gestao.listar_cobrancas_asaas(ambiente, customer_id)
                    resultado = {"data": todas}
                else:
                    resultado = await asaas_integracao.listar_cobrancas(
                        http_cliente, url_base, api_key, customer_id=customer_id, status=status, offset=offset,
                    )
        except asaas_integracao.ErroAsaas as erro:
            log.warning("Falha ao listar cobranças Asaas: %s", erro)
            await _json(send, 502, _erro(f"Falha ao consultar o Asaas: {erro}"))
            return
        cobrancas = resultado.get("data") or []
        clientes = self.gestao.listar_clientes()
        if self.integracoes:
            clientes = [{**c, 'asaas_customer_id': self.integracoes.asaas_cliente(c['id'], 'producao' if url_base == asaas_integracao.URL_BASE_PRODUCAO else 'sandbox')} for c in clientes]
        clientes_por_asaas_id = {
            c["asaas_customer_id"]: c for c in clientes if c.get("asaas_customer_id")
        }
        for cobranca in cobrancas:
            vinculado = clientes_por_asaas_id.get(cobranca.get("customer"))
            cobranca["cliente_id"] = vinculado["id"] if vinculado else None
            cobranca["cliente_nome"] = vinculado["nome"] if vinculado else None
        if situacao:
            def _data(chave: str) -> str:
                valor = (query.get(chave) or "").strip()
                return valor if re.fullmatch(r"\d{4}-\d{2}-\d{2}", valor) else ""
            painel = asaas_integracao.montar_painel_pagamentos(
                cobrancas, hoje=datetime.now(ZoneInfo("America/Sao_Paulo")).date(), situacao=situacao,
                forma=(query.get("forma") or "").strip(), vencimento_de=_data("vencimento_de"),
                vencimento_ate=_data("vencimento_ate"), busca=(query.get("busca") or "").strip(),
                cpf_por_cliente={c["id"]: c.get("cpf_cnpj") or "" for c in clientes}, offset=offset,
            )
            painel["truncado"] = truncado
            painel["atualizado_em"] = sincronizado
            painel["aviso"] = aviso_cache
            await _json(send, 200, painel)
            return
        await _json(send, 200, {
            "cobrancas": cobrancas, "totalCount": resultado.get("totalCount", len(cobrancas)),
            "hasMore": resultado.get("hasMore", False),
        })

    async def _pagamento_detalhe(self, scope, receive, send, payment_id: str) -> None:
        """DELETE /pagamentos/<id>: cancela uma cobrança Asaas ainda não paga."""
        if scope.get("method") != "DELETE" or not payment_id:
            await _responder(send, 404, b"Nao encontrado")
            return
        config = _asaas_config()
        if config is None:
            await _json(send, 404, _erro("Integração Asaas não configurada (falta a API key no servidor)."))
            return
        url_base, api_key = config
        try:
            async with _cliente(20) as http_cliente:
                resultado = await asaas_integracao.excluir_cobranca(http_cliente, url_base, api_key, payment_id)
        except asaas_integracao.ErroAsaas as erro:
            log.warning("Falha ao cancelar cobrança Asaas %s: %s", payment_id, erro)
            await _json(send, 400, _erro(f"Falha ao cancelar cobrança: {erro}"))
            return
        self.gestao.remover_cobranca_asaas(_ambiente_asaas(url_base), payment_id)
        await _json(send, 200, resultado)

    async def _asaas_webhook(self, scope, receive, send) -> None:
        """POST /asaas/webhook: avisos do Asaas sobre cobranças (criada, paga, vencida, excluída…).
        Autenticado pelo cabeçalho `asaas-access-token`, que deve ser igual a ASAAS_WEBHOOK_TOKEN.
        Atualiza a cópia local usada pela tela Pagamentos."""
        esperado = (_config_integracao("ASAAS_WEBHOOK_TOKEN", "") or "").strip()
        config = _asaas_config()
        if not esperado or config is None or self.gestao is None:
            await _responder(send, 404, b"Nao encontrado")
            return
        if scope.get("method") != "POST":
            await _responder(send, 405, b"Metodo nao permitido")
            return
        recebido = dict(scope.get("headers") or []).get(b"asaas-access-token", b"").decode("latin-1")
        if not hmac.compare_digest(recebido, esperado):
            await _responder(send, 401, b"Token invalido")
            return
        corpo = await _ler_corpo(receive, limite=256 * 1024)
        try:
            dados = json.loads((corpo or b"").decode("utf-8") or "{}")
        except (ValueError, UnicodeDecodeError):
            await _json(send, 400, _erro("JSON inválido."))
            return
        cobranca = dados.get("payment") if isinstance(dados, dict) else None
        if isinstance(cobranca, dict) and cobranca.get("id"):
            ambiente = _ambiente_asaas(config[0])
            if dados.get("event") == "PAYMENT_DELETED" or cobranca.get("deleted"):
                self.gestao.remover_cobranca_asaas(ambiente, cobranca["id"])
            else:
                self.gestao.salvar_cobrancas_asaas(ambiente, [cobranca], _agora_utc)
        await _json(send, 200, {"recebido": True})

    async def _preferencias(self, scope, receive, send, chave: str | None) -> None:
        """GET /preferencias: favoritos e histórico do usuário. PUT /preferencias/<chave> com
        {"valor": [...]}: substitui a lista (favoritos_casos, favoritos_consultas, historico_consultas)."""
        usuario = scope.get("usuario") or ""
        metodo = scope.get("method")
        if metodo == "GET" and not chave:
            await _json(send, 200, {"preferencias": self.gestao.obter_preferencias(usuario)})
            return
        if metodo != "PUT" or not chave:
            await _responder(send, 405, b"Metodo nao permitido")
            return
        if chave not in self.gestao.CHAVES_PREFERENCIA:
            await _json(send, 404, _erro("Preferência desconhecida."))
            return
        corpo = await _ler_corpo(receive, limite=64 * 1024)
        if corpo is None:
            await _json(send, 413, _erro("Lista grande demais."))
            return
        try:
            valor = json.loads(corpo.decode("utf-8") or "{}").get("valor")
        except (ValueError, UnicodeDecodeError, AttributeError):
            await _json(send, 400, _erro("JSON inválido."))
            return
        if not isinstance(valor, list) or len(valor) > 500:
            await _json(send, 400, _erro("Envie a lista em 'valor' (até 500 itens)."))
            return
        self.gestao.salvar_preferencia(usuario, chave, valor, _agora_utc)
        await _json(send, 200, {"ok": True})

    async def _views(self, scope, receive, send, view_id: str | None) -> None:
        """CRUD de views salvas de tabelas:
        GET /views?tela=<tela>, POST /views, PATCH /views/<id>, DELETE /views/<id>."""
        usuario = scope.get("usuario") or ""
        metodo = scope.get("method")
        admin = scope.get("papel") == "admin"

        if metodo == "GET" and not view_id:
            tela = (dict(_query(scope)).get("tela") or "").strip()
            if not tela or not re.fullmatch(r"[a-z0-9_-]{1,40}", tela):
                await _json(send, 400, _erro("Informe o parâmetro 'tela'."))
                return
            views = self.gestao.listar_views_salvas(tela, usuario)
            await _json(send, 200, {"views": views})
            return

        if metodo == "POST" and not view_id:
            corpo = await _ler_corpo(receive, limite=32 * 1024)
            if corpo is None:
                await _json(send, 413, _erro("Payload grande demais."))
                return
            try:
                dados = json.loads(corpo.decode("utf-8") or "{}")
            except (ValueError, UnicodeDecodeError):
                await _json(send, 400, _erro("JSON inválido."))
                return
            if not isinstance(dados, dict):
                await _json(send, 400, _erro("Envie um objeto JSON."))
                return
            tela = str(dados.get("tela") or "").strip()
            nome = str(dados.get("nome") or "").strip()
            if not tela or not re.fullmatch(r"[a-z0-9_-]{1,40}", tela):
                await _json(send, 400, _erro("Tela inválida."))
                return
            if not nome or len(nome) > 80:
                await _json(send, 400, _erro("Informe um nome entre 1 e 80 caracteres."))
                return
            estado = dados.get("estado") if isinstance(dados.get("estado"), dict) else {}
            compartilhada = bool(dados.get("compartilhada", False))
            view = self.gestao.criar_view_salva(tela, nome, usuario, compartilhada, estado, _agora_utc)
            await _json(send, 201, {"view": view})
            return

        if metodo == "PATCH" and view_id:
            corpo = await _ler_corpo(receive, limite=32 * 1024)
            if corpo is None:
                await _json(send, 413, _erro("Payload grande demais."))
                return
            try:
                dados = json.loads(corpo.decode("utf-8") or "{}")
            except (ValueError, UnicodeDecodeError):
                await _json(send, 400, _erro("JSON inválido."))
                return
            if not isinstance(dados, dict):
                await _json(send, 400, _erro("Envie um objeto JSON."))
                return
            try:
                atualizada = self.gestao.atualizar_view_salva(view_id, usuario, dados, _agora_utc, admin=admin)
            except PermissionError as exc:
                await _json(send, 403, _erro(str(exc)))
                return
            if not atualizada:
                await _json(send, 404, _erro("View não encontrada."))
                return
            await _json(send, 200, {"view": atualizada})
            return

        if metodo == "DELETE" and view_id:
            try:
                removida = self.gestao.excluir_view_salva(view_id, usuario, admin=admin)
            except PermissionError as exc:
                await _json(send, 403, _erro(str(exc)))
                return
            if not removida:
                await _json(send, 404, _erro("View não encontrada."))
                return
            await _json(send, 200, {"ok": True})
            return

        await _responder(send, 405, b"Metodo nao permitido")

    async def _casos(self, scope, receive, send):
        metodo = scope.get("method")
        if metodo == "GET":
            termo = dict(_query(scope)).get("q")
            casos = _consultar_casos_para_vinculo(self.gestao, termo) if termo is not None else self.gestao.listar_casos()
            await _json(send, 200, {"casos": casos})
            return
        if metodo == "POST":
            corpo = await _ler_corpo(receive)
            if corpo is None:
                await _json(send, 413, _erro("O conteúdo enviado passou do limite de 64 KB. Encurte o texto e tente de novo."))
                return
            try:
                dados = json.loads(corpo.decode("utf-8") or "{}")
            except (ValueError, UnicodeDecodeError):
                await _json(send, 400, _erro("JSON inválido."))
                return
            caso, erro = _criar_caso_validado(self.gestao, dados, self.publicacoes, usuario_padrao=scope.get("usuario"))
            if erro:
                await _json(send, 400, erro)
                return
            # Pasta no Drive criada na hora; se falhar, o processo já está salvo e a tela avisa.
            await self._tentar_pasta_drive(caso)
            await _json(send, 201, caso)
            return
        await _responder(send, 404, b"Nao encontrado")

    async def _pasta_existente_ou_nova(self, http, token: str, pasta_id: str | None, nome: str, pai: str | None) -> str:
        """Reaproveita a pasta guardada se ainda existir no Drive; senão (apagada, lixeira) cria outra."""
        if pasta_id and await google_integracao.pasta_drive_existe(http, token, pasta_id):
            return pasta_id
        resultado = await google_integracao.criar_pasta_drive(http, token, nome, pai)
        if not resultado.get("id"):
            raise google_integracao.ErroGoogle("O Google não devolveu o ID da pasta criada.")
        return resultado["id"]

    async def _pastas_drive(self, caso_ou_cliente_id: str, *, caso: dict | None) -> tuple[str, str | None]:
        """Garante CLIENTES/<cliente>/ (e, para um processo, CLIENTES/<cliente>/<processo>).
        Devolve (id da pasta do cliente, id da pasta do processo ou None)."""
        conexao_google = self.registro_google.obter_conexao() if self.registro_google else None
        if not conexao_google:
            raise LookupError("O Google não está conectado. Conecte em Configurações → Integrações.")
        cliente_id = caso["cliente_id"] if caso else caso_ou_cliente_id
        cliente_do_caso = self.gestao.obter_cliente(cliente_id)
        nome_cliente = cliente_do_caso["nome"] if cliente_do_caso else cliente_id
        raiz = _config_integracao("CNJ_GOOGLE_DRIVE_PASTA_RAIZ", "").strip() or None
        async with _cliente(20) as http:
            token = await google_integracao.obter_access_token(
                http, self.google_client_id, self.google_client_secret, conexao_google["refresh_token"])
            # Pasta CLIENTES: a informada em CNJ_GOOGLE_DRIVE_PASTA_CLIENTES (uma pasta que já
            # existe) ou a criada aqui dentro da raiz e lembrada no banco.
            fixa = _config_integracao("CNJ_GOOGLE_DRIVE_PASTA_CLIENTES", "").strip() or None
            if fixa:
                clientes_id = fixa
            else:
                clientes_id = await self._pasta_existente_ou_nova(
                    http, token, self.gestao.obter_config_drive("pasta_clientes"), "CLIENTES", raiz)
                self.gestao.salvar_config_drive("pasta_clientes", clientes_id)
            pasta_cliente = await self._pasta_existente_ou_nova(
                http, token, self.gestao.obter_drive_pasta_cliente(cliente_id), nome_cliente, clientes_id)
            self.gestao.atualizar_drive_pasta_cliente(cliente_id, pasta_cliente)
            if not caso:
                return pasta_cliente, None
            nome_pasta = caso.get("titulo") or ", ".join(caso.get("processos") or []) or caso["id"]
            pasta_caso = await self._pasta_existente_ou_nova(http, token, caso.get("drive_pasta_id"), nome_pasta, pasta_cliente)
            self.gestao.atualizar_drive_pasta(caso["id"], pasta_caso)
            return pasta_cliente, pasta_caso

    async def _criar_pasta_drive_do_caso(self, caso: dict) -> str | None:
        return (await self._pastas_drive(caso["id"], caso=caso))[1]

    async def _tentar_pasta_drive(self, caso: dict) -> None:
        """Pasta no Drive logo após criar o processo. Nunca derruba o cadastro: o resultado vai em
        caso["pasta_drive"] ('criada', 'falhou', 'nao_configurado' ou 'em_segundo_plano') para a tela avisar.
        Se a criação passar de PASTA_DRIVE_ESPERA_S, ela continua em segundo plano e o cadastro responde na hora."""
        if not self._google_conectado():
            caso["pasta_drive"] = "nao_configurado"
            return
        tarefa = asyncio.ensure_future(self._criar_pasta_drive_do_caso(caso))
        await asyncio.wait({tarefa}, timeout=PASTA_DRIVE_ESPERA_S)
        if not tarefa.done():
            caso["pasta_drive"] = "em_segundo_plano"
            self._tarefas_fundo.add(tarefa)
            tarefa.add_done_callback(lambda t: self._pasta_drive_terminou(t, caso["id"]))
            return
        try:
            caso["drive_pasta_id"] = tarefa.result()
            caso["pasta_drive"] = "criada"
        except Exception:
            log.exception("Caso %s: falha ao criar pasta no Drive", caso["id"])
            caso["pasta_drive"] = "falhou"

    def _pasta_drive_terminou(self, tarefa: asyncio.Task, caso_id: str) -> None:
        """Callback de uma criação de pasta que ficou em segundo plano."""
        self._tarefas_fundo.discard(tarefa)
        if tarefa.cancelled():
            return
        erro = tarefa.exception()
        if erro is not None:
            log.error("Caso %s: falha ao criar pasta no Drive em segundo plano: %s", caso_id, erro)

    async def _pasta_drive_sob_demanda(self, send, alvo: str, alvo_id: str) -> None:
        """POST /casos/<id>/pasta-drive e /clientes/<id>/pasta-drive: cria (ou refaz) a pasta."""
        caso = self.gestao.obter_caso(alvo_id) if alvo == "casos" else None
        if alvo == "casos" and caso is None:
            await _json(send, 404, _erro("Processo não encontrado."))
            return
        if alvo == "clientes" and self.gestao.obter_cliente(alvo_id) is None:
            await _json(send, 404, _erro("Contato não encontrado."))
            return
        try:
            pasta_cliente, pasta_caso = await self._pastas_drive(alvo_id, caso=caso)
        except LookupError as e:
            await _json(send, 409, _erro(str(e)))
            return
        except Exception:
            log.exception("Falha ao criar pasta no Drive (%s %s)", alvo, alvo_id)
            await _json(send, 502, _erro("Não foi possível criar a pasta no Google Drive agora. Tente de novo em instantes."))
            return
        await _json(send, 200, {"drive_pasta_id": pasta_caso or pasta_cliente, "drive_pasta_cliente_id": pasta_cliente})

    async def _corpo_json(self, receive, send):
        """Lê um corpo JSON objeto. Se inválido ou grande demais, já responde o erro e devolve None."""
        corpo = await _ler_corpo(receive)
        if corpo is None:
            await _json(send, 413, _erro("O conteúdo enviado passou do limite de 64 KB."))
            return None
        try:
            dados = json.loads(corpo.decode("utf-8") or "{}")
        except (ValueError, UnicodeDecodeError):
            await _json(send, 400, _erro("JSON inválido."))
            return None
        if not isinstance(dados, dict):
            await _json(send, 400, _erro("Informe um objeto JSON."))
            return None
        return dados

    async def _zapsign_webhook(self, scope, receive, send) -> None:
        """POST /zapsign/webhook: avisos da ZapSign (doc_signed, doc_refused, doc-expired...).
        Autenticado pelo cabeçalho X-Webhook-Token, igual a ZAPSIGN_WEBHOOK_TOKEN (cadastrado junto
        com o webhook na ZapSign). Atualiza o documento pelo token e baixa o PDF assinado."""
        esperado = (_config_integracao("ZAPSIGN_WEBHOOK_TOKEN", "") or "").strip()
        if not esperado or self.gestao is None:
            await _responder(send, 404, b"Nao encontrado")
            return
        if scope.get("method") != "POST":
            await _responder(send, 405, b"Metodo nao permitido")
            return
        recebido = dict(scope.get("headers") or []).get(b"x-webhook-token", b"").decode("latin-1")
        if not hmac.compare_digest(recebido, esperado):
            await _responder(send, 401, b"Token invalido")
            return
        corpo = await _ler_corpo(receive, limite=512 * 1024)
        try:
            dados = json.loads((corpo or b"").decode("utf-8") or "{}")
        except (ValueError, UnicodeDecodeError):
            await _json(send, 400, _erro("JSON inválido."))
            return
        if isinstance(dados, dict) and dados.get("token"):
            await self._aplicar_retorno_zapsign(documentos.Repositorio(self.gestao.caminho), dados, dados.get("event_type"))
        await _json(send, 200, {"recebido": True})  # sempre 200: senão a ZapSign reenvia e duplica

    async def _aplicar_retorno_zapsign(self, repo, zap: dict, evento: str | None) -> str:
        # Visualização, e-mail devolvido e prazo acabando só geram aviso no sino do responsável.
        tipo_aviso = {"doc_viewed": "doc_visualizado", "email_bounce": "doc_email_devolvido",
                      "doc-expiration-alert": "doc_prazo_assinatura"}.get(evento)
        if tipo_aviso:
            signatarios = documentos.signatarios_do_retorno(zap) if zap.get("signers") else None
            aviso = repo.registrar_aviso(zap["token"], evento, signatarios)
            if aviso:
                destinatarios = [aviso.get("criado_por")]
                if aviso.get("caso_id"):
                    caso = self.gestao.obter_caso(aviso["caso_id"])
                    responsavel = (caso or {}).get("responsavel")
                    if responsavel and responsavel != aviso.get("criado_por"):
                        destinatarios.append(responsavel)
                notificacoes.Repositorio(self.gestao.caminho).registrar_aviso_documento(aviso["id"], tipo_aviso, destinatarios)
            return "enviado"
        status = documentos.status_do_retorno(zap, evento)
        assinado = None
        if status == "assinado" and zap.get("signed_file"):
            try:
                assinado = await documentos.baixar(zap["signed_file"])
            except documentos.ErroDocumento:
                log.warning("ZapSign: não baixou o PDF assinado de %s", zap.get("token"))
        repo.aplicar_estado(zap["token"], status, documentos.signatarios_do_retorno(zap), assinado)
        return status

    async def _dossie_prazo(self, scope, receive, send) -> None:
        """POST /atividades/dossie {"atividade_id": N}: gera o dossiê (DOCX) da diligência de um prazo e registra a
        impressão digital SHA-256 do arquivo, com a data do servidor. Não é carimbo ICP-Brasil."""
        if scope.get("method") != "POST":
            await _responder(send, 405, b"Metodo nao permitido")
            return
        dados = await self._corpo_json(receive, send)
        if dados is None:
            return
        try:
            atividade_id = int(dados.get("atividade_id"))
        except (TypeError, ValueError):
            await _json(send, 400, _erro("Informe o id do prazo."))
            return
        atividades = self.gestao.atividades_por_ids([atividade_id])
        if not atividades:
            await _json(send, 404, _erro("Prazo não encontrado."))
            return
        atividade = atividades[0]
        caso = self.gestao.obter_caso(atividade["caso_id"])
        memoria = prazos_contraprova.ler_memoria(atividade.get("observacoes")) or {}
        hash_publicacao = atividade.get("origem_djen_hash") or memoria.get("publicacao")
        publicacao = self.publicacoes.obter(str(hash_publicacao)) if hash_publicacao and self.publicacoes is not None else None
        try:
            conferencia = await prazos_contraprova.verificar(atividade, _feriados_com_cache())
        except Exception:  # sem conferência o dossiê sai assim mesmo, dizendo isso
            log.exception("Conferência do prazo %s falhou ao gerar o dossiê", atividade_id)
            conferencia = {"veredito": "sem_calendario", "ressalvas": [], "mensagem": "Não foi possível conferir agora: calendário indisponível."}
        agora = datetime.now(timezone.utc)
        usuario = scope["usuario"]
        fatos = dossie_prazo.coletar(self.gestao.caminho, atividade, caso, publicacao, conferencia, usuario, agora)
        sha_fatos = dossie_prazo.hash_dos_fatos(fatos)
        docx = await asyncio.to_thread(dossie_prazo.montar_docx, fatos, sha_fatos)
        nome = f"Dossiê do prazo - {atividade.get('titulo') or 'prazo'}"[:120]
        documento = documentos.Repositorio(self.gestao.caminho).criar_documento(
            None, nome, (caso or {}).get("cliente_id"), atividade["caso_id"], {}, docx, None, usuario, publicacao["hash"] if publicacao else None)
        registro = dossie_prazo.Repositorio(self.gestao.caminho).registrar(documento["id"], atividade_id, atividade["caso_id"], docx, fatos, sha_fatos, usuario, agora)
        await _json(send, 201, {"documento": documento, **registro, "arquivo_base64": base64.b64encode(docx).decode()})

    async def _verificar_dossie(self, scope, receive, send) -> None:
        """POST /dossies/verificar {"arquivo_base64": ...}: diz se o arquivo é exatamente um dossiê emitido pelo sistema."""
        if scope.get("method") != "POST":
            await _responder(send, 405, b"Metodo nao permitido")
            return
        bruto = await _ler_corpo(receive, 8 * 1024 * 1024)
        try:
            dados = json.loads((bruto or b"").decode("utf-8") or "{}")
            arquivo = base64.b64decode(dados.get("arquivo_base64") or "", validate=True)
        except (ValueError, UnicodeDecodeError, AttributeError):
            arquivo = None
        if bruto is None or not arquivo:
            await _json(send, 400, _erro("Envie o arquivo do dossiê (arquivo_base64) com até 5 MB."))
            return
        achado = dossie_prazo.Repositorio(self.gestao.caminho).verificar(arquivo)
        await _json(send, 200, {"registrado": achado is not None, "sha256": dossie_prazo.sha256(arquivo), "dossie": achado,
                               "mensagem": "Este arquivo é exatamente o dossiê emitido pelo AstraJus." if achado else
                               "Nenhum dossiê emitido tem esta impressão digital: o arquivo foi alterado (até abrir e salvar no Word altera) ou não veio daqui."})

    async def _contraprova_prazos(self, scope, send) -> None:
        """GET /atividades/contraprova?ids=1,2,3: segunda contagem dos prazos (até 100), por atividade.
        Conferência auxiliar: confere, divergência, pendente, sem memória ou sem calendário."""
        if scope.get("method") != "GET":
            await _responder(send, 405, b"Metodo nao permitido")
            return
        bruto = (dict(_query(scope)).get("ids") or "").strip()
        try:
            ids = [int(i) for i in bruto.split(",") if i.strip()]
        except ValueError:
            ids = []
        if not ids or len(ids) > 100:
            await _json(send, 400, _erro("Informe de 1 a 100 ids de atividades, separados por vírgula."))
            return
        feriados = _feriados_com_cache()
        resultado = {}
        for atividade in self.gestao.atividades_por_ids(ids):
            try:
                resultado[str(atividade["id"])] = await prazos_contraprova.verificar(atividade, feriados)
            except Exception:  # uma atividade com dado estranho não derruba a lista
                log.exception("Contraprova do prazo %s falhou", atividade.get("id"))
                resultado[str(atividade["id"])] = {"atividade_id": atividade["id"], "veredito": "sem_calendario", "ressalvas": [],
                                                   "mensagem": "Não foi possível conferir agora: calendário indisponível."}
        await _json(send, 200, {"contraprovas": resultado})

    def _publicacao_da_minuta(self, hash_publicacao):
        """Publicação de origem da minuta (ou None); hash informado e inexistente vira 404."""
        if not hash_publicacao:
            return None
        publicacao = self.publicacoes.obter(str(hash_publicacao)) if self.publicacoes is not None else None
        if not publicacao:
            raise LookupError("Publicação não encontrada.")
        return publicacao

    async def _documentos(self, scope, receive, send, resto: str) -> None:
        """Modelos DOCX e documentos gerados. GET /documentos/catalogo; GET/POST /documentos/modelos,
        DELETE /documentos/modelos/<id> (administrador), POST /documentos/modelos/<id>/previa;
        GET/POST /documentos; GET /documentos/<id>/arquivo?tipo=docx|pdf|assinado;
        POST /documentos/<id>/enviar (ZapSign) e /documentos/<id>/atualizar; DELETE /documentos/<id>."""
        repo = documentos.Repositorio(self.gestao.caminho)
        usuario, metodo = scope["usuario"], scope.get("method")
        administrador = scope.get("nivel_acesso") == "administrador"
        consulta = parse_qs((scope.get("query_string") or b"").decode("utf-8", "ignore"))
        partes = resto.split("/") if resto else []
        chave = _config_integracao("ZAPSIGN_API_KEY", "") or ""
        ambiente = _config_integracao("ZAPSIGN_AMBIENTE", "") or ""

        async def corpo(limite=64 * 1024):
            bruto = await _ler_corpo(receive, limite)
            if bruto is None:
                raise ValueError("O conteúdo enviado passou do limite.")
            try:
                dados = json.loads(bruto.decode("utf-8") or "{}")
            except (ValueError, UnicodeDecodeError):
                raise ValueError("JSON inválido.") from None
            if not isinstance(dados, dict):
                raise ValueError("Informe um objeto JSON.")
            return dados

        try:
            if partes == ["catalogo"] and metodo == "GET":
                await _json(send, 200, {"variaveis": [{"chave": k, "rotulo": v[0], "origem": v[1]} for k, v in documentos.VARIAVEIS.items()],
                                       "poderes": [{"chave": k, "texto": t} for k, t in documentos.PODERES],
                                       "tipos": list(documentos.TIPOS), "zapsign": bool(chave)})
                return
            if partes == ["modelos"]:
                if metodo == "GET":
                    await _json(send, 200, {"modelos": repo.modelos()})
                    return
                if metodo == "POST":
                    if not administrador:
                        raise PermissionError("Só um administrador envia modelos.")
                    dados = await corpo(8 * 1024 * 1024)
                    try:
                        arquivo = base64.b64decode(dados.get("arquivo_base64") or "", validate=True)
                    except ValueError:
                        raise ValueError("Arquivo inválido.") from None
                    await _json(send, 201, {"modelo": repo.criar_modelo(dados.get("nome"), dados.get("tipo") or "outro", arquivo, usuario)})
                    return
            elif len(partes) == 2 and partes[0] == "modelos" and partes[1].isdigit() and metodo == "DELETE":
                if not administrador:
                    raise PermissionError("Só um administrador exclui modelos.")
                repo.excluir_modelo(int(partes[1]))
                await _json(send, 200, {"excluido": True})
                return
            elif len(partes) == 3 and partes[0] == "modelos" and partes[1].isdigit() and partes[2] == "previa" and metodo == "POST":
                dados = await corpo()
                modelo = repo.modelo(int(partes[1]))
                cliente_id, caso_id = dados.get("cliente_id") or None, dados.get("caso_id") or None
                publicacao = self._publicacao_da_minuta(dados.get("publicacao_hash"))
                if publicacao:
                    caso_id = caso_id or publicacao.get("caso_id")
                caso = self.gestao.obter_caso(caso_id) if caso_id else None
                cliente_id = cliente_id or (caso or {}).get("cliente_id")
                auto = documentos.valores_automaticos(self.gestao.obter_cliente(cliente_id) if cliente_id else None, caso)
                if publicacao:  # a minuta nasce de uma publicação: acrescenta publicação, vara, prazo e polo
                    numero = publicacao.get("numero_processo")
                    capa = self.gestao.obter_capa_processo(caso_id, numero) if caso_id and numero else None
                    triagem = self.publicacoes.obter_triagens([publicacao["hash"]]).get(publicacao["hash"])
                    auto = {**documentos.valores_da_publicacao(
                        publicacao, caso, capa, self.gestao.listar_atividades(caso_id) if caso_id else [], cliente_id, triagem), **auto}
                campos = [{"chave": v, "rotulo": documentos.VARIAVEIS.get(v, (v, ""))[0], "origem": documentos.VARIAVEIS.get(v, ("", "manual"))[1],
                           "valor": auto.get(v, "")} for v in modelo["variaveis"]]
                paragrafos = await asyncio.to_thread(lambda: documentos.texto_do_modelo(repo.docx_do_modelo(modelo["id"])))
                await _json(send, 200, {"modelo": modelo, "campos": campos, "paragrafos": paragrafos,
                                        "contexto": {"caso_id": caso_id, "cliente_id": cliente_id}})
                return
            elif not partes:
                if metodo == "GET":
                    await _json(send, 200, {"documentos": repo.documentos(
                        (consulta.get("cliente_id") or [None])[0], (consulta.get("caso_id") or [None])[0], (consulta.get("publicacao_hash") or [None])[0])})
                    return
                if metodo == "POST":
                    dados = await corpo(256 * 1024)
                    modelo = repo.modelo(int(dados.get("modelo_id") or 0))
                    publicacao = self._publicacao_da_minuta(dados.get("publicacao_hash"))
                    valores = {k: str(v) for k, v in (dados.get("valores") or {}).items() if k in modelo["variaveis"]}
                    docx = await asyncio.to_thread(documentos.preencher, repo.docx_do_modelo(modelo["id"]), valores)
                    # Peça (minuta de petição) sai só em DOCX, para editar no Word; o PDF fica opcional.
                    gerar_pdf = dados["gerar_pdf"] is True if "gerar_pdf" in dados else modelo["tipo"] != "peca"
                    pdf = await asyncio.to_thread(documentos.converter_pdf, docx) if gerar_pdf else None
                    nome = str(dados.get("nome") or modelo["nome"]).strip()[:120] or modelo["nome"]
                    criado = repo.criar_documento(modelo["id"], nome, dados.get("cliente_id"), dados.get("caso_id"), valores, docx, pdf, usuario,
                                                  publicacao["hash"] if publicacao else None)
                    await _json(send, 201, {"documento": criado})
                    return
            elif partes[0].isdigit():
                doc_id = int(partes[0])
                acao = partes[1] if len(partes) == 2 else None
                if len(partes) == 1 and metodo == "DELETE":
                    repo.excluir_documento(doc_id)
                    await _json(send, 200, {"excluido": True})
                    return
                if acao == "arquivo" and metodo == "GET":
                    tipo = (consulta.get("tipo") or ["pdf"])[0]
                    if tipo not in ("docx", "pdf", "assinado"):
                        raise ValueError("Tipo de arquivo inválido.")
                    conteudo = repo.arquivo(doc_id, tipo)
                    if not conteudo:
                        raise LookupError("Arquivo ainda não disponível.")
                    nome = re.sub(r"[^\w.-]+", "_", repo.documento(doc_id)["nome"]) + ("." + ("docx" if tipo == "docx" else "pdf"))
                    mime = "application/vnd.openxmlformats-officedocument.wordprocessingml.document" if tipo == "docx" else "application/pdf"
                    await _responder(send, 200, conteudo, tipo=mime, cabecalhos_extra=[(b"content-disposition", f'attachment; filename="{nome}"'.encode("latin-1", "replace"))])
                    return
                if acao == "enviar" and metodo == "POST":
                    dados = await corpo()
                    doc = repo.documento(doc_id)
                    if doc["status"] != "gerado":
                        raise documentos.ErroDocumento("Esse documento já foi enviado para assinatura.")
                    pdf = repo.arquivo(doc_id, "pdf")
                    if not pdf:
                        raise documentos.ErroDocumento("Esta minuta não tem PDF. Gere o PDF antes de enviar para assinatura.")
                    signatarios = documentos.signatarios_zapsign(dados.get("signatarios"), "whatsapp" if dados.get("canal") == "whatsapp" else "email")
                    zap = await documentos.enviar_para_assinatura(pdf, doc["nome"], signatarios, chave, ambiente, f"astrajus-{doc_id}", dados.get("prazo") or None)
                    repo.marcar_enviado(doc_id, zap["token"], documentos.signatarios_do_retorno(zap))
                    await _json(send, 200, {"documento": repo.documento(doc_id)})
                    return
                if acao == "atualizar" and metodo == "POST":
                    token = repo.token_zap(doc_id)
                    if not token:
                        raise documentos.ErroDocumento("Esse documento ainda não foi enviado para assinatura.")
                    await self._aplicar_retorno_zapsign(repo, await documentos.detalhar(token, chave, ambiente), None)
                    await _json(send, 200, {"documento": repo.documento(doc_id)})
                    return
        except PermissionError as erro:
            await _json(send, 403, _erro(str(erro)))
            return
        except LookupError as erro:
            await _json(send, 404, _erro(str(erro.args[0]) if erro.args else "Não encontrado."))
            return
        except (ValueError, KeyError) as erro:  # ErroDocumento é ValueError
            await _json(send, 400, _erro(str(erro)))
            return
        await _responder(send, 405, b"Metodo nao permitido")

    async def _horas(self, scope, receive, send, resto: str) -> None:
        """Horas por processo. GET/POST /horas, PATCH/DELETE /horas/<id>, GET /horas/relatorio,
        GET /horas/tarifas, PUT /horas/tarifas/<usuario> (administrador), GET/POST/DELETE /horas/cronometro,
        POST /horas/cronometro/parar, POST /horas/faturar (cria um lançamento de honorário no Financeiro)."""
        repo = horas.Repositorio(self.gestao.caminho)
        usuario, metodo = scope["usuario"], scope.get("method")
        administrador = scope.get("nivel_acesso") == "administrador"
        agora = lambda: datetime.now(timezone.utc)
        consulta = parse_qs((scope.get("query_string") or b"").decode("utf-8", "ignore"))

        def parametro(nome):
            return (consulta.get(nome) or [None])[0] or None

        def booleano(nome):
            valor = parametro(nome)
            if valor is None:
                return None
            if valor not in ("true", "false"):
                raise ValueError(f"O filtro {nome} deve ser true ou false.")
            return valor == "true"

        def filtros():
            return {"de": parametro("de"), "ate": parametro("ate"), "usuario": parametro("usuario"), "caso_id": parametro("caso_id"),
                    "cliente_id": parametro("cliente_id"), "faturavel": booleano("faturavel"), "faturado": booleano("faturado")}

        try:
            partes = resto.split("/") if resto else []
            if not partes:
                if metodo == "GET":
                    itens = repo.listar(**filtros())
                    await _json(send, 200, {"horas": itens, "totais": repo.totais(itens)})
                    return
                if metodo == "POST":
                    dados = await self._corpo_json(receive, send)
                    if dados is None:
                        return
                    dono = usuario
                    if dados.get("usuario") not in (None, usuario):
                        if not administrador:
                            raise horas.ProibidoHoras("Só um administrador lança horas em nome de outra pessoa.")
                        dono = str(dados["usuario"])
                        if dono not in self.registro.carregar():
                            raise LookupError("Usuário não encontrado.")
                    criado = repo.criar(caso_id=dados.get("caso_id"), usuario=dono,
                                        data=dados.get("data") or agora().astimezone(horas.BRASILIA).date().isoformat(),
                                        minutos=dados.get("minutos"), descricao=dados.get("descricao"),
                                        faturavel=dados.get("faturavel", True), valor_hora=dados.get("valor_hora"), agora=agora)
                    await _json(send, 201, {"horas": criado})
                    return
            elif len(partes) == 1 and partes[0].isdigit():
                horas_id = int(partes[0])
                if metodo == "PATCH":
                    dados = await self._corpo_json(receive, send)
                    if dados is not None:
                        await _json(send, 200, {"horas": repo.atualizar(horas_id, dados, usuario, administrador, agora)})
                    return
                if metodo == "DELETE":
                    repo.excluir(horas_id, usuario, administrador)
                    await _json(send, 200, {"excluido": True})
                    return
            elif partes == ["relatorio"] and metodo == "GET":
                await _json(send, 200, repo.relatorio(**filtros()))
                return
            elif partes[0] == "tarifas":
                if len(partes) == 1 and metodo == "GET":
                    await _json(send, 200, {"tarifas": repo.listar_tarifas() if administrador else {usuario: v for u, v in repo.listar_tarifas().items() if u == usuario},
                                            "administrador": administrador})
                    return
                if len(partes) == 2 and metodo == "PUT":
                    if not administrador:
                        raise horas.ProibidoHoras("Só um administrador define o valor por hora.")
                    alvo = unquote(partes[1])
                    if alvo not in self.registro.carregar():
                        raise LookupError("Usuário não encontrado.")
                    dados = await self._corpo_json(receive, send)
                    if dados is not None:
                        await _json(send, 200, {"usuario": alvo, "valor_hora": repo.definir_tarifa(alvo, dados.get("valor_hora"), agora)})
                    return
            elif partes[0] == "cronometro":
                if len(partes) == 1 and metodo == "GET":
                    await _json(send, 200, {"cronometro": repo.cronometro(usuario)})
                    return
                if len(partes) == 1 and metodo == "POST":
                    dados = await self._corpo_json(receive, send)
                    if dados is not None:
                        await _json(send, 201, {"cronometro": repo.iniciar_cronometro(usuario, dados.get("caso_id"), dados.get("descricao"), agora)})
                    return
                if len(partes) == 1 and metodo == "DELETE":
                    await _json(send, 200, {"descartado": repo.descartar_cronometro(usuario)})
                    return
                if partes == ["cronometro", "parar"] and metodo == "POST":
                    dados = await self._corpo_json(receive, send)
                    if dados is not None:
                        await _json(send, 200, {"horas": repo.parar_cronometro(usuario, dados.get("faturavel", True), agora)})
                    return
            elif partes == ["faturar"] and metodo == "POST":
                dados = await self._corpo_json(receive, send)
                if dados is not None:
                    await _json(send, 200, repo.faturar(dados.get("ids"), usuario, self.gestao, dados.get("vencimento"), dados.get("descricao"), agora))
                return
        except horas.ConflitoHoras as erro:
            await _json(send, 409, _erro(str(erro)))
            return
        except ValueError as erro:
            await _json(send, 400, _erro(str(erro)))
            return
        except LookupError as erro:
            await _json(send, 404, _erro(str(erro.args[0]) if erro.args else "Não encontrado."))
            return
        except PermissionError as erro:
            await _json(send, 403, _erro(str(erro)))
            return
        conhecida = not partes or partes[0].isdigit() or partes[0] in ("relatorio", "tarifas", "cronometro", "faturar")
        await _responder(send, 405 if conhecida else 404, b"Metodo nao permitido" if conhecida else b"Nao encontrado")

    async def _contratos_honorarios(self, scope, receive, send, resto: str) -> None:
        """Contratos de honorários: GET/POST /contratos-honorarios, POST /contratos-honorarios/previa,
        GET/PATCH /contratos-honorarios/<id>, POST .../<id>/ativar|cancelar|encerrar."""
        repo = contratos_honorarios.Repositorio(self.gestao.caminho, self.gestao)
        usuario, metodo = scope["usuario"], scope.get("method")
        consulta = parse_qs((scope.get("query_string") or b"").decode("utf-8", "ignore"))
        partes = resto.split("/") if resto else []
        try:
            if not partes:
                if metodo == "GET":
                    cliente_id = (consulta.get("cliente_id") or [None])[0] or None
                    situacao = (consulta.get("situacao") or [None])[0] or None
                    await _json(send, 200, {"contratos": repo.listar(cliente_id, situacao)})
                    return
                if metodo == "POST":
                    dados = await self._corpo_json(receive, send)
                    if dados is not None:
                        await _json(send, 201, {"contrato": repo.criar(dados, usuario)})
                    return
            elif partes == ["previa"] and metodo == "POST":
                dados = await self._corpo_json(receive, send)
                if dados is not None:
                    await _json(send, 200, {"parcelas": repo.previa(dados)})
                return
            elif len(partes) == 1 and partes[0]:
                contrato_id = partes[0]
                if metodo == "GET":
                    await _json(send, 200, {"contrato": repo.obter(contrato_id)})
                    return
                if metodo == "PATCH":
                    dados = await self._corpo_json(receive, send)
                    if dados is not None:
                        await _json(send, 200, {"contrato": repo.atualizar(contrato_id, dados)})
                    return
            elif len(partes) == 2 and partes[0] and metodo == "POST":
                contrato_id, acao = partes
                if acao == "ativar":
                    await _json(send, 200, {"contrato": repo.ativar(contrato_id, usuario)})
                    return
                if acao == "cancelar":
                    resultado = repo.cancelar(contrato_id)
                    await _json(send, 200, {**resultado, "contrato": repo.obter(contrato_id)})
                    return
                if acao == "encerrar":
                    await _json(send, 200, {"contrato": repo.encerrar(contrato_id)})
                    return
        except contratos_honorarios.ConflitoContrato as erro:
            await _json(send, 409, _erro(str(erro)))
            return
        except LookupError as erro:
            await _json(send, 404, _erro(str(erro.args[0]) if erro.args else "Não encontrado."))
            return
        except ValueError as erro:
            await _json(send, 400, _erro(str(erro)))
            return
        except PermissionError as erro:
            await _json(send, 403, _erro(str(erro)))
            return
        conhecida = not partes or partes == ["previa"] or (partes[0] and (
            len(partes) == 1 or (len(partes) == 2 and partes[1] in ("ativar", "cancelar", "encerrar"))))
        await _responder(send, 405 if conhecida else 404, b"Metodo nao permitido" if conhecida else b"Nao encontrado")

    async def _tipos_prazo(self, scope, receive, send, tipo_id: str) -> None:
        """Tipos de prazo: GET /tipos-prazo[/<id>], POST /tipos-prazo,
        PATCH /tipos-prazo/<id>, DELETE /tipos-prazo/<id>."""
        repo = regras_prazo.Repositorio(self.gestao.caminho)
        metodo = scope.get("method")
        try:
            if metodo == "GET":
                if not tipo_id:
                    await _json(send, 200, {"tipos": repo.listar_tipos()})
                    return
                tipo = repo.obter_tipo(tipo_id)
                await _json(send, 200 if tipo else 404,
                            {"tipo": tipo} if tipo else _erro("Tipo de prazo não encontrado."))
                return
            if metodo == "POST" and not tipo_id:
                dados = await self._corpo_json(receive, send)
                if dados is not None:
                    await _json(send, 201, {"tipo": repo.criar_tipo(dados, scope.get("usuario"))})
                return
            if metodo == "PATCH" and tipo_id:
                dados = await self._corpo_json(receive, send)
                if dados is None:
                    return
                tipo = repo.atualizar_tipo(tipo_id, dados)
                await _json(send, 200 if tipo else 404,
                            {"tipo": tipo} if tipo else _erro("Tipo de prazo não encontrado."))
                return
            if metodo == "DELETE" and tipo_id:
                try:
                    achou = repo.excluir_tipo(tipo_id)
                except ValueError as erro:
                    await _json(send, 409, _erro(str(erro)))
                    return
                await _json(send, 200 if achou else 404,
                            {"excluido": True} if achou else _erro("Tipo de prazo não encontrado."))
                return
        except ValueError as erro:
            await _json(send, 400, _erro(str(erro)))
            return
        await _responder(send, 405, b"Metodo nao permitido")

    async def _regras_prazo(self, scope, receive, send, resto: str) -> None:
        """Regras de prazo: GET/POST /regras-prazo, GET/PATCH/DELETE /regras-prazo/<id>,
        POST /regras-prazo/previa e POST /regras-prazo/padroes."""
        repo = regras_prazo.Repositorio(self.gestao.caminho)
        metodo = scope.get("method")
        try:
            if resto == "previa":
                if metodo != "POST":
                    await _responder(send, 405, b"Metodo nao permitido")
                    return
                dados = await self._corpo_json(receive, send)
                if dados is not None:
                    await _json(send, 200, {"leitura": regras_prazo.compilar(dados.get("palavras")).descrever()})
                return
            if resto == "padroes":
                if metodo != "POST":
                    await _responder(send, 405, b"Metodo nao permitido")
                    return
                resultado = regras_prazo.semear_padroes(self.gestao.caminho, usuario=scope.get("usuario") or "padrão")
                await _json(send, 200, resultado)
                return
            if metodo == "GET":
                if not resto:
                    await _json(send, 200, {"regras": repo.listar_regras()})
                    return
                regra = repo.obter_regra(resto)
                await _json(send, 200 if regra else 404,
                            {"regra": regra} if regra else _erro("Regra de prazo não encontrada."))
                return
            if metodo == "POST" and not resto:
                dados = await self._corpo_json(receive, send)
                if dados is not None:
                    await _json(send, 201, {"regra": repo.criar_regra(dados, scope.get("usuario"))})
                return
            if metodo == "PATCH" and resto:
                dados = await self._corpo_json(receive, send)
                if dados is None:
                    return
                regra = repo.atualizar_regra(resto, dados)
                await _json(send, 200 if regra else 404,
                            {"regra": regra} if regra else _erro("Regra de prazo não encontrada."))
                return
            if metodo == "DELETE" and resto:
                achou = repo.excluir_regra(resto)
                await _json(send, 200 if achou else 404,
                            {"excluido": True} if achou else _erro("Regra de prazo não encontrada."))
                return
        except ValueError as erro:
            await _json(send, 400, _erro(str(erro)))
            return
        await _responder(send, 405, b"Metodo nao permitido")

    async def _regras_prazo_do_caso(self, scope, receive, send, caso_id: str, resto: str) -> None:
        """POST /casos/<id>/regras-prazo/sugestoes: regras que casam com o processo e o evento.
        POST .../<regra>/aplicar: cria UM prazo já revisado pela pessoa.
        POST .../<regra>/dispensar: não sugerir esta regra para este evento."""
        metodo = scope.get("method")
        if metodo != "POST":
            await _responder(send, 405, b"Metodo nao permitido")
            return
        repo = regras_prazo.Repositorio(self.gestao.caminho)
        partes = resto.split("/") if resto else []
        if partes == ["sugestoes"]:
            if self.gestao.obter_caso(caso_id) is None:
                await _json(send, 404, _erro("Processo não encontrado."))
                return
            dados = await self._corpo_json(receive, send)
            if dados is None:
                return
            try:
                sugestoes = repo.sugestoes(caso_id, dados)
            except ValueError as erro:
                await _json(send, 400, _erro(str(erro)))
                return
            await _json(send, 200 if sugestoes is not None else 404,
                        {"sugestoes": sugestoes} if sugestoes is not None else _erro("Processo não encontrado."))
            return
        if len(partes) != 2 or partes[1] not in ("aplicar", "dispensar"):
            await _responder(send, 404, b"Nao encontrado")
            return
        regra_id, acao = partes
        regra = repo.obter_regra(regra_id)
        if regra is None or self.gestao.obter_caso(caso_id) is None:
            await _json(send, 404, _erro("Regra ou processo não encontrado."))
            return
        dados = await self._corpo_json(receive, send)
        if dados is None:
            return
        usuario = scope.get("usuario")
        origem, origem_id = dados.get("origem"), dados.get("origem_id")
        if origem not in regras_prazo.ORIGENS:
            await _json(send, 400, _erro("A origem deve ser publicacao ou movimento."))
            return
        if not isinstance(origem_id, str) or not origem_id.strip():
            await _json(send, 400, _erro("Informe o identificador do evento."))
            return
        origem_id = origem_id.strip()
        if acao == "dispensar":
            try:
                decidiu = repo.reservar(regra_id, origem, origem_id, caso_id, "dispensado", usuario)
            except ValueError as erro:
                await _json(send, 400, _erro(str(erro)))
                return
            if not decidiu:
                await _json(send, 409, _erro("Esta regra já foi aplicada ou dispensada para este evento."))
                return
            await _json(send, 200, {"dispensado": True})
            return
        titulo = " ".join(str(dados.get("titulo") or "").split())
        if not titulo or len(titulo) > 200:
            await _json(send, 400, _erro("Informe o título do prazo (até 200 caracteres)."))
            return
        data = dados.get("data")
        try:
            datetime.strptime(str(data), "%Y-%m-%d")
        except ValueError:
            await _json(send, 400, _erro("Informe a data do prazo no formato AAAA-MM-DD."))
            return
        observacoes = dados.get("observacoes")
        if observacoes is not None and not isinstance(observacoes, str):
            await _json(send, 400, _erro("Informe as observações como texto."))
            return
        observacoes = " ".join((observacoes or "").split()) \
            or f"Sugerido pela regra “{regra['nome']}”. Confira antes de cumprir."
        try:
            reservou = repo.reservar(regra_id, origem, origem_id, caso_id, "aplicado", usuario)
        except ValueError as erro:
            await _json(send, 400, _erro(str(erro)))
            return
        if not reservou:
            await _json(send, 409, _erro("Esta regra já foi aplicada ou dispensada para este evento."))
            return
        origem_djen_hash = None
        if origem == "publicacao":
            pub = self.publicacoes.obter(origem_id)
            if pub is not None and pub.get("caso_id") == caso_id:
                origem_djen_hash = origem_id
        try:
            atividade = self.gestao.criar_atividade(
                caso_id, "prazo", titulo, data, None, observacoes, lambda: datetime.now(timezone.utc),
                origem_djen_hash=origem_djen_hash)
        except Exception:
            log.exception("Regra de prazo: falha ao criar o prazo (processo %s, regra %s)", caso_id, regra_id)
            try:
                repo.liberar(regra_id, origem, origem_id)
            except Exception:
                log.exception("Regra de prazo: não foi possível liberar a decisão (processo %s, regra %s)",
                              caso_id, regra_id)
            await _json(send, 500, _erro("Não foi possível criar o prazo. Nada foi criado; tente de novo."))
            return
        await _json(send, 201, {"atividade": atividade})

    async def _rascunhos(self, scope, send, caminho: str) -> None:
        """Processos criados sozinhos a partir de publicações, a confirmar.
        GET /rascunhos; POST /rascunhos/<id>/confirmar; POST /rascunhos/<id>/descartar. Toda a equipe vê e decide."""
        auto = autocadastro.Autocadastro(self.gestao.caminho)
        metodo = scope.get("method")
        if caminho == "/rascunhos" and metodo == "GET":
            lista = auto.listar(self.gestao)
            await _json(send, 200, {"rascunhos": lista, "total": len(lista)})
            return
        partes = caminho.strip("/").split("/")
        if len(partes) == 3 and metodo == "POST" and partes[2] in ("confirmar", "descartar"):
            feito = auto.confirmar(self.gestao, partes[1]) if partes[2] == "confirmar" else auto.descartar(self.gestao, partes[1])
            if not feito:
                await _json(send, 404, _erro("Rascunho não encontrado (talvez já tenha sido confirmado ou descartado)."))
                return
            await _json(send, 200, {"ok": True})
            return
        await _responder(send, 404, b"Nao encontrado")

    async def _sugestao_responsavel(self, scope, send) -> None:
        """GET /responsaveis/sugestao?publicacao=<hash>&cliente_id=<id>: quem as regras indicam como responsável (ou {}).
        Serve só de sugestão para os formulários; não grava nada."""
        if not automacoes.Repositorio(self.gestao.caminho).ativa("responsavel_regras"):
            await _json(send, 200, {})
            return
        consulta = parse_qs((scope.get("query_string") or b"").decode("latin-1"))
        hash_pub = (consulta.get("publicacao") or [""])[0]
        cliente_id = (consulta.get("cliente_id") or [""])[0]
        publicacao = self.publicacoes.obter(hash_pub) if hash_pub and self.publicacoes is not None else None
        nomes = {c["id"]: c.get("nome") for c in self.gestao.listar_clientes()}
        contexto = (regras_responsavel.contexto_da_publicacao(
            self.registro_monitoramentos, publicacao, _assunto_da_publicacao((publicacao.get("dados") or {}).get("texto")),
            [cliente_id] if cliente_id else [], nomes) if publicacao and self.registro_monitoramentos is not None
            else {"cliente_ids": [cliente_id] if cliente_id else [], "cliente_nomes": nomes})
        resultado = regras_responsavel.resolver_responsavel(
            contexto, regras_responsavel.Regras(self.gestao.caminho).listar(), set(self.registro.ativos()))
        await _json(send, 200, {"responsavel": resultado["responsavel"], "motivo": resultado["motivo"]} if resultado else {})

    async def _aviso_processo_parado(self, scope, receive, send, caso_id: str, usuario: str | None) -> None:
        """GET/PUT /casos/<id>/aviso-processo-parado: se a rotina "Processo parado" avisa sobre este processo.
        PUT {silenciado: true|false} liga ou desliga o silêncio (reversível); qualquer pessoa com acesso ao processo pode."""
        metodo = scope.get("method")
        if metodo not in ("GET", "PUT"):
            await _json(send, 405, _erro("Método não permitido."))
            return
        if self.gestao.obter_caso(caso_id) is None:
            await _json(send, 404, _erro("Processo não encontrado."))
            return
        config = automacoes.Repositorio(self.gestao.caminho)
        if metodo == "PUT":
            dados = await self._corpo_json(receive, send)
            if dados is None:
                return
            if not isinstance(dados.get("silenciado"), bool):
                await _json(send, 400, _erro("Informe silenciado como verdadeiro ou falso."))
                return
            config.silenciar("processo_parado", caso_id, usuario or "", dados["silenciado"])
        estado = config.estado("processo_parado")
        await _json(send, 200, {"silenciado": caso_id in config.silenciados("processo_parado"),
                                "rotina_ativa": estado["ativo"], "dias": estado["parametros"]["dias"]})

    async def _caso_polos(self, scope, receive, send, caso_id: str) -> None:
        """PUT /casos/<id>/polos: {cliente_id, polo}. Corrige o polo de um cliente no processo
        (ativo, passivo ou terceiro); polo vazio volta ao polo deduzido da capa e das publicações."""
        if scope.get("method") != "PUT":
            await _responder(send, 405, b"Metodo nao permitido")
            return
        corpo = await _ler_corpo(receive)
        try:
            dados = json.loads((corpo or b"").decode("utf-8") or "{}")
        except (ValueError, UnicodeDecodeError):
            await _json(send, 400, _erro("JSON inválido."))
            return
        cliente_id = str(dados.get("cliente_id") or "").strip()
        polo = str(dados.get("polo") or "").strip().lower() or None
        agora = lambda: datetime.now(timezone.utc)
        trocados = False
        try:
            ok = self.gestao.definir_polo(caso_id, cliente_id, polo, agora)
            antigo = self.gestao.obter_cliente(cliente_id) if ok else None
            if ok and polo in ("ativo", "passivo") and (antigo or {}).get("nome", "").strip().lower() == "pendente":
                # "Pendente" escolhe um polo: as partes desse polo na capa viram contatos (clientes) do processo.
                caso = self.gestao.obter_caso(caso_id) or {}
                excecoes = nomes_mod.Nomes(self.gestao.caminho).excecoes()
                nomes = list(dict.fromkeys(
                    nomes_mod.normalizar(p["nome"].strip(), excecoes)
                    for n in caso.get("processos") or []
                    for p in (self.gestao.obter_capa_processo(caso_id, n) or {}).get("partes") or []
                    if (p.get("nome") or "").strip() and polos_mod.polo_da_parte(p.get("polo")) == polo))
                novos = [i for n in nomes if (i := _resolver_cliente_id(self.gestao, {"cliente_novo": {"nome": n}})[0])]
                if novos and self.gestao.substituir_cliente_do_caso(caso_id, cliente_id, novos):
                    trocados = True
                    for novo in novos:
                        self.gestao.definir_polo(caso_id, novo, polo, agora)
        except ValueError as e:
            await _json(send, 400, _erro(str(e)))
            return
        if not ok:
            await _json(send, 404, _erro("Processo ou cliente do processo não encontrado."))
            return
        await _json(send, 200, {"polos": (self.gestao.obter_caso(caso_id) or {}).get("polos", []), "clientes_trocados": trocados})

    async def _caso_detalhe(self, scope, receive, send, caso_id: str):
        """GET /casos/<id>: o caso com sua linha do tempo.
        PATCH /casos/<id>: atualiza campos cadastrais e partes.
        DELETE /casos/<id>: exclui o caso."""
        metodo = scope.get("method")
        if not caso_id or metodo not in ("GET", "PATCH", "DELETE"):
            await _responder(send, 404, b"Nao encontrado")
            return
        if metodo == "DELETE":
            try:
                excluiu = self.gestao.excluir_caso(caso_id)
            except _db.ConflitoAgenda as erro:
                await _json(send, 409, _erro(str(erro)))
                return
            except sqlite3.IntegrityError:
                # Algum registro ainda aponta para o processo: avisa em vez de devolver um erro genérico de servidor.
                log.exception("Exclusão do processo %s recusada pelo banco (chave estrangeira)", caso_id)
                await _json(send, 409, _erro("Este processo ainda tem registros ligados a ele e não pode ser excluído. Exclua ou mova esses registros primeiro."))
                return
            if not excluiu:
                await _json(send, 404, _erro("Caso não encontrado."))
                return
            await _json(send, 200, {"excluido": True})
            return
        if metodo == "PATCH":
            corpo = await _ler_corpo(receive)
            if corpo is None:
                await _json(send, 413, _erro("O conteúdo enviado passou do limite de 64 KB. Encurte o texto e tente de novo."))
                return
            try:
                dados = json.loads((corpo or b"").decode("utf-8") or "{}")
            except (ValueError, UnicodeDecodeError):
                await _json(send, 400, _erro("JSON inválido."))
                return
            atual = self.gestao.obter_caso(caso_id)
            if atual is None:
                await _json(send, 404, _erro("Caso não encontrado."))
                return
            # PATCH de Partes e Cadastro envia somente os campos da respectiva aba.
            dados = {**atual, **dados}
            numeros = dados.get("numeros_processo")
            if numeros is not None:
                try:
                    numeros = _db.normalizar_numero_processo(numeros)
                except ValueError as erro:
                    await _json(send, 400, _erro(str(erro)))
                    return
            acesso = dados.get("acesso")
            if acesso and acesso not in RegistroClientesCasos._ACESSOS_VALIDOS:
                await _json(send, 400, _erro(f"Acesso inválido: use um entre {RegistroClientesCasos._ACESSOS_VALIDOS}."))
                return
            caso = self.gestao.atualizar_caso(
                caso_id,
                titulo=dados.get("titulo"),
                responsavel=dados.get("responsavel"),
                acao=dados.get("acao"),
                foro=dados.get("foro"),
                autor=dados.get("autor"),
                reu=dados.get("reu"),
                advogados=dados.get("advogados"),
                numeros_processo=numeros,
                desfecho=dados.get("desfecho"),
                pasta=dados.get("pasta"),
                acesso=acesso,
            )
            if caso is None:
                await _json(send, 404, _erro("Caso não encontrado."))
                return
            await _json(send, 200, caso)
            return
        caso = self.gestao.obter_caso(caso_id)
        if caso is None:
            await _json(send, 404, _erro("Caso não encontrado."))
            return
        aplicacao = regras_responsavel.Regras(self.gestao.caminho).aplicacao(caso_id)
        await _json(send, 200, {**caso, "eventos": self.gestao.eventos_do_caso(caso_id),
                                "contagens": self.gestao.contagens_caso(caso_id),
                                # Só mostra "definido por regra" enquanto o responsável é o que a regra definiu.
                                "responsavel_regra": aplicacao if aplicacao and aplicacao["responsavel"] == caso.get("responsavel") else None})

    async def _lancamentos(self, scope, receive, send) -> None:
        """GET /lancamentos: lista todos os lançamentos financeiros.
        POST /lancamentos: cria um lançamento (fase 1: só tipo HONORARIO tem tela no painel)."""
        metodo = scope.get("method")
        if metodo == "GET":
            await _json(send, 200, {"lancamentos": self.gestao.listar_lancamentos()})
            return
        if metodo != "POST":
            await _responder(send, 405, b"Metodo nao permitido")
            return
        corpo = await _ler_corpo(receive)
        if corpo is None:
            await _json(send, 413, _erro("O conteúdo enviado passou do limite de 64 KB. Encurte o texto e tente de novo."))
            return
        try:
            dados = json.loads((corpo or b"").decode("utf-8") or "{}")
        except (ValueError, UnicodeDecodeError):
            await _json(send, 400, _erro("JSON inválido."))
            return
        vencimento = (dados.get("vencimento") or "").strip()
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", vencimento):
            await _json(send, 400, _erro("Informe a data de vencimento (AAAA-MM-DD)."))
            return
        try:
            valor = float(dados.get("valor"))
        except (TypeError, ValueError):
            await _json(send, 400, _erro("Informe o valor (número)."))
            return
        if valor <= 0:
            await _json(send, 400, _erro("O valor deve ser maior que zero."))
            return
        descricao = (dados.get("descricao") or "").strip()
        if not descricao:
            await _json(send, 400, _erro("Informe a descrição."))
            return
        responsavel = (dados.get("responsavel") or "").strip()
        if not responsavel:
            await _json(send, 400, _erro("Informe o responsável."))
            return
        caso_id = (dados.get("caso_id") or "").strip() or None
        if caso_id and self.gestao.obter_caso(caso_id) is None:
            await _json(send, 400, _erro("Selecione um processo/caso válido."))
            return
        cliente_id = (dados.get("cliente_id") or "").strip()
        if self.gestao.obter_cliente(cliente_id) is None:
            await _json(send, 400, _erro("Selecione um cliente válido."))
            return
        tipo = (dados.get("tipo") or "HONORARIO").strip().upper()
        if tipo not in self.gestao.TIPOS_LANCAMENTO:
            await _json(send, 400, _erro("Tipo inválido (use " + ", ".join(self.gestao.TIPOS_LANCAMENTO) + ")."))
            return
        # Custas e repasses são saídas; honorários, receitas. "Outro" aceita as duas direções.
        padrao = {"CUSTAS": "DESPESA", "REPASSE": "DESPESA"}.get(tipo, "RECEITA")
        direcao = (dados.get("direcao") or padrao).strip().upper()
        if direcao not in ("RECEITA", "DESPESA"):
            await _json(send, 400, _erro("Direção inválida (use RECEITA ou DESPESA)."))
            return
        if tipo in ("REPASSE",) and direcao != "DESPESA" or tipo in ("HONORARIO", "EXITO") and direcao != "RECEITA":
            await _json(send, 400, _erro("Esse tipo de lançamento não aceita essa direção."))
            return
        try:
            parcelas = int(dados.get("parcelas") or 1)
        except (TypeError, ValueError):
            await _json(send, 400, _erro("Informe o número de parcelas."))
            return
        favorecido = (dados.get("favorecido") or "").strip()[:200] or None
        if tipo == "REPASSE" and not favorecido:
            await _json(send, 400, _erro("Informe a quem o repasse será feito."))
            return
        try:
            lancamento = self.gestao.criar_lancamento(
                tipo=tipo, vencimento=vencimento, valor=valor, descricao=descricao,
                recorrente=bool(dados.get("recorrente")), caso_id=caso_id, cliente_id=cliente_id,
                responsavel=responsavel, agora=lambda: datetime.now(timezone.utc), direcao=direcao,
                parcelas=parcelas, reembolsavel=bool(dados.get("reembolsavel")) and tipo == "CUSTAS",
                favorecido=favorecido, origem_id=(dados.get("origem_id") or "").strip() or None,
            )
        except ValueError as e:
            await _json(send, 400, _erro(str(e)))
            return
        await _json(send, 201, lancamento)

    async def _financeiro_resumo(self, scope, send) -> None:
        """GET /lancamentos/resumo[?hoje=AAAA-MM-DD]: situação por processo (honorários, custas,
        repasses, saldo) e inadimplência (por faixa de atraso e por cliente)."""
        if scope.get("method") != "GET":
            await _responder(send, 405, b"Metodo nao permitido")
            return
        hoje = (dict(_query(scope)).get("hoje") or "").strip() or datetime.now(timezone.utc).date().isoformat()
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", hoje):
            await _json(send, 400, _erro("Data inválida (AAAA-MM-DD)."))
            return
        lancamentos = self.gestao.listar_lancamentos()
        await _json(send, 200, {
            "hoje": hoje, "processos": financeiro_juridico.por_processo(lancamentos, hoje),
            "inadimplencia": financeiro_juridico.inadimplencia(lancamentos, hoje),
        })

    async def _lancamento_reembolso(self, scope, receive, send, lancamento_id: str) -> None:
        """POST /lancamentos/<id>/reembolso: cobra do cliente o reembolso de uma custa reembolsável
        (cria a receita vinculada à custa; uma custa só gera um reembolso)."""
        if scope.get("method") != "POST":
            await _responder(send, 405, b"Metodo nao permitido")
            return
        custa = self.gestao.obter_lancamento(lancamento_id)
        if custa is None:
            await _json(send, 404, _erro("Lançamento não encontrado."))
            return
        if custa["tipo"] != "CUSTAS" or custa["direcao"] != "DESPESA" or not custa["reembolsavel"]:
            await _json(send, 400, _erro("Só custas marcadas como reembolsáveis geram cobrança de reembolso."))
            return
        if any(l.get("origem_id") == custa["id"] and l["direcao"] == "RECEITA" for l in self.gestao.listar_lancamentos()):
            await _json(send, 409, _erro("O reembolso desta custa já foi cobrado."))
            return
        corpo = await _ler_corpo(receive)
        try:
            dados = json.loads((corpo or b"").decode("utf-8") or "{}")
        except (ValueError, UnicodeDecodeError):
            await _json(send, 400, _erro("JSON inválido."))
            return
        vencimento = (dados.get("vencimento") or (datetime.now(timezone.utc).date() + timedelta(days=7)).isoformat()).strip()
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", vencimento):
            await _json(send, 400, _erro("Informe o vencimento (AAAA-MM-DD)."))
            return
        reembolso = self.gestao.criar_lancamento(
            tipo="CUSTAS", vencimento=vencimento, valor=custa["valor"], descricao=f"Reembolso de custas: {custa['descricao']}",
            recorrente=False, caso_id=custa["caso_id"], cliente_id=custa["cliente_id"], responsavel=custa["responsavel"],
            agora=lambda: datetime.now(timezone.utc), direcao="RECEITA", origem_id=custa["id"],
        )
        await _json(send, 201, reembolso)

    async def _lancamento_detalhe(self, scope, receive, send, lancamento_id: str) -> None:
        """DELETE /lancamentos/<id>: exclui um lançamento. PATCH /lancamentos/<id>: marca/
        desmarca como pago (recebido, se direção RECEITA; pago, se DESPESA)."""
        metodo = scope.get("method")
        if not lancamento_id or metodo not in ("DELETE", "PATCH"):
            await _responder(send, 404, b"Nao encontrado")
            return
        if metodo == "DELETE":
            excluiu = self.gestao.excluir_lancamento(lancamento_id)
            await _json(send, 200 if excluiu else 404, {"excluido": excluiu})
            return
        corpo = await _ler_corpo(receive)
        if corpo is None:
            await _json(send, 413, _erro("O conteúdo enviado passou do limite de 64 KB. Encurte o texto e tente de novo."))
            return
        try:
            dados = json.loads((corpo or b"").decode("utf-8") or "{}")
        except (ValueError, UnicodeDecodeError):
            await _json(send, 400, _erro("JSON inválido."))
            return
        pago_em = (dados.get("pago_em") or "").strip() or None
        if pago_em and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", pago_em):
            await _json(send, 400, _erro("Data do pagamento inválida (AAAA-MM-DD)."))
            return
        lancamento = self.gestao.atualizar_lancamento_pago(lancamento_id, bool(dados.get("pago")), pago_em)
        if lancamento is None:
            await _json(send, 404, _erro("Lançamento não encontrado."))
            return
        await _json(send, 200, lancamento)

    async def _lancamento_cobranca(self, scope, receive, send, lancamento_id: str) -> None:
        """POST /lancamentos/<id>/cobranca: emite um boleto no Asaas para o lançamento, com o
        valor/vencimento/descrição já cadastrados, e guarda o id da cobrança gerada."""
        config = _asaas_config()
        if config is None:
            await _json(send, 404, _erro("Integração Asaas não configurada (falta a API key no servidor)."))
            return
        if scope.get("method") != "POST":
            await _responder(send, 405, b"Metodo nao permitido")
            return
        url_base, api_key = config
        lancamento = self.gestao.obter_lancamento(lancamento_id)
        if lancamento is None:
            await _json(send, 404, _erro("Lançamento não encontrado."))
            return
        if lancamento["pago"]:
            await _json(send, 400, _erro("Lançamento já está pago; não é possível gerar cobrança."))
            return
        if lancamento.get("asaas_cobranca_id"):
            await _json(send, 409, _erro("Este lançamento já tem uma cobrança gerada."))
            return
        cliente_registro = self.gestao.obter_cliente(lancamento["cliente_id"])
        if cliente_registro is None or not cliente_registro.get("cpf_cnpj"):
            await _json(send, 400, _erro("Cadastre o CPF/CNPJ do cliente antes de emitir cobrança."))
            return
        try:
            async with _cliente(20) as http_cliente:
                customer_id = await self._asaas_customer_id(http_cliente, url_base, api_key, cliente_registro)
                cobranca = await asaas_integracao.criar_cobranca(
                    http_cliente, url_base, api_key, customer_id, lancamento["vencimento"],
                    billing_type="BOLETO", descricao=lancamento["descricao"], valor=lancamento["valor"],
                )
        except asaas_integracao.ErroAsaas as erro:
            log.warning("Falha ao criar cobrança Asaas para o lançamento %s: %s", lancamento_id, erro)
            await _json(send, 400, _erro(f"Falha ao criar cobrança: {erro}"))
            return
        self.gestao.definir_cobranca_lancamento(lancamento_id, cobranca["id"])
        await _json(send, 201, cobranca)

    async def _atividades_globais(self, scope, send) -> None:
        """GET /atividades: atividades de todos os processos (tela Atividades).
        Parâmetros: situacao (abertas|concluidas|todas), tipo, responsavel (login; "__sem__" = sem
        responsável), responsavel_processo, busca. Cada item traz `caso` (id, título,
        responsável, números), `checklist` ({total, concluidos} ou null) e `agenda` (vínculo do
        usuário com a agenda Google, se houver)."""
        if scope.get("method") != "GET":
            await _responder(send, 405, b"Metodo nao permitido")
            return
        parametros = dict(_query(scope))
        situacao = parametros.get("situacao") or "abertas"
        if situacao not in ("abertas", "concluidas", "todas"):
            await _json(send, 400, _erro("Situação inválida: use abertas, concluidas ou todas."))
            return
        tipo = (parametros.get("tipo") or "").strip() or None
        if tipo and tipo not in ("tarefa", "prazo", "audiencia", "reuniao", "outro"):
            await _json(send, 400, _erro("Tipo inválido."))
            return
        responsavel = (parametros.get("responsavel") or "").strip()[:120] or None
        periodo = {}
        for campo in ("de", "ate"):
            valor = (parametros.get(campo) or "").strip()
            if valor and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", valor):
                await _json(send, 400, _erro(f"Data inválida em '{campo}': use AAAA-MM-DD."))
                return
            periodo[campo] = valor or None
        atividades = self.gestao.listar_atividades_globais(
            situacao=situacao, tipo=tipo, **periodo,
            responsavel=None if responsavel == "__sem__" else responsavel, sem_responsavel=responsavel == "__sem__",
            responsavel_processo=(parametros.get("responsavel_processo") or "").strip()[:120] or None,
            busca=(parametros.get("busca") or "").strip()[:120] or None,
        )
        vinculos = {}
        for v in agenda_atividades.Repositorio(self.gestao.caminho).listar():
            if not self.integracoes or v.get("usuario") == scope.get("usuario"):
                vinculos[v["atividade_id"]] = agenda_atividades.resumo(v)
        for a in atividades:
            a["agenda"] = vinculos.get(a["id"])
        await _json(send, 200, {"atividades": atividades, "situacao": situacao})

    async def _atividades_do_caso(self, scope, receive, send, caso_id: str, aid: int | None):
        """GET /casos/<id>/atividades, POST /casos/<id>/atividades,
        PATCH /casos/<id>/atividades/<aid>, DELETE /casos/<id>/atividades/<aid>.
        Responsável vazio/null significa o usuário autenticado ("Eu mesmo").
        Omitir responsável no PATCH preserva a atribuição existente.
        """
        metodo = scope.get("method")
        if not caso_id:
            await _responder(send, 404, b"Nao encontrado")
            return
        if aid is None:
            if metodo == "GET":
                todos = agenda_atividades.Repositorio(self.gestao.caminho).listar(caso_id)
                vinculos = {v['atividade_id']: agenda_atividades.resumo(v) for v in todos if not self.integracoes or v['usuario'] == scope['usuario']}
                legados = {v['atividade_id'] for v in todos if self.integracoes and v['usuario'] is None}
                atividades = [{**a, 'agenda': vinculos.get(a['id']), 'agenda_institucional_anterior': a['id'] in legados} for a in self.gestao.listar_atividades(caso_id)]
                await _json(send, 200, {"atividades": atividades, "origem_djen_estruturada": True,
                                       "agenda_disponivel": bool(self.integracoes.google('calendar', scope['usuario']).obter_conexao() if self.integracoes else self._google_conectado()) and self._google_configurado()})
                return
            if metodo == "POST":
                corpo = await _ler_corpo(receive)
                if corpo is None:
                    await _json(send, 413, _erro("O conteúdo enviado passou do limite de 64 KB. Encurte o texto e tente de novo."))
                    return
                try:
                    dados = json.loads((corpo or b"").decode("utf-8") or "{}")
                except (ValueError, UnicodeDecodeError):
                    await _json(send, 400, _erro("JSON inválido."))
                    return
                if not isinstance(dados, dict):
                    await _json(send, 400, _erro("Informe um objeto JSON."))
                    return
                try:
                    origem = _origem_djen_da_atividade(dados, criando=True)
                except ValueError as erro:
                    await _json(send, 400, _erro(str(erro)))
                    return
                titulo = (dados.get("titulo") or "").strip()
                if not titulo:
                    await _json(send, 400, _erro("Informe o título da atividade."))
                    return
                # caso_id não tem mais FK (atividades sem processo): o processo precisa existir.
                if caso_id != _db.CASO_SEM_PROCESSO and self.gestao.obter_caso(caso_id) is None:
                    await _json(send, 404, _erro("Processo não encontrado."))
                    return
                responsavel = (dados.get("responsavel") or "").strip() or scope.get("usuario")
                if responsavel and self.registro is not None and responsavel not in self.registro.ativos():
                    await _json(send, 400, _erro("Responsável inválido."))
                    return
                try:
                    atividade = self.gestao.criar_atividade(
                        caso_id,
                        tipo=dados.get("tipo") or "tarefa",
                        titulo=titulo,
                        data=dados.get("data"),
                        hora=dados.get("hora"),
                        observacoes=dados.get("observacoes"),
                        responsavel=responsavel,
                        agora=lambda: datetime.now(timezone.utc), ator=scope.get("usuario"), **origem,
                    )
                except ValueError:
                    await _json(send, 404, _erro("Publicação de origem indisponível neste processo."))
                    return
                if responsavel and responsavel != scope.get("usuario"):
                    await self._avisar_atividade_delegada(responsavel, atividade)
                await _json(send, 201, atividade)
                return
            await _responder(send, 405, b"Metodo nao permitido")
            return
        if metodo == "PATCH":
            corpo = await _ler_corpo(receive)
            if corpo is None:
                await _json(send, 413, _erro("O conteúdo enviado passou do limite de 64 KB. Encurte o texto e tente de novo."))
                return
            try:
                dados = json.loads((corpo or b"").decode("utf-8") or "{}")
            except (ValueError, UnicodeDecodeError):
                await _json(send, 400, _erro("JSON inválido."))
                return
            if not isinstance(dados, dict):
                await _json(send, 400, _erro("Informe um objeto JSON."))
                return
            muda_responsavel = "responsavel" in dados
            try:
                origem = _origem_djen_da_atividade(dados, criando=False)
            except ValueError as erro:
                await _json(send, 400, _erro(str(erro)))
                return
            responsavel_antigo = None
            if muda_responsavel:
                novo_responsavel = (dados.get("responsavel") or "").strip() or scope.get("usuario")
                if not novo_responsavel:
                    await _json(send, 400, _erro("Não foi possível identificar o responsável. Selecione um usuário."))
                    return
                if novo_responsavel and self.registro is not None and novo_responsavel not in self.registro.ativos():
                    await _json(send, 400, _erro("Responsável inválido."))
                    return
                dados["responsavel"] = novo_responsavel
                atual = next((a for a in self.gestao.listar_atividades(caso_id) if a["id"] == aid), None)
                responsavel_antigo = atual["responsavel"] if atual else None
            try:
                if "data" in dados and dados["data"] is None and any(
                    v["atividade_id"] == aid and v["estado"] != "cancelado"
                    for v in agenda_atividades.Repositorio(self.gestao.caminho).listar(caso_id)
                ):
                    raise _db.ConflitoAgenda("Cancele o vínculo antes de remover a data da atividade.")
                atividade = self.gestao.atualizar_atividade(caso_id, aid, **{
                    k: v for k, v in dados.items()
                    if k in ("titulo", "tipo", "data", "hora", "status", "observacoes", "responsavel")
                }, ator=scope.get("usuario"), **origem)
            except _db.ConflitoAgenda as erro:
                await _json(send, 409, _erro(str(erro)))
                return
            except ValueError:
                await _json(send, 404, _erro("Publicação de origem indisponível neste processo."))
                return
            if atividade is None:
                await _json(send, 404, _erro("Atividade não encontrada."))
                return
            novo_responsavel = atividade.get("responsavel")
            if (muda_responsavel and novo_responsavel and novo_responsavel != responsavel_antigo
                    and novo_responsavel != scope.get("usuario")):
                await self._avisar_atividade_delegada(novo_responsavel, atividade)
            await _json(send, 200, atividade)
            return
        if metodo == "DELETE":
            try:
                excluiu = self.gestao.excluir_atividade(caso_id, aid)
            except _db.ConflitoAgenda as erro:
                await _json(send, 409, _erro(str(erro)))
                return
            await _json(send, 200 if excluiu else 404, {"excluido": excluiu})
            return
        await _responder(send, 405, b"Metodo nao permitido")

    async def _notificacoes(self, scope, receive, send, caminho):
        if self.gestao is None:
            await _json(send, 503, _erro("A central de notificações não está disponível neste servidor."))
            return
        repo = notificacoes.Repositorio(self.gestao.caminho)
        usuario = scope["usuario"]
        metodo = scope.get("method")
        try:
            if caminho == "/notificacoes" and metodo == "GET":
                parametros = dict(_query(scope))
                dados = repo.listar(usuario, limite=int(parametros.get("limite", "20")),
                                    estado=parametros.get("estado", "todas"), cursor=parametros.get("cursor"))
                await _json(send, 200, dados)
                return
            if caminho == "/notificacoes" and metodo == "PATCH":
                corpo = await _ler_corpo(receive)
                if corpo is None:
                    await _json(send, 413, _erro("O conteúdo enviado passou do limite de 64 KB. Encurte o texto e tente de novo."))
                    return
                try:
                    dados = json.loads(corpo.decode("utf-8"))
                except (ValueError, UnicodeDecodeError):
                    raise ValueError("JSON inválido.")
                if not isinstance(dados, dict) or set(dados) != {"lida"} or dados["lida"] is not True:
                    raise ValueError("Informe somente lida: true para marcar as notificações como lidas.")
                await _json(send, 200, repo.marcar_todas_lidas(usuario))
                return
            destino = re.fullmatch(r"/notificacoes/([0-9]{1,20})/destino", caminho)
            if destino and metodo == "GET":
                dados = repo.destino(usuario, destino[1])
                await _json(send, 200 if dados else 404, {"destino": dados} if dados else _erro("Notificação indisponível."))
                return
            item = re.fullmatch(r"/notificacoes/([0-9]{1,20})", caminho)
            if item and metodo == "PATCH":
                corpo = await _ler_corpo(receive)
                if corpo is None:
                    await _json(send, 413, _erro("O conteúdo enviado passou do limite de 64 KB. Encurte o texto e tente de novo."))
                    return
                try:
                    dados = json.loads(corpo.decode("utf-8"))
                except (ValueError, UnicodeDecodeError):
                    raise ValueError("JSON inválido.")
                if not isinstance(dados, dict) or set(dados) != {"lida"} or dados["lida"] is not True:
                    raise ValueError("Informe somente lida: true para marcar a notificação como lida.")
                marcada = repo.marcar_lida(usuario, item[1])
                await _json(send, 200 if marcada else 404, marcada or _erro("Notificação indisponível."))
                return
            await _json(send, 405 if caminho == "/notificacoes" or item or destino else 404,
                        _erro("Operação de notificação indisponível."))
        except ValueError as erro:
            await _json(send, 400, _erro(str(erro)))

    async def _ciencia_da_atividade(self, scope, send, caso_id, aid):
        """POST /casos/<id>/atividades/<aid>/ciencia: a pessoa confirma que está ciente do prazo.
        Idempotente: repetir devolve a primeira confirmação daquela data."""
        if scope.get("method") != "POST":
            await _responder(send, 405, b"Metodo nao permitido")
            return
        ciencia = self.gestao.confirmar_ciencia(caso_id, aid, scope["usuario"], lambda: datetime.now(timezone.utc))
        if ciencia is None:
            await _json(send, 404, _erro("Prazo não encontrado."))
            return
        await _json(send, 200, {"ciencia": ciencia})

    async def _agenda_da_atividade(self, scope, receive, send, caso_id, aid):
        """Agenda individual autenticada, com propriedade verificada em cada vínculo."""
        repo = agenda_atividades.Repositorio(self.gestao.caminho, scope['usuario'] if self.integracoes else None)
        registro_calendar = self.integracoes.google('calendar', scope['usuario']) if self.integracoes else self.registro_google
        metodo = scope.get("method")
        try:
            if metodo == "GET":
                if not any(a["id"] == aid for a in self.gestao.listar_atividades(caso_id)):
                    raise agenda_atividades.ErroAgenda("Atividade não encontrada.", 404)
                await _json(send, 200, {"agenda": agenda_atividades.resumo(repo.obter(caso_id, aid))})
                return
            if metodo not in ("POST", "PATCH", "DELETE"):
                await _responder(send, 405, b"Metodo nao permitido")
                return
            corpo = await _ler_corpo(receive)
            if corpo is None:
                await _json(send, 413, _erro("O conteúdo enviado passou do limite de 64 KB. Encurte o texto e tente de novo."))
                return
            try:
                dados = json.loads(corpo.decode("utf-8") or "{}")
            except (ValueError, UnicodeDecodeError):
                raise agenda_atividades.ErroAgenda("JSON inválido.", 400)
            if not isinstance(dados, dict):
                raise agenda_atividades.ErroAgenda("Informe um objeto JSON.", 400)
            caso_agenda = self.gestao.obter_caso(caso_id) or {}
            numero_agenda = (caso_agenda.get("processos") or [None])[0]
            atividade_agenda = next((a for a in self.gestao.listar_atividades(caso_id) if a["id"] == aid), None) or {}
            resumo_prazo = prazos_contraprova.resumo_memoria(atividade_agenda.get("observacoes"))
            descricao_agenda = "\n\n".join(filter(None, ["\n".join(resumo_prazo), "\n".join(filter(None, [
                f"Processo: {numero_agenda}" if numero_agenda else "",
                f"Abrir no AstraJus: {_base_publica(scope)}/radix/#/casos?id={caso_id}&aba=atividades&atividadeId={aid}",
            ]))]))
            async with _cliente(20) as http_cliente:
                if metodo == 'POST' and dados == {'reconciliar_institucional': True} and self.integracoes:
                    token, calendario = await agenda_atividades.conectar(registro_calendar, self.google_client_id, self.google_client_secret, http_cliente)
                    antigo = agenda_atividades.Repositorio(self.gestao.caminho).obter(caso_id, aid)
                    if not antigo or antigo['usuario'] is not None or antigo['calendario_id'] != calendario:
                        raise agenda_atividades.ErroAgenda('A conta conectada não corresponde ao vínculo institucional original.')
                    remoto = await google_integracao.obter_evento_vinculado(http_cliente, token, calendario, antigo['evento_id'])
                    agenda_atividades.conferir_identidade(antigo, remoto)
                    atual = repo.reconciliar_institucional(caso_id, aid, calendario)
                    await _json(send, 200, {'agenda': agenda_atividades.resumo(atual)})
                    return
                if metodo == "POST":
                    chave = dict(scope.get("headers") or []).get(b"idempotency-key", b"").decode("latin-1")
                    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", chave):
                        raise agenda_atividades.ErroAgenda("Informe uma Idempotency-Key válida.", 400)
                    pedido = agenda_atividades.assinatura_pedido(caso_id, aid, dados)
                    v = repo.por_chave(scope["usuario"], chave, pedido)
                    conexao = None
                    if not v:
                        if dados:
                            raise agenda_atividades.ErroAgenda("O vínculo usa data e título da atividade. Envie um objeto vazio.", 400)
                        atividade = next((a for a in self.gestao.listar_atividades(caso_id) if a["id"] == aid), None)
                        if not atividade:
                            raise agenda_atividades.ErroAgenda("Atividade não encontrada.", 404)
                        _db.validar_data_atividade_agenda(atividade["data"], atividade["hora"])
                        # Ler a identidade não cria recurso remoto; reservar antes do INSERT.
                        conexao = await agenda_atividades.conectar(registro_calendar, self.google_client_id, self.google_client_secret, http_cliente)
                        v = repo.reservar(caso_id, aid, conexao[1], scope["usuario"], chave, pedido)
                    await agenda_atividades.processar(repo, v["id"], registro_calendar, self.google_client_id, self.google_client_secret, http_cliente, conexao, descricao_agenda)
                else:
                    identificador = dados.get("vinculo_id")
                    versao = dados.get("versao")
                    if not isinstance(identificador, str) or type(versao) is not int or versao < 1:
                        raise agenda_atividades.ErroAgenda("Informe vínculo e versão válidos.", 400)
                    v = repo.obter(caso_id, aid, identificador)
                    if not v:
                        raise agenda_atividades.ErroAgenda("Vínculo não encontrado.", 404)
                    if metodo == "DELETE":
                        v = repo.cancelar(caso_id, aid, identificador, versao)
                    else:
                        if dados.get("comando") not in ("usar_data_da_atividade", "aceitar_data_da_agenda"):
                            raise agenda_atividades.ErroAgenda("Comando de agenda inválido.", 400)
                        token, calendario = await agenda_atividades.conectar(registro_calendar, self.google_client_id, self.google_client_secret, http_cliente)
                        if calendario != v["calendario_id"]:
                            raise agenda_atividades.ErroAgenda("Reconecte o calendário original para resolver o vínculo.")
                        remoto = await google_integracao.obter_evento_vinculado(http_cliente, token, calendario, v["evento_id"])
                        agenda_atividades.conferir_identidade(v, remoto)
                        repo.resolver(caso_id, aid, identificador, versao, dados["comando"], remoto)
                    await agenda_atividades.processar(repo, v["id"], registro_calendar, self.google_client_id, self.google_client_secret, http_cliente, None, descricao_agenda)
                atual = repo.obter(caso_id, aid, v["id"])
                status = 202 if atual["estado"] in ("pendente", "cancelamento_pendente", "falha") else 200
                await _json(send, status, {"agenda": agenda_atividades.resumo(atual)})
        except (agenda_atividades.ErroAgenda, _db.ConflitoAgenda) as erro:
            await _json(send, getattr(erro, "status", 409), _erro(str(erro)))
        except (google_integracao.ErroGoogle, httpx.HTTPError):
            await _json(send, 502, _erro("Não foi possível consultar o Google Calendar. Atualize a agenda para tentar novamente."))

    async def _meet_da_atividade(self, scope, send, caso_id: str, aid: int):
        """POST /casos/<id>/atividades/<aid>/meet: cria na agenda individual de quem pediu um evento
        com horário e link do Meet (essa pessoa é a criadora/organizadora) e grava o link na atividade."""
        if scope.get("method") != "POST":
            await _responder(send, 405, b"Metodo nao permitido")
            return
        atividade = next((a for a in self.gestao.listar_atividades(caso_id) if a["id"] == aid), None)
        if atividade is None:
            await _json(send, 404, _erro("Atividade não encontrada."))
            return
        if atividade.get("meet_url"):
            await _json(send, 200, {"meet_url": atividade["meet_url"]})
            return
        if not atividade.get("data") or not re.fullmatch(r"\d{2}:\d{2}", atividade.get("hora") or ""):
            await _json(send, 400, _erro("Informe data e hora na atividade para criar o link do Meet."))
            return
        conexao_google = (self.integracoes.google('calendar', scope['usuario']).obter_conexao() if self.integracoes else self._google_conectado())
        if not conexao_google:
            await _json(send, 400, _erro("Conecte sua agenda individual na página Integrações antes de criar o link do Meet."))
            return
        caso = self.gestao.obter_caso(caso_id) or {}
        numero = (caso.get("processos") or [None])[0]
        descricao = "\n".join(filter(None, [
            f"Processo: {numero}" if numero else "",
            f"Abrir no AstraJus: {_base_publica(scope)}/radix/#/casos?id={caso_id}&aba=atividades&atividadeId={aid}"
            if caso_id != _db.CASO_SEM_PROCESSO else "",
        ]))
        try:
            async with _cliente(20) as http_cliente:
                token = await google_integracao.obter_access_token(
                    http_cliente, self.google_client_id, self.google_client_secret, conexao_google["refresh_token"])
                evento = await google_integracao.criar_evento_com_meet(
                    http_cliente, token, atividade["titulo"], atividade["data"], atividade["hora"], descricao, caso_id)
        except (google_integracao.ErroGoogle, httpx.HTTPError, ValueError) as erro:
            log.warning("Caso %s: falha ao criar Meet da atividade %s: %s", caso_id, aid, erro)
            await _json(send, 502, _erro("Não foi possível criar o link do Meet no Google Calendar. Tente novamente."))
            return
        url = evento.get("hangoutLink")
        if not url:
            await _json(send, 502, _erro("O Google criou o evento, mas não devolveu o link do Meet."))
            return
        self.gestao.gravar_meet_atividade(caso_id, aid, url)
        await _json(send, 201, {"meet_url": url, "link": evento.get("htmlLink")})

    async def _aviso_cliente_atividade(self, scope, receive, send, caso_id: str, aid: int):
        """GET /casos/<id>/atividades/<aid>/aviso: clientes do processo (nome, e-mail, telefone) e se o
        escritório tem e-mail (Brevo/SMTP). POST {assunto, mensagem, clientes: [ids]}: envia a mensagem
        por e-mail a cada cliente escolhido que tenha e-mail. O WhatsApp é aberto no navegador (wa.me)."""
        atividade = next((a for a in self.gestao.listar_atividades(caso_id) if a["id"] == aid), None)
        if atividade is None:
            await _json(send, 404, _erro("Atividade não encontrada."))
            return
        caso = self.gestao.obter_caso(caso_id) if caso_id != _db.CASO_SEM_PROCESSO else None
        ids = list(dict.fromkeys(filter(None, [(caso or {}).get("cliente_id"), *((caso or {}).get("clientes_adicionais") or [])])))
        clientes = [c for c in (self.gestao.obter_cliente(i) for i in ids) if c]
        metodo = scope.get("method")
        if metodo == "GET":
            await _json(send, 200, {
                "clientes": [{"id": c["id"], "nome": c["nome"], "email": (c.get("email") or "").strip(),
                              "telefone": (c.get("telefone") or "").strip()} for c in clientes],
                "email_disponivel": _smtp_do_ambiente() is not None,
                "processo": ((caso or {}).get("processos") or [None])[0],
            })
            return
        if metodo != "POST":
            await _responder(send, 405, b"Metodo nao permitido")
            return
        corpo = await _ler_corpo(receive)
        try:
            dados = json.loads((corpo or b"").decode("utf-8") or "{}")
        except (ValueError, UnicodeDecodeError):
            dados = None
        if not isinstance(dados, dict):
            await _json(send, 400, _erro("JSON inválido."))
            return
        mensagem = str(dados.get("mensagem") or "").strip()
        assunto = " ".join(str(dados.get("assunto") or atividade["titulo"]).split())[:150]
        escolhidos = {str(i) for i in dados.get("clientes") or []} if isinstance(dados.get("clientes"), list) else set()
        if not mensagem or len(mensagem) > 4000:
            await _json(send, 400, _erro("Escreva a mensagem (até 4.000 caracteres)."))
            return
        cfg = _smtp_do_ambiente()
        if cfg is None:
            await _json(send, 400, _erro("O envio de e-mail não está configurado no escritório (Integrações › Brevo ou SMTP)."))
            return
        alvos = [c for c in clientes if c["id"] in escolhidos and "@" in (c.get("email") or "")]
        if not alvos:
            await _json(send, 400, _erro("Escolha ao menos um cliente com e-mail cadastrado."))
            return
        html = emails_html.montar(assunto, [l for l in mensagem.split("\n") if l.strip()], rodape="Enviado pelo escritório via AstraJus.")
        enviados, falhas = [], []
        for c in alvos:
            try:
                await asyncio.to_thread(_enviar_email_simples, cfg, c["email"].strip(), assunto, mensagem, html)
                enviados.append(c["nome"])
            except Exception:
                log.exception("Falha ao enviar aviso da atividade %s ao cliente %s", aid, c["id"])
                falhas.append(c["nome"])
        await _json(send, 200 if enviados else 502, {"enviados": enviados, "falhas": falhas,
                                                   **({} if enviados else _erro("Não foi possível enviar o e-mail. Tente novamente."))})

    async def _checklist_da_atividade(self, scope, receive, send, caso_id: str, aid: int, item_id: int | None):
        """GET/POST /casos/<id>/atividades/<aid>/checklist,
        PATCH/DELETE /casos/<id>/atividades/<aid>/checklist/<item_id>"""
        metodo = scope.get("method")
        if item_id is None:
            if metodo == "GET":
                itens = self.gestao.listar_checklist(caso_id, aid)
                if itens is None:
                    await _json(send, 404, _erro("Atividade não encontrada."))
                    return
                await _json(send, 200, {"itens": itens})
                return
            if metodo == "POST":
                corpo = await _ler_corpo(receive)
                if corpo is None:
                    await _json(send, 413, _erro("O conteúdo enviado passou do limite de 64 KB. Encurte o texto e tente de novo."))
                    return
                try:
                    dados = json.loads((corpo or b"").decode("utf-8") or "{}")
                except (ValueError, UnicodeDecodeError):
                    await _json(send, 400, _erro("JSON inválido."))
                    return
                texto = (dados.get("texto") or "").strip()
                if not texto:
                    await _json(send, 400, _erro("Informe o texto do item."))
                    return
                item = self.gestao.criar_item_checklist(caso_id, aid, texto, agora=lambda: datetime.now(timezone.utc))
                if item is None:
                    await _json(send, 404, _erro("Atividade não encontrada."))
                    return
                await _json(send, 201, item)
                return
            await _responder(send, 405, b"Metodo nao permitido")
            return
        if metodo == "PATCH":
            corpo = await _ler_corpo(receive)
            if corpo is None:
                await _json(send, 413, _erro("O conteúdo enviado passou do limite de 64 KB. Encurte o texto e tente de novo."))
                return
            try:
                dados = json.loads((corpo or b"").decode("utf-8") or "{}")
            except (ValueError, UnicodeDecodeError):
                await _json(send, 400, _erro("JSON inválido."))
                return
            item = self.gestao.atualizar_item_checklist(
                caso_id, aid, item_id,
                texto=dados.get("texto"), concluido=dados.get("concluido"),
            )
            if item is None:
                await _json(send, 404, _erro("Item não encontrado."))
                return
            await _json(send, 200, item)
            return
        if metodo == "DELETE":
            excluiu = self.gestao.excluir_item_checklist(caso_id, aid, item_id)
            await _json(send, 200 if excluiu else 404, {"excluido": excluiu})
            return
        await _responder(send, 405, b"Metodo nao permitido")

    async def _avisar_atividade_delegada(self, responsavel: str, atividade: dict) -> None:
        """Dispara e-mail de aviso de delegação, se houver SMTP configurado (modo hospedado).
        Falha de envio não derruba a requisição - só fica no log, como no job de monitoramento."""
        if self.cadastro is None or "@" not in responsavel:
            return
        try:
            await asyncio.to_thread(_enviar_aviso_atividade_delegada, self.cadastro.cfg, responsavel, atividade)
        except Exception:
            log.exception("Falha ao enviar aviso de atividade delegada para %s", _rotulo_usuario(responsavel))

    _CAMPOS_CAPA_MANUAIS = (
        "area_direito", "magistrado", "tipo_justica", "cidade", "uf", "valor_causa", "fase", "status_processo",
    )

    def _processo_monitorando(self, scope, numero: str) -> bool:
        if self.registro_monitoramentos is None:
            return False
        return any(
            m.get("criterio", {}).get("numero_processo") == numero
            for m in self.registro_monitoramentos.do_usuario(scope.get("usuario")).values()
        )

    async def _capa_do_processo(
        self, scope, receive, send, caso_id: str, numero_processo: str, acao: str | None,
    ):
        """GET /casos/<id>/processos/<numero>/capa
        PATCH /casos/<id>/processos/<numero>/capa (campos manuais)
        POST /casos/<id>/processos/<numero>/capa/atualizar {tribunal} (auto-preenche via
        consultar_processo_unificado: capa+movimentos do DataJud, partes/advogados do DJEN)
        POST/DELETE /casos/<id>/processos/<numero>/capa/monitorar (cria/remove um Monitoramento
        do usuário autenticado para este número de processo - mesma infra de monitorar_publicacoes,
        só que escopado a este processo específico, em vez de uma tool MCP separada)"""
        metodo = scope.get("method")
        if not caso_id or not numero_processo:
            await _responder(send, 404, b"Nao encontrado")
            return
        numero = _so_digitos(numero_processo)

        if acao == "atualizar":
            if metodo != "POST":
                await _responder(send, 405, b"Metodo nao permitido")
                return
            corpo = await _ler_corpo(receive)
            if corpo is None:
                await _json(send, 413, _erro("O conteúdo enviado passou do limite de 64 KB. Encurte o texto e tente de novo."))
                return
            try:
                dados = json.loads((corpo or b"").decode("utf-8") or "{}")
            except (ValueError, UnicodeDecodeError):
                await _json(send, 400, _erro("JSON inválido."))
                return
            tribunal = (dados.get("tribunal") or "").strip().lower()
            if not tribunal:
                await _json(send, 400, _erro("Informe o tribunal."))
                return
            avisos: list[str] = []
            campos, erro = await _montar_capa_via_tribunal(numero, tribunal, aviso_out=avisos)
            if erro:
                await _json(send, 502, erro)
                return
            capa = self.gestao.salvar_capa_processo(
                caso_id, numero, agora=lambda: datetime.now(timezone.utc), **campos,
            )
            caso = self.gestao.obter_caso(caso_id)
            if caso and (caso.get("processos") or [None])[0] == numero:
                vazio = lambda v: not (v or "").strip()
                titulo_atual = caso.get("titulo")
                novos = {
                    k: v for k, v, falta in (
                        ("titulo", campos.get("nome_processo"), vazio(titulo_atual) or _so_digitos(titulo_atual) == numero),
                        ("acao", campos.get("classe"), vazio(caso.get("acao"))),
                        ("foro", campos.get("orgao_julgador"), vazio(caso.get("foro"))),
                    ) if falta and v
                }
                if novos:
                    atualizaveis = {
                        k: caso.get(k) for k in (
                            "titulo", "responsavel", "acao", "foro", "autor", "reu", "advogados", "desfecho", "pasta", "acesso",
                        )
                    }
                    atualizaveis.update(novos)
                    self.gestao.atualizar_caso(caso_id, **atualizaveis)
            aviso = (
                avisos[0]
                if avisos
                else (
                    "Capa atualizada com os dados disponíveis no DJEN. Processo não encontrado no DataJud; os dados anteriores foram preservados."
                    if "datajud" not in campos
                    else None
                )
            )
            await _json(send, 200, {
                **capa,
                **({"aviso": aviso} if aviso else {}),
                "monitorando": self._processo_monitorando(scope, numero),
            })
            return

        if acao == "monitorar":
            if self.registro_monitoramentos is None:
                await _json(send, 503, _erro("Monitoramento não disponível neste servidor."))
                return
            usuario = scope.get("usuario")
            if metodo == "POST":
                resultado = _criar_monitoramento(
                    self.registro_monitoramentos, usuario, numero, None, None, None,
                    lambda: datetime.now(timezone.utc),
                )
                if resultado.get("erro"):
                    await _json(send, 400, resultado)
                    return
                await _json(send, 201, {**resultado, 'monitorando': self._processo_monitorando(scope, numero)})
                return
            if metodo == "DELETE":
                ids = [i for i, m in self.registro_monitoramentos.do_usuario(usuario).items()
                       if m.get('criterio', {}).get('numero_processo') == numero]
                if not ids:
                    await _json(send, 404, _erro('Este processo não está sendo monitorado.'))
                    return
                for mid in ids:
                    _remover_monitoramento(self.registro_monitoramentos, usuario, mid)
                await _json(send, 200, {'removido': True, 'monitorando': self._processo_monitorando(scope, numero)})
                return
            await _responder(send, 405, b"Metodo nao permitido")
            return

        if acao:
            await _responder(send, 404, b"Nao encontrado")
            return

        if metodo == "GET":
            capa = self.gestao.obter_capa_processo(caso_id, numero) or {
                **{campo: None for campo in (*self.gestao._CAMPOS_CAPA, "atualizado_em", "consultado_em", "editado_em")},
                "origens": {},
                "valores_fonte": {},
            }
            await _json(send, 200, {**_completar_capa_com_datajud(capa), "monitorando": self._processo_monitorando(scope, numero)})
            return
        if metodo == "PATCH":
            corpo = await _ler_corpo(receive)
            if corpo is None:
                await _json(send, 413, _erro("O conteúdo enviado passou do limite de 64 KB. Encurte o texto e tente de novo."))
                return
            try:
                dados = json.loads((corpo or b"").decode("utf-8") or "{}")
            except (ValueError, UnicodeDecodeError):
                await _json(send, 400, _erro("JSON inválido."))
                return
            campos = {k: v for k, v in dados.items() if k in self._CAMPOS_CAPA_MANUAIS}
            capa = self.gestao.salvar_capa_processo(
                caso_id, numero, agora=lambda: datetime.now(timezone.utc), manual=True, **campos,
            )
            await _json(send, 200, _completar_capa_com_datajud(capa))
            return
        await _responder(send, 405, b"Metodo nao permitido")

    async def _evento_calendar_do_caso(self, scope, receive, send, caso_id: str):
        """POST /casos/<id>/evento-calendar: cria um evento de dia inteiro no Google Calendar
        institucional para o prazo calculado (Fase 4), e grava na linha do tempo do caso (mesma
        tabela caso_eventos da Fase 2) - {titulo, data} no corpo."""
        if scope.get("method") != "POST":
            await _responder(send, 404, b"Nao encontrado")
            return
        caso = self.gestao.obter_caso(caso_id)
        if caso is None:
            await _json(send, 404, _erro("Caso não encontrado."))
            return
        conexao_google = (self.integracoes.google('calendar', scope['usuario']).obter_conexao() if self.integracoes else self._google_conectado())
        if not conexao_google:
            await _json(send, 400, _erro("Conecte sua agenda individual na página Integrações antes de criar eventos."))
            return
        corpo = await _ler_corpo(receive)
        if corpo is None:
            await _json(send, 413, _erro("O conteúdo enviado passou do limite de 64 KB. Encurte o texto e tente de novo."))
            return
        try:
            dados = json.loads((corpo or b"").decode("utf-8") or "{}")
        except (ValueError, UnicodeDecodeError):
            await _json(send, 400, _erro("JSON inválido."))
            return
        data_iso = (dados.get("data") or "").strip()
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", data_iso):
            await _json(send, 400, _erro("Informe 'data' no formato AAAA-MM-DD."))
            return
        titulo = (dados.get("titulo") or "").strip() or f"Prazo: {caso.get('titulo') or caso_id}"
        try:
            async with _cliente(20) as http_cliente:
                access_token = await google_integracao.obter_access_token(
                    http_cliente, self.google_client_id, self.google_client_secret,
                    conexao_google["refresh_token"],
                )
                resultado = await google_integracao.criar_evento_calendar(
                    http_cliente, access_token, titulo, data_iso,
                    "\n".join(filter(None, [
                        f"Processo: {(caso.get('processos') or [''])[0]}" if caso.get("processos") else "",
                        f"Abrir no AstraJus: {_base_publica(scope)}/radix/#/casos?id={caso_id}",
                    ])), caso_id,
                )
        except google_integracao.ErroGoogle as erro:
            log.warning("Caso %s: falha ao criar evento no Calendar: %s", caso_id, erro)
            await _json(send, 502, _erro(f"Falha ao criar evento no Google Calendar: {erro}"))
            return
        self.gestao.registrar_evento_no_caso(
            caso_id=caso_id, numero_processo=(caso.get("processos") or [None])[0], tipo="prazo_agenda",
            conteudo={"titulo": titulo, "data": data_iso, "evento_id": resultado.get("id"),
                      "link": resultado.get("htmlLink"), "usuario": scope["usuario"]},
            agora=lambda: datetime.now(timezone.utc),
        )
        await _json(send, 201, {"evento_id": resultado.get("id"), "link": resultado.get("htmlLink"), "usuario": scope["usuario"]})

    # --- Publicações vinculadas a um caso -------------------------------------

    async def _publicacoes_do_caso(self, scope, receive, send, caso_id: str, pub_hash: str | None):
        metodo = scope.get("method")
        if metodo == "GET" and pub_hash is None:
            pubs = self.publicacoes.listar_por_caso(caso_id)
            await _json(send, 200, {"publicacoes": pubs})
        elif metodo == "POST" and pub_hash is None:
            try:
                corpo = json.loads(await _ler_corpo(receive))
            except Exception:
                await _json(send, 400, _erro("JSON inválido."))
                return
            h = (corpo.get("hash") or "").strip()
            if not h:
                await _json(send, 400, _erro("hash obrigatório."))
                return
            ok = self.publicacoes.vincular_caso(h, caso_id)
            if not ok:
                # Publicação ainda não existia no log (ex.: resultado de busca avulsa no DJEN ou
                # processo pendente de triagem, que não passam pela captura de monitoramento por
                # OAB) - se o cliente mandou os dados da publicação, grava agora já vinculada.
                dados_publicacao = corpo.get("dados")
                if isinstance(dados_publicacao, dict):
                    self.publicacoes.registrar(
                        h, None, corpo.get("nome_pesquisado"), corpo.get("numero_processo"),
                        dados_publicacao, "nao_tratada", caso_id,
                        lambda: datetime.now(timezone.utc),
                    )
                    ok = True
            await _json(send, 200 if ok else 404, {"vinculada": ok})
        elif metodo == "DELETE" and pub_hash:
            ok = self.publicacoes.desvincular_do_caso(pub_hash, caso_id)
            await _json(send, 200 if ok else 404, {"desvinculada": ok})
        else:
            await _responder(send, 405, b"Method Not Allowed")

    # --- Vínculos entre casos -------------------------------------------------

    async def _vinculos_do_caso(
        self, scope, receive, send, caso_id: str, vinculado_id: str | None,
    ):
        """GET /casos/<id>/vinculos
        POST /casos/<id>/vinculos              {caso_vinculado_id, tipo}
        DELETE /casos/<id>/vinculos/<vid>"""
        metodo = scope.get("method")
        if not caso_id:
            await _responder(send, 404, b"Nao encontrado")
            return
        if metodo == "GET" and vinculado_id is None:
            vinculos = self.gestao.listar_vinculos_do_caso(caso_id)
            await _json(send, 200, {"vinculos": vinculos})
            return
        if metodo == "POST" and vinculado_id is None:
            try:
                dados = json.loads((await _ler_corpo(receive) or b"").decode("utf-8") or "{}")
            except (ValueError, UnicodeDecodeError):
                await _json(send, 400, _erro("JSON inválido."))
                return
            outro_id = (dados.get("caso_vinculado_id") or "").strip()
            tipo = (dados.get("tipo") or "relacionado").strip()
            tipos_validos = {"recurso", "apenso", "execucao", "cautelar", "relacionado"}
            if not outro_id:
                await _json(send, 400, _erro("Informe caso_vinculado_id."))
                return
            if tipo not in tipos_validos:
                await _json(send, 400, _erro(f"tipo inválido. Use: {', '.join(sorted(tipos_validos))}."))
                return
            try:
                vinculo = self.gestao.adicionar_vinculo(
                    caso_id, outro_id, tipo, agora=lambda: datetime.now(timezone.utc),
                )
            except ValueError as exc:
                await _json(send, 409, _erro(str(exc)))
                return
            if vinculo is None:
                await _json(send, 404, _erro("Um dos casos não foi encontrado."))
                return
            await _json(send, 201, vinculo)
            return
        if metodo == "DELETE" and vinculado_id:
            removeu = self.gestao.remover_vinculo(caso_id, vinculado_id)
            await _json(send, 200 if removeu else 404, {"removido": removeu})
            return
        await _responder(send, 405, b"Method Not Allowed")

    # --- Publicações por OAB (log geral, captura a cada 24h) -------------------

    async def _publicacoes_oab(self, scope, send):
        if scope.get("method") != "GET":
            await _responder(send, 404, b"Nao encontrado")
            return
        parametros = dict(_query(scope))
        status = parametros.get("status") or None
        if status and status not in ("nao_tratada", "tratada", "arquivada"):
            await _json(send, 400, _erro("status inválido."))
            return
        try:
            pagina = int(parametros.get("pagina", "1"))
            tamanho = int(parametros.get("tamanho", "300"))
            if pagina < 1 or tamanho < 1 or tamanho > 300:
                raise ValueError
        except ValueError:
            await _json(send, 400, _erro("Paginação inválida: página deve ser positiva e tamanho entre 1 e 300."))
            return
        datas = {}
        for chave in ("data", "desde", "ate"):
            valor = parametros.get(chave) or None
            if valor:
                try:
                    if datetime.strptime(valor, "%Y-%m-%d").strftime("%Y-%m-%d") != valor:
                        raise ValueError
                except ValueError:
                    await _json(send, 400, _erro("Data inválida: use AAAA-MM-DD."))
                    return
            datas[chave] = valor
        data = datas["data"]
        ordem = parametros.get("ordem") or "divulgado_desc"
        if ordem not in RegistroPublicacoesOAB._ORDENS:
            await _json(send, 400, _erro("Ordenação inválida."))
            return
        busca = (parametros.get("busca") or "").strip()[:120] or None
        tipo = (parametros.get("tipo") or "").strip()[:80] or None
        # várias referências: parâmetro `referencia` repetido (até 50)
        referencias = [v.strip()[:120] for k, v in _query(scope) if k == "referencia" and v.strip()][:50] or None
        filtros = {"tipo": tipo, "desde": datas["desde"], "ate": datas["ate"], "busca": busca, "referencias": referencias}
        total = self.publicacoes.contar(status, data, **filtros)
        pagina = min(pagina, max(1, (total + tamanho - 1) // tamanho))
        publicacoes = self.publicacoes.listar(status, tamanho, (pagina - 1) * tamanho, data, ordem=ordem, **filtros)
        monitoramentos = self.registro_monitoramentos.carregar() if self.registro_monitoramentos is not None else None
        excecoes = nomes_mod.Nomes(self.gestao.caminho).excecoes() if self.gestao is not None else None
        for pub in publicacoes:
            representadas = _partes_do_advogado_monitorado(pub, self.registro_monitoramentos, monitoramentos=monitoramentos)
            pub["partes_monitoradas"] = [nomes_mod.normalizar(n, excecoes) for n in representadas] if excecoes is not None else representadas
        await _json(send, 200, {"publicacoes": publicacoes, "total": total,
                              "pagina": pagina, "tamanho": tamanho, "campos_djen": self.publicacoes.campos_djen(),
                              "contagem_status": self.publicacoes.contar_por_status(data, **filtros),
                              "tipos_disponiveis": self.publicacoes.tipos_disponiveis(),
                              "referencias_disponiveis": self.publicacoes.referencias_disponiveis(),
                              "datas_disponiveis": self.publicacoes.datas_disponiveis(status),
                              "hashes_disponiveis": self.publicacoes.hashes_disponiveis(status, data, **filtros),
                              "destinadas_a_clientes": len(self.publicacoes.hashes_para_clientes(status, data, **filtros)),
                              "triagem": {"modo": _classificador_triagem()[1], "limite_alto": triagem.LIMITE_ALTO, "limite_baixo": triagem.LIMITE_BAIXO}})

    async def _publicacoes_oab_unificar(self, scope, receive, send):
        """POST /publicacoes-oab/unificar-duplicadas {aplicar: bool}: sem `aplicar` só conta as duplicadas."""
        if scope.get("method") != "POST":
            await _responder(send, 404, b"Nao encontrado")
            return
        corpo = await _ler_corpo(receive)
        try:
            dados = json.loads((corpo or b"").decode("utf-8") or "{}")
        except (ValueError, UnicodeDecodeError):
            await _json(send, 400, _erro("JSON inválido."))
            return
        await _json(send, 200, await asyncio.to_thread(self.publicacoes.unificar_duplicadas, bool(dados.get("aplicar"))))

    async def _publicacoes_oab_triagem(self, scope, receive, send):
        """POST /publicacoes-oab/triagem: {hashes: [...até 50], refazer?: bool}. Classifica as publicações
        (texto sem nomes) e devolve {resultados, falhas, modo}. É só apoio à leitura: nada é alterado."""
        if scope.get("method") != "POST":
            await _responder(send, 404, b"Nao encontrado")
            return
        corpo = await _ler_corpo(receive)
        if corpo is None:
            await _json(send, 413, _erro("O conteúdo enviado passou do limite de 64 KB."))
            return
        try:
            dados = json.loads((corpo or b"").decode("utf-8") or "{}")
        except (ValueError, UnicodeDecodeError):
            await _json(send, 400, _erro("JSON inválido."))
            return
        hashes = dados.get("hashes")
        if not isinstance(hashes, list) or not hashes or len(hashes) > 50 or not all(isinstance(h, str) for h in hashes):
            await _json(send, 400, _erro("Informe de 1 a 50 publicações."))
            return
        classificador, modo = _classificador_triagem()
        if classificador is None:
            mensagem = ("A triagem está ligada, mas não há integração OpenRouter ativa (Administração › Integrações)."
                        if modo == "sem_chave" else "A triagem por IA está desligada (Configurações › Módulos).")
            await _json(send, 409, _erro(mensagem))
            return
        resultados, falhas = await _classificar_publicacoes(self.publicacoes, list(dict.fromkeys(hashes)), bool(dados.get("refazer")))
        await _json(send, 200, {"resultados": resultados, "falhas": falhas, "modo": modo})

    async def _publicacoes_oab_status(self, scope, receive, send):
        """POST /publicacoes-oab/status: atualização em lote - {hashes: [...], status: "..."}."""
        if scope.get("method") != "POST":
            await _responder(send, 404, b"Nao encontrado")
            return
        corpo = await _ler_corpo(receive)
        if corpo is None:
            await _json(send, 413, _erro("O conteúdo enviado passou do limite de 64 KB. Encurte o texto e tente de novo."))
            return
        try:
            dados = json.loads((corpo or b"").decode("utf-8") or "{}")
        except (ValueError, UnicodeDecodeError):
            await _json(send, 400, _erro("JSON inválido."))
            return
        hashes = dados.get("hashes")
        status = dados.get("status")
        if not isinstance(hashes, list) or not hashes or len(hashes) > 10000 or not all(isinstance(h, str) and h for h in hashes):
            await _json(send, 400, _erro("Informe ao menos um hash em 'hashes'."))
            return
        if status not in ("nao_tratada", "tratada", "arquivada"):
            await _json(send, 400, _erro("status deve ser nao_tratada, tratada ou arquivada."))
            return
        resultado = self.publicacoes.atualizar_status_detalhado(hashes, status, usuario=scope.get('usuario'))
        await _json(send, 200, resultado)

    async def _publicacoes_oab_capturar_manual(self, scope, receive, send):
        """POST /publicacoes-oab/capturar-manual: captura sob demanda por OAB + intervalo de datas."""
        if scope.get("method") != "POST":
            await _responder(send, 404, b"Nao encontrado")
            return
        corpo = await _ler_corpo(receive)
        if corpo is None:
            await _json(send, 413, _erro("O conteúdo enviado passou do limite de 64 KB. Encurte o texto e tente de novo."))
            return
        try:
            dados = json.loads((corpo or b"").decode("utf-8") or "{}")
        except (ValueError, UnicodeDecodeError):
            await _json(send, 400, _erro("JSON inválido."))
            return
        resultado, erro = await _capturar_publicacoes_oab_manual(self.publicacoes, self.gestao, dados)
        if erro:
            await _json(send, 400, erro)
            return
        await _json(send, 200, resultado)

    async def _publicacao_oab_criar_caso(self, scope, receive, send, hash_publicacao: str):
        """POST /publicacoes-oab/<hash>/criar-caso: atalho do "+" na tabela - cria o caso (cliente
        novo com o nome pesquisado, se houver) e preserva o estado de revisão da publicação."""
        if scope.get("method") != "POST":
            await _responder(send, 404, b"Nao encontrado")
            return
        publicacao = self.publicacoes.obter(hash_publicacao)
        if publicacao is None:
            await _json(send, 404, _erro("Publicação não encontrada."))
            return
        if not publicacao.get("numero_processo"):
            await _json(send, 400, _erro("Publicação sem número de processo identificado; não é possível criar caso."))
            return
        corpo = await _ler_corpo(receive)
        if corpo is None:
            await _json(send, 413, _erro("O conteúdo enviado passou do limite de 64 KB. Encurte o texto e tente de novo."))
            return
        try:
            dados_corpo = json.loads((corpo or b"").decode("utf-8") or "{}")
        except (ValueError, UnicodeDecodeError):
            await _json(send, 400, _erro("JSON inválido."))
            return
        if not isinstance(dados_corpo, dict):
            await _json(send, 400, _erro("Informe um objeto JSON."))
            return
        responsavel = dados_corpo.get("responsavel")
        if dados_corpo.get("cliente_id") and not responsavel:
            await _json(send, 400, _erro("Selecione o responsável."))
            return
        if responsavel and responsavel not in self.registro.ativos():
            await _json(send, 400, _erro("Selecione um responsável ativo."))
            return
        caso, erro = _criar_caso_de_publicacao(self.gestao, self.publicacoes, publicacao, dados_corpo, scope.get("usuario"),
                                                registro_monitoramentos=self.registro_monitoramentos)
        if erro:
            await _json(send, 400, erro)
            return
        if caso.get("cliente_id"):
            await self._tentar_pasta_drive(caso)
        await _json(send, 201, caso)


def _ip_cliente(scope) -> str:
    """IP de quem fez a requisição. Atrás do Caddy, o último X-Forwarded-For é o IP que o proxy viu."""
    for nome, valor in scope.get("headers") or []:
        if nome == b"x-forwarded-for":
            return valor.decode("latin-1").split(",")[-1].strip() or "desconhecido"
    cliente = scope.get("client")
    return cliente[0] if cliente else "desconhecido"


CADASTRO_TEMPO_MINIMO_S = float(os.environ.get("CNJ_CADASTRO_TEMPO_MINIMO_S", "2.5"))


async def _com_tempo_minimo(atendimento, scope, receive, send) -> None:
    """Executa o atendimento e só entrega a resposta depois de um tempo mínimo fixo."""
    inicio = time.monotonic()
    mensagens: list[dict] = []

    async def guardar(mensagem):
        mensagens.append(mensagem)

    await atendimento(scope, receive, guardar)
    restante = CADASTRO_TEMPO_MINIMO_S - (time.monotonic() - inicio)
    if restante > 0:
        await asyncio.sleep(restante)
    for mensagem in mensagens:
        await send(mensagem)


async def _ler_corpo(receive, limite: int = _TAMANHO_MAX_API) -> bytes | None:
    """Lê o corpo da requisição. Devolve None se passar do limite (64 KB nas rotas autenticadas;
    as públicas, como login e cadastro, passam _TAMANHO_MAX_FORM)."""
    partes: list[bytes] = []
    total = 0
    while True:
        mensagem = await receive()
        bloco = mensagem.get("body", b"")
        total += len(bloco)
        if total > limite:
            return None
        partes.append(bloco)
        if not mensagem.get("more_body"):
            return b"".join(partes)


async def _healthz(send) -> None:
    """Responde ao /healthz com JSON rico: circuit breakers, cache DataJud e backoff de monitoramentos."""
    agora = time.time()

    cache_stats: dict
    if _CACHE_DATAJUD is not None:
        try:
            cache_stats = await asyncio.to_thread(_CACHE_DATAJUD.stats)
            cache_stats["ttl_s"] = _CACHE_DATAJUD.ttl_s
        except Exception:
            cache_stats = {"erro": "indisponivel"}
    else:
        cache_stats = {"total": 0, "validos": 0, "ttl_s": 0}

    agora_ts = agora
    em_backoff = sum(
        1 for ts in _PROXIMA_TENTATIVA_MONITORAMENTO.values() if ts > agora_ts
    )

    payload = {
        "status": "ok",
        "uptime_s": round(agora - _INICIO_SERVIDOR, 1),
        "circuit_breakers": {
            "datajud": _resumo_circuit_datajud(agora),
            "djen": _info_circuit_breaker(_CIRCUIT_DJEN, agora),
        },
        "cache_datajud": cache_stats,
        "monitoramentos": {
            "em_backoff": em_backoff,
            "com_falhas": len(_FALHAS_MONITORAMENTO),
        },
    }
    corpo = json.dumps(payload, ensure_ascii=False).encode()
    await _responder(send, 200, corpo, tipo="application/json; charset=utf-8")


async def _responder(send, status: int, corpo: bytes, tipo: str = "text/plain; charset=utf-8",
                     cabecalhos_extra=()) -> None:
    cabecalhos = [(b"content-type", tipo.encode()), (b"content-length", str(len(corpo)).encode())]
    cabecalhos.extend(cabecalhos_extra)
    await send({"type": "http.response.start", "status": status, "headers": cabecalhos})
    await send({"type": "http.response.body", "body": corpo})


_RECURSOS_CONTROLES = '<link rel="stylesheet" href="/static/ui-controls.css">\n<script src="/static/carbon/ui-controls.min.js" defer></script>\n<script src="/static/ui-controls.js" defer></script>'

_RECURSOS_TEMA = '<script src="/static/theme.js"></script>\n<link rel="stylesheet" href="/static/theme.css">\n<script src="/static/carbon/theme-components.min.js" defer></script>'


_ESTILO_PAGINAS = """
body { font-family: system-ui, sans-serif; max-width: 760px; margin: 2rem auto; padding: 0 1rem; color: #1a1a1a; }
table { border-collapse: collapse; width: 100%; margin: 1rem 0; }
td, th { border-bottom: 1px solid #ddd; padding: .4rem; text-align: left; }
form { display: block; margin: .6rem 0; }
input { padding: .5rem; margin: .2rem 0; width: 100%; max-width: 360px; box-sizing: border-box; }
button { padding: .5rem 1rem; }
.aviso { background: #f3f3f3; padding: .6rem; border-radius: 6px; }
"""


# Estilo próprio da página de cadastro. Paleta: tinta fria + um único acento teal (contraste AA
# com texto branco no botão). Raio único: 14px no cartão, 10px nos controles.
_ESTILO_CADASTRO = """
:root {
  color-scheme: light dark;
  --fundo: #f4f6f8;
  --cartao: #ffffff;
  --texto: #14202b;
  --texto-suave: #4a5a68;
  --borda: #d6dde4;
  --acento: #0f766e;
  --acento-hover: #0c5f58;
  --foco: #0f766e;
  --erro-fundo: #fdecec;
  --erro-texto: #8a1c1c;
  --aviso-fundo: #e7f4f2;
  --aviso-texto: #0c4a45;
}
@media (prefers-color-scheme: dark) {
  :root:not([data-theme="light"]) {
    --fundo: #0e151c;
    --cartao: #17222c;
    --texto: #eaf0f4;
    --texto-suave: #9fb0bd;
    --borda: #2b3a46;
    --acento: #2dd4bf;
    --acento-hover: #5eead4;
    --foco: #5eead4;
    --erro-fundo: #3a1c1c;
    --erro-texto: #ffb4b4;
    --aviso-fundo: #12332f;
    --aviso-texto: #bff3ea;
  }
}
:root[data-theme="dark"] {
  --fundo: #0e151c;
  --cartao: #17222c;
  --texto: #eaf0f4;
  --texto-suave: #9fb0bd;
  --borda: #2b3a46;
  --acento: #2dd4bf;
  --acento-hover: #5eead4;
  --foco: #5eead4;
  --erro-fundo: #3a1c1c;
  --erro-texto: #ffb4b4;
  --aviso-fundo: #12332f;
  --aviso-texto: #bff3ea;
}
* { box-sizing: border-box; }
body {
  margin: 0;
  min-height: 100dvh;
  display: grid;
  place-items: center;
  padding: 24px 16px;
  background: var(--fundo);
  color: var(--texto);
  font-family: system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
  line-height: 1.5;
  -webkit-font-smoothing: antialiased;
}
.cartao {
  width: 100%;
  max-width: 440px;
  background: var(--cartao);
  border: 1px solid var(--borda);
  border-radius: 14px;
  padding: 32px 28px;
  box-shadow: 0 1px 2px rgb(20 32 43 / 0.06), 0 12px 32px rgb(20 32 43 / 0.06);
}
.marca {
  font-size: 0.8125rem;
  font-weight: 600;
  letter-spacing: 0.02em;
  color: var(--texto-suave);
  margin: 0 0 16px;
}
h1 {
  font-size: 1.5rem;
  line-height: 1.25;
  font-weight: 650;
  letter-spacing: -0.01em;
  margin: 0 0 8px;
}
.apoio {
  margin: 0 0 24px;
  color: var(--texto-suave);
  font-size: 0.975rem;
}
.aviso {
  margin: 0 0 20px;
  padding: 12px 14px;
  border-radius: 10px;
  background: var(--aviso-fundo);
  color: var(--aviso-texto);
  font-size: 0.925rem;
}
.aviso.erro {
  background: var(--erro-fundo);
  color: var(--erro-texto);
}
form { margin: 0; }
label {
  display: block;
  font-weight: 600;
  font-size: 0.9rem;
  margin-bottom: 6px;
}
input {
  width: 100%;
  padding: 12px 14px;
  font: inherit;
  color: var(--texto);
  background: var(--cartao);
  border: 1px solid var(--borda);
  border-radius: 10px;
}
input::placeholder { color: var(--texto-suave); opacity: 0.8; }
input:focus-visible,
button:focus-visible,
a:focus-visible {
  outline: 3px solid var(--foco);
  outline-offset: 2px;
}
.ajuda {
  display: block;
  margin-top: 6px;
  font-size: 0.85rem;
  color: var(--texto-suave);
}
button {
  width: 100%;
  margin-top: 18px;
  padding: 13px 16px;
  font: inherit;
  font-weight: 600;
  color: #ffffff;
  background: var(--acento);
  border: 0;
  border-radius: 10px;
  cursor: pointer;
  transition: background-color 150ms ease, transform 100ms ease;
}
button:hover { background: var(--acento-hover); }
button:active { transform: scale(0.98); }
.rodape {
  margin: 24px 0 0;
  padding-top: 18px;
  border-top: 1px solid var(--borda);
  font-size: 0.875rem;
  color: var(--texto-suave);
}
@media (max-width: 480px) {
  .cartao { padding: 24px 20px; }
  h1 { font-size: 1.3rem; }
}
.termos {
  max-height: 300px;
  overflow-y: auto;
  padding: 14px 16px;
  margin: 0 0 18px;
  border: 1px solid var(--borda);
  border-radius: 10px;
  background: var(--fundo);
  font-size: 0.9rem;
  color: var(--texto);
}
.termos:focus-visible { outline: 3px solid var(--foco); outline-offset: 2px; }
.termos h2 {
  font-size: 0.95rem;
  font-weight: 650;
  margin: 14px 0 4px;
}
.termos h2:first-child { margin-top: 0; }
.termos p { margin: 0 0 8px; }
.aceite {
  display: flex;
  gap: 10px;
  align-items: flex-start;
  font-size: 0.9rem;
  font-weight: 500;
  margin: 0 0 4px;
}
.aceite input { width: auto; margin-top: 3px; }
.alerta {
  margin: 0 0 20px;
  padding: 12px 14px;
  border-radius: 10px;
  border: 1px solid var(--foco);
  background: var(--aviso-fundo);
  color: var(--aviso-texto);
  font-size: 0.925rem;
}
.alerta strong { display: block; margin-bottom: 2px; }
.g-recaptcha { margin-top: 16px; }
/* Feedback de envio: a barra só aparece enquanto o formulário está sendo enviado */
.enviando-barra {
  position: relative;
  height: 2px;
  margin-top: 10px;
  overflow: hidden;
  border-radius: 2px;
  background: var(--borda);
  opacity: 0;
  transition: opacity 150ms ease-out;
}
.enviando-barra::after {
  content: "";
  position: absolute;
  inset: 0;
  background: var(--acento);
  transform: translateX(-100%);
}
form.enviando .enviando-barra { opacity: 1; }
form.enviando .enviando-barra::after { animation: enviando-correr 1.2s linear infinite; }
button:disabled { opacity: 0.7; cursor: progress; }
@keyframes enviando-correr {
  to { transform: translateX(100%); }
}
.voltar {
  display: inline-block;
  margin-top: 14px;
  font-size: 0.875rem;
  color: var(--texto-suave);
}
@media (prefers-reduced-motion: reduce) {
  button { transition: none; }
  form.enviando .enviando-barra::after { animation: none; transform: translateX(-40%); }
}
"""


def _pagina_termos(mensagem: str | None = None, erro: bool = False) -> str:
    """Primeira tela do cadastro: os termos precisam ser lidos e aceitos antes do e-mail."""
    classe_aviso = "aviso erro" if erro else "aviso"
    aviso = f"<p class='{classe_aviso}' role='status'>{_escapar(mensagem)}</p>" if mensagem else ""
    secoes = "\n".join(
        f"<h2>{_escapar(titulo)}</h2>" + "".join(f"<p>{_escapar(p)}</p>" for p in paragrafos)
        for titulo, paragrafos in TERMOS_SECOES
    )
    return f"""<!doctype html>
<html lang="pt-BR"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Termos de uso · cnj-processual</title>
<link rel="stylesheet" href="/static/carbon/styles.min.css">
<style>{_ESTILO_CADASTRO}</style>{_RECURSOS_TEMA}</head><body>
<main class="cartao">
<p class="marca">cnj-processual · versão {_escapar(TERMOS_VERSAO)}</p>
<h1>Termos de uso</h1>
<p class="apoio">Leia os termos antes de pedir o seu token.</p>
{aviso}
<div class="termos" tabindex="0" aria-label="Texto dos termos de uso">
{secoes}
</div>
<form method="get" action="/cadastro">
<input type="hidden" name="etapa" value="email">
<label class="aceite"><input type="checkbox" name="aceite" value="sim" required>
<span>Li os termos de uso e concordo com eles.</span></label>
<button type="submit">Continuar</button>
</form>
<p class="rodape">A versão aceita fica registrada junto ao seu e-mail.</p>
<a class="voltar" href="/guia">Guia do usuário: como usar o serviço</a>
</main>
{_RECURSOS_CONTROLES}
</body></html>"""


def _pagina_cadastro(mensagem: str | None = None, erro: bool = False, site_key: str | None = None) -> str:
    classe_aviso = "aviso erro" if erro else "aviso"
    aviso = (
        f"<p class='{classe_aviso}' role='status'>{_escapar(mensagem)}</p>" if mensagem else ""
    )
    # reCAPTCHA só aparece quando a chave de site está configurada no servidor
    if site_key:
        captcha = (
            '<script src="https://www.google.com/recaptcha/api.js" async defer></script>'
            f'<div class="g-recaptcha" data-sitekey="{_escapar(site_key)}"></div>'
        )
    else:
        captcha = ""
    return f"""<!doctype html>
<html lang="pt-BR"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Pedir token de acesso · cnj-processual</title>
<link rel="stylesheet" href="/static/carbon/styles.min.css">
<style>{_ESTILO_CADASTRO}</style>{_RECURSOS_TEMA}</head><body>
<main class="cartao">
<p class="marca">cnj-processual</p>
<h1>Pedir seu token de acesso</h1>
<p class="apoio">Informe o seu e-mail. O token será enviado para esse endereço e não aparece nesta página.</p>
<p class="alerta" role="note"><strong>Anote o seu token assim que chegar no e-mail.</strong>
Ele não será mostrado novamente. Se perder, peça um novo, e o anterior deixa de valer.</p>
{aviso}
<form method="post" action="/cadastro">
<input type="hidden" name="aceite" value="sim">
<label for="email">E-mail</label>
<input id="email" type="email" name="email" required autocomplete="email" inputmode="email"
       placeholder="voce@exemplo.com.br" aria-describedby="ajuda-email">
<span id="ajuda-email" class="ajuda">Use o e-mail que você vai cadastrar no seu cliente MCP.</span>
{captcha}
<button type="submit">Enviar token por e-mail</button>

</form>
<a class="voltar" href="/cadastro">Voltar aos termos de uso</a>
<a class="voltar" href="/guia">Guia do usuário: como usar o serviço</a>
<p class="rodape">Já tem token e perdeu o acesso? Peça um novo: o token anterior deixa de valer.</p>
</main>
<script src="/static/cadastro.js" defer></script>
{_RECURSOS_CONTROLES}
</body></html>"""


# Layout da página administrativa, sobre a folha do Carbon (static/carbon/styles.min.css).
_ESTILO_ADMIN_LAYOUT = """
body { margin: 0; min-height: 100dvh; }
.admin-pagina { max-width: 960px; margin: 0 auto; padding: 2rem 1rem; }
.admin-cabecalho { margin-bottom: 2rem; }
.admin-cabecalho h1 { font-size: 1.75rem; font-weight: 600; margin: 0.25rem 0; }
.admin-cabecalho p { margin: 0; }
.admin-secao { margin-bottom: 2rem; }
.admin-secao h2 { font-size: 1.125rem; font-weight: 600; margin: 0 0 0.75rem; }
.cds--data-table-container { overflow-x: auto; }
.admin-form { max-width: 30rem; }
.admin-form .cds--form-item { margin-bottom: 1rem; }
.admin-acoes { display: flex; flex-wrap: wrap; gap: 0.5rem; }
.token-valor {
  margin: 1rem 0 0;
  padding: 1rem;
  overflow-x: auto;
  background: var(--cds-layer-02, #f4f4f4);
  font-family: ui-monospace, SFMono-Regular, Consolas, "Liberation Mono", monospace;
  font-size: 0.875rem;
}
.admin-notificacao { margin-bottom: 1.5rem; }
"""


def _data_legivel(iso: str) -> str:
    """'2026-10-05T14:03:00+00:00' vira '05/10/2026 14:03'. Valores fora do padrão voltam como vieram."""
    try:
        dt = datetime.fromisoformat(iso)
    except (TypeError, ValueError):
        return str(iso or "")
    return dt.strftime("%d/%m/%Y %H:%M")


def _notificacao(tipo: str, titulo: str, subtitulo: str | None = None) -> str:
    """Notificação inline do Carbon. tipo: 'info', 'success', 'warning' ou 'error'."""
    sub = f"<p class='cds--inline-notification__subtitle'>{_escapar(subtitulo)}</p>" if subtitulo else ""
    papel = "alert" if tipo in ("warning", "error") else "status"
    return (
        f"<div class='cds--inline-notification cds--inline-notification--{tipo} admin-notificacao' role='{papel}'>"
        "<div class='cds--inline-notification__details'>"
        "<div class='cds--inline-notification__text-wrapper'>"
        f"<p class='cds--inline-notification__title'>{_escapar(titulo)}</p>{sub}"
        "</div></div></div>"
    )


def _pagina_admin(registro: RegistroUsuarios, mensagem: str | None, token_novo: str | None = None,
                  mostrar_lista: bool = False, erro: bool = False,
                  google_conectado: dict | None = None, google_configurado: bool = False) -> str:
    linhas = []
    if mostrar_lista:
        for nome, r in sorted(registro.carregar().items()):
            revogado = bool(r.get("revogado"))
            tag = "<span class='cds--tag cds--tag--gray'>Revogado</span>" if revogado \
                else "<span class='cds--tag cds--tag--green'>Ativo</span>"
            linhas.append(
                "<tr>"
                f"<td>{_escapar(nome)}</td>"
                f"<td>{tag}</td>"
                f"<td>{_escapar(_data_legivel(r.get('criado_em', '')))}</td>"
                "</tr>"
            )
    if linhas:
        corpo_tabela = "\n".join(linhas)
    elif mostrar_lista:
        corpo_tabela = "<tr><td colspan='3'>Nenhum usuário cadastrado.</td></tr>"
    else:
        corpo_tabela = ("<tr><td colspan='3'>Informe o token administrativo e escolha uma ação "
                        "para carregar a lista.</td></tr>")

    bloco_mensagem = ""
    if mensagem:
        bloco_mensagem = _notificacao("error" if erro else "info", mensagem)
    bloco_token = ""
    if token_novo:
        bloco_token = (
            "<section class='admin-secao'>"
            + _notificacao("warning", "Copie o token agora",
                           "Ele não será mostrado de novo. Entregue por canal seguro.")
            + f"<pre class='token-valor'>{_escapar(token_novo)}</pre>"
            + "</section>"
        )

    if not google_configurado:
        bloco_google_acao = "<p>Não configurada: defina CNJ_GOOGLE_CLIENT_ID e CNJ_GOOGLE_CLIENT_SECRET no servidor.</p>"
    elif google_conectado:
        bloco_google_acao = (
            f"<p>Conectada em {_escapar(_data_legivel(google_conectado.get('conectado_em', '')))}.</p>"
            "<form method='post' action='/admin/google/desconectar' class='admin-form'>"
            "<div class='cds--form-item'>"
            "<label class='cds--label' for='token_admin_google_desc'>Token administrativo</label>"
            "<input class='cds--text-input' id='token_admin_google_desc' type='password' name='token_admin' required autocomplete='off'>"
            "</div>"
            "<button class='cds--btn cds--btn--danger' type='submit'>Desconectar</button>"
            "</form>"
        )
    else:
        bloco_google_acao = (
            "<p>Agenda (Calendar) e arquivos (Drive) do escritório, numa única conta institucional.</p>"
            "<form method='post' action='/admin/google/iniciar' class='admin-form'>"
            "<div class='cds--form-item'>"
            "<label class='cds--label' for='token_admin_google'>Token administrativo</label>"
            "<input class='cds--text-input' id='token_admin_google' type='password' name='token_admin' required autocomplete='off'>"
            "</div>"
            "<button class='cds--btn cds--btn--primary' type='submit'>Conectar Google</button>"
            "</form>"
        )
    bloco_google = f"<section class='admin-secao'><h2>Integração Google</h2>{bloco_google_acao}</section>"

    return f"""<!doctype html>
<html lang="pt-BR"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Administração · cnj-processual</title>
<link rel="stylesheet" href="/static/carbon/styles.min.css">
<style>{_ESTILO_ADMIN_LAYOUT}</style>{_RECURSOS_TEMA}</head>
<body>
<main class="admin-pagina">
<header class="admin-cabecalho">
<p class="cds--label">cnj-processual · administração</p>
<h1>Usuários</h1>
<p>Crie ou revogue o acesso de cada pessoa. A revogação vale imediatamente.</p>
</header>
{bloco_mensagem}
{bloco_token}
<section class="admin-secao">
<h2>Lista</h2>
<div class="cds--data-table-container">
<table class="cds--data-table">
<thead><tr>
<th scope="col">Nome</th><th scope="col">Situação</th><th scope="col">Criado em</th>
</tr></thead>
<tbody>
{corpo_tabela}
</tbody>
</table>
</div>
</section>

<section class="admin-secao">
<h2>Ação</h2>
<form method="post" action="/admin/acao" class="admin-form">
<div class="cds--form-item">
<label class="cds--label" for="nome">Nome ou e-mail</label>
<input class="cds--text-input" id="nome" name="nome" placeholder="ana ou ana@exemplo.com.br" required autocomplete="off">
</div>
<div class="cds--form-item">
<label class="cds--label" for="token_admin">Token administrativo</label>
<input class="cds--text-input" id="token_admin" type="password" name="token_admin" required autocomplete="off">
</div>
<div class="admin-acoes">
<button class="cds--btn cds--btn--primary" type="submit" name="acao" value="criar">Criar</button>
<button class="cds--btn cds--btn--danger" type="submit" name="acao" value="revogar">Revogar</button>
</div>
</form>
</section>

{bloco_google}
</main>
{_RECURSOS_CONTROLES}
</body></html>"""


def _executar_acao_admin(registro: RegistroUsuarios, acao: str, nome: str) -> tuple[str, str | None]:
    """Cria ou revoga um usuário e devolve (mensagem, token_novo). Usada pela página administrativa."""
    nome = nome.strip().lower()
    if acao == "criar":
        _, mensagem, token = _criar_usuario_core(registro, nome)
        return mensagem, token
    if acao == "revogar":
        _, mensagem = _revogar_usuario_core(registro, nome)
        return mensagem, None
    return "Ação desconhecida.", None


# --- Administração de usuários (linha de comando e página) -------------------

def _criar_usuario_core(registro: RegistroUsuarios, nome: str) -> tuple[bool, str, str | None]:
    if not _NOME_USUARIO.fullmatch(nome):
        return False, "Nome inválido: use letras minúsculas, números, '.', '_', '-', '+', '@' (2 a 254 caracteres).", None
    token = secrets.token_urlsafe(32)
    resultado = {"ok": False}

    def criar(dados: dict):
        if nome in dados and not dados[nome].get("revogado"):
            return False
        dados[nome] = {
            "hash": _hash_token(token),
            "criado_em": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "revogado": False,
            "origem": "admin",
            "status": "ativo",
        }
        resultado["ok"] = True

    registro.atualizar(criar)
    if not resultado["ok"]:
        return False, f"Já existe um usuário ativo chamado '{nome}'. Revogue antes de recriar.", None
    return True, f"Usuário '{nome}' criado.", token


def _revogar_usuario_core(registro: RegistroUsuarios, nome: str) -> tuple[bool, str]:
    resultado = {"ok": False}

    def revogar(dados: dict):
        if nome not in dados or dados[nome].get("revogado"):
            return False
        dados[nome]["revogado"] = True
        dados[nome]["revogado_em"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        dados[nome]["revogado_por"] = "admin"
        resultado["ok"] = True

    registro.atualizar(revogar)
    if not resultado["ok"]:
        return False, f"Não há usuário ativo chamado '{nome}'."
    return True, f"Usuário '{nome}' revogado. O token deixa de valer imediatamente."


def _criar_usuario(registro: RegistroUsuarios, nome: str) -> int:
    ok, mensagem, token = _criar_usuario_core(registro, nome)
    if not ok:
        print(mensagem)
        return 1
    print(mensagem + " Token (mostrado só agora; entregue por canal seguro):")
    print(token)
    return 0


def _revogar_usuario(registro: RegistroUsuarios, nome: str) -> int:
    ok, mensagem = _revogar_usuario_core(registro, nome)
    print(mensagem)
    return 0 if ok else 1


def _listar_usuarios(registro: RegistroUsuarios) -> int:
    dados = registro.carregar()
    if not dados:
        print("Nenhum usuário cadastrado.")
        return 0
    for nome, r in sorted(dados.items()):
        situacao = "revogado" if r.get("revogado") else "ativo"
        print(f"{nome:<40} {situacao:<9} criado em {r.get('criado_em', '?')}")
    return 0


def _seguranca_de_transporte(hosts_permitidos: str) -> "TransportSecuritySettings | None":
    """Monta a lista de Host e Origin aceitos pelo SDK, a partir de CNJ_MCP_HOSTS_PERMITIDOS.

    O navegador manda o cabeçalho Origin em requisições POST, mesmo de mesma origem. Por isso o
    domínio público precisa entrar tanto em allowed_hosts quanto em allowed_origins: liberar só o
    primeiro derruba o painel web com "Invalid Origin header", porque curl e clientes MCP comuns
    não mandam Origin e por isso nunca pegam esse caso.
    """
    hosts_extras = [h.strip() for h in hosts_permitidos.split(",") if h.strip()]
    if not hosts_extras:
        return None
    origens_extras = [f"https://{h}" for h in hosts_extras] + [f"http://{h}" for h in hosts_extras]
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=["127.0.0.1:*", "localhost:*", "[::1]:*", *hosts_extras],
        allowed_origins=["http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*", *origens_extras],
    )


def _inteiro_env(nome: str, padrao: int) -> int:
    try:
        return max(0, int(os.environ.get(nome, padrao)))
    except ValueError:
        sys.exit(f"Erro: {nome} deve ser um número inteiro.")


def _smtp_do_ambiente() -> "ConfiguracaoBrevo | ConfiguracaoSMTP | None":
    """Configuração de e-mail do escritório. O Brevo (API HTTPS) tem prioridade quando há chave e remetente; senão vale o
    SMTP. O nome ficou por compatibilidade: todo o código chama isto e entrega pelo `_entregar_email`. Sem nenhum dos dois,
    o envio de e-mail e o cadastro público ficam desligados."""
    chave = _config_integracao("CNJ_BREVO_API_KEY", "").strip()
    remetente_brevo = _config_integracao("CNJ_BREVO_REMETENTE", "").strip()
    if chave and remetente_brevo:
        return ConfiguracaoBrevo(api_key=chave, remetente=remetente_brevo, nome=_config_integracao("CNJ_BREVO_NOME_REMETENTE", "").strip())
    host = _config_integracao("CNJ_SMTP_HOST", "").strip()
    if not host:
        return None
    remetente = _config_integracao("CNJ_SMTP_REMETENTE", "").strip() or _config_integracao("CNJ_SMTP_USUARIO", "").strip()
    return ConfiguracaoSMTP(
        host=host,
        porta=int(_config_integracao("CNJ_SMTP_PORTA", "587")),
        usuario=_config_integracao("CNJ_SMTP_USUARIO", "").strip(),
        senha=_config_integracao("CNJ_SMTP_SENHA", ""),
        remetente=remetente,
    )


def _montar_app_http(
    registro,
    limitador,
    admin_token: str | None,
    cadastro,
    oauth,
    captcha,
    site_captcha_key: str | None,
    falhas,
    gestao,
    registro_google,
    google_client_id: str | None,
    google_client_secret: str | None,
    publicacoes,
    registro_monitoramentos=None,
):
    """Constrói e retorna o app ASGI completo (AutenticacaoBearer envolvendo o MCP)."""
    return _AutenticacaoBearer(
        mcp.streamable_http_app(),
        registro,
        limitador,
        admin_token,
        cadastro,
        oauth,
        captcha,
        site_captcha_key,
        falhas=falhas,
        gestao=gestao,
        registro_google=registro_google,
        google_client_id=google_client_id,
        google_client_secret=google_client_secret,
        publicacoes=publicacoes,
        registro_monitoramentos=registro_monitoramentos,
    )


def _montar_agendador(
    smtp,
    registro_monitoramentos,
    gestao,
    google_configurado: bool,
    registro_google,
    google_client_id: str | None,
    google_client_secret: str | None,
    publicacoes,
):
    """Monta e retorna um AsyncIOScheduler com todos os jobs periódicos configurados."""
    from apscheduler.schedulers.asyncio import AsyncIOScheduler

    agendador = AsyncIOScheduler()
    repo = monitoramento_runtime.Repositorio(gestao.caminho)
    for nome, horas, funcao, args, kwargs in (
        ('monitoramentos', MONITORAMENTO_INTERVALO_HORAS, _verificar_monitoramentos_pendentes,
         [registro_monitoramentos, smtp], {'gestao': gestao}),
        ('captura_oab', 24, _capturar_publicacoes_oab, [registro_monitoramentos, publicacoes, gestao], {}),
        ('movimentos', 12, _atualizar_movimentos_processos, [gestao], {}),
        ('alertas_prazo', 6, _alertar_prazos, [gestao], {}),
        ('triagem_publicacoes', 1, _triagem_automatica, [publicacoes], {}),
        ('autocadastro_rascunho', 24, _autocadastrar_rascunhos, [registro_monitoramentos, publicacoes, gestao], {}),
        ('processo_parado', 24, _avisar_processos_parados, [gestao], {}),
        ('resumo_publicacoes', 1, _enviar_resumos_publicacoes, [registro_monitoramentos, gestao], {}),
    ):
        agendador.add_job(repo.executar, 'interval', minutes=5, id=nome,
            args=[nome, horas, funcao, args, kwargs], next_run_time=datetime.now(timezone.utc),
            max_instances=1, coalesce=True, misfire_grace_time=3600)
    if google_configurado or _COFRE_INTEGRACOES:
        agendador.add_job(_sincronizar_calendar_google_job, 'interval', hours=1,
            args=[registro_google, gestao, google_client_id, google_client_secret])

    return agendador


def _principal() -> int:
    parser = argparse.ArgumentParser(description="Servidor MCP cnj-processual.")
    parser.add_argument(
        "--transport",
        choices=["stdio", "http"],
        default=os.environ.get("CNJ_MCP_TRANSPORT", "stdio"),
        help="stdio (padrão, uso local) ou http (servidor compartilhado).",
    )
    parser.add_argument("--host", default=os.environ.get("CNJ_MCP_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("CNJ_MCP_PORT", "8000")))
    parser.add_argument("--criar-usuario", metavar="NOME", help="Cria um usuário e mostra o token uma vez.")
    parser.add_argument("--revogar-usuario", metavar="NOME", help="Revoga o token de um usuário.")
    parser.add_argument("--listar-usuarios", action="store_true", help="Lista os usuários cadastrados.")
    parser.add_argument("--gerar-token-admin", action="store_true", help="Gera um novo token administrativo, grava somente o hash no banco e mostra o token uma vez. Invalida o anterior.")
    parser.add_argument(
        "--atualizar-arvores-cjpg", action="store_true",
        help="Baixa e salva as árvores de Vara/Classe/Assunto/Magistrado do CJPG (TJSP), usadas pelo autocomplete da aba Jurimetria.",
    )
    args = parser.parse_args()

    # CNJ_MCP_USUARIOS, por compatibilidade, só define o diretório de dados agora: o arquivo
    # usuarios.json (se existir) é migrado uma vez para o banco SQLite (cnj.db) nesse mesmo diretório.
    dados_dir = Path(os.environ.get("CNJ_MCP_USUARIOS", "usuarios.json")).parent
    banco_caminho = dados_dir / os.environ.get("CNJ_MCP_BANCO", "cnj.db")
    _db.migrar_de_json_se_necessario(banco_caminho, dados_dir)
    registro = RegistroUsuarios(banco_caminho)
    if args.gerar_token_admin:
        print(usuarios_admin.gerar_token_admin(registro))
        return 0
    global _COFRE_INTEGRACOES
    chave_integracoes = os.environ.get('CNJ_INTEGRACOES_CHAVE', '').strip()
    if chave_integracoes:
        _COFRE_INTEGRACOES = integracoes.Cofre(banco_caminho, chave_integracoes, [k.strip() for k in os.environ.get('CNJ_INTEGRACOES_CHAVES_ANTERIORES', '').split(',') if k.strip()])
        ambiente_importacao = dict(os.environ)
        ambiente_importacao.setdefault('DATAJUD_API_KEY', DATAJUD_API_KEY_PADRAO)
        _COFRE_INTEGRACOES.importar_ambiente(ambiente_importacao)
        with _COFRE_INTEGRACOES.abrir() as c:
            if not c.execute("SELECT 1 FROM integracoes_meta WHERE nome='asaas_clientes_importados'").fetchone():
                c.execute("INSERT OR IGNORE INTO integracoes_asaas_clientes SELECT id,?,asaas_customer_id FROM clientes WHERE asaas_customer_id IS NOT NULL", (_COFRE_INTEGRACOES.ambiente_asaas(),))
                c.execute("INSERT INTO integracoes_meta VALUES ('asaas_clientes_importados','sim')")
        # Migrar somente para Drive; não atribuir agenda institucional a um usuário.
        legado = RegistroIntegracaoGoogle(banco_caminho)
        conexao = legado.obter_conexao()
        if conexao and not _COFRE_INTEGRACOES.google().obter_conexao():
            _COFRE_INTEGRACOES.google().salvar_conexao(conexao['refresh_token'], lambda: datetime.now(timezone.utc))
        if conexao:
            legado.desconectar()
            # Eliminar cópias residuais do token antigo nas páginas livres do SQLite.
            with _COFRE_INTEGRACOES.abrir() as c:
                c.execute('VACUUM')

    if args.criar_usuario:
        return _criar_usuario(registro, args.criar_usuario.strip().lower())
    if args.revogar_usuario:
        return _revogar_usuario(registro, args.revogar_usuario.strip().lower())
    if args.listar_usuarios:
        return _listar_usuarios(registro)
    if args.atualizar_arvores_cjpg:
        resumo = asyncio.run(atualizar_arvores_cjpg())
        for campo, quantidade in resumo.items():
            print(f"{campo}: {quantidade} registros salvos em {_dir_arvores_cjpg() / (campo + '.json')}")
        if resumo.get("magistrado", 0) == 0:
            print(
                "\nAVISO: 'magistrado' salvou 0 registros. Esse campo não é um scraping HTTP simples "
                "como os outros três - a grade de magistrados é montada no DOM pelo JavaScript do "
                "e-SAJ, não é espelhável por GET/POST direto (ver comentário em _CJPG_ARVORE_URLS). "
                "Até isso ser resolvido, atualize magistrado.json manualmente: abra a lupa de "
                "Magistrado no CJPG num navegador, extraia os pares código/nome do DOM "
                "(td[reference=cdAgente] + td[reference=nmAgente]) e salve como "
                "[{\"codigo\": \"...\", \"nome\": \"...\"}, ...] no arquivo magistrado.json.",
                file=sys.stderr,
            )
        return 0

    if args.transport == "stdio":
        mcp.run(transport="stdio")
        return 0

    # Importação única para instalações antigas; o banco prevalece nas partidas seguintes.
    legado_admin = os.environ.pop("CNJ_MCP_ADMIN_TOKEN", "").strip()
    if legado_admin and not usuarios_admin.token_admin_configurado(registro):
        if len(legado_admin) < 24:
            sys.exit("Erro: o token administrativo legado precisa ter pelo menos 24 caracteres.")
        usuarios_admin.configurar_token_admin(registro, legado_admin, somente_se_ausente=True)
    del legado_admin
    admin_habilitado = usuarios_admin.token_admin_configurado(registro)
    smtp = _smtp_do_ambiente()
    if not registro.ativos() and smtp is None and not admin_habilitado:
        print(
            "Erro: nenhum usuário ativo e cadastro público desligado (sem CNJ_SMTP_HOST). "
            "Crie um usuário com --criar-usuario NOME ou configure o SMTP.",
            file=sys.stderr,
        )
        return 1

    limitador = LimitadorUso(
        por_minuto=_inteiro_env("CNJ_MCP_LIMITE_POR_MINUTO", 20),
        por_dia=_inteiro_env("CNJ_MCP_LIMITE_DIARIO", 300),
    )
    cadastro = None
    if smtp is not None or _COFRE_INTEGRACOES:
        cadastro = CadastroPublico(
            registro,
            smtp,
            limitador_ip=LimitadorUso(por_minuto=3, por_dia=30),
            limitador_email=LimitadorUso(por_minuto=1, por_dia=5),
        )

    # O SDK recusa Host e Origin que não estejam na lista (proteção contra DNS rebinding). Atrás de
    # um domínio público, é preciso liberá-lo em CNJ_MCP_HOSTS_PERMITIDOS (ex.: mcp.seudominio.com.br).
    seguranca = _seguranca_de_transporte(os.environ.get("CNJ_MCP_HOSTS_PERMITIDOS", ""))
    if seguranca:
        mcp.settings.transport_security = seguranca

    import uvicorn

    segredo_captcha = _config_integracao("CNJ_RECAPTCHA_SECRET", "").strip()
    site_captcha = _config_integracao("CNJ_RECAPTCHA_SITE_KEY", "").strip()
    if bool(segredo_captcha) != bool(site_captcha):
        sys.exit("Erro: defina CNJ_RECAPTCHA_SITE_KEY e CNJ_RECAPTCHA_SECRET juntos.")
    url_publica = os.environ.get("CNJ_MCP_URL_PUBLICA", "").strip()
    host_publico = urlsplit(url_publica).hostname if url_publica else None
    captcha = VerificadorRecaptcha(segredo_captcha, host_publico) if segredo_captcha else None
    if captcha is not None and not host_publico:
        log.warning("CNJ_MCP_URL_PUBLICA não definida: o reCAPTCHA não confere o domínio da resposta.")
    if cadastro is not None and captcha is None:
        log.warning("reCAPTCHA não configurado: o cadastro público não verifica se é um robô.")

    oauth = ServidorOAuth(registro, registro.caminho.parent / "oauth.json",
                          limitador_registro=LimitadorUso(por_minuto=5, por_dia=50))
    falhas = LimitadorUso(por_minuto=10, por_dia=300)

    registro_monitoramentos = RegistroMonitoramentos(banco_caminho)
    gestao = RegistroClientesCasos(banco_caminho)
    registro_modulos.configurar(banco_caminho)
    registro_google = RegistroIntegracaoGoogle(banco_caminho)
    publicacoes = RegistroPublicacoesOAB(banco_caminho)
    global _CACHE_DATAJUD
    _CACHE_DATAJUD = CacheDataJud(banco_caminho, ttl_s=DATAJUD_CACHE_TTL_S)
    google_client_id = _config_integracao("CNJ_GOOGLE_CLIENT_ID", "").strip() or None
    google_client_secret = _config_integracao("CNJ_GOOGLE_CLIENT_SECRET", "").strip() or None
    global _ESTADO_MONITORAMENTO
    _ESTADO_MONITORAMENTO = _EstadoMonitoramento(
        registro_usuarios=registro, oauth=oauth, registro_monitoramentos=registro_monitoramentos, smtp=smtp,
    )

    def normalizar_datas(dados):
        for mon in dados.values():
            for campo in ('criado_em', 'expira_em', 'ultimo_aviso_expiracao'):
                if mon.get(campo):
                    mon[campo] = monitoramento_runtime.utc(mon[campo]).isoformat()
    registro_monitoramentos.atualizar(normalizar_datas)

    app = _montar_app_http(
        registro, limitador, None, cadastro, oauth,
        captcha, site_captcha or None, falhas, gestao,
        registro_google, google_client_id, google_client_secret, publicacoes,
        registro_monitoramentos=registro_monitoramentos,
    )
    log.info(
        "Servidor HTTP em http://%s:%d/mcp (%d usuário(s) ativo(s); cadastro %s; admin %s; monitoramento %s)",
        args.host, args.port, len(registro.ativos()),
        "habilitado" if cadastro else "desabilitado", "habilitado" if admin_habilitado else "desabilitado",
        "habilitado" if smtp else "desabilitado",
    )

    google_configurado = bool(google_client_id and google_client_secret)

    async def _servir() -> None:
        agendador = _montar_agendador(
            smtp, registro_monitoramentos, gestao, google_configurado,
            registro_google, google_client_id, google_client_secret, publicacoes,
        )
        for pendente in gestao.listar_pendentes():
            _registrar_itens_capturados([pendente['dados']], None, None, publicacoes, gestao,
                lambda: datetime.now(timezone.utc), pendente.get('usuario'))
        agendador.start()

        # access_log desligado: o log padrão do uvicorn gravaria a URL completa, inclusive os
        # parâmetros assinados dos links de certidão. As requisições autenticadas já são
        # registradas pelo middleware. uvicorn.Server.serve() (em vez de uvicorn.run) porque o
        # agendador precisa do mesmo loop asyncio já em execução para disparar no horário certo.
        configuracao = uvicorn.Config(app, host=args.host, port=args.port, log_level="info", access_log=False)
        servidor = uvicorn.Server(configuracao)
        try:
            await servidor.serve()
        finally:
            if agendador is not None:
                agendador.shutdown(wait=False)

    asyncio.run(_servir())
    return 0


if __name__ == "__main__":
    sys.exit(_principal())
