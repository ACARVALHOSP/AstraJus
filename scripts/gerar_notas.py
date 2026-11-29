"""Gera os mapas do cofre de notas (notas/mapa-*.md, lidos pelo scripts/cofre.py) a partir do próprio código.

Uso: python scripts/gerar_notas.py            (reescreve os mapas)
     python scripts/gerar_notas.py --checar   (sai com 1 se algum mapa estiver desatualizado)
"""
import ast
import re
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
NOTAS = RAIZ / "notas"
AVISO = "<!-- gerado por scripts/gerar_notas.py — não editar à mão -->\n"


def _linhas(p: Path) -> int:
    return sum(1 for _ in p.open(encoding="utf-8"))


def mapa_backend() -> str:
    linhas = ["---\nresumo: Cada módulo Python da raiz — o que faz, tamanho e teste.\n---\n" + AVISO, "# Mapa do backend\n", "Módulos Python da raiz: 1ª linha da docstring · nº de linhas.\n"]
    for p in sorted(RAIZ.glob("*.py")):
        if p.name.startswith("test_"):
            continue
        doc = ast.get_docstring(ast.parse(p.read_text(encoding="utf-8"))) or "—"
        teste = RAIZ / f"test_{p.stem}.py"
        extra = f" · teste: [{teste.name}](../{teste.name})" if teste.exists() else ""
        linhas.append(f"- [{p.name}](../{p.name}) ({_linhas(p)}) — {doc.splitlines()[0]}{extra}")
    return "\n".join(linhas) + "\n"


def mapa_frontend() -> str:
    src = RAIZ / "frontend" / "src"
    linhas = ["---\nresumo: Telas React/Radix e módulos opcionais do frontend.\n---\n" + AVISO, "# Mapa do frontend\n", "Telas em `frontend/src/routes` (arquivo · nº de linhas · subpasta de componentes).\n"]
    for p in sorted((src / "routes").glob("*.tsx")):
        sub = [d for d in (src / "routes").iterdir() if d.is_dir() and d.name.replace("-", "") == p.stem.lower()]
        extra = f" · [{sub[0].name}/](../frontend/src/routes/{sub[0].name})" if sub else ""
        linhas.append(f"- [{p.name}](../frontend/src/routes/{p.name}) ({_linhas(p)}){extra}")
    linhas.append("\n## Módulos opcionais (`frontend/src/modulos`)\n")
    for d in sorted(x for x in (src / "modulos").iterdir() if x.is_dir()):
        linhas.append(f"- [{d.name}/](../frontend/src/modulos/{d.name})")
    return "\n".join(linhas) + "\n"


def ferramentas_mcp() -> str:
    codigo = (RAIZ / "server.py").read_text(encoding="utf-8")
    arvore = ast.parse(codigo)
    linhas = ["---\nresumo: Ferramentas @mcp.tool do server.py com linha e descrição.\n---\n" + AVISO, "# Ferramentas MCP\n", "Funções `@mcp.tool` em [server.py](../server.py): linha · 1ª linha da docstring.\n"]
    for no in arvore.body:
        if isinstance(no, (ast.FunctionDef, ast.AsyncFunctionDef)) and any(
            re.match(r"mcp\.tool", ast.unparse(d)) for d in no.decorator_list
        ):
            doc = (ast.get_docstring(no) or "—").splitlines()[0]
            linhas.append(f"- `{no.name}` (L{no.lineno}) — {doc}")
    return "\n".join(linhas) + "\n"


MAPAS = {"mapa-backend.md": mapa_backend, "mapa-frontend.md": mapa_frontend, "ferramentas-mcp.md": ferramentas_mcp}


REF = re.compile(r"`([\w/.\-]+\.(?:py|tsx?|mjs))::([\w.]+)`")


def refs_quebradas() -> list[str]:
    """Referências `arquivo::função` das notas à mão que o código não tem mais (função renomeada ou apagada)."""
    import cofre  # mesma pasta (scripts/); é o mesmo resolvedor do comando `cofre.py ler`
    ruins = []
    for p in sorted(NOTAS.glob("*.md")):
        for arq, simbolo in REF.findall(p.read_text(encoding="utf-8")):
            try:
                cofre.achar_simbolo(f"{arq}::{simbolo}")
            except ValueError as e:
                ruins.append(f"{p.name} → {e}")
    return ruins


def hook() -> int:
    """Hook Stop do Claude Code: ao fim da tarefa, atualiza os mapas e, se mudaram, devolve a vez ao Claude."""
    import json
    sys.stderr.reconfigure(encoding="utf-8")  # o Claude Code lê a mensagem em UTF-8; o console do Windows não
    try:
        if json.load(sys.stdin).get("stop_hook_active"):
            return 0  # já é a volta pedida por este hook: não prende o Claude em laço
    except ValueError:
        pass
    velhos = [nome for nome, gerar in MAPAS.items()
              if not (NOTAS / nome).exists() or (NOTAS / nome).read_text(encoding="utf-8") != gerar()]
    quebradas = refs_quebradas()
    if not velhos and not quebradas:
        return 0
    for nome in velhos:
        (NOTAS / nome).write_text(MAPAS[nome](), encoding="utf-8", newline="\n")
    avisos = []
    if velhos:
        avisos.append(f"os mapas {', '.join(velhos)} estavam desatualizados e foram regenerados em notas/ "
                      "(inclua-os no commit desta tarefa; confira se alguma nota de área também precisa mudar)")
    if quebradas:
        avisos.append("referências `arquivo::função` que não existem mais, corrija nas notas: " + "; ".join(quebradas))
    print("Cofre: " + ". ".join(avisos) + ".", file=sys.stderr)
    return 2


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    if "--hook" in sys.argv:
        return hook()
    checar = "--checar" in sys.argv
    velhos = []
    for nome, gerar in MAPAS.items():
        alvo, texto = NOTAS / nome, gerar()
        assert AVISO in texto and texto.count("\n- ") > 0, f"{nome} saiu vazio"
        atual = alvo.read_text(encoding="utf-8") if alvo.exists() else ""
        if atual != texto:
            velhos.append(nome)
            if not checar:
                alvo.write_text(texto, encoding="utf-8", newline="\n")
    print(("desatualizados: " if checar else "atualizados: ") + (", ".join(velhos) or "nenhum"))
    quebradas = refs_quebradas()
    for q in quebradas:
        print("referência quebrada:", q)
    return 1 if checar and (velhos or quebradas) else 0


if __name__ == "__main__":
    sys.exit(main())
