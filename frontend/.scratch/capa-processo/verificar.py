import re
from pathlib import Path
from playwright.sync_api import sync_playwright, expect

OUT = Path(__file__).parent
numero = '10018401920265020072'
caso = dict(
    id='c1',
    titulo='Bruno da Silva Miguel X Carrefour Comercio E Industria Ltda',
    processos=[numero],
    cliente_id='cli1',
    clientes_adicionais=[],
    polos=[dict(cliente_id='cli1', nome='Cliente Vinculado Pelo Polo', polo='ativo', origem='manual')],
    acao='Reclamação Trabalhista',
    foro='72ª Vara do Trabalho',
    responsavel='Ariel',
    ultima_movimentacao_data='2026-10-29T10:00:00',
    ultima_movimentacao_descricao='Audiência designada',
)
clientes = [
    dict(id='cli1', nome='Cliente Vinculado Pelo Polo', perfil='cliente'),
    dict(id='cli2', nome='Carrefour Comercio E Industria Ltda', perfil='parte_contraria'),
]
capa = dict(
    nome_processo=caso['titulo'],
    tipo_justica='Justiça do Trabalho',
    tribunal='TRT2',
    classe='Reclamação Trabalhista',
    orgao_julgador=caso['foro'],
    data_distribuicao='20260102123000',
    assuntos=['Verbas rescisórias'],
    cidade='São Paulo',
    uf='SP',
    grau='G1',
    nivel_sigilo=0,
    atualizado_em='2026-10-30T12:00:00Z',
    consultado_em='2026-10-30T12:00:00Z',
    editado_em=None,
    monitorando=False,
    partes=[
        dict(nome='Autor Um', polo='A'),
        dict(nome='Autor Dois', polo='A'),
        dict(nome='Autor Tres', polo='A'),
        dict(nome='Carrefour Comercio E Industria Ltda', polo='P'),
        dict(nome='Terceiro sem polo'),
    ],
    advogados=[
        dict(advogado=dict(nome='Ariel de Souza Carvalho', numero_oab='450598', uf_oab='SP')),
    ],
    movimentos=[
        dict(nome='Distribuído', dataHora='2026-01-02T12:00:00'),
        dict(nome='Audiência designada', dataHora='2026-10-29T10:00:00'),
    ],
    valor_causa=0,
    origens=dict(
        tipo_justica='cnj',
        tribunal='datajud',
        data_distribuicao='datajud',
        nome_processo='djen',
        classe='datajud',
        orgao_julgador='datajud',
        assuntos='datajud',
        cidade='datajud',
        uf='datajud',
        grau='datajud',
        nivel_sigilo='datajud',
        valor_causa='manual',
        partes='djen',
        advogados='djen',
    ),
    valores_fonte=dict(valor_causa=dict(valor=900, origem='djen')),
)
requests = []
fail = {'patch': False, 'update': False, 'get': False, 'clients': False}


def api(route):
    req = route.request
    path = req.url.split('5174')[-1].split('?')[0]
    method = req.method
    body = req.post_data_json if req.post_data else {}
    requests.append((method, path, body))
    status, data = 200, {}
    if path == '/mcp':
        if 'id' not in body:
            route.fulfill(status=202, body='')
            return
        data = dict(jsonrpc='2.0', id=body['id'], result=dict(protocolVersion='2024-11-05', capabilities={}, serverInfo=dict(name='mock', version='1')))
    elif path == '/clientes':
        status, data = (503, {'mensagem': 'Clientes indisponíveis'}) if fail['clients'] else (200, {'clientes': clientes})
    elif path == '/casos':
        data = dict(casos=[caso])
    elif path == '/casos/c1':
        data = caso
    elif path.endswith('/capa/atualizar'):
        if fail['update']:
            status, data = 502, dict(mensagem='Falha DataJud de teste')
        else:
            data = capa
    elif path.endswith('/capa/monitorar'):
        capa['monitorando'] = method == 'POST'
        data = {'monitorando': capa['monitorando']}
    elif path.endswith('/capa'):
        if method == 'PATCH':
            if fail['patch']:
                status, data = 500, dict(mensagem='Falha ao salvar de teste')
            else:
                capa.update(body)
                capa['editado_em'] = '2026-10-30T14:00:00Z'
                data = capa
        elif fail['get']:
            status, data = 503, dict(mensagem='Falha leitura')
        else:
            data = capa
    elif path == '/responsaveis/me':
        data = dict(usuario=dict(login='ariel', nome_completo='Ariel', nivel_acesso='administrador'))
    elif path == '/responsaveis':
        data = dict(responsaveis=['Ariel'])
    elif path == '/modulos':
        data = dict(modulos=[])
    elif path == '/preferencias':
        data = {}
    elif path == '/notificacoes':
        data = dict(nao_lidas=0, notificacoes=[])
    else:
        data = {}
    route.fulfill(status=status, json=data, headers={'mcp-session-id': 'mock'} if path == '/mcp' else {})


with sync_playwright() as p:
    browser = p.chromium.launch()
    page = browser.new_page(viewport=dict(width=1440, height=1100))
    page.add_init_script("localStorage.setItem('cnj_token','mock');")
    page.route(re.compile(r'http://127\.0\.0\.1:5174/(mcp|casos|clientes|responsaveis|notificacoes|modulos|preferencias)(/|\?|$)'), api)
    errors = []
    page.on('pageerror', lambda e: errors.append(str(e)))
    page.goto('http://127.0.0.1:5174/radix/#/casos')
    page.locator('button.casos-titulo').first.click()

    card = page.get_by_role('region', name='Capa do processo 1001840-19.2026.5.02.0072')
    expect(card.get_by_text('1º grau', exact=True)).to_be_visible()
    expect(card.get_by_text('R$ 0,00', exact=True)).to_be_visible()
    expect(card.get_by_text('DataJud', exact=True).first).to_be_visible()
    expect(card.get_by_text('02/01/2026', exact=True)).to_be_visible()
    expect(card.get_by_text('Terceiro sem Polo', exact=True)).to_be_visible()
    expect(card.get_by_text('Ariel De Souza Carvalho — OAB 450598/SP')).to_be_visible()

    # 3 partes no polo ativo + cliente vinculado só pelo polo: sem tag "Cliente" nas partes.
    expect(card.get_by_text('Cliente', exact=True)).to_have_count(0)
    expect(card.get_by_text('Cliente do escritório neste polo: Cliente Vinculado Pelo Polo')).to_be_visible()

    # Última movimentação unificada na seção Movimentação.
    mov_card = page.get_by_role('region', name='Movimentação')
    expect(mov_card.get_by_text('29/10/2026 · Audiência designada')).to_be_visible()

    # Formulário único Dados do escritório (sem "Organização do escritório" e com 1 botão Salvar alterações).
    expect(page.get_by_text('Organização do escritório')).to_have_count(0)
    salvar_btn = page.get_by_role('button', name='Salvar alterações', exact=True)
    expect(salvar_btn).to_have_count(1)
    expect(salvar_btn).to_be_disabled()

    # Edição do valor da causa com máscara e desabilitação de Atualizar capa enquanto pendente.
    campo_valor = page.get_by_label('Valor da causa', exact=True)
    campo_valor.fill('1234,56')
    expect(campo_valor).to_have_value('1.234,56')
    atualizar_btn = card.get_by_role('button', name='Atualizar capa (DataJud + DJEN)', exact=True)
    expect(atualizar_btn).to_be_disabled()
    expect(salvar_btn).to_be_enabled()
    salvar_btn.click()
    expect(page.get_by_text('Alterações do processo salvas.')).to_be_visible()
    patch = [r[2] for r in requests if r[0] == 'PATCH' and r[1].endswith('/capa')][-1]
    assert patch == {'valor_causa': 1234.56}, patch
    expect(card.get_by_text('R$ 1.234,56', exact=True)).to_be_visible()
    expect(atualizar_btn).to_be_enabled()

    # Atualizar capa (DataJud + DJEN) e interruptor de avisos.
    atualizar_btn.click()
    expect(page.get_by_text('Capa atualizada com DataJud e DJEN.')).to_be_visible()
    assert [r[2] for r in requests if r[1].endswith('/atualizar')][-1] == {'tribunal': 'trt2'}

    sw = card.get_by_role('switch', name='Avisos de publicações')
    expect(sw).not_to_be_checked()
    sw.click()
    expect(sw).to_be_checked()
    assert [r[0] for r in requests if r[1].endswith('/monitorar')][-1] == 'POST'
    sw.click()
    expect(sw).not_to_be_checked()
    assert [r[0] for r in requests if r[1].endswith('/monitorar')][-1] == 'DELETE'

    page.screenshot(path=str(OUT / 'desktop.png'), full_page=True)
    for width in [768, 390]:
        page.set_viewport_size(dict(width=width, height=900))
        assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth'), f'overflow {width}'
        if width == 390:
            page.screenshot(path=str(OUT / 'tela-390.png'), full_page=True)

    # Navegação para Movimentações e volta para Cadastro.
    mov_card.get_by_role('button', name='Ver movimentações', exact=True).click()
    expect(page.get_by_role('tab', name='Movimentações', exact=True)).to_have_attribute('aria-selected', 'true')
    page.get_by_role('tab', name='Cadastro', exact=True).click()

    # Erro de leitura e recuperação, seguido de processo sem CNJ (reload já reabre #/casos?id=c1).
    fail['get'] = True
    page.reload()
    page.get_by_role('button', name='Tentar novamente', exact=True).wait_for()
    fail['get'] = False
    page.get_by_role('button', name='Tentar novamente', exact=True).click()
    expect(card.get_by_text('1º grau', exact=True)).to_be_visible()

    caso['processos'] = []
    page.reload()
    expect(page.get_by_text('Este processo ainda não tem número CNJ para consultar a capa.')).to_be_visible()

    assert not errors, errors
    browser.close()
print('Fluxos de capa, origens, polo, edição unificada, avisos e responsividade passaram.')
