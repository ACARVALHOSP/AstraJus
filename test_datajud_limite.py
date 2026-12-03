"""Testes do limitador global e das retentativas do DataJud (offline, sem rede).

Cobrem o semáforo de concorrência, o intervalo entre requisições e as esperas de retentativa
(Retry-After e backoff). As esperas são simuladas para os testes rodarem rápido.

Uso:
    python -m pytest test_datajud_limite.py -q
"""

import asyncio
import unittest
from unittest import mock

import httpx

import server

URL = "https://exemplo.invalid/api_publica_tjsp/_search"
HEADERS = {"Authorization": "APIKey teste", "Content-Type": "application/json"}
CORPO = {"query": {"match": {"numeroProcesso": "1"}}}


def _rodar(coro):
    return asyncio.run(coro)


class _Base(unittest.TestCase):
    """Transporte simulado e limitador/backoff zerados (o limitador é recriado a cada loop)."""

    def setUp(self):
        self._transporte_original = server._TRANSPORTE_HTTP
        self._patches = [
            mock.patch.object(server, "DATAJUD_INTERVALO_S", 0.0),
            mock.patch.object(server, "DATAJUD_BACKOFF_JITTER", 0.0),
            mock.patch.object(server, "DATAJUD_BACKOFFS_S", (0.0, 0.0, 0.0)),
            mock.patch.object(server, "_LOOP_DATAJUD", None),
            mock.patch.object(server, "_SEM_DATAJUD", None),
            mock.patch.object(server, "_LOCK_INTERVALO_DATAJUD", None),
            mock.patch.object(server, "_ULTIMO_INICIO_DATAJUD", 0.0),
            mock.patch.object(server, "_CIRCUIT_DATAJUD", server.CircuitBreaker("DataJud")),
        ]
        for p in self._patches:
            p.start()
        self.chamadas: list[httpx.Request] = []

    def tearDown(self):
        server._TRANSPORTE_HTTP = self._transporte_original
        for p in reversed(self._patches):
            p.stop()

    def responder(self, *respostas):
        """Cada chamada HTTP consome a próxima resposta; a última se repete."""
        fila = list(respostas)

        def handler(request: httpx.Request) -> httpx.Response:
            self.chamadas.append(request)
            item = fila.pop(0) if len(fila) > 1 else fila[0]
            if isinstance(item, Exception):
                raise item
            return item

        server._TRANSPORTE_HTTP = httpx.MockTransport(handler)


class RetentativaTest(_Base):
    def test_429_com_retry_after_espera_e_repete(self):
        self.responder(
            httpx.Response(429, headers={"Retry-After": "1"}),
            httpx.Response(200, json={"hits": {}}),
        )
        dormidas: list[float] = []

        async def dormir(segundos):
            dormidas.append(segundos)

        with mock.patch.object(server.asyncio, "sleep", dormir):
            resposta = _rodar(server._datajud_post_com_retry(URL, HEADERS, CORPO))

        self.assertEqual(resposta.status_code, 200)
        self.assertEqual(len(self.chamadas), 2)
        self.assertEqual(len(dormidas), 1)
        self.assertAlmostEqual(dormidas[0], 1.0, places=3)

    def test_quatro_504_esgotam_as_tentativas_com_erro_estruturado(self):
        self.responder(httpx.Response(504))
        dormidas: list[float] = []

        async def dormir(segundos):
            dormidas.append(segundos)

        with mock.patch.object(server.asyncio, "sleep", dormir):
            resultado = _rodar(server._datajud_post_com_retry(URL, HEADERS, CORPO))

        self.assertTrue(resultado.get("erro"))
        self.assertIn(f"após {server.DATAJUD_TENTATIVAS} tentativas", resultado["mensagem"])
        self.assertEqual(len(self.chamadas), server.DATAJUD_TENTATIVAS)
        self.assertEqual(len(dormidas), server.DATAJUD_TENTATIVAS - 1)

    def test_interativo_usa_duas_tentativas_e_fundo_usa_quatro(self):
        self.assertEqual(server.DATAJUD_TENTATIVAS, 2)
        self.assertEqual(server.DATAJUD_TENTATIVAS_FUNDO, 4)
        self.responder(httpx.Response(504))
        dormidas: list[float] = []

        async def dormir(segundos):
            dormidas.append(segundos)

        with mock.patch.object(server.asyncio, "sleep", dormir):
            res_fundo = _rodar(server._datajud_post_com_retry(URL, HEADERS, CORPO, em_fundo=True))

        self.assertTrue(res_fundo.get("erro"))
        self.assertEqual(len(self.chamadas), 4)
        self.assertEqual(len(dormidas), 3)

    def test_circuito_aberto_falha_rapido_e_semi_aberto_faz_sonda_unica(self):
        agora = [1000.0]
        cb = server.CircuitBreaker("DataJud", falhas_para_abrir=2, cooldown_s=180.0, agora=lambda: agora[0])
        self.responder(httpx.Response(504))

        async def dormir(_):
            pass

        with mock.patch.object(server, "_CIRCUIT_DATAJUD", cb), \
                mock.patch.object(server.asyncio, "sleep", dormir):
            _rodar(server._datajud_post_com_retry(URL, HEADERS, CORPO))
            _rodar(server._datajud_post_com_retry(URL, HEADERS, CORPO))
            self.assertEqual(cb.estado, server.CircuitBreaker.ABERTO)
            chamadas_antes = len(self.chamadas)

            # Em segundo plano, circuito aberto bloqueia com 0 chamadas à rede.
            bloqueado = _rodar(server._datajud_post_com_retry(URL, HEADERS, CORPO, em_fundo=True))
            self.assertTrue(bloqueado.get("circuito_aberto"))
            self.assertTrue(bloqueado.get("temporario"))
            self.assertEqual(len(self.chamadas), chamadas_antes)

            # Em clique manual (interativo), faz 1 sonda rápida; se falhar, mantém o circuito aberto sem estender o cooldown.
            sonda_manual = _rodar(server._datajud_post_com_retry(URL, HEADERS, CORPO, em_fundo=False))
            self.assertTrue(sonda_manual.get("circuito_aberto"))
            self.assertEqual(len(self.chamadas), chamadas_antes + 1)
            self.assertEqual(cb.estado, server.CircuitBreaker.ABERTO)

            # Após o cooldown, background entra em semi-aberto e faz apenas 1 sonda (não 4).
            agora[0] += 181.0
            sonda = _rodar(server._datajud_post_com_retry(URL, HEADERS, CORPO, em_fundo=True))
            self.assertTrue(sonda.get("erro"))
            self.assertEqual(len(self.chamadas), chamadas_antes + 2)
            self.assertEqual(cb.estado, server.CircuitBreaker.ABERTO)

            # Se a sonda manual responder 200 válido, o circuito fecha na hora.
            self.responder(httpx.Response(200, json={"hits": {}}))
            ok = _rodar(server._datajud_post_com_retry(URL, HEADERS, CORPO, em_fundo=False))
            self.assertEqual(ok.status_code, 200)
            self.assertEqual(cb.estado, server.CircuitBreaker.FECHADO)

    def test_circuito_por_tribunal_isola_tjsp_de_stj(self):
        url_stj = "https://exemplo.invalid/api_publica_stj/_search"
        self.responder(httpx.Response(504))

        async def dormir(_):
            pass

        with mock.patch.object(server, "_CIRCUIT_DATAJUD", server._CIRCUIT_DATAJUD_PADRAO), \
                mock.patch.dict(server._CIRCUITS_DATAJUD, {}, clear=True), \
                mock.patch.object(server.asyncio, "sleep", dormir):
            for _ in range(3):
                _rodar(server._datajud_post_com_retry(URL, HEADERS, CORPO, em_fundo=False))
            self.assertEqual(server._circuito_datajud("tjsp").estado, server.CircuitBreaker.ABERTO)
            self.assertEqual(server._circuito_datajud("stj").estado, server.CircuitBreaker.FECHADO)

            # STJ continua funcionando mesmo em background enquanto TJSP está aberto.
            self.responder(httpx.Response(200, json={"hits": {}}))
            resp_stj = _rodar(server._datajud_post_com_retry(url_stj, HEADERS, CORPO, em_fundo=True))
            self.assertEqual(resp_stj.status_code, 200)
            resumo = _rodar(server.status_apis())
            self.assertEqual(resumo["datajud"]["por_tribunal"]["tjsp"]["estado"], server.CircuitBreaker.ABERTO)
            self.assertEqual(resumo["datajud"]["por_tribunal"]["stj"]["estado"], server.CircuitBreaker.FECHADO)


class LimitadorTest(_Base):
    def test_semaforo_limita_chamadas_simultaneas(self):
        em_voo = 0
        pico = 0

        async def handler(request: httpx.Request) -> httpx.Response:
            nonlocal em_voo, pico
            em_voo += 1
            pico = max(pico, em_voo)
            try:
                await asyncio.sleep(0.05)
                return httpx.Response(200, json={"hits": {}})
            finally:
                em_voo -= 1

        server._TRANSPORTE_HTTP = httpx.MockTransport(handler)

        async def cenario():
            tarefas = [
                asyncio.create_task(server._datajud_post_com_retry(URL, HEADERS, CORPO))
                for _ in range(6)
            ]
            return await asyncio.gather(*tarefas)

        with mock.patch.object(server, "DATAJUD_MAX_CONCORRENTES", 2):
            respostas = _rodar(cenario())

        self.assertEqual(len(respostas), 6)
        self.assertTrue(all(r.status_code == 200 for r in respostas))
        self.assertEqual(pico, 2)

    def test_interativo_tem_prioridade_sobre_background_na_fila(self):
        ordem: list[str] = []
        liberar_primeira = None

        async def handler(request: httpx.Request) -> httpx.Response:
            tag = request.headers.get("X-Tag", "")
            ordem.append(tag)
            if tag == "ocupando":
                await liberar_primeira.wait()
            return httpx.Response(200, json={"hits": {}})

        server._TRANSPORTE_HTTP = httpx.MockTransport(handler)

        async def cenario():
            nonlocal liberar_primeira
            liberar_primeira = asyncio.Event()
            t1 = asyncio.create_task(
                server._datajud_post_com_retry(URL, {**HEADERS, "X-Tag": "ocupando"}, CORPO, em_fundo=False)
            )
            await asyncio.sleep(0.02)
            # Interativo entra esperando enquanto o fundo também tenta entrar; o fundo deve ceder.
            t_inter = asyncio.create_task(
                server._datajud_post_com_retry(URL, {**HEADERS, "X-Tag": "interativo"}, CORPO, em_fundo=False)
            )
            t_fundo = asyncio.create_task(
                server._datajud_post_com_retry(URL, {**HEADERS, "X-Tag": "fundo"}, CORPO, em_fundo=True)
            )
            await asyncio.sleep(0.02)
            liberar_primeira.set()
            await asyncio.gather(t1, t_inter, t_fundo)

        with mock.patch.object(server, "DATAJUD_MAX_CONCORRENTES", 1):
            _rodar(cenario())

        self.assertEqual(ordem, ["ocupando", "interativo", "fundo"])


if __name__ == "__main__":
    unittest.main()
