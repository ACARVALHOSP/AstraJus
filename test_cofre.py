"""Cofre de notas: resolução de [[links]], backlinks e bloqueio de caminhos fora do cofre."""
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent / "scripts"))
import cofre  # noqa: E402
import cofre_http  # noqa: E402


@pytest.fixture
def cofre_tmp(tmp_path, monkeypatch):
    (tmp_path / "notas").mkdir()
    (tmp_path / "docs").mkdir()
    (tmp_path / "notas" / "INDEX.md").write_text("---\nresumo: entrada\n---\n[[prazos]] [[CONTEXT|glossário]] [[docs/ref#x]] [[nova]]", encoding="utf-8")
    (tmp_path / "notas" / "prazos.md").write_text("ver [[index]] e `[[codigo]]`\n```\n[[bloco]]\n```", encoding="utf-8")
    (tmp_path / "CONTEXT.md").write_text("# glossário", encoding="utf-8")
    (tmp_path / "docs" / "ref.md").write_text("ref", encoding="utf-8")
    monkeypatch.setattr(cofre, "RAIZ", tmp_path)
    monkeypatch.setattr(cofre, "NOTAS", tmp_path / "notas")
    return tmp_path


def test_links_resumo_e_backlinks(cofre_tmp):
    notas = cofre.carregar()
    assert notas["INDEX"]["resumo"] == "entrada"
    assert notas["INDEX"]["links"] == ["CONTEXT", "docs/ref", "nova", "prazos"]
    assert notas["prazos"]["links"] == ["INDEX"]  # resolve sem diferenciar maiúsculas
    assert notas["CONTEXT"]["backlinks"] == ["INDEX"]
    assert notas["INDEX"]["backlinks"] == ["prazos"]


def test_caminho_seguro(cofre_tmp):
    assert cofre.caminho_seguro("CONTEXT") == cofre_tmp / "CONTEXT.md"
    assert cofre.caminho_seguro("decisoes/nova") == (cofre_tmp / "notas" / "decisoes" / "nova.md").resolve()
    for ruim in ("../server", "../../x", "a\\..\\..\\b", "c:/x"):
        with pytest.raises(ValueError):
            cofre.caminho_seguro(ruim)


def test_origens_do_painel(cofre_tmp):
    import threading
    import urllib.error
    import urllib.request
    from http.server import ThreadingHTTPServer

    srv = ThreadingHTTPServer(("127.0.0.1", 0), cofre_http.Cofre)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}/api/notas"
    try:
        def pedir(origem, metodo="GET", corpo=None, url=base):
            req = urllib.request.Request(url, data=corpo, method=metodo, headers={"Origin": origem})
            try:
                with urllib.request.urlopen(req) as r:
                    return r.status, r.headers
            except urllib.error.HTTPError as e:
                return e.code, e.headers

        st, h = pedir("https://191-252-110-22.sslip.io")
        assert st == 200 and h["Access-Control-Allow-Origin"] == "https://191-252-110-22.sslip.io"
        st, h = pedir("https://191-252-110-22.sslip.io", "OPTIONS")
        assert st == 204 and h["Access-Control-Allow-Private-Network"] == "true"
        assert pedir("https://site-qualquer.com")[0] == 403
        assert pedir("https://site-qualquer.com", "OPTIONS")[0] == 403
        assert pedir("https://site-qualquer.com", "PUT", b"x", base + "?n=invasao")[0] == 403
        assert not (cofre_tmp / "notas" / "invasao.md").exists()
    finally:
        srv.shutdown()


def test_ler_so_o_trecho(cofre_tmp, capsys):
    (cofre_tmp / "mod.py").write_text(
        "def solta():\n    return 1\n\n\n@decorador\nclass Repo:\n    def criar(self):\n        return 2\n\n    def listar(self):\n        return 3\n",
        encoding="utf-8")
    (cofre_tmp / "tela.tsx").write_text(
        "import x from 'y'\n\nexport default function Tela() {\n  return 1\n}\n\nconst util = () => {\n  return 2\n}\n", encoding="utf-8")
    assert cofre.simbolos(cofre_tmp / "mod.py") == {"solta": (1, 2), "Repo": (5, 11), "Repo.criar": (7, 8), "Repo.listar": (10, 11)}
    assert cofre.simbolos(cofre_tmp / "tela.tsx") == {"Tela": (3, 5), "util": (7, 9)}
    cofre.ler("mod.py::criar")  # aceita só o nome do método quando é único
    saida = capsys.readouterr().out
    assert "def criar" in saida and "return 2" in saida and "listar" not in saida and "solta" not in saida
    cofre.ler("tela.tsx::util")
    assert "const util" in capsys.readouterr().out
    for ruim in ("mod.py::nao_existe", "../fora.py::x", "mod.py::"):
        with pytest.raises(ValueError):
            cofre.achar_simbolo(ruim)


def test_import_leve():
    """ler/buscar rodam a cada passo do agente: o núcleo não pode puxar o servidor web."""
    codigo = "import sys; sys.path.insert(0, 'scripts'); import cofre; print('http.server' in sys.modules, 'webbrowser' in sys.modules, 'ast' in sys.modules)"
    saida = subprocess.run([sys.executable, "-c", codigo], capture_output=True, text=True, cwd=Path(__file__).parent).stdout.split()
    assert saida == ["False", "False", "False"]


DOC = (
    "---\nresumo: x\n---\nIntro solta\n\n# Guia\n\n## Rotas públicas\ntexto das rotas\n\n"
    "```\n## isto é código, não título\n```\n\n## Tarifa por hora\no valor da tarifa é copiado\n\n## Outra\nfim\n"
)


def test_secoes_e_ler_secao(cofre_tmp, capsys):
    (cofre_tmp / "docs" / "guia.md").write_text(DOC, encoding="utf-8")
    assert [s[0] for s in cofre.secoes(DOC)] == ["(início)", "Guia", "Rotas públicas", "Tarifa por hora", "Outra"]
    cofre.ler("docs/guia.md#tarifa")  # parcial, sem maiúsculas
    saida = capsys.readouterr().out
    assert "o valor da tarifa é copiado" in saida and "texto das rotas" not in saida and "fim" not in saida
    cofre.ler("docs/guia.md#rotas publicas")  # sem acento; o bloco de código com '##' fica dentro da seção
    saida = capsys.readouterr().out
    assert "texto das rotas" in saida and "isto é código" in saida and "Tarifa" not in saida
    cofre.ler("docs/guia.md")  # esboço de títulos
    assert "Tarifa por hora  L" in capsys.readouterr().out
    with pytest.raises(ValueError):
        cofre.achar_secao("docs/guia.md#nao existe")
    with pytest.raises(ValueError):
        cofre.achar_secao("docs/guia.md#o")  # ambíguo: casa com várias seções


def test_buscar_ordena_por_relevancia(cofre_tmp, capsys):
    (cofre_tmp / "docs" / "guia.md").write_text(DOC, encoding="utf-8")
    cofre.buscar("tarifas")  # plural casa com singular
    linhas = capsys.readouterr().out.strip().split("\n")
    assert linhas[0].startswith("docs/guia.md#Tarifa por hora") and len(linhas) == 1
    cofre.buscar("palavra-inexistente-xyz")
    assert "nada encontrado" in capsys.readouterr().out
