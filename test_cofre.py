"""Cofre de notas: resolução de [[links]], backlinks e bloqueio de caminhos fora do cofre."""
import importlib.util
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location("cofre", Path(__file__).parent / "scripts" / "cofre.py")
cofre = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cofre)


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

    srv = ThreadingHTTPServer(("127.0.0.1", 0), cofre.Cofre)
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
