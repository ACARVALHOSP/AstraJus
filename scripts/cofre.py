"""Cofre: o "Obsidian" do AstraJus. Notas Markdown com [[links]], backlinks, busca e grafo.

Uso:
  python scripts/cofre.py                  abre o cofre no navegador (http://127.0.0.1:8765)
  python scripts/cofre.py buscar <termo>   lista notas que citam o termo: nome — resumo (barato em tokens)
  python scripts/cofre.py links <nota>     links de saída e backlinks de uma nota
  python scripts/cofre.py ler <arquivo>    esboço do arquivo: funções/classes e linhas (barato)
  python scripts/cofre.py ler <arquivo>::<funcao>   só o código daquela função (ex.: db.py::Classe.metodo)
"""
import ast
import json
import re
import sys
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

RAIZ = Path(__file__).resolve().parent.parent
NOTAS = RAIZ / "notas"
PAGINA = Path(__file__).with_name("cofre.html")
PORTA = 8765
# Quem pode ler e gravar o cofre pelo navegador: a página do próprio cofre e o painel do AstraJus
# (produção e `npm run dev`). As notas ficam só nesta máquina; o painel fala direto com 127.0.0.1.
ORIGENS = {f"http://127.0.0.1:{PORTA}", f"http://localhost:{PORTA}",
           "https://191-252-110-22.sslip.io", "http://localhost:5174"}
LINK = re.compile(r"\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|[^\]]*)?\]\]")
CODIGO = re.compile(r"```.*?```|`[^`\n]*`", re.S)  # [[x]] dentro de código não é link
RESUMO = re.compile(r"^---\s*\n(?:.*\n)*?resumo:\s*(.+)\n(?:.*\n)*?---", re.M)


def arquivos() -> list[Path]:
    """Notas do cofre + documentos Markdown da raiz e de docs/."""
    return sorted({*NOTAS.rglob("*.md"), *RAIZ.glob("*.md"), *(RAIZ / "docs").rglob("*.md")})


def nome(p: Path) -> str:
    """Nome da nota como aparece nos [[links]]: caminho sem .md, relativo a notas/ ou à raiz."""
    base = NOTAS if p.is_relative_to(NOTAS) else RAIZ
    return p.relative_to(base).with_suffix("").as_posix()


def carregar() -> dict[str, dict]:
    notas = {}
    for p in arquivos():
        texto = p.read_text(encoding="utf-8")
        m = RESUMO.match(texto)
        notas[nome(p)] = {"cofre": p.is_relative_to(NOTAS), "texto": texto, "resumo": m.group(1).strip() if m else "", "links": LINK.findall(CODIGO.sub("", texto))}
    por_base = {n.rsplit("/", 1)[-1].lower(): n for n in notas}
    for n in notas.values():  # [[x]] resolve pelo caminho exato ou pelo nome do arquivo
        n["links"] = sorted({alvo if alvo in notas else por_base.get(alvo.strip().lower().rsplit("/", 1)[-1], alvo.strip())
                             for alvo in n["links"]})
    for chave, n in notas.items():
        n["backlinks"] = sorted(k for k, o in notas.items() if chave in o["links"] and k != chave)
    return notas


def caminho_seguro(n: str) -> Path:
    """Arquivo de uma nota existente, ou nota nova dentro de notas/. Nunca sai do cofre."""
    for p in arquivos():
        if nome(p) == n:
            return p
    alvo = (NOTAS / f"{n}.md").resolve()
    if not alvo.is_relative_to(NOTAS.resolve()) or not re.fullmatch(r"[\w\-/ À-ÿ]+", n):
        raise ValueError("nome de nota inválido")
    return alvo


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
            self._enviar(200, json.dumps(carregar(), ensure_ascii=False).encode())
        else:
            self._enviar(404, b'{"erro":"nao encontrado"}')

    def do_PUT(self):
        n = parse_qs(urlparse(self.path).query).get("n", [""])[0]
        if not self._origem_ok():
            return self._enviar(403, b'{"erro":"origem recusada"}')  # outra página não grava no cofre
        try:
            alvo = caminho_seguro(n)
        except ValueError as e:
            return self._enviar(400, json.dumps({"erro": str(e)}).encode())
        texto = self.rfile.read(int(self.headers.get("Content-Length", 0))).decode("utf-8")
        alvo.parent.mkdir(parents=True, exist_ok=True)
        alvo.write_text(texto, encoding="utf-8", newline="\n")
        self._enviar(200, b'{"ok":true}')

    def log_message(self, *_):
        pass


def buscar(termo: str) -> None:
    t = termo.lower()
    for k, n in carregar().items():
        if t in k.lower() or t in n["texto"].lower():
            print(f"{k} — {n['resumo'] or '(sem resumo)'}")


def links(alvo: str) -> None:
    n = carregar().get(alvo)
    if not n:
        sys.exit(f"nota não encontrada: {alvo}")
    print("saída:", ", ".join(n["links"]) or "—")
    print("backlinks:", ", ".join(n["backlinks"]) or "—")


TS_SIMBOLO = re.compile(r"^(?:export\s+)?(?:default\s+)?(?:async\s+)?(?:function\*?\s+(\w+)|(?:const|let|class)\s+(\w+))", re.M)


def simbolos(arquivo: Path) -> dict[str, tuple[int, int]]:
    """Funções e classes de um arquivo: nome -> (linha inicial, linha final). Métodos como Classe.metodo."""
    texto = arquivo.read_text(encoding="utf-8")
    achados: dict[str, tuple[int, int]] = {}
    if arquivo.suffix == ".py":
        def visita(nos, prefixo=""):
            for n in nos:
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    nome = prefixo + n.name
                    achados[nome] = (min([n.lineno, *(d.lineno for d in n.decorator_list)]), n.end_lineno)
                    if isinstance(n, ast.ClassDef):
                        visita(n.body, nome + ".")
        visita(ast.parse(texto).body)
    elif arquivo.suffix in (".ts", ".tsx", ".js", ".mjs"):
        # shortcut: só símbolos na coluna 0, e o trecho vai até o próximo símbolo; trocar por parser TS se precisar de mais precisão.
        total = texto.count("\n") + 1
        marcas = [(texto.count("\n", 0, m.start()) + 1, m.group(1) or m.group(2)) for m in TS_SIMBOLO.finditer(texto)]
        linhas = texto.split("\n")
        for i, (ini, nome) in enumerate(marcas):
            fim = (marcas[i + 1][0] - 1) if i + 1 < len(marcas) else total
            while fim > ini and not linhas[fim - 1].strip():
                fim -= 1
            achados[nome] = (ini, fim)
    return achados


def achar_simbolo(ref: str) -> tuple[Path, str, tuple[int, int]]:
    """'arquivo::simbolo' -> (arquivo, nome, (ini, fim)). Aceita só o nome do método se for único no arquivo."""
    caminho, _, nome = ref.partition("::")
    arq = (RAIZ / caminho).resolve()
    if not arq.is_relative_to(RAIZ.resolve()) or not arq.is_file() or ".venv" in arq.parts or "node_modules" in arq.parts:
        raise ValueError(f"arquivo inválido: {caminho}")
    todos = simbolos(arq)
    if nome in todos:
        return arq, nome, todos[nome]
    parecidos = [k for k in todos if k.endswith("." + nome)]
    if len(parecidos) == 1:
        return arq, parecidos[0], todos[parecidos[0]]
    raise ValueError(f"símbolo '{nome}' não encontrado em {caminho}" + (f"; talvez: {', '.join(parecidos)}" if parecidos else ""))


def ler(ref: str) -> None:
    """Sem '::' lista o esboço do arquivo (nome e linhas); com '::' imprime só aquele trecho."""
    if "::" not in ref:
        arq = (RAIZ / ref).resolve()
        if not arq.is_relative_to(RAIZ.resolve()) or not arq.is_file():
            sys.exit(f"arquivo inválido: {ref}")
        for nome, (ini, fim) in simbolos(arq).items():
            print(f"{nome}  L{ini}-{fim} ({fim - ini + 1} linhas)")
        return
    try:
        arq, nome, (ini, fim) = achar_simbolo(ref)
    except ValueError as e:
        sys.exit(str(e))
    linhas = arq.read_text(encoding="utf-8").split("\n")[ini - 1:fim]
    print(f"# {arq.relative_to(RAIZ).as_posix()}::{nome}  L{ini}-{fim}")
    print("\n".join(linhas))


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    args = sys.argv[1:]
    if args[:1] == ["ler"] and len(args) > 1:
        return ler(args[1])
    if args[:1] == ["buscar"] and len(args) > 1:
        return buscar(" ".join(args[1:]))
    if args[:1] == ["links"] and len(args) > 1:
        return links(args[1])
    servidor = ThreadingHTTPServer(("127.0.0.1", PORTA), Cofre)  # só esta máquina
    print(f"Cofre em http://127.0.0.1:{PORTA}  (Ctrl+C para sair)")
    if "--sem-navegador" not in args:
        webbrowser.open(f"http://127.0.0.1:{PORTA}")
    servidor.serve_forever()


if __name__ == "__main__":
    main()
