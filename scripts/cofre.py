"""Cofre: o "Obsidian" do AstraJus. Notas Markdown com [[links]], backlinks, busca e grafo.

Uso:
  python scripts/cofre.py                    abre o cofre no navegador (http://127.0.0.1:8765)
  python scripts/cofre.py buscar <termos>    seções mais relevantes (BM25): arquivo#título (~tokens) — trecho
  python scripts/cofre.py links <nota>       links de saída e backlinks de uma nota
  python scripts/cofre.py ler <arquivo>      esboço: funções/classes (código) ou títulos (.md), com linhas
  python scripts/cofre.py ler <arquivo>::<funcao>   só o código daquela função (ex.: db.py::Classe.metodo)
  python scripts/cofre.py ler <arquivo.md>#<título> só aquela seção do documento (título parcial vale, se único)

Mantém só módulos leves no topo: `ler` e `buscar` rodam a cada passo do agente, então o servidor web
(http.server, webbrowser) fica em cofre_http.py e só é importado ao abrir a interface.
"""
import math
import re
import sys
import unicodedata
from collections import Counter
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
NOTAS = RAIZ / "notas"
LINK = re.compile(r"\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|[^\]]*)?\]\]")
CODIGO = re.compile(r"```.*?```|`[^`\n]*`", re.S)  # [[x]] dentro de código não é link
RESUMO = re.compile(r"^---\s*\n(?:.*\n)*?resumo:\s*(.+)\n(?:.*\n)*?---", re.M)
CABECALHO = re.compile(r"#{1,6}\s+(.*\S)")
TS_SIMBOLO = re.compile(r"^(?:export\s+)?(?:default\s+)?(?:async\s+)?(?:function\*?\s+(\w+)|(?:const|let|class)\s+(\w+))", re.M)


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


def _arquivo(caminho: str) -> Path:
    arq = (RAIZ / caminho).resolve()
    if not arq.is_relative_to(RAIZ.resolve()) or not arq.is_file() or ".venv" in arq.parts or "node_modules" in arq.parts:
        raise ValueError(f"arquivo inválido: {caminho}")
    return arq


# ---------- Markdown: seções e busca por relevância ----------

def secoes(texto: str) -> list[tuple[str, int, int]]:
    """Seções de um Markdown: (título, linha inicial, linha final). O que vem antes do 1º título é '(início)'."""
    linhas = texto.split("\n")
    marcas, cerca = [], False
    for i, linha in enumerate(linhas, 1):
        if linha.lstrip().startswith("```"):
            cerca = not cerca
        elif not cerca and (m := CABECALHO.match(linha)):
            marcas.append((i, m.group(1).strip()))
    if not marcas or marcas[0][0] > 1:
        marcas.insert(0, (1, "(início)"))
    achadas = []
    for k, (ini, titulo) in enumerate(marcas):
        fim = marcas[k + 1][0] - 1 if k + 1 < len(marcas) else len(linhas)
        while fim > ini and not linhas[fim - 1].strip():
            fim -= 1
        if titulo == "(início)" and not "".join(linhas[ini - 1:fim]).strip():
            continue
        achadas.append((titulo, ini, fim))
    return achadas


def _plano(s: str) -> str:
    s = unicodedata.normalize("NFD", s.lower())
    return "".join(c for c in s if not unicodedata.combining(c))


def _termos(s: str) -> list[str]:
    """Palavras sem acento e sem plural simples ('tarifas' casa com 'tarifa')."""
    return [t[:-1] if len(t) > 3 and t.endswith("s") else t for t in re.findall(r"[a-z0-9_]+", _plano(s))]


def _tokens(texto: str) -> int:
    return round(len(texto) / 3.5)  # estimativa: ~3,5 caracteres por token em português/código


def buscar(consulta: str, limite: int = 6) -> None:
    """Ranqueia SEÇÕES (BM25) de todos os .md do cofre; título e caminho pesam mais que o corpo."""
    q = set(_termos(consulta))
    if not q:
        sys.exit("consulta vazia")
    docs = []
    for p in arquivos():
        texto = p.read_text(encoding="utf-8")
        linhas = texto.split("\n")
        rel = p.relative_to(RAIZ).as_posix()
        for titulo, ini, fim in secoes(texto):
            corpo = linhas[ini - 1:fim]
            docs.append((rel, titulo, ini, fim, corpo, Counter(_termos(titulo) * 3 + _termos(rel) + _termos("\n".join(corpo)))))
    n = len(docs)
    medio = sum(sum(d[5].values()) for d in docs) / n
    idf = {t: math.log(1 + (n - df + 0.5) / (df + 0.5)) for t in q if (df := sum(1 for d in docs if t in d[5]))}
    k1, b = 1.5, 0.75
    pontuados = []
    for d in docs:
        tam = sum(d[5].values())
        pontos = sum(idf[t] * d[5][t] * (k1 + 1) / (d[5][t] + k1 * (1 - b + b * tam / medio)) for t in idf if d[5][t])
        if pontos:
            pontuados.append((pontos, d))
    if not pontuados:
        print("nada encontrado")
    for _, (rel, titulo, ini, fim, corpo, _c) in sorted(pontuados, key=lambda x: -x[0])[:limite]:
        util = [x.strip() for x in corpo[1:] if x.strip() and not x.strip().startswith(("#", "---", "<!--"))]
        trecho = next((x for x in util if q & set(_termos(x))), util[0] if util else "")
        print(f"{rel}#{titulo} (~{_tokens(chr(10).join(corpo))} tok) — {trecho.replace('*', '')[:100]}")


def achar_secao(ref: str) -> tuple[Path, tuple[str, int, int]]:
    """'arquivo.md#título' -> (arquivo, seção). O título casa sem acento/maiúsculas; parcial vale se único."""
    caminho, _, titulo = ref.partition("#")
    arq = _arquivo(caminho)
    todas = secoes(arq.read_text(encoding="utf-8"))
    alvo = _plano(titulo.strip())
    candidatas = [s for s in todas if _plano(s[0]) == alvo] or [s for s in todas if alvo and alvo in _plano(s[0])]
    if len(candidatas) != 1:
        raise ValueError(f"seção '{titulo}' {'ambígua' if candidatas else 'não encontrada'} em {caminho}; títulos: "
                         + " | ".join(s[0] for s in (candidatas or todas)))
    return arq, candidatas[0]


def links(alvo: str) -> None:
    n = carregar().get(alvo)
    if not n:
        sys.exit(f"nota não encontrada: {alvo}")
    print("saída:", ", ".join(n["links"]) or "—")
    print("backlinks:", ", ".join(n["backlinks"]) or "—")


# ---------- Código: funções e classes ----------

def simbolos(arquivo: Path) -> dict[str, tuple[int, int]]:
    """Funções e classes de um arquivo: nome -> (linha inicial, linha final). Métodos como Classe.metodo."""
    texto = arquivo.read_text(encoding="utf-8")
    achados: dict[str, tuple[int, int]] = {}
    if arquivo.suffix == ".py":
        import ast  # adiado: só `ler` de código Python precisa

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
    arq = _arquivo(caminho)
    todos = simbolos(arq)
    if nome in todos:
        return arq, nome, todos[nome]
    parecidos = [k for k in todos if k.endswith("." + nome)]
    if len(parecidos) == 1:
        return arq, parecidos[0], todos[parecidos[0]]
    raise ValueError(f"símbolo '{nome}' não encontrado em {caminho}" + (f"; talvez: {', '.join(parecidos)}" if parecidos else ""))


def ler(ref: str) -> None:
    """Código: sem '::' lista o esboço, com '::' o trecho. Markdown: sem '#' lista os títulos, com '#' a seção."""
    try:
        if "::" in ref:
            arq, nome, (ini, fim) = achar_simbolo(ref)
            rotulo = f"{arq.relative_to(RAIZ).as_posix()}::{nome}"
        elif ref.partition("#")[0].endswith(".md") and "#" in ref:
            arq, (titulo, ini, fim) = achar_secao(ref)
            rotulo = f"{arq.relative_to(RAIZ).as_posix()}#{titulo}"
        else:
            arq = _arquivo(ref)
            if arq.suffix == ".md":
                linhas = arq.read_text(encoding="utf-8").split("\n")
                for titulo, ini, fim in secoes("\n".join(linhas)):
                    print(f"{titulo}  L{ini}-{fim} (~{_tokens(chr(10).join(linhas[ini - 1:fim]))} tok)")
            else:
                for nome, (ini, fim) in simbolos(arq).items():
                    print(f"{nome}  L{ini}-{fim} ({fim - ini + 1} linhas)")
            return
    except ValueError as e:
        sys.exit(str(e))
    print(f"# {rotulo}  L{ini}-{fim}")
    print("\n".join(arq.read_text(encoding="utf-8").split("\n")[ini - 1:fim]))


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    args = sys.argv[1:]
    if args[:1] == ["ler"] and len(args) > 1:
        return ler(args[1])
    if args[:1] == ["buscar"] and len(args) > 1:
        return buscar(" ".join(args[1:]))
    if args[:1] == ["links"] and len(args) > 1:
        return links(args[1])
    import cofre_http  # só a interface web precisa do servidor
    cofre_http.servir("--sem-navegador" not in args)


if __name__ == "__main__":
    main()
