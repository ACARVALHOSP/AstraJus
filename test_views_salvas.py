from datetime import datetime, timezone
import pytest

from db import RegistroClientesCasos


def _agora():
    return datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)


def test_views_salvas_crud_e_permissoes(tmp_path):
    repo = RegistroClientesCasos(tmp_path / "cnj.db")

    # Cria view privada e view compartilhada
    v_priv = repo.criar_view_salva(
        "casos", "Minha carteira", "camila@esc.br", False,
        {"filtros": {"responsavel": "camila@esc.br"}, "sorting": [{"id": "proximo", "desc": False}]},
        _agora,
    )
    v_comp = repo.criar_view_salva(
        "casos", "Prazos da semana", "camila@esc.br", True,
        {"filtros": {"atalho": "atrasado"}, "columnVisibility": {"cliente": True}},
        _agora,
    )

    # Camila vê ambas
    vis_camila = repo.listar_views_salvas("casos", "camila@esc.br")
    assert [v["id"] for v in vis_camila] == [v_priv["id"], v_comp["id"]]
    assert all(v["propria"] for v in vis_camila)

    # Rafael só vê a compartilhada
    vis_rafael = repo.listar_views_salvas("casos", "rafael@esc.br")
    assert [v["id"] for v in vis_rafael] == [v_comp["id"]]
    assert vis_rafael[0]["propria"] is False

    # Rafael não pode editar nem excluir view da Camila
    with pytest.raises(PermissionError):
        repo.atualizar_view_salva(v_comp["id"], "rafael@esc.br", {"nome": "Hack"}, _agora)
    with pytest.raises(PermissionError):
        repo.excluir_view_salva(v_comp["id"], "rafael@esc.br")

    # Camila consegue atualizar
    atualizada = repo.atualizar_view_salva(v_priv["id"], "camila@esc.br", {"nome": "Carteira TJSP", "compartilhada": True}, _agora)
    assert atualizada is not None
    assert atualizada["nome"] == "Carteira TJSP"
    assert atualizada["compartilhada"] is True

    # Admin consegue excluir mesmo não sendo dono
    assert repo.excluir_view_salva(v_priv["id"], "admin@esc.br", admin=True) is True
    assert repo.excluir_view_salva("inexistente", "admin@esc.br", admin=True) is False
