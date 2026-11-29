"""Servidor local do cofre (interface web e API). Separado de cofre.py para que `ler`/`buscar`
não paguem o import de http.server e webbrowser a cada chamada (~300 ms)."""
import json
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import cofre

PAGINA = Path(__file__).with_name("cofre.html")
PORTA = 8765
# Quem pode ler e gravar o cofre pelo navegador: a página do próprio cofre e o painel do AstraJus
# (produção e `npm run dev`). As notas ficam só nesta máquina; o painel fala direto com 127.0.0.1.
ORIGENS = {f"http://127.0.0.1:{PORTA}", f"http://localhost:{PORTA}",
           "https://191-252-110-22.sslip.io", "http://localhost:5174"}


class Cofre(BaseHTTPRequestHandler):
    def _origem_ok(self) -> bool:
        return self.headers.get("Origin") in (None, *ORIGENS)

    def _enviar(self, codigo: int, corpo: bytes, tipo: str = "application/json; charset=utf-8"):
        self.send_response(codigo)
        self.send_header("Content-Type", tipo)
        self.send_header("Content-Length", str(len(corpo)))
        if self.headers.get("Origin") in ORIGENS:  # só o painel do AstraJus lê o cofre de outra origem
            self.send_header("Access-Control-Allow-Origin", self.headers["Origin"])
            self.send_header("Vary", "Origin")
        self.end_headers()
        self.wfile.write(corpo)

    def do_OPTIONS(self):
        if not self._origem_ok():
            return self._enviar(403, b"")
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", self.headers["Origin"])
        self.send_header("Access-Control-Allow-Methods", "GET, PUT")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Allow-Private-Network", "true")  # site público chamando 127.0.0.1 (Chrome)
        self.send_header("Vary", "Origin")
        self.end_headers()

    def do_GET(self):
        url = urlparse(self.path)
        if not self._origem_ok():
            return self._enviar(403, b'{"erro":"origem recusada"}')
        if url.path == "/":
            self._enviar(200, PAGINA.read_bytes(), "text/html; charset=utf-8")
        elif url.path == "/api/notas":
            self._enviar(200, json.dumps(cofre.carregar(), ensure_ascii=False).encode())
        else:
            self._enviar(404, b'{"erro":"nao encontrado"}')

    def do_PUT(self):
        n = parse_qs(urlparse(self.path).query).get("n", [""])[0]
        if not self._origem_ok():
            return self._enviar(403, b'{"erro":"origem recusada"}')  # outra página não grava no cofre
        try:
            alvo = cofre.caminho_seguro(n)
        except ValueError as e:
            return self._enviar(400, json.dumps({"erro": str(e)}).encode())
        texto = self.rfile.read(int(self.headers.get("Content-Length", 0))).decode("utf-8")
        alvo.parent.mkdir(parents=True, exist_ok=True)
        alvo.write_text(texto, encoding="utf-8", newline="\n")
        self._enviar(200, b'{"ok":true}')

    def log_message(self, *_):
        pass


def servir(abrir_navegador: bool = True) -> None:
    servidor = ThreadingHTTPServer(("127.0.0.1", PORTA), Cofre)  # só esta máquina
    print(f"Cofre em http://127.0.0.1:{PORTA}  (Ctrl+C para sair)")
    if abrir_navegador:
        webbrowser.open(f"http://127.0.0.1:{PORTA}")
    servidor.serve_forever()
