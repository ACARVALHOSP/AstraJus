"""Gera os modelos de peça de exemplo (DOCX) da "Minuta de 1 clique" em modelos_exemplo/.

Uso:  python scripts/gerar_modelos_pecas.py
Cada modelo usa campos {{assim}} que o AstraJus preenche sozinho (publicação, processo, prazo, cliente) ou deixa
para você digitar na tela Gerar minuta. Os textos são ESTRUTURAS de exemplo: revise o conteúdo jurídico antes de usar.
"""
import re
import sys
from pathlib import Path

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK
from docx.oxml.ns import qn
from docx.shared import Cm, Pt

PASTA = Path(__file__).resolve().parents[1] / "modelos_exemplo"

TEMPESTIVIDADE = (
    "A parte foi intimada por meio de **{{publicacao_tipo}}** disponibilizada em **{{publicacao_data}}** "
    "({{prazo_nome}}). O prazo termina em **{{prazo_final}}**, de modo que a presente peça é tempestiva."
)
ADVOGADO = "{{advogado_nome}}"


def novo_documento() -> Document:
    doc = Document()
    secao = doc.sections[0]
    secao.left_margin, secao.right_margin, secao.top_margin, secao.bottom_margin = Cm(3), Cm(2), Cm(3), Cm(2)
    normal = doc.styles["Normal"]
    normal.font.name, normal.font.size = "Times New Roman", Pt(12)
    normal.element.rPr.rFonts.set(qn("w:eastAsia"), "Times New Roman")
    normal.paragraph_format.line_spacing = 1.5
    normal.paragraph_format.space_after = Pt(6)
    return doc


def texto(paragrafo, conteudo: str) -> None:
    """**negrito** vira run em negrito; o resto fica como está (os {{campos}} ficam sempre dentro de um run só)."""
    for i, parte in enumerate(re.split(r"\*\*", conteudo)):
        if parte:
            paragrafo.add_run(parte).bold = i % 2 == 1


def corpo(doc, conteudo: str, recuo: bool = True, alinhamento=WD_ALIGN_PARAGRAPH.JUSTIFY):
    p = doc.add_paragraph()
    p.alignment = alinhamento
    if recuo:
        p.paragraph_format.first_line_indent = Cm(1.25)
    texto(p, conteudo)
    return p


def titulo(doc, conteudo: str):
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.space_before = Pt(18)
    p.paragraph_format.space_after = Pt(12)
    p.add_run(conteudo).bold = True
    return p


def secao(doc, conteudo: str):
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(10)
    p.paragraph_format.keep_with_next = True
    p.add_run(conteudo).bold = True
    return p


def enderecamento(doc, forma: str = "EXCELENTÍSSIMO(A) SENHOR(A) DOUTOR(A) JUIZ(A) DE DIREITO DA") -> None:
    p = doc.add_paragraph()
    p.paragraph_format.space_after = Pt(36)
    p.add_run(f"{forma} {{{{enderecamento}}}}").bold = True


def referencia(doc, extra: tuple[str, ...] = ()) -> None:
    for linha in ("Processo nº **{{processo_numero}}**", "{{publicacao_classe}}", *extra):
        p = doc.add_paragraph()
        p.paragraph_format.space_after = Pt(0)
        texto(p, linha)
    doc.add_paragraph()


def fecho(doc) -> None:
    corpo(doc, "Termos em que, pede deferimento.", recuo=True)
    corpo(doc, "{{data_extenso}}.", recuo=False, alinhamento=WD_ALIGN_PARAGRAPH.LEFT)
    for linha in (ADVOGADO, "OAB {{advogado_oab}}"):
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.paragraph_format.space_after = Pt(0)
        p.add_run(linha)


def nova_pagina(doc) -> None:
    doc.add_paragraph().add_run().add_break(WD_BREAK.PAGE)


def manifestacao_simples() -> Document:
    doc = novo_documento()
    enderecamento(doc)
    referencia(doc, ("Parte representada: **{{cliente_nome}}** ({{cliente_polo}})",))
    titulo(doc, "MANIFESTAÇÃO")
    corpo(doc, "**{{cliente_nome}}**, nos autos do processo em epígrafe, vem, respeitosamente, por seu advogado, em atenção à "
               "**{{publicacao_tipo}}** disponibilizada em **{{publicacao_data}}**, manifestar-se nos seguintes termos:")
    corpo(doc, "{{manifestacao}}")
    corpo(doc, "Diante do exposto, requer a juntada da presente manifestação aos autos e o regular prosseguimento do feito. {{pedidos}}")
    fecho(doc)
    return doc


def contestacao() -> Document:
    doc = novo_documento()
    enderecamento(doc)
    referencia(doc)
    titulo(doc, "CONTESTAÇÃO")
    corpo(doc, "**{{cliente_nome}}**, já qualificado(a) nos autos da **{{caso_acao}}** ajuizada por **{{caso_autor}}** em face de "
               "**{{caso_reu}}**, vem, respeitosamente, por seu advogado, apresentar **CONTESTAÇÃO**, com fundamento nos arts. 335 e "
               "seguintes do Código de Processo Civil, pelas razões de fato e de direito a seguir expostas.")
    secao(doc, "I – DA TEMPESTIVIDADE")
    corpo(doc, TEMPESTIVIDADE)
    secao(doc, "II – SÍNTESE DA DEMANDA")
    corpo(doc, "{{sintese}}")
    secao(doc, "III – DAS PRELIMINARES")
    corpo(doc, "{{preliminares}}")
    secao(doc, "IV – DO MÉRITO")
    corpo(doc, "{{merito}}")
    secao(doc, "V – DAS PROVAS")
    corpo(doc, "Protesta provar o alegado por todos os meios de prova em direito admitidos, notadamente a documental, a testemunhal "
               "e a pericial, se necessária, bem como pelo depoimento pessoal da parte contrária.")
    secao(doc, "VI – DOS PEDIDOS")
    corpo(doc, "Ante o exposto, requer: (a) o acolhimento das preliminares suscitadas, se for o caso; (b) no mérito, a total "
               "improcedência dos pedidos formulados na petição inicial; (c) a condenação da parte autora ao pagamento das custas "
               "processuais e dos honorários advocatícios; (d) a produção de todas as provas admitidas em direito. {{pedidos}}")
    fecho(doc)
    return doc


def replica() -> Document:
    doc = novo_documento()
    enderecamento(doc)
    referencia(doc)
    titulo(doc, "RÉPLICA À CONTESTAÇÃO")
    corpo(doc, "**{{cliente_nome}}**, já qualificado(a) nos autos do processo em epígrafe, vem, respeitosamente, por seu advogado, "
               "apresentar **RÉPLICA** à contestação, nos termos dos arts. 350 e 351 do Código de Processo Civil, pelos fundamentos "
               "a seguir.")
    secao(doc, "I – DA TEMPESTIVIDADE")
    corpo(doc, TEMPESTIVIDADE)
    secao(doc, "II – SÍNTESE DA CONTESTAÇÃO")
    corpo(doc, "{{sintese}}")
    secao(doc, "III – DA IMPUGNAÇÃO ÀS PRELIMINARES")
    corpo(doc, "{{preliminares}}")
    secao(doc, "IV – DO MÉRITO E DOS DOCUMENTOS JUNTADOS")
    corpo(doc, "{{merito}}")
    secao(doc, "V – DOS PEDIDOS")
    corpo(doc, "Ante o exposto, requer: (a) a rejeição das preliminares arguidas; (b) a procedência dos pedidos formulados na petição "
               "inicial; (c) a produção das provas anteriormente requeridas. {{pedidos}}")
    fecho(doc)
    return doc


def apelacao() -> Document:
    doc = novo_documento()
    enderecamento(doc)
    referencia(doc)
    titulo(doc, "APELAÇÃO")
    corpo(doc, "**{{cliente_nome}}**, já qualificado(a) nos autos do processo em epígrafe, inconformado(a) com a r. sentença proferida, "
               "vem, respeitosamente, por seu advogado, interpor **APELAÇÃO**, com fundamento no art. 1.009 e seguintes do Código de "
               "Processo Civil, requerendo seja o recurso recebido nos efeitos legais e determinada a remessa dos autos ao Egrégio "
               "**{{tribunal}}**, com as razões anexas.")
    corpo(doc, TEMPESTIVIDADE)
    corpo(doc, "Preparo: {{preparo}}")
    corpo(doc, "Nesses termos, pede deferimento.", recuo=True)
    corpo(doc, "{{data_extenso}}.", recuo=False, alinhamento=WD_ALIGN_PARAGRAPH.LEFT)
    nova_pagina(doc)
    titulo(doc, "RAZÕES DE APELAÇÃO")
    for linha in ("Apelante: **{{cliente_nome}}**", "Apelado(a): **{{parte_contraria}}**", "Processo nº **{{processo_numero}}**"):
        p = doc.add_paragraph()
        p.paragraph_format.space_after = Pt(0)
        texto(p, linha)
    doc.add_paragraph()
    corpo(doc, "Egrégio Tribunal, Colenda Câmara, Douto(a) Relator(a),", recuo=False, alinhamento=WD_ALIGN_PARAGRAPH.LEFT)
    secao(doc, "I – SÍNTESE DO PROCESSO E DA SENTENÇA")
    corpo(doc, "{{sintese}}")
    secao(doc, "II – DO CABIMENTO E DA TEMPESTIVIDADE")
    corpo(doc, "O recurso é cabível, nos termos do art. 1.009 do Código de Processo Civil, e tempestivo, conforme demonstrado na "
               "petição de interposição.")
    secao(doc, "III – DAS RAZÕES PARA A REFORMA DA SENTENÇA")
    corpo(doc, "{{razoes}}")
    secao(doc, "IV – DOS PEDIDOS")
    corpo(doc, "Ante o exposto, requer o conhecimento e o provimento do recurso, para reformar a r. sentença nos termos acima "
               "expostos, com a inversão dos ônus da sucumbência, se for o caso. {{pedidos}}")
    fecho(doc)
    return doc


def contrarrazoes() -> Document:
    doc = novo_documento()
    enderecamento(doc)
    referencia(doc, ("Apelante: **{{parte_contraria}}**", "Apelado(a): **{{cliente_nome}}**"))
    titulo(doc, "CONTRARRAZÕES DE APELAÇÃO")
    corpo(doc, "**{{cliente_nome}}**, apelado(a) nos autos do processo em epígrafe, vem, respeitosamente, por seu advogado, "
               "apresentar **CONTRARRAZÕES** à apelação interposta por **{{parte_contraria}}**, nos termos do art. 1.010, §1º, do "
               "Código de Processo Civil, pelas razões a seguir.")
    secao(doc, "I – DA TEMPESTIVIDADE")
    corpo(doc, TEMPESTIVIDADE)
    secao(doc, "II – SÍNTESE DO RECURSO")
    corpo(doc, "{{sintese}}")
    secao(doc, "III – DAS PRELIMINARES DE NÃO CONHECIMENTO")
    corpo(doc, "{{preliminares}}")
    secao(doc, "IV – DO MÉRITO: A MANUTENÇÃO DA SENTENÇA")
    corpo(doc, "{{razoes}}")
    secao(doc, "V – DOS PEDIDOS")
    corpo(doc, "Ante o exposto, requer: (a) o não conhecimento do recurso, se verificada alguma das preliminares acima; (b) no mérito, "
               "o desprovimento da apelação, com a manutenção integral da r. sentença; (c) a majoração dos honorários advocatícios "
               "em grau recursal, nos termos do art. 85, §11, do Código de Processo Civil. {{pedidos}}")
    fecho(doc)
    return doc


MODELOS = {
    "minuta-manifestacao-simples.docx": manifestacao_simples,
    "minuta-contestacao.docx": contestacao,
    "minuta-replica.docx": replica,
    "minuta-apelacao.docx": apelacao,
    "minuta-contrarrazoes.docx": contrarrazoes,
}


def gerar(pasta: Path = PASTA) -> list[Path]:
    pasta.mkdir(parents=True, exist_ok=True)
    caminhos = []
    for nome, montar in MODELOS.items():
        caminho = pasta / nome
        montar().save(caminho)
        caminhos.append(caminho)
    return caminhos


if __name__ == "__main__":
    for c in gerar():
        print(c.relative_to(PASTA.parent))
    sys.exit(0)
