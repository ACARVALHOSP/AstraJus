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
