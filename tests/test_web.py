"""Percurso completo num servidor real, com a leitura do PDF simulada."""
import http.cookiejar
import json
import os
import re
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

import pytest
import uvicorn

from gsv2 import app as aplicacao
from gsv2 import dados

SENHA = 'senha-de-teste-123'
CNPJ = '11.222.333/0001-81'
EMPRESA = '12.345.678/0001-95'
TEXTO_PDF = b'%PDF-conteudo-que-nao-pode-ser-gravado'


def leitura_falsa(conteudo, cnpj):
    return {
        'nome_completo': 'SINDICATO DE EXEMPLO', 'partes': [], 'avisos': [],
        'registro_mte': 'XX000001/2026', 'vigencia_inicio': '01/01/2026', 'vigencia_fim': '31/12/2026',
        'data_base': '01/01',
        'base_territorial': {'municipios': ['ÁGUA PRETA/PE'], 'categoria': 'teste', 'clausula': 2},
        'funcoes': [{'funcao': 'Zelador', 'cbo': '5141', 'salario': '2.000,00', 'clausula': 1}],
        'beneficios': [{'beneficio': 'PAF', 'itens': [{
            'clausula': 1, 'titulo': 'PAF', 'valor': '55,77', 'pago_pela_empresa': True, 'conferir': False,
            'parcela_empregado': {'valor': '51,08', 'opcional': True, 'dependentes': True}}]}],
        'contribuicoes': [{'clausula': 1, 'tipo': 'NEGOCIAL', 'devido_por': 'empregado', 'conferir': False,
                           'valores': ['30,00'], 'percentuais': [], 'mes_desconto': 'maio', 'vencimento': ''}],
        'clausulas': [{'numero': 1, 'ordinal': 'PRIMEIRA', 'titulo': 'FÉRIAS', 'grupo': '',
                       'texto': '<script>x</script> férias coletivas'}],
    }


class Navegador:
    def __init__(self, base):
        self.base = base
        self.abrir = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())).open
        self.csrf = ''

    def pedir(self, caminho, campos=None, pdf=None, csrf=True, campo='pdf', arquivo='c.pdf'):
        corpo, cabecalhos = None, {}
        if campos is not None:
            itens = list(campos.items()) if isinstance(campos, dict) else list(campos)
            if csrf:
                itens.append(('csrf', self.csrf))
            if pdf:
                limite = uuid.uuid4().hex
                partes = [f'--{limite}\r\nContent-Disposition: form-data; name="{n}"\r\n\r\n{v}\r\n'.encode()
                          for n, v in itens]
                partes.append(f'--{limite}\r\nContent-Disposition: form-data; name="{campo}"; filename="{arquivo}"\r\n'
                              '\r\n'.encode() + pdf + f'\r\n--{limite}--\r\n'.encode())
                corpo = b''.join(partes)
                cabecalhos['Content-Type'] = f'multipart/form-data; boundary={limite}'
            else:
                corpo = urllib.parse.urlencode(itens).encode()
        try:
            r = self.abrir(urllib.request.Request(self.base + caminho, corpo, cabecalhos))
            status = r.status
        except urllib.error.HTTPError as e:
            r, status = e, e.code
        html = r.read().decode()
        achou = re.search(r'name="csrf" value="([^"]+)"', html)
        if achou:
            self.csrf = achou[1]
        return status, urllib.parse.urlparse(r.url).path, html


def contrato_novo(n, campos):
    """Cadastro de contrato em dois passos: dados e CCTs, depois a página de benefícios e adicionais."""
    r = n.pedir('/contratos/novo', campos)
    if r[1].startswith('/contratos/novo/itens/'):
        padrao = re.findall(r'name="usa" value="([^"]+)" id="[^"]+" checked', r[2])
        r = n.pedir(r[1], [('usa', v) for v in padrao])
    return r


def limpar_postgres(url):
    """Só no banco descartável dos testes: apaga os bancos de empresas e o cadastro central."""
    import psycopg
    with psycopg.connect(url, autocommit=True) as con:
        nomes = con.execute("SELECT datname FROM pg_database WHERE datname LIKE 'gsv2\\_emp\\_%'").fetchall()
        for (nome,) in nomes:
            con.execute(f'DROP DATABASE "{nome}" WITH (FORCE)')
        con.execute('DROP TABLE IF EXISTS gerais, empresas, historico_geral')


def entrar_em(n, usuario, senha=SENHA, cnpj=EMPRESA):
    n.pedir('/entrar')
    n.pedir('/entrar', {'cnpj': cnpj})
    return n.pedir('/entrar/usuario', {'usuario': usuario, 'senha': senha})


@pytest.fixture
def servidor(tmp_path, monkeypatch):
    monkeypatch.setattr(aplicacao, 'ler_cct', leitura_falsa)
    url = os.environ.get('TEST_DATABASE_URL') or f'sqlite:///{tmp_path}/t.db'
    if url.startswith('postgres'):
        limpar_postgres(url)
    app = aplicacao.criar_app(url, 'k' * 40, ('geral', SENHA), desenvolvimento=True,
                              primeira={'nome': 'Primeira', 'cnpj': EMPRESA, 'usuario': 'admin', 'senha': SENHA})
    central = app.state.central
    # Atalho só dos testes para conferir o banco da primeira empresa.
    app.state.banco_de_teste = central.banco_de(central.lista()[0])
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    porta = s.getsockname()[1]
    s.close()
    srv = uvicorn.Server(uvicorn.Config(app, port=porta, log_level='error'))
    fio = threading.Thread(target=srv.run, daemon=True)
    fio.start()
    while not srv.started:
        time.sleep(0.02)
    yield app, f'http://127.0.0.1:{porta}'
    srv.should_exit = True
    fio.join(5)


def logado(base):
    n = Navegador(base)
    assert entrar_em(n, 'admin')[1] == '/'
    n.pedir('/sindicatos/novo')
    return n


def novo_sindicato(n, codigo='99', apelido='EXEMPLO', cnpj=CNPJ):
    n.pedir('/sindicatos/novo')
    _, caminho, _ = n.pedir('/sindicatos/novo', {'codigo_dominio': codigo, 'apelido': apelido, 'cnpj': cnpj})
    return caminho.rsplit('/', 1)[1]


def enviar_cct(n, sid, identificacao='Asseio'):
    n.pedir(f'/sindicatos/{sid}/importar')
    return n.pedir(f'/sindicatos/{sid}/importar', {'identificacao': identificacao}, TEXTO_PDF)


def primeira_cct(app):
    with app.state.banco_de_teste.conectar() as c:
        return c.um('SELECT id FROM convencoes ORDER BY id')['id']


def test_sem_login_nao_acessa_e_senha_errada_bloqueia(servidor):
    _, base = servidor
    n = Navegador(base)
    for caminho in ('/', '/contratos', '/sindicatos/novo', '/sindicatos/1', '/convencoes/1/clausulas'):
        assert n.pedir(caminho)[1] == '/entrar'
    for _ in range(5):
        assert entrar_em(n, 'admin', 'errada')[0] == 401
    assert entrar_em(n, 'admin')[0] == 429


def test_percurso_completo(servidor):
    app, base = servidor
    n = logado(base)
    cadastro = {'codigo_dominio': '99', 'apelido': 'EXEMPLO', 'cnpj': CNPJ}

    assert n.pedir('/sindicatos/novo', cadastro, csrf=False)[0] == 403
    assert n.pedir('/sindicatos/novo', {**cadastro, 'cnpj': '11.111.111/1111-11'})[0] == 400
    sid = novo_sindicato(n)                                    # o sindicato existe sem nenhuma CCT
    assert 'Nenhuma CCT ainda' in n.pedir(f'/sindicatos/{sid}')[2]
    assert n.pedir('/sindicatos/novo', cadastro)[0] == 400     # não duplica
    status, revisao, html = enviar_cct(n, sid)
    assert status == 200 and revisao.startswith('/revisao/') and 'SINDICATO DE EXEMPLO' in html
    assert 'data-abrir-clausula' in html and 'id="clausula-1"' in html     # atalho para a cláusula lida
    assert 'id="painel-clausula"' in html and 'data-proximo-conferir' in html and 'href="#sec-beneficios"' in html
    assert 'data-filtrar-clausulas' in html and 'aria-label="Remover esta linha"' in html
    with app.state.banco_de_teste.conectar() as c:
        assert not c.um('SELECT id FROM convencoes')          # CCT só é salva após confirmar
        assert 'nao-pode-ser-gravado' not in c.um('SELECT dados FROM rascunhos')['dados']

    formulario = [
        ('acao', 'salvar'), ('identificacao', 'Asseio'), ('nome_completo', 'SINDICATO CORRIGIDO'), ('registro_mte', 'XX000001/2026'),
        ('vigencia_inicio', '01/01/2026'), ('vigencia_fim', '31/12/2026'), ('data_base', '01/01'),
        ('municipios', 'água preta/pe\nÁGUA PRETA/PE\nXexéu/PE'),
        ('f_funcao', 'Zelador'), ('f_cbo', '5141'), ('f_salario', '2.000,00'), ('f_clausula', '1'),
        ('b_beneficio', 'PAF'), ('b_valor', '55,77'), ('b_pago_pela_empresa', 'sim'),
        ('b_parcela_empregado', 'R$ 51,08'), ('b_carga_horaria', 'acima de 6 horas'), ('b_observacao', ''), ('b_clausula', '1'),
        ('c_tipo', 'NEGOCIAL'), ('c_devido_por', 'empregado'), ('c_valor', '30,00'), ('c_percentual', ''),
        ('c_mes_desconto', 'maio'), ('c_vencimento', ''), ('c_clausula', '1')]
    status, painel, html = n.pedir(revisao, formulario)
    assert status == 200 and painel.startswith('/convencoes/')
    assert 'SINDICATO CORRIGIDO' in html and html.count('ÁGUA PRETA/PE') == 1 and 'XEXÉU/PE' in html
    assert n.pedir(revisao)[0] == 404                          # rascunho apagado

    for termo in ('agua preta', 'zelador', 'corrigido', '11222333000181', 'exemplo'):
        assert 'SINDICATO CORRIGIDO' in n.pedir('/?q=' + urllib.parse.quote(termo))[2], termo
    assert 'SINDICATO CORRIGIDO' not in n.pedir('/?q=inexistente')[2]

    cid = re.search(r'/convencoes/(\d+)/clausulas', html)[1]
    texto = n.pedir(f'/convencoes/{cid}/clausulas?q=ferias')[2]
    assert 'férias coletivas' in texto and '<script>x</script>' not in texto

    _, outra, _ = enviar_cct(n, sid)
    assert 'já está cadastrada' in n.pedir(outra, formulario)[2]

    contrato = [('nome', 'Prefeitura Água Preta'), ('cct', cid)]
    assert contrato_novo(n, contrato)[1] == '/contratos'
    assert 'Já existe' in contrato_novo(n, [('nome', 'PREFEITURA AGUA PRETA'), ('cct', cid)])[2]
    assert 'PREFEITURA ÁGUA PRETA' in n.pedir('/contratos?q=exemplo')[2]
    assert 'PREFEITURA ÁGUA PRETA' in n.pedir(f'/sindicatos/{sid}')[2]

    editar = f'/convencoes/{cid}/editar'
    n.pedir(editar)
    assert 'Alterações salvas' in n.pedir(editar, formulario)[2]
    novos = {'codigo_dominio': '100', 'apelido': 'EXEMPLO NOVO', 'cnpj': CNPJ}
    n.pedir(f'/sindicatos/{sid}/editar')
    assert 'EXEMPLO NOVO' in n.pedir(f'/sindicatos/{sid}/editar', novos)[2]


def test_duplicidade_de_sindicato_diz_o_campo_e_o_sindicato(servidor):
    from gsv2 import transferencia
    app, base = servidor
    n = logado(base)
    sid = novo_sindicato(n, codigo='77', apelido='ASSEIO RECIFE', cnpj=CNPJ)
    outro = '45.723.174/0001-10'

    status, _, html = n.pedir('/sindicatos/novo', {'codigo_dominio': '77', 'apelido': 'OUTRO', 'cnpj': outro})
    assert status == 400 and 'O código Domínio 77 já é usado por ASSEIO RECIFE' in html
    assert 'value="OUTRO"' in html and f'value="{outro}"' in html            # o que foi digitado continua
    assert f'href="/sindicatos/{sid}">Abrir ASSEIO RECIFE' in html

    html = n.pedir('/sindicatos/novo', {'codigo_dominio': '78', 'apelido': 'asseio  recife', 'cnpj': outro})[2]
    assert 'O apelido ASSEIO RECIFE já é usado por ASSEIO RECIFE' in html

    html = n.pedir('/sindicatos/novo', {'codigo_dominio': '78', 'apelido': 'OUTRO', 'cnpj': CNPJ})[2]
    assert f'O CNPJ {CNPJ} já é usado por ASSEIO RECIFE' in html

    html = n.pedir('/sindicatos/novo', {'codigo_dominio': '77', 'apelido': 'Asseio Recife', 'cnpj': CNPJ})[2]
    assert all(x in html for x in ('código Domínio 77', 'apelido ASSEIO RECIFE', f'CNPJ {CNPJ}'))
    assert html.count('>Abrir ASSEIO RECIFE<') == 1

    sid2 = novo_sindicato(n, codigo='78', apelido='OUTRO', cnpj=outro)
    n.pedir(f'/sindicatos/{sid2}/editar')
    html = n.pedir(f'/sindicatos/{sid2}/editar', {'codigo_dominio': '78', 'apelido': 'ASSEIO RECIFE', 'cnpj': outro})[2]
    assert 'O apelido ASSEIO RECIFE já é usado por ASSEIO RECIFE' in html
    n.pedir(f'/sindicatos/{sid}/editar')
    assert 'Sindicato salvo' in n.pedir(f'/sindicatos/{sid}/editar',
                                         {'codigo_dominio': '77', 'apelido': 'ASSEIO RECIFE', 'cnpj': CNPJ})[2]

    terceiro = '04.252.011/0001-10'
    pacote = {'sindicatos': [
        {'codigo_dominio': '90', 'apelido': 'ASSEIO RECIFE', 'cnpj': terceiro, 'ccts': []},
        {'codigo_dominio': '91', 'apelido': 'NOVO', 'cnpj': '33.000.167/0001-01', 'ccts': []},
        {'codigo_dominio': '91', 'apelido': 'NOVO', 'cnpj': '60.746.948/0001-12', 'ccts': []}]}
    with app.state.banco_de_teste.conectar() as c:
        plano = transferencia.planejar(c, pacote)
    assert plano[0]['situacao'] == 'impedido' and 'O apelido ASSEIO RECIFE já é usado por ASSEIO RECIFE' in plano[0]['motivo']
    assert plano[1]['situacao'] == 'novo'
    assert plano[2]['situacao'] == 'impedido'
    assert 'Código Domínio 91 repetido' in plano[2]['motivo'] and 'Apelido NOVO repetido' in plano[2]['motivo']


def test_lista_de_sindicatos_ordena_por_codigo_ou_nome(servidor):
    app, base = servidor
    n = logado(base)
    novo_sindicato(n, codigo='10', apelido='ALFA', cnpj=CNPJ)
    novo_sindicato(n, codigo='2', apelido='ÉPSILON', cnpj='45.723.174/0001-10')
    novo_sindicato(n, codigo='3', apelido='BETA', cnpj='04.252.011/0001-10')

    def ordem(caminho):
        html = n.pedir(caminho)[2].split('<tbody>')[1]
        return [x for x in re.findall(r'<b>(ALFA|BETA|ÉPSILON)</b>', html)]

    assert ordem('/') == ['ALFA', 'BETA', 'ÉPSILON']                    # padrão: alfabética
    assert ordem('/?ordem=nome') == ['ALFA', 'BETA', 'ÉPSILON']
    assert ordem('/?ordem=codigo') == ['ÉPSILON', 'BETA', 'ALFA']       # 2, 3, 10
    assert ordem('/?ordem=codigo_desc') == ['ALFA', 'BETA', 'ÉPSILON']  # 10, 3, 2
    html = n.pedir('/?ordem=codigo')[2]
    assert 'href="/?ordem=codigo_desc"' in html and 'Código ▲' in html
    assert 'name="ordem" value="codigo"' in html                       # a pesquisa mantém a ordem
    html = n.pedir('/?ordem=codigo_desc&q=a')[2]
    assert 'href="/?ordem=codigo&amp;q=a"' in html and 'Código ▼' in html
    assert ordem('/?ordem=qualquer') == ['ALFA', 'BETA', 'ÉPSILON']


def test_municipios_da_cct_seguem_a_grafia_do_ibge(servidor, monkeypatch):
    from gsv2 import municipios as mun
    app, base = servidor
    with app.state.banco_de_teste.conectar() as c:
        mun.importar(c, [('2600203', 'ÁGUA PRETA', 'PE'), ('2616001', 'XEXÉU', 'PE'), ('2611606', 'RECIFE', 'PE'),
                         ('3550308', 'SÃO PAULO', 'SP'), ('3170206', 'UBERLÂNDIA', 'MG'),
                         ('3170107', 'UBERABA', 'MG'), ('2600054', 'ABREU E LIMA', 'PE')])
        lista, ajustes = mun.oficializar(c, ['AGUA PRETA/PE', 'Xexeu/PE', 'S O PAULO/SP', 'UBERL?NDIA/MG',
                                             'SAO PAULO/SP', 'ITU/SP', 'UBERABA/MG', 'RECIFI/PE', 'XEXU/PE'])
        assert lista == ['ÁGUA PRETA/PE', 'XEXÉU/PE', 'SÃO PAULO/SP', 'UBERLÂNDIA/MG', 'ITU/SP', 'UBERABA/MG',
                         'RECIFE/PE', 'XEXU/PE']                     # XEXU: curto demais para aproximar
        assert ajustes == [('S O PAULO/SP', 'SÃO PAULO/SP'), ('UBERL?NDIA/MG', 'UBERLÂNDIA/MG'),
                           ('RECIFI/PE', 'RECIFE/PE')]
        assert mun.oficializar(c, ['S O PAULO/SP'], aproximar=False)[0] == ['S O PAULO/SP']

    lido = leitura_falsa(b'', CNPJ)
    lido['base_territorial']['municipios'] = ['AGUA PRETA/PE', 'XEXU/PE', 'ABREU E LMA/PE']
    monkeypatch.setattr(aplicacao, 'ler_cct', lambda conteudo, cnpj: lido)
    n = logado(base)
    sid = novo_sindicato(n)
    _, revisao, html = enviar_cct(n, sid)
    assert 'ÁGUA PRETA/PE' in html and 'AGUA PRETA/PE' not in html.replace('ÁGUA PRETA/PE', '')
    assert 'Grafia ajustada pela base do IBGE (confira): ABREU E LMA/PE → ABREU E LIMA/PE.' in html
    assert 'Não conferem com a base do IBGE: XEXU/PE' in html


def test_regras_de_dados():
    assert dados.cnpj_valido('62.653.233/0001-40') and not dados.cnpj_valido('62.653.233/0001-41')
    assert dados.municipios('Abreu e Lima/PE, Água Preta/PE e Xexéu/PE.') == [
        'ABREU E LIMA/PE', 'ÁGUA PRETA/PE', 'XEXÉU/PE']
    assert dados.data_iso('31/02/2026') == ''


def test_municipios_ibge_vinculo_e_consultas(servidor, monkeypatch):
    app, base = servidor
    n = logado(base)
    _, revisao, _ = enviar_cct(n, novo_sindicato(n, '7', 'CONSULTA'))
    campos = [('acao', 'salvar'), ('identificacao', 'Asseio'), ('nome_completo', 'SINDICATO X'), ('registro_mte', ''),
              ('vigencia_inicio', '01/01/2026'), ('vigencia_fim', '31/12/2026'), ('data_base', '01/01'),
              ('municipios', 'Água Preta/PE'),
              ('b_beneficio', 'Vale alimentação / refeição'), ('b_valor', '31,34'), ('b_pago_pela_empresa', ''),
              ('b_parcela_empregado', 'até 20%'), ('b_carga_horaria', '190 horas ou 12x36'),
              ('b_observacao', ''), ('b_clausula', '1'),
              ('c_tipo', 'PATRONAL'), ('c_devido_por', 'empresa'), ('c_valor', '12,00'), ('c_percentual', ''),
              ('c_mes_desconto', ''), ('c_vencimento', ''), ('c_clausula', '1')]
    assert n.pedir(revisao, campos)[1].startswith('/convencoes/')

    # A base do IBGE completa o município já vinculado, sem duplicar.
    ibge = [{'id': 2600401, 'nome': 'Água Preta',
             'microrregiao': {'mesorregiao': {'UF': {'sigla': 'PE'}}}},
            {'id': 5101837, 'nome': 'Boa Esperança do Norte', 'microrregiao': None,
             'regiao-imediata': {'regiao-intermediaria': {'UF': {'sigla': 'MT'}}}}]
    monkeypatch.setattr(aplicacao.mun, 'MINIMO', 2)
    monkeypatch.setattr(aplicacao.mun, 'baixar_ibge', lambda: json.dumps(ibge).encode())
    n.pedir('/municipios')
    for _ in range(2):
        assert n.pedir('/municipios/importar', {})[1] == '/municipios'
    with app.state.banco_de_teste.conectar() as c:
        assert c.um('SELECT COUNT(*) AS n FROM municipios')['n'] == 2
        mid = c.um("SELECT id FROM municipios WHERE codigo_ibge = '2600401'")['id']
    assert 'CONSULTA' in n.pedir(f'/municipios/{mid}')[2]
    assert 'ÁGUA PRETA' in n.pedir('/municipios?q=agua+preta&uf=PE')[2]
    assert 'ÁGUA PRETA' in n.pedir('/municipios')[2]
    n.pedir('/municipios')
    assert n.pedir(f'/municipios/{mid}', {})[0] == 400          # em uso: não remove

    html = n.pedir('/consultas?item=alimentacao&municipio=agua+preta')[2]
    assert 'até 20%' in html and '190 horas ou 12x36' in html and '1 resultado' in html
    assert '0 resultado' in n.pedir('/consultas?municipio=recife')[2]
    assert '1 resultado' in n.pedir('/consultas?item=alimentacao&uf=PE')[2]
    assert '0 resultado' in n.pedir('/consultas?item=alimentacao&uf=SP')[2]
    assert '0 resultado' in n.pedir('/consultas?uf=SP&municipio=agua+preta')[2]
    assert 'Patronal' in n.pedir('/consultas?tipo=contribuicoes&quem=empresa')[2]
    assert '0 resultado' in n.pedir('/consultas?tipo=contribuicoes&quem=empregado')[2]
    assert '1 resultado' in n.pedir('/consultas?tipo=contribuicoes&mes=sem')[2]
    for parcela in (13, 14):
        assert '0 resultado' in n.pedir(f'/consultas?tipo=contribuicoes&mes={parcela}')[2]


def test_lista_do_ibge_incompleta_e_recusada():
    with pytest.raises(ValueError):
        aplicacao.mun.interpretar(b'[]')


def cadastrar(n, vigencia_fim='31/12/2026'):
    sid = novo_sindicato(n, '7', 'SÃO JOÃO')
    _, revisao, _ = enviar_cct(n, sid)
    campos = [('acao', 'salvar'), ('identificacao', 'Asseio'), ('nome_completo', 'SINDICATO X'), ('registro_mte', 'XX000001/2026'),
              ('vigencia_inicio', '01/01/2020'), ('vigencia_fim', vigencia_fim), ('data_base', '01/01'),
              ('municipios', 'Água Preta/PE'),
              ('f_funcao', 'Zelador'), ('f_cbo', ''), ('f_salario', '2.000,00'), ('f_clausula', '1'),
              ('f_funcao', 'Porteiro'), ('f_cbo', ''), ('f_salario', '1.900,00'), ('f_clausula', '1')]
    assert n.pedir(revisao, campos)[1].startswith('/convencoes/')
    return sid


def test_alerta_sugestoes_inativar_e_excluir(servidor):
    app, base = servidor
    n = logado(base)
    sid = cadastrar(n, '31/01/2020')
    inicio = n.pedir('/')[2]
    assert '<b>1</b><span>CCTs vencidas</span>' in inicio and '<span>CCTs a vencer em 60 dias</span>' in inicio
    for campo, termo, esperado in (('busca', 'sao joao', 'SÃO JOÃO'), ('busca', 'ZELA', 'Zelador'),
                                   ('cidade', 'agua pr', 'ÁGUA PRETA/PE'), ('busca', 'agua pr', 'ÁGUA PRETA/PE'),
                                   ('municipio', 'agua pr', 'ÁGUA PRETA/PE'), ('sindicato', 'JOÃO', 'SÃO JOÃO')):
        resposta = n.pedir(f'/sugestoes?campo={campo}&q={urllib.parse.quote(termo)}')[2]
        assert esperado in json.loads(resposta), (campo, termo)
    assert Navegador(base).pedir('/sugestoes?campo=busca&q=sao')[1] == '/entrar'
    # A sugestão vem com a UF e as telas aceitam o texto assim.
    sugerido = urllib.parse.quote('ÁGUA PRETA/PE')
    assert 'SÃO JOÃO' in n.pedir(f'/?q={sugerido}')[2].split('<tbody>')[1]
    assert re.search(r'href="/municipios/\d+">ÁGUA PRETA<', n.pedir(f'/municipios?q={sugerido}')[2])
    assert 'ÁGUA PRETA/PE' in n.pedir(f'/busca?q={sugerido}')[2]

    n.pedir('/contratos/novo')
    contrato_novo(n, [('nome', 'Contrato A'), ('cct', primeira_cct(app))])
    with app.state.banco_de_teste.conectar() as c:
        kid = c.um('SELECT id FROM contratos')['id']
    n.pedir('/contratos')
    n.pedir(f'/contratos/{kid}/situacao', {'ativo': '0'})
    assert '<b>Contrato A</b>' not in n.pedir('/contratos')[2]
    assert '<b>CONTRATO A</b>' in n.pedir('/contratos?ver=inativos')[2]

    assert 'Confirmar exclusão' in n.pedir(f'/sindicatos/{sid}/excluir')[2]
    with app.state.banco_de_teste.conectar() as c:
        assert c.um('SELECT id FROM sindicatos')               # só abrir a tela não apaga
    assert n.pedir(f'/sindicatos/{sid}/excluir', {}, csrf=False)[0] == 403
    n.pedir(f'/sindicatos/{sid}/excluir')
    assert n.pedir(f'/sindicatos/{sid}/excluir', {})[1] == '/'
    with app.state.banco_de_teste.conectar() as c:
        for tabela in ('sindicatos', 'convencoes', 'contrato_sindicato', 'contrato_convencao', 'convencao_municipio'):
            assert c.um(f'SELECT COUNT(*) AS n FROM {tabela}')['n'] == 0, tabela
        assert c.um('SELECT COUNT(*) AS n FROM contratos')['n'] == 1
    n.pedir(f'/contratos/{kid}/excluir')
    n.pedir(f'/contratos/{kid}/excluir', {})
    with app.state.banco_de_teste.conectar() as c:
        assert not c.um('SELECT id FROM contratos')


def test_termo_aditivo(servidor, monkeypatch):
    app, base = servidor
    n = logado(base)
    sid = cadastrar(n)
    with app.state.banco_de_teste.conectar() as c:
        cid = c.um('SELECT id FROM convencoes')['id']

    def aditivo_falso(conteudo, cnpj):
        lido = leitura_falsa(conteudo, cnpj)
        lido.update(registro_mte='XX000002/2026', beneficios=[], contribuicoes=[], clausulas=[
            {'numero': 1, 'ordinal': 'PRIMEIRA', 'titulo': 'FÉRIAS', 'grupo': '', 'texto': 'nova redação'},
            {'numero': 2, 'ordinal': 'SEGUNDA', 'titulo': 'UNIFORMES', 'grupo': '', 'texto': 'dois por ano'}])
        lido['funcoes'] = [{'funcao': 'Zelador', 'cbo': '', 'salario': '2.100,00', 'clausula': 1}]
        return lido

    monkeypatch.setattr(aplicacao, 'ler_cct', aditivo_falso)
    n.pedir(f'/convencoes/{cid}/aditivo')
    _, conferir, html = n.pedir(f'/convencoes/{cid}/aditivo', {}, TEXTO_PDF)
    assert conferir.startswith('/aditivos/') and 'Substituir 1.' in html
    _, revisao, html = n.pedir(conferir, [('destino', '1'), ('destino', 'nova'), ('acao', 'aplicar')])
    assert revisao.startswith('/revisao/') and '2.100,00' in html and '1.900,00' in html
    with app.state.banco_de_teste.conectar() as c:
        assert 'nova redação' not in c.um('SELECT dados FROM convencoes')['dados']   # só após confirmar

    campos = [('acao', 'salvar'), ('identificacao', 'Asseio'), ('nome_completo', 'SINDICATO X'), ('registro_mte', 'XX000001/2026'),
              ('vigencia_inicio', '01/01/2020'), ('vigencia_fim', '31/12/2026'), ('data_base', '01/01'),
              ('municipios', 'Água Preta/PE'), ('f_funcao', 'Zelador'), ('f_cbo', ''), ('f_salario', '2.100,00'),
              ('f_clausula', '1')]
    assert n.pedir(revisao, campos)[1] == f'/convencoes/{cid}'
    with app.state.banco_de_teste.conectar() as c:
        assert c.um('SELECT COUNT(*) AS n FROM convencoes')['n'] == 1
        dados_salvos = json.loads(c.um('SELECT dados FROM convencoes')['dados'])
    primeira, segunda = dados_salvos['clausulas']
    assert primeira['texto'] == 'nova redação' and 'férias coletivas' in primeira['anteriores'][0]['texto']
    assert segunda['numero'] == 2 and segunda['incluida']
    html = n.pedir(f'/convencoes/{cid}/clausulas')[2]
    assert 'Redação anterior' in html and 'Incluída por termo aditivo' in html

    # o aditivo entra no histórico da CCT, com o que mudou
    aditivo = dados_salvos['aditivos'][0]
    assert aditivo['usuario'] == 'admin' and aditivo['quando']
    assert aditivo['resumo']['clausulas']['novos'] == ['2. Uniformes']
    assert aditivo['resumo']['clausulas']['alterados'] == ['1. Férias']
    html = n.pedir(f'/convencoes/{cid}')[2]
    for trecho in ('Histórico de alterações', 'Termo aditivo XX000002/2026', 'de 2.000,00 para 2.100,00'):
        assert trecho in html, trecho
    # editar depois não apaga o histórico
    n.pedir(f'/convencoes/{cid}/editar')
    n.pedir(f'/convencoes/{cid}/editar', campos[1:])
    assert 'Termo aditivo XX000002/2026' in n.pedir(f'/convencoes/{cid}')[2]
    # aditivo aplicado antes desta função continua listado
    del aditivo['quando'], aditivo['usuario'], aditivo['resumo']
    with app.state.banco_de_teste.conectar() as c:
        atual = json.loads(c.um('SELECT dados FROM convencoes')['dados'])
        atual['aditivos'] = [aditivo]
        c.executar('UPDATE convencoes SET dados = ?', (json.dumps(atual),))
    assert 'Incluído antes deste histórico existir' in n.pedir(f'/convencoes/{cid}')[2]
    n.pedir(f'/convencoes/{cid}/aditivo')
    assert 'já foi importado' in n.pedir(f'/convencoes/{cid}/aditivo', {}, TEXTO_PDF)[2]


def test_aditivo_de_outro_periodo_exige_confirmacao(servidor, monkeypatch):
    app, base = servidor
    n = logado(base)
    cadastrar(n)
    with app.state.banco_de_teste.conectar() as c:
        cid = c.um('SELECT id FROM convencoes')['id']
        antes = c.um('SELECT dados FROM convencoes')['dados']

    def de_outro_ano(conteudo, cnpj):
        lido = leitura_falsa(conteudo, cnpj)
        lido.update(registro_mte='XX000003/2019', vigencia_inicio='01/01/2019', vigencia_fim='31/12/2019')
        return lido

    monkeypatch.setattr(aplicacao, 'ler_cct', de_outro_ano)
    n.pedir(f'/convencoes/{cid}/aditivo')
    _, conferir, html = n.pedir(f'/convencoes/{cid}/aditivo', {}, TEXTO_PDF)
    assert 'parece ser de outra CCT' in html
    destinos = [('destino', 'nova')] * len(leitura_falsa(b'', '')['clausulas'])
    assert 'Marque a confirmação' in n.pedir(conferir, destinos + [('acao', 'aplicar')])[2]
    _, revisao, _ = n.pedir(conferir, destinos + [('confirmo', 'sim'), ('acao', 'aplicar')])
    assert revisao.startswith('/revisao/')
    with app.state.banco_de_teste.conectar() as c:
        assert c.um('SELECT dados FROM convencoes')['dados'] == antes


def test_sindicato_com_varias_ccts(servidor, monkeypatch):
    app, base = servidor
    n = logado(base)
    sid = novo_sindicato(n)
    contador = iter(range(10))

    def outra_leitura(conteudo, cnpj):
        lido = leitura_falsa(conteudo, cnpj)
        lido['registro_mte'] = f'XX00001{next(contador)}/2026'
        return lido

    monkeypatch.setattr(aplicacao, 'ler_cct', outra_leitura)

    def salvar(identificacao, inicio, fim, valor):
        _, revisao, _ = enviar_cct(n, sid, identificacao)
        return n.pedir(revisao, [
            ('acao', 'salvar'), ('identificacao', identificacao), ('nome_completo', 'SINDICATO X'),
            ('registro_mte', ''), ('vigencia_inicio', inicio), ('vigencia_fim', fim), ('data_base', '01/01'),
            ('municipios', 'Recife/PE'), ('b_beneficio', 'Cesta básica'), ('b_valor', valor),
            ('b_pago_pela_empresa', ''), ('b_parcela_empregado', ''), ('b_carga_horaria', ''),
            ('b_observacao', ''), ('b_clausula', '')])

    assert enviar_cct(n, sid, '')[0] == 400                       # apelido é obrigatório
    assert salvar('Interior', '01/01/2020', '31/12/2020', '100,00')[1].startswith('/convencoes/')
    assert salvar('Capital', '01/01/2020', '31/12/2020', '200,00')[1].startswith('/convencoes/')
    # mesmo nome no mesmo período confundiria as duas
    assert 'nome diferente' in salvar('interior', '01/06/2020', '31/05/2021', '1,00')[2]
    # renovação: só a do Interior substitui a vencida de mesmo nome
    assert salvar('INTERIOR', '01/01/2021', '31/12/2099', '300,00')[1].startswith('/convencoes/')

    painel = n.pedir(f'/sindicatos/{sid}')[2]
    assert 'CAPITAL' in painel and 'Registro MTE' in painel
    inicio = n.pedir('/')[2]
    assert '<b>1</b><span>CCTs vencidas' in inicio and 'EXEMPLO, CAPITAL' in inicio
    assert 'CCTs anteriores (1)' in painel
    # a vencida de mesmo apelido vira versão anterior: aparece na nova e fica só para consulta
    with app.state.banco_de_teste.conectar() as c:
        interior = [x['id'] for x in c.todos('SELECT id, dados FROM convencoes ORDER BY id')
                    if json.loads(x['dados'])['identificacao'] == 'INTERIOR']      # apelido gravado em maiúsculas
    velha, atual = interior
    tela = n.pedir(f'/convencoes/{atual}')[2]
    assert 'Versões anteriores (1)' in tela and f'/convencoes/{velha}' in tela
    n.pedir('/usuarios')
    n.pedir('/usuarios', {'nome': 'editor', 'permissao': 'edicao', 'senha': SENHA, 'repetida': SENHA})
    editor = Navegador(base)
    entrar_em(editor, 'editor')
    tela = editor.pedir(f'/convencoes/{velha}')[2]
    assert 'somente para consulta' not in tela and f'/convencoes/{velha}/editar' not in tela
    assert editor.pedir(f'/convencoes/{velha}/editar')[0] == 400
    # o administrador ainda corrige a versão anterior
    tela = n.pedir(f'/convencoes/{velha}')[2]
    assert f'/convencoes/{velha}/editar' in tela
    assert n.pedir(f'/convencoes/{velha}/editar')[0] == 200
    consulta = n.pedir('/consultas?item=cesta')[2]
    assert '200,00' in consulta and '300,00' in consulta and '100,00' not in consulta


def entrar_como(base, usuario, senha):
    n = Navegador(base)
    return n, entrar_em(n, usuario, senha)


def test_usuarios_leitura_e_edicao(servidor):
    app, base = servidor
    admin = logado(base)
    sid = cadastrar(admin)
    admin.pedir('/usuarios')
    novo = {'nome': 'Maria', 'permissao': 'leitura', 'senha': 'senha-da-maria-1', 'repetida': 'senha-da-maria-1'}
    assert admin.pedir('/usuarios', {**novo, 'senha': '', 'repetida': ''})[0] == 400
    assert 'maria' in admin.pedir('/usuarios', novo)[2]
    assert 'Já existe' in admin.pedir('/usuarios', novo)[2]
    admin.pedir('/contratos/novo')
    contrato_novo(admin, [('nome', 'Contrato A'), ('cct', primeira_cct(app))])
    with app.state.banco_de_teste.conectar() as c:
        uid = c.um("SELECT id FROM usuarios WHERE usuario = 'maria'")['id']
        cid = c.um('SELECT id FROM convencoes')['id']
        kid = c.um('SELECT id FROM contratos')['id']

    leitora, resposta = entrar_como(base, 'maria', 'senha-da-maria-1')
    assert resposta[1] == '/'
    for caminho in ('/', f'/sindicatos/{sid}', f'/convencoes/{cid}', f'/convencoes/{cid}/clausulas',
                    '/contratos', '/consultas', '/municipios', '/minha-senha'):
        status, _, html = leitora.pedir(caminho)
        assert status == 200, caminho
        for proibido in ('/excluir', '/editar', '/importar', '/aditivo"', '/situacao', '/sindicatos/novo',
                         '/contratos/novo', 'href="/usuarios"'):
            assert proibido not in html, (caminho, proibido)
    leitora.pedir('/minha-senha')
    for caminho in ('/sindicatos/novo', f'/sindicatos/{sid}/editar', f'/sindicatos/{sid}/importar',
                    f'/convencoes/{cid}/editar', f'/convencoes/{cid}/aditivo', '/contratos/novo',
                    f'/contratos/{kid}', f'/sindicatos/{sid}/excluir', f'/convencoes/{cid}/excluir',
                    '/usuarios', f'/usuarios/{uid}'):
        assert leitora.pedir(caminho)[0] == 403, caminho
    for caminho in (f'/sindicatos/{sid}/excluir', f'/contratos/{kid}/situacao', '/municipios',
                    '/municipios/importar', '/usuarios'):
        leitora.pedir('/minha-senha')
        assert leitora.pedir(caminho, {'ativo': '0', 'nome': 'x', 'uf': 'PE'})[0] == 403, caminho
    with app.state.banco_de_teste.conectar() as c:
        assert c.um('SELECT ativo FROM contratos')['ativo'] == 1 and c.um('SELECT id FROM sindicatos')

    # com edição passa a gravar, mas continua sem gerenciar usuários
    admin.pedir(f'/usuarios/{uid}')
    admin.pedir(f'/usuarios/{uid}', {'permissao': 'edicao', 'ativo': '1', 'senha': ''})
    assert leitora.pedir(f'/sindicatos/{sid}/editar')[0] == 200
    assert leitora.pedir('/usuarios')[0] == 403

    # trocar a senha mantém quem trocou e derruba as outras sessões
    outra, _ = entrar_como(base, 'maria', 'senha-da-maria-1')
    leitora.pedir('/minha-senha')
    troca = {'atual': 'senha-da-maria-1', 'senha': 'outra-senha-2026', 'repetida': 'outra-senha-2026'}
    assert leitora.pedir('/minha-senha', troca)[1] == '/'
    assert outra.pedir('/')[1] == '/entrar' and leitora.pedir('/')[1] == '/'

    admin.pedir(f'/usuarios/{uid}')
    admin.pedir(f'/usuarios/{uid}', {'permissao': 'edicao', 'ativo': '0', 'senha': ''})
    assert leitora.pedir('/')[1] == '/entrar'
    assert entrar_como(base, 'maria', 'outra-senha-2026')[1][0] == 401

    with app.state.banco_de_teste.conectar() as c:
        adm = c.um('SELECT id FROM usuarios WHERE admin = 1')['id']
    assert admin.pedir(f'/usuarios/{adm}/excluir')[0] == 404
    admin.pedir(f'/usuarios/{uid}/excluir')
    assert admin.pedir(f'/usuarios/{uid}/excluir', {})[1] == '/usuarios'
    with app.state.banco_de_teste.conectar() as c:
        assert c.um('SELECT COUNT(*) AS n FROM usuarios')['n'] == 1


def test_aparencia_fica_no_usuario(servidor):
    app, base = servidor
    admin = logado(base)
    with app.state.banco_de_teste.conectar() as c:
        c.executar("UPDATE usuarios SET tema = 'claro', cor_principal = '', cor_destaque = ''")
    admin.pedir('/usuarios')
    admin.pedir('/usuarios', {'nome': 'joao', 'permissao': 'leitura', 'senha': 'senha-do-joao-1',
                              'repetida': 'senha-do-joao-1'})
    joao, _ = entrar_como(base, 'joao', 'senha-do-joao-1')
    joao.pedir('/aparencia')
    html = joao.pedir('/aparencia', {'tema': 'escuro', 'cor_principal': '#224466', 'cor_destaque': '#ffcc00',
                                     'acao': 'salvar'})[2]
    assert 'data-tema="escuro"' in html and '/tema.css' in html
    assert '--latao:#ffcc00' in joao.pedir('/tema.css')[2]
    assert 'data-tema="claro"' in admin.pedir('/')[2]              # não afeta os outros
    outro_acesso, _ = entrar_como(base, 'joao', 'senha-do-joao-1')
    assert 'data-tema="escuro"' in outro_acesso.pedir('/')[2]

    joao.pedir('/aparencia')
    joao.pedir('/aparencia', {'tema': 'claro', 'cor_principal': 'red;}body{x', 'cor_destaque': '#ffcc00',
                              'acao': 'padrao'})
    with app.state.banco_de_teste.conectar() as c:
        assert c.um("SELECT cor_principal, cor_destaque FROM usuarios WHERE usuario = 'joao'") == {
            'cor_principal': '', 'cor_destaque': ''}


def test_cores_continuam_legiveis():
    from gsv2 import aparencia as apa
    saida = apa.css('#ffee00', '#222222')
    principal = re.search(r'--noite:(#\w{6})', saida)[1]
    destaque = re.search(r'--latao:(#\w{6})', saida)[1]
    assert apa.contraste(principal, '#ffffff') >= 8 and apa.contraste(destaque, principal) >= 4.5
    assert '--noite:#101d33' in apa.css('x', '') and '--latao:#b8945a' in apa.css('', '')


def test_usuario_antigo_vira_administrador(tmp_path):
    import sqlite3
    from gsv2.db import Banco
    arquivo = tmp_path / 'antigo.db'
    c = sqlite3.connect(arquivo)
    c.execute('CREATE TABLE usuarios (id INTEGER PRIMARY KEY AUTOINCREMENT, usuario TEXT NOT NULL UNIQUE, senha TEXT NOT NULL)')
    c.execute("INSERT INTO usuarios (usuario, senha) VALUES ('dono', 'x$y')")
    c.commit()
    c.close()
    banco = Banco(f'sqlite:///{arquivo}')
    banco.criar_tabelas()
    banco.criar_tabelas()
    with banco.conectar() as con:
        assert con.um('SELECT usuario, senha, admin, permissao, ativo FROM usuarios') == {
            'usuario': 'dono', 'senha': 'x$y', 'admin': 1, 'permissao': 'edicao', 'ativo': 1}
        assert con.um('SELECT tema FROM usuarios')['tema'] == 'claro'


def test_contrato_segue_cct_e_relatorios(servidor, monkeypatch):
    app, base = servidor
    n = logado(base)
    sid = novo_sindicato(n)

    def salvar(apelido, inicio, fim, valor):
        monkeypatch.setattr(aplicacao, 'ler_cct', lambda c, k: {**leitura_falsa(c, k), 'registro_mte': ''})
        _, revisao, _ = enviar_cct(n, sid, apelido)
        return n.pedir(revisao, [
            ('acao', 'salvar'), ('identificacao', apelido), ('nome_completo', 'SINDICATO X'), ('registro_mte', ''),
            ('vigencia_inicio', inicio), ('vigencia_fim', fim), ('data_base', '01/01'), ('municipios', ''),
            ('f_funcao', '=2+2'), ('f_cbo', ''), ('f_salario', valor), ('f_clausula', ''),
            ('b_beneficio', 'Cesta básica'), ('b_valor', valor), ('b_pago_pela_empresa', ''),
            ('b_parcela_empregado', ''), ('b_carga_horaria', ''), ('b_observacao', ''), ('b_clausula', ''),
            ('c_tipo', 'NEGOCIAL'), ('c_devido_por', 'empregado'), ('c_valor', '10,00'), ('c_percentual', ''),
            ('c_mes_desconto', 'março'), ('c_vencimento', ''), ('c_clausula', '')])[1].rsplit('/', 1)[1]

    velha = salvar('Interior', '01/01/2020', '31/12/2020', '111,00')
    outra = salvar('Capital', '01/01/2020', '31/12/2099', '222,00')
    n.pedir('/contratos/novo')
    assert contrato_novo(n, [('nome', 'Obra Um')])[0] == 400         # exige CCT
    assert contrato_novo(n, [('nome', 'Obra Um'), ('cct', velha)])[1] == '/contratos'
    with app.state.banco_de_teste.conectar() as c:
        kid = c.um('SELECT id FROM contratos')['id']
    relatorio = n.pedir('/relatorios?tipo=beneficios_contrato')[2]
    assert '111,00' in relatorio and '222,00' not in relatorio     # só a CCT escolhida

    nova = salvar('Interior', '01/01/2021', '31/12/2099', '333,00')
    assert 'Contratos com pendência' not in n.pedir('/')[2]          # cartão retirado do painel
    assert '<b>Pendências</b>' in n.pedir(f'/contratos/{kid}/ficha')[2]     # a pendência segue na ficha
    assert 'Usar a CCT nova' in n.pedir('/contratos')[2]
    assert '111,00' in n.pedir('/relatorios?tipo=beneficios_contrato')[2]     # nada muda sozinho
    n.pedir(f'/contratos/{kid}/atualizar', {})
    with app.state.banco_de_teste.conectar() as c:
        assert [x['convencao_id'] for x in c.todos('SELECT convencao_id FROM contrato_convencao')] == [int(nova)]
    assert '<b>Pendências</b>' not in n.pedir(f'/contratos/{kid}/ficha')[2]

    for tipo in aplicacao.rel.TIPOS:
        assert n.pedir(f'/relatorios?tipo={tipo}')[0] == 200, tipo
        assert n.pedir(f'/relatorios?tipo={tipo}&formato=csv')[0] == 200, tipo
    assert 'Negocial' in n.pedir('/relatorios?tipo=contribuicoes_contrato&mes=3')[2]
    assert 'Nada a mostrar' in n.pedir('/relatorios?tipo=contribuicoes_contrato&mes=4')[2]
    planilha = n.pedir('/relatorios?tipo=pisos_contrato&formato=csv')[2]
    assert "'=2+2" in planilha and planilha.lstrip('\ufeff').startswith('Contrato;Sindicato')

    # Só as CCTs escolhidas em contratos, separando contratos ativos e inativos.
    def valores(caminho):
        html = n.pedir(caminho)[2]
        return [v for v in ('222,00', '333,00') if v in html]

    for tela in ('/relatorios?tipo=beneficios&', '/consultas?'):
        assert valores(tela) == ['222,00', '333,00']
        assert valores(tela + 'vinculo=ativos') == ['333,00'] == valores(tela + 'vinculo=todos')
        assert valores(tela + 'vinculo=inativos') == []
    assert 'name="vinculo"' in n.pedir('/relatorios?tipo=pisos')[2]
    assert 'name="vinculo"' not in n.pedir('/relatorios?tipo=folha')[2]
    assert 'vinculo=ativos' in n.pedir('/relatorios?tipo=contribuicoes&vinculo=ativos')[2]     # vai para a planilha
    n.pedir(f'/contratos/{kid}/situacao', {'ativo': '0'})
    assert valores('/consultas?vinculo=inativos') == ['333,00'] and valores('/consultas?vinculo=ativos') == []
    n.pedir(f'/contratos/{kid}/situacao', {'ativo': '1'})
    assert Navegador(base).pedir('/relatorios')[1] == '/entrar'

    n.pedir(f'/convencoes/{nova}/excluir')
    n.pedir(f'/convencoes/{nova}/excluir', {})
    assert 'Escolher a CCT' in n.pedir('/contratos')[2]                       # contrato fica pendente
    assert outra


def test_banco_antigo_recebe_coluna_sem_perder_contratos(tmp_path):
    import sqlite3
    from gsv2.db import Banco
    arquivo = tmp_path / 'antigo.db'
    c = sqlite3.connect(arquivo)
    c.execute('CREATE TABLE contratos (id INTEGER PRIMARY KEY AUTOINCREMENT, nome TEXT NOT NULL, chave TEXT NOT NULL UNIQUE)')
    c.execute("INSERT INTO contratos (nome, chave) VALUES ('Antigo', 'ANTIGO')")
    c.commit()
    c.close()
    banco = Banco(f'sqlite:///{arquivo}')
    banco.criar_tabelas()
    banco.criar_tabelas()
    with banco.conectar() as con:
        assert con.um('SELECT nome, ativo FROM contratos') == {'nome': 'Antigo', 'ativo': 1}


def planilha_de_teste(extra_total=0):
    import io

    import openpyxl
    livro = openpyxl.Workbook()
    aba = livro.active
    aba.append(['Prefixo', 'Dependencia', 'FUNCIONÁRIO 44h', '30h', '12/36h', 'Carga Horária', 'e-mail',
                'Cidade', 'UF'])
    aba.append([10, 'AG AGUA PRETA', 2, None, None, '2 x 44h', 'nao-importar@exemplo.com', ' AGUA PRETA ', ' PE '])
    aba.append([11, 'STA.CRUZ', None, 3, 1, '', '', 'STA.CRUZ', 'PE'])
    aba.append([None, None, 2 + extra_total, 3, 1, None, None, None, None])
    oculta = livro.create_sheet('Outro estado')
    oculta.append(['Cidade', 'UF', '44h'])
    oculta.append(['MANAUS', 'AM', 50])
    oculta.sheet_state = 'hidden'
    saida = io.BytesIO()
    livro.save(saida)
    return saida.getvalue()


def test_leitura_da_planilha():
    from gsv2 import postos
    lido = postos.ler_planilha(planilha_de_teste())
    assert [p['municipio'] for p in lido['postos']] == ['AGUA PRETA', 'SANTA CRUZ']
    assert all('quadro' not in p for p in lido['postos'])        # quantidades não são lidas
    assert not lido['avisos'] and lido['ignoradas'] == ['Outro estado (oculta)']
    assert 'nao-importar' not in json.dumps(lido)
    with pytest.raises(ValueError):
        postos.ler_planilha(b'isto nao e uma planilha')


def enviar_planilha(n, caminho, conteudo):
    limite = uuid.uuid4().hex
    corpo = (f'--{limite}\r\nContent-Disposition: form-data; name="csrf"\r\n\r\n{n.csrf}\r\n'
             f'--{limite}\r\nContent-Disposition: form-data; name="planilha"; filename="q.xlsx"\r\n\r\n'
             ).encode() + conteudo + f'\r\n--{limite}--\r\n'.encode()
    r = n.abrir(urllib.request.Request(n.base + caminho, corpo,
                                       {'Content-Type': f'multipart/form-data; boundary={limite}'}))
    return urllib.parse.urlparse(r.url).path, r.read().decode()


def test_postos_folha_e_historico(servidor):
    app, base = servidor
    n = logado(base)
    sid = novo_sindicato(n)
    _, revisao, _ = enviar_cct(n, sid)
    campos = [('acao', 'salvar'), ('identificacao', 'Asseio'), ('nome_completo', 'SINDICATO X'), ('registro_mte', ''),
              ('vigencia_inicio', '01/01/2026'), ('vigencia_fim', '31/12/2099'), ('data_base', '01/01'),
              ('municipios', 'Água Preta/PE'),
              ('b_beneficio', 'Vale alimentação / refeição'), ('b_valor', '10,00'), ('b_pago_pela_empresa', ''),
              ('b_parcela_empregado', 'até 20%'), ('b_carga_horaria', ''), ('b_observacao', ''), ('b_clausula', ''),
              ('b_beneficio', 'Seguro de vida'), ('b_valor', '9.999,00'), ('b_pago_pela_empresa', ''),
              ('b_parcela_empregado', ''), ('b_carga_horaria', ''), ('b_observacao', ''), ('b_clausula', ''),
              ('c_tipo', 'NEGOCIAL'), ('c_devido_por', 'empregado'), ('c_valor', '30,00'), ('c_percentual', ''),
              ('c_mes_desconto', 'maio'), ('c_vencimento', 'dia 10'), ('c_clausula', '')]
    assert n.pedir(revisao, campos)[1].startswith('/convencoes/')
    n.pedir('/contratos/novo')
    contrato_novo(n, [('nome', 'Banco'), ('cct', primeira_cct(app))])
    with app.state.banco_de_teste.conectar() as c:
        kid = c.um('SELECT id FROM contratos')['id']

    tela = f'/contratos/{kid}/postos'
    n.pedir(tela)
    previa, html = enviar_planilha(n, tela, planilha_de_teste())
    assert previa.startswith('/postos/') and '2 posto(s), 2 município(s)' in html
    with app.state.banco_de_teste.conectar() as c:
        assert not c.um('SELECT id FROM contrato_posto')                      # só grava ao confirmar
    assert n.pedir(previa.replace('/postos/', '/revisao/'))[0] == 404
    n.pedir(previa)
    linhas = [('acao', 'salvar'), ('municipio', 'Água Preta'), ('uf', 'PE'), ('municipio', 'Santa Cruz'), ('uf', 'PE')]
    assert n.pedir(previa, [('acao', 'salvar'), ('municipio', ''), ('uf', 'PE'), *linhas[3:]])[0] == 400
    assert n.pedir(previa, linhas)[1] == tela
    previa, _ = enviar_planilha(n, tela, planilha_de_teste())
    n.pedir(previa)
    n.pedir(previa, linhas)                                                  # reimportar substitui
    html = n.pedir(tela)[2]
    assert '2 posto(s) em 2 município(s)' in html and '1 município(s) com posto estão fora' in html
    assert 'empregado(s)' not in html
    assert '2 posto(s) e municípios' in n.pedir('/contratos')[2]
    assert '<b>1</b><span>Municípios com posto fora' in n.pedir('/')[2]
    fora = n.pedir(tela + '?ver=fora')[2]
    assert 'SANTA CRUZ' in fora and '<b>Água Preta</b>' not in fora and '<b>ÁGUA PRETA</b>' not in fora

    assert 'Negocial' in n.pedir('/relatorios?tipo=folha&mes=5')[2]
    junho = n.pedir('/relatorios?tipo=folha&mes=6')[2]
    assert 'NEGOCIAL' not in junho and 'Desconto de benefício' in junho
    # Não há mais quantidade de empregados nem estimativa que dependia dela.
    for tipo in ('postos', 'folha', 'custo'):
        saida = n.pedir(f'/relatorios?tipo={tipo}&mes=5')[2]
        assert 'Empregados na base' not in saida and 'Estimativa mensal' not in saida
    assert 'SANTA CRUZ' in n.pedir('/relatorios?tipo=postos')[2]

    historico = n.pedir('/historico')[2]
    assert 'Importou postos do contrato' in historico and 'Cadastrou CCT' in historico

    assert 'Baixar cópia agora' in n.pedir('/copia')[2]
    from gsv2 import backup
    assert backup.exportar(app.state.banco_de_teste)[1]
    n.pedir('/usuarios', {'nome': 'leitor', 'permissao': 'leitura', 'senha': SENHA, 'repetida': SENHA})
    leitor = Navegador(base)
    entrar_em(leitor, 'leitor')
    assert leitor.pedir(tela)[0] == 200
    assert leitor.pedir(tela, {})[0] == 403
    for caminho in ('/historico', '/copia'):
        assert leitor.pedir(caminho)[0] == 403
    assert leitor.pedir('/copia', {})[0] == 403

    n.pedir(f'/contratos/{kid}/excluir')
    n.pedir(f'/contratos/{kid}/excluir', {})
    with app.state.banco_de_teste.conectar() as c:
        assert not c.um('SELECT id FROM contrato_posto')


def test_comparativo_de_reajuste():
    from gsv2 import relatorios as rel

    def cct(ident, ano, salario, vale):
        return {'id': ano, 'sindicato_id': 1, 'identificacao': ident, 'registro_mte': '', 'substituida': False,
                'situacao': None, 'vigencia_inicio': f'01/01/{ano}', 'vigencia_fim': f'31/12/{ano}',
                'conteudo': {'funcoes': [{'funcao': 'Zelador', 'salario': salario}],
                             'beneficios': [{'beneficio': 'Cesta básica', 'valor': vale}], 'contribuicoes': []}}

    _, linhas = rel.gerar('reajuste', [{'id': 1, 'apelido': 'S'}],
                          [cct('A', 2025, '2.000,00', '100,00'), cct('A', 2026, '2.100,00', '90,00')], [])
    assert [linha[-1] for linha in linhas] == ['5,00', '-10,00']
    assert b";-10,00" in rel.planilha(['v'], [['x', '-10,00']])


def test_copia_de_seguranca(tmp_path):
    import sqlite3

    from gsv2 import backup
    from gsv2.db import Banco
    arquivo = tmp_path / 'gsv2.db'
    banco = Banco(f'sqlite:///{arquivo}')
    assert backup.copia_local(arquivo, tmp_path / 'backups') is None
    banco.criar_tabelas()
    pasta = tmp_path / 'backups'
    pasta.mkdir()
    for dia in range(1, 4):
        (pasta / f'gsv2_2020010{dia}_000000.db').write_bytes(b'antiga')
    (pasta / 'minha_copia.db').write_bytes(b'do usuario')
    backup.copia_local(arquivo, pasta, manter=2)
    nomes = sorted(p.name for p in pasta.iterdir())
    assert len(nomes) == 3 and 'minha_copia.db' in nomes and 'gsv2_20200103_000000.db' in nomes
    nome, conteudo, _ = backup.exportar(banco)
    (tmp_path / nome).write_bytes(conteudo)
    con = sqlite3.connect(tmp_path / nome)
    assert con.execute('SELECT COUNT(*) FROM historico').fetchone() == (0,)
    con.close()


def test_relatorio_na_tela_junta_a_cct_sem_mudar_a_planilha():
    from gsv2 import relatorios as rel
    colunas = ['Contrato', 'Sindicato', 'CCT', 'Registro MTE', 'Vigência', 'Vazia']
    cabecalho, corpo = rel.para_tela(colunas, [['Obra', 'S', 'Asseio', 'R1', '2026', '']], um_contrato=True)
    assert cabecalho == ['Sindicato', 'CCT']
    assert corpo == [[('S', []), ('Asseio', ['R1', '2026'])]]
    assert b'Registro MTE' in rel.planilha(colunas, [])


def test_resumo_da_jornada_so_quando_seguro():
    longo = ('que laborarem em jornada mensal, já compreendidos os dias de repousos semanais remunerados, '
             'igual ou superior a 190 (cento e noventa) horas ou em jornada especial de 12x36 horas')
    assert dados.resumir_jornada(longo) == 'A partir de 190 h por mês ou escala 12x36'
    assert dados.resumir_jornada('que cumpram jornada diária de trabalho superior a 6 (seis) horas') == \
        'Acima de 6 h por dia'
    for texto in ('jornada de quatro horas cumpridas aos sábados (para quem cumpre jornada de 44 horas semanais)',
                  'R$ 300,00 para jornada de 8 horas diárias e R$ 150,00 para quem trabalha menos que isso',
                  'jornada de 6 horas diárias ou de 8 horas diárias conforme o posto de trabalho indicado', '44h'):
        assert dados.resumir_jornada(texto) == '', texto


def test_configuracoes_contrato_folha_busca_e_letra(servidor, tmp_path):
    app, base = servidor
    n = logado(base)
    cadastrar(n, '31/12/2099')
    cid = primeira_cct(app)
    n.pedir('/contratos/novo')
    campos = [('nome', 'Banco'), ('numero', 'CTR 118'), ('cliente', 'Cliente Ágil'), ('inicio', '01/01/2020'),
              ('fim', '01/01/2021'), ('cct', cid)]
    assert contrato_novo(n, [('nome', 'Banco'), ('fim', '31/02/2026'), ('cct', cid)])[0] == 400
    assert contrato_novo(n, campos)[1] == '/contratos'
    with app.state.banco_de_teste.conectar() as c:
        kid = c.um('SELECT id FROM contratos')['id']
    ficha = f'/contratos/{kid}/ficha'
    html = n.pedir(ficha)[2]
    assert 'Contrato encerrado em 01/01/2021' in html and 'CTR 118' in html
    for termo in ('ctr118', 'agil'):
        assert 'BANCO' in n.pedir('/busca?q=' + termo)[2]
    assert 'SÃO JOÃO' in n.pedir('/busca?q=sao+joao')[2]
    assert 'Férias' in n.pedir('/busca?q=ferias')[2]
    assert 'Digite ao menos' in n.pedir('/busca?q=a')[2]

    # a conferência da folha saiu: a ficha mostra a folha do mês sem marcar como conferida
    html = n.pedir(ficha + '?mes=3&ano=2026')[2]
    assert 'Folha do mês' in html and 'Marcar como conferida' not in html
    assert n.pedir(f'/contratos/{kid}/folha', {'mes': '3', 'ano': '2026', 'acao': 'marcar'})[0] in (404, 405)
    inicio = n.pedir('/')[2]
    assert 'Itens na folha' not in inicio and 'Contratos com pendência' not in inicio

    n.pedir('/configuracoes')
    pasta = tmp_path / 'copias'
    pasta.mkdir()
    valores = {'alerta_dias': '90', 'empresa': 'Empresa Teste', 'pasta_copias': str(pasta),
               'beneficios': 'Auxílio creche\nauxilio creche\nPAF'}
    assert n.pedir('/configuracoes', {**valores, 'alerta_dias': '0'})[0] == 400
    with app.state.banco_de_teste.conectar() as c:
        postgres = app.state.banco_de_teste.postgres
    if not postgres:
        assert n.pedir('/configuracoes', {**valores, 'pasta_copias': 'nao-existe'})[0] == 400
    assert 'Configurações salvas' in n.pedir('/configuracoes', valores)[2]
    with app.state.banco_de_teste.conectar() as c:
        cfg = aplicacao.config.carregar(c)
    assert cfg['beneficios'] == ['Auxílio creche', 'PAF'] and cfg['alerta_dias'] == 90
    assert 'a vencer em 90 dias' in n.pedir('/')[2]
    assert 'Empresa Teste' in n.pedir('/relatorios')[2]
    assert 'Auxílio creche' in n.pedir('/consultas')[2]
    if not postgres:
        from scripts.rodar_local import copia_extra
        copia_extra(app.state.banco_de_teste)
        assert list(pasta.glob('gsv2_*.db'))

    n.pedir('/aparencia')
    html = n.pedir('/aparencia', {'tema': 'claro', 'letra': 'grande', 'acao': 'salvar'})[2]
    assert 'data-letra="grande"' in html

    n.pedir('/usuarios', {'nome': 'leitor', 'permissao': 'leitura', 'senha': SENHA, 'repetida': SENHA})
    leitor = Navegador(base)
    entrar_em(leitor, 'leitor')
    assert leitor.pedir(ficha)[0] == 200 and leitor.pedir('/busca?q=banco')[0] == 200
    assert leitor.pedir('/configuracoes')[0] == 403

    n.pedir(f'/contratos/{kid}/excluir')
    n.pedir(f'/contratos/{kid}/excluir', {})
    with app.state.banco_de_teste.conectar() as c:
        assert not c.um('SELECT contrato_id FROM folha_conferida')


def imagem_com_margem(tamanho=1254, formato='PNG'):
    """Quadrado branco com um desenho pequeno no meio, como um logotipo com muita margem."""
    import io
    from PIL import Image, ImageDraw
    img = Image.new('RGB', (tamanho, tamanho), 'white')
    f = tamanho / 1254
    ImageDraw.Draw(img).rectangle((500 * f, 560 * f, 760 * f, 690 * f), fill=(20, 80, 160))
    saida = io.BytesIO()
    img.save(saida, formato)
    return saida.getvalue()


def test_logotipo_aceita_imagem_e_recorta_margens():
    import base64
    import io
    from PIL import Image
    from gsv2 import config
    for ruim in (b'<svg></svg>', b'\x89PNG\r\n\x1a\n123', b'\x89PNG\r\n\x1a\n' + b'0' * config.LIMITE_ENVIO_LOGO):
        with pytest.raises(ValueError):
            config.ler_logo(ruim)
    tipo, dados = config.ler_logo(imagem_com_margem())
    img = Image.open(io.BytesIO(base64.b64decode(dados)))
    assert tipo == 'image/png' and img.width < 320 and img.height < 160     # sobrou só o desenho e uma folga
    inteira = Image.open(io.BytesIO(base64.b64decode(config.ler_logo(imagem_com_margem(), cortar=False)[1])))
    assert inteira.size == (config.LADO_MAXIMO_LOGO, config.LADO_MAXIMO_LOGO)  # sem recorte, só reduzida
    assert config.ler_logo(imagem_com_margem(formato='JPEG'))[0] == 'image/png'


def test_logotipo_tamanho_no_menu_e_recorte_do_atual(servidor):
    app, base = servidor
    n = logado(base)
    n.pedir('/configuracoes')
    with app.state.banco_de_teste.conectar() as c:
        aplicacao.config.gravar(c, 'logo', __import__('base64').b64encode(imagem_com_margem(400)).decode())
        aplicacao.config.gravar(c, 'logo_tipo', 'image/png')
    tela = n.pedir('/configuracoes')[2]
    assert 'previa-menu' in tela and 'logo-empresa medio' in tela
    valores = {'alerta_dias': '60', 'empresa': '', 'beneficios': 'PAF', 'logo_tamanho': 'grande', 'cortar_atual': 'sim'}
    if not app.state.banco_de_teste.postgres:
        valores['pasta_copias'] = ''
    assert 'Configurações salvas' in n.pedir('/configuracoes', valores)[2]
    assert 'logo-empresa grande' in n.pedir('/')[2]
    with app.state.banco_de_teste.conectar() as c:
        cfg = aplicacao.config.carregar(c, com_logo=True)
    from PIL import Image
    import io
    assert cfg['logo_tamanho'] == 'grande'
    assert Image.open(io.BytesIO(__import__('base64').b64decode(cfg['logo']))).width < 400


OUTRA = '45.723.174/0001-10'


def entrar_geral(base, senha=SENHA):
    g = Navegador(base)
    g.pedir('/geral/entrar')
    return g, g.pedir('/geral/entrar', {'usuario': 'geral', 'senha': senha})


def cadastrar_empresa(g, nome='Segunda', cnpj=OUTRA, usuario='admin', senha=SENHA):
    g.pedir('/geral')
    return g.pedir('/geral', {'nome': nome, 'cnpj': cnpj, 'usuario': usuario, 'senha': senha, 'repetida': senha})


def test_empresas_tem_bancos_isolados(servidor):
    app, base = servidor
    primeira = logado(base)
    sid = novo_sindicato(primeira, apelido='SOMENTE-DA-PRIMEIRA')

    g, resposta = entrar_geral(base)
    assert resposta[1] == '/geral'
    assert cadastrar_empresa(g, cnpj='11.111.111/1111-11')[0] == 400
    assert cadastrar_empresa(g, cnpj=EMPRESA)[0] == 400
    assert 'cadastrada com banco' in cadastrar_empresa(g, senha='outra-senha-456')[2]
    central = app.state.central
    assert len({e['banco'] for e in central.lista()}) == 2
    # O administrador geral não abre dados de empresa.
    for caminho in ('/', f'/sindicatos/{sid}', '/usuarios', '/copia'):
        assert g.pedir(caminho)[1] == '/entrar'

    # Mesmo nome de usuário nas duas: cada senha só vale no seu CNPJ.
    segunda = Navegador(base)
    assert entrar_em(segunda, 'admin', SENHA, OUTRA)[0] == 401
    assert entrar_em(segunda, 'admin', 'outra-senha-456', OUTRA)[1] == '/'
    assert 'SOMENTE-DA-PRIMEIRA' not in segunda.pedir('/')[2]
    assert 'SOMENTE-DA-PRIMEIRA' not in segunda.pedir('/busca?q=somente-da')[2].split('<main')[1].split('</h1>')[1]
    assert segunda.pedir(f'/sindicatos/{sid}')[0] == 404
    assert 'Segunda' in segunda.pedir('/')[2] and '45.723.174/0001-10' in segunda.pedir('/')[2]
    # Sessão de empresa não serve na administração geral.
    assert segunda.pedir('/geral')[1] == '/geral/entrar'
    assert segunda.pedir('/')[1] == '/'
    novo_sindicato(segunda, apelido='DA-SEGUNDA')
    assert 'DA-SEGUNDA' not in primeira.pedir('/')[2]

    segunda_id = central.por_cnpj(OUTRA)['id']
    g.pedir(f'/geral/empresas/{segunda_id}')
    g.pedir(f'/geral/empresas/{segunda_id}', {'nome': 'Segunda', 'cnpj': OUTRA, 'ativa': '0'})
    assert segunda.pedir('/')[1] == '/entrar'
    assert entrar_em(segunda, 'admin', 'outra-senha-456', OUTRA)[0] == 401
    assert primeira.pedir('/')[1] == '/'
    g.pedir(f'/geral/empresas/{segunda_id}')
    g.pedir(f'/geral/empresas/{segunda_id}', {'nome': 'Segunda', 'cnpj': OUTRA, 'ativa': '1'})
    assert entrar_em(segunda, 'admin', 'outra-senha-456', OUTRA)[1] == '/'

    # Senha nova dada pelo administrador geral encerra a sessão anterior.
    with central.banco_de(central.empresa(segunda_id)).conectar() as c:
        uid = c.um('SELECT id FROM usuarios WHERE admin = 1')['id']
    g.pedir(f'/geral/empresas/{segunda_id}')
    nova = 'senha-redefinida-789'
    assert 'Senha nova definida' in g.pedir(f'/geral/empresas/{segunda_id}',
                                            {'acao': 'senha', 'admin': str(uid), 'senha': nova, 'repetida': nova})[2]
    assert segunda.pedir('/')[1] == '/entrar'
    assert entrar_em(segunda, 'admin', nova, OUTRA)[1] == '/'


def test_login_nao_revela_quais_cnpjs_existem(servidor):
    app, base = servidor
    n = Navegador(base)
    n.pedir('/entrar')
    assert n.pedir('/entrar/usuario')[1] == '/entrar'
    assert n.pedir('/entrar', {'cnpj': '123'})[0] == 400
    cadastrado = entrar_em(n, 'ninguem', 'qualquer-senha-1', EMPRESA)
    desconhecido = entrar_em(n, 'ninguem', 'qualquer-senha-1', OUTRA)
    assert cadastrado[0] == desconhecido[0] == 401
    assert aplicacao.ACESSO_NEGADO in cadastrado[2] and aplicacao.ACESSO_NEGADO in desconhecido[2]
    assert 'Primeira' not in cadastrado[2]
    # Sem sessão geral, nada da administração geral abre nem grava.
    for caminho in ('/geral', '/geral/empresas/1', '/geral/senha'):
        assert n.pedir(caminho)[1] == '/geral/entrar'
    assert cadastrar_empresa(n)[1] == '/geral/entrar'
    assert len(app.state.central.lista()) == 1
    assert entrar_geral(base, 'errada')[1][0] == 401


def test_instalacao_anterior_vira_primeira_empresa_sem_perder_dados(tmp_path):
    from gsv2.db import Banco
    from gsv2.seguranca import gerar_hash
    from scripts.rodar_local import copiar_tudo

    url = f'sqlite:///{tmp_path}/gsv2.db'
    antigo = Banco(url)
    antigo.criar_tabelas()
    with antigo.conectar() as c:
        c.executar("INSERT INTO usuarios (usuario, senha, admin, permissao) VALUES ('antiga', ?, 1, 'edicao')",
                   (gerar_hash(SENHA),))
        c.executar("INSERT INTO sindicatos (codigo_dominio, apelido, cnpj, busca) VALUES ('1', 'A', ?, 'a')", (CNPJ,))
    with pytest.raises(RuntimeError):
        aplicacao.criar_app(url, 'k' * 40, ('geral', SENHA), desenvolvimento=True)
    app = aplicacao.criar_app(url, 'k' * 40, ('geral', SENHA), desenvolvimento=True,
                              primeira={'nome': 'Minha', 'cnpj': EMPRESA})
    central = app.state.central
    [empresa] = central.lista()
    assert empresa['banco'] == 'gsv2.db' and central.prefixo_da_copia(empresa) == 'gsv2'
    with central.banco_de(empresa).conectar() as c:
        assert [u['usuario'] for u in c.todos('SELECT * FROM usuarios')] == ['antiga']
        assert len(c.todos('SELECT id FROM sindicatos')) == 1
    # Reabrir não cria nada de novo.
    aplicacao.criar_app(url, 'k' * 40, desenvolvimento=True)
    assert len(central.lista()) == 1
    # Cópias de uma empresa não apagam as de outra.
    central.cadastrar('Outra', OUTRA, 'admin', SENHA, 'geral')
    antes = os.getcwd()
    os.chdir(tmp_path)
    try:
        copiar_tudo(central)
    finally:
        os.chdir(antes)
    nomes = sorted(p.name for p in (tmp_path / 'backups').iterdir())
    assert len(nomes) == 3 and sum(n.startswith('central_') for n in nomes) == 1
    assert sum(n.startswith('gsv2_45723174000110_') for n in nomes) == 1
    # Banco sumido não é recriado vazio.
    segunda = central.por_cnpj(OUTRA)
    (tmp_path / segunda['banco']).unlink()
    with pytest.raises(FileNotFoundError):
        central.banco_de(segunda)
    assert central.atualizar_bancos()[0][0] == 'Outra'
    assert not (tmp_path / segunda['banco']).exists()


def test_cct_cadastrada_manualmente(servidor):
    app, base = servidor
    n = logado(base)
    sid = novo_sindicato(n)
    tela = f'/sindicatos/{sid}/manual'
    assert 'Cadastrar CCT sem PDF' in n.pedir(tela)[2]
    campos = [('acao', 'salvar'), ('identificacao', ''), ('nome_completo', 'SINDICATO DIGITADO'),
              ('registro_mte', ''), ('vigencia_inicio', '01/01/2026'), ('vigencia_fim', '31/12/2099'),
              ('data_base', '01/01'), ('municipios', 'Água Preta/PE'),
              ('b_beneficio', 'PAF'), ('b_valor', '55,00'), ('b_pago_pela_empresa', 'sim'),
              ('b_parcela_empregado', ''), ('b_carga_horaria', ''), ('b_observacao', ''), ('b_clausula', '7'),
              ('c_tipo', 'NEGOCIAL'), ('c_devido_por', 'empregado'), ('c_valor', '30,00'), ('c_percentual', ''),
              ('c_mes_desconto', 'maio'), ('c_vencimento', ''), ('c_clausula', '')]
    status, _, html = n.pedir(tela, campos)
    assert status == 400 and 'SINDICATO DIGITADO' in html            # sem apelido: nada é perdido
    campos[1] = ('identificacao', 'Digitada')
    _, caminho, html = n.pedir(tela, campos)
    assert caminho.startswith('/convencoes/') and 'CCT cadastrada.' in html and 'cadastrada sem PDF' in html
    assert 'Consultar cláusulas' not in html and 'termo aditivo' not in html and 'ÁGUA PRETA' in html
    assert n.pedir(caminho + '/aditivo')[0] == 400
    assert n.pedir(caminho + '/editar')[0] == 200
    assert n.pedir(tela, campos)[0] == 400                           # não duplica
    assert 'Negocial' in n.pedir('/relatorios?tipo=contribuicoes&mes=5')[2]
    with app.state.banco_de_teste.conectar() as c:
        assert len(c.todos('SELECT id FROM convencoes')) == 1
        assert c.um("SELECT id FROM historico WHERE acao = 'Cadastrou CCT sem PDF'")

    n.pedir('/usuarios', {'nome': 'leitor', 'permissao': 'leitura', 'senha': SENHA, 'repetida': SENHA})
    leitor = Navegador(base)
    entrar_em(leitor, 'leitor')
    assert leitor.pedir(tela)[0] == 403


def test_planilha_no_cadastro_e_vinculo_manual_de_municipio(servidor):
    app, base = servidor
    n = logado(base)
    cadastrar(n, '31/12/2099')                         # CCT cuja base não inclui SANTA CRUZ
    cct = primeira_cct(app)
    banco = app.state.banco_de_teste

    def enviar_cadastro(nome, conteudo):
        n.pedir('/contratos/novo')
        limite = uuid.uuid4().hex
        partes = [f'--{limite}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
                  for k, v in (('csrf', n.csrf), ('nome', nome), ('cct', cct), ('numero', '7'))]
        partes.append(f'--{limite}\r\nContent-Disposition: form-data; name="planilha"; filename="q.xlsx"'
                      '\r\n\r\n'.encode() + conteudo + f'\r\n--{limite}--\r\n'.encode())
        r = n.abrir(urllib.request.Request(base + '/contratos/novo', b''.join(partes),
                                           {'Content-Type': f'multipart/form-data; boundary={limite}'}))
        return urllib.parse.urlparse(r.url).path, r.read().decode()

    previa, html = enviar_cadastro('Obra', planilha_de_teste())
    assert previa.startswith('/postos/') and 'Cadastrar contrato e salvar postos' in html
    assert 'não estão na base territorial' in html
    with banco.conectar() as c:
        assert not c.um('SELECT id FROM contratos') and not c.um('SELECT id FROM contrato_posto')
    n.pedir(previa)
    assert n.pedir(previa, [('acao', 'descartar')])[1] == '/contratos/novo'
    with banco.conectar() as c:
        assert not c.um('SELECT id FROM contratos')

    previa, _ = enviar_cadastro('Obra', planilha_de_teste())
    n.pedir(previa)
    linhas = [('acao', 'salvar'), ('municipio', 'Água Preta'), ('uf', 'PE'), ('municipio', 'Santa Cruz'), ('uf', 'PE')]
    _, tela, html = n.pedir(previa, linhas)
    assert tela.endswith('/postos') and 'Contrato e postos salvos.' in html and 'Vincular manualmente' in html
    with banco.conectar() as c:
        k = c.um('SELECT * FROM contratos')
        fora = c.um("SELECT id FROM municipios WHERE chave = 'SANTACRUZ/PE'")['id']
        antes = c.todos('SELECT * FROM convencao_municipio ORDER BY municipio_id')
    assert k['numero'] == '7' and '<b>1</b><span>Municípios com posto fora' in n.pedir('/')[2]
    lista = n.pedir('/municipios')[2]
    assert 'CCT vinculada' in lista and f'<a href="/convencoes/{cct}"><b>ASSEIO</b></a>' in lista and 'SÃO JOÃO' not in lista

    rota = f"/contratos/{k['id']}/municipios-cct"
    n.pedir(tela)
    html = n.pedir(rota, [('municipio', str(fora)), ('cct', str(cct))])[2]
    assert 'vinculado(s)' in html and 'Vínculo manual' in html and 'sem correspondência' not in html
    assert '<b>0</b><span>Municípios com posto fora' in n.pedir('/')[2]
    assert '(vínculo manual)' in n.pedir('/relatorios?tipo=postos')[2]
    with banco.conectar() as c:                         # a CCT não é alterada
        assert c.todos('SELECT * FROM convencao_municipio ORDER BY municipio_id') == antes

    n.pedir(tela)
    assert 'sem correspondência' in n.pedir(rota, [('acao', 'desfazer'), ('municipio', str(fora))])[2]
    n.pedir(rota, [('municipio', str(fora)), ('cct', str(cct))])
    n.pedir('/usuarios', {'nome': 'leitor', 'permissao': 'leitura', 'senha': SENHA, 'repetida': SENHA})
    leitor = Navegador(base)
    entrar_em(leitor, 'leitor')
    assert 'Vincular marcados' not in leitor.pedir(tela)[2]
    assert leitor.pedir(rota, [('municipio', str(fora))])[0] == 403

    # Excluir a CCT ou o contrato leva junto o vínculo manual.
    n.pedir(f'/convencoes/{cct}/excluir')
    n.pedir(f'/convencoes/{cct}/excluir', {})
    with banco.conectar() as c:
        assert not c.um('SELECT contrato_id FROM contrato_municipio_cct')


def test_cct_aparece_so_pelo_apelido_nas_buscas_e_listas():
    from gsv2 import dados as d

    def cct(i, sindicato, apelido, registro='R', substituida=False):
        return {'id': i, 'sindicato_id': sindicato, 'identificacao': apelido, 'registro_mte': registro,
                'substituida': substituida}

    nomes = d.nomes_das_ccts([cct(1, 1, 'Asseio'), cct(2, 1, 'Asseio', substituida=True), cct(3, 1, 'Portaria'),
                              cct(4, 1, '')], {1: 'NORTE'})
    assert nomes == {1: 'Asseio', 2: 'Asseio', 3: 'Portaria', 4: 'Sem apelido (NORTE)'}
    # só quando duas ficariam iguais é que entra o sindicato ou o registro
    nomes = d.nomes_das_ccts([cct(1, 1, 'Asseio'), cct(2, 2, 'asseio')], {1: 'NORTE', 2: 'SUL'})
    assert nomes == {1: 'Asseio (NORTE)', 2: 'asseio (SUL)'}
    nomes = d.nomes_das_ccts([cct(1, 1, 'Asseio', 'A1'), cct(2, 1, 'Asseio', 'A2')], {1: 'NORTE'})
    assert nomes == {1: 'Asseio, registro A1', 2: 'Asseio, registro A2'}


def test_comparacao_de_cct():
    from gsv2 import comparar as cmp
    antiga = {'nome_completo': 'S', 'vigencia_inicio': '01/01/2025', 'municipios': ['RECIFE/PE', 'OLINDA/PE'],
              'beneficios': [{'beneficio': 'Cesta básica', 'valor': '100,00', 'clausula': '3'},
                             {'beneficio': 'Seguro', 'valor': '10,00'}],
              'contribuicoes': [{'tipo': 'NEGOCIAL', 'devido_por': 'empregado', 'mes_desconto': 'maio'}],
              'funcoes': [{'funcao': 'Zelador', 'salario': '2.000,00'}],
              'clausulas': [{'numero': 1, 'titulo': 'FÉRIAS', 'texto': 'trinta dias corridos de férias'},
                            {'numero': 2, 'titulo': 'UNIFORME', 'texto': 'a empresa fornece dois uniformes por ano'},
                            {'numero': 3, 'titulo': 'TRANSPORTE', 'texto': 'vale conforme a lei'}]}
    nova = {**antiga, 'vigencia_inicio': '01/01/2026', 'municipios': ['Recife/PE', 'CARPINA/PE'],
            'beneficios': [{'beneficio': 'CESTA BÁSICA', 'valor': '105,00', 'clausula': '9'},
                           {'beneficio': 'Creche', 'valor': '200,00'}],
            'contribuicoes': [{'tipo': 'Negocial', 'devido_por': 'empregado', 'mes_desconto': 'Maio'}],
            'clausulas': [{'numero': 1, 'titulo': 'FÉRIAS', 'texto': 'Trinta dias  corridos de férias'},
                          {'numero': 2, 'titulo': 'FARDAMENTO', 'texto': 'a empresa fornece três uniformes por ano'},
                          {'numero': 3, 'titulo': 'TELETRABALHO', 'texto': 'regras do trabalho remoto'}]}
    r = cmp.comparar(antiga, nova)
    b = r['beneficios']
    assert [x['nome'] for x in b['novos']] == ['Creche'] and [x['nome'] for x in b['removidos']] == ['Seguro']
    assert b['alterados'][0]['campos'] == [{'rotulo': 'Valor', 'antes': '100,00', 'depois': '105,00',
                                            'variacao': '+5,00%'}]
    assert not r['contribuicoes']['alterados'] and not r['contribuicoes']['novos']
    assert r['municipios'] == {'novos': ['CARPINA/PE'], 'removidos': ['OLINDA/PE']}
    k = r['clausulas']
    assert [m['estado'] for m in k['marcas']] == ['', 'alterado', 'novo']        # título reescrito é a mesma
    assert [x['titulo'] for x in k['removidos']] == ['TRANSPORTE']
    assert cmp.comparar(antiga, {**nova, 'clausulas': []})['clausulas'] is None


def test_atualizar_cct_destaca_guarda_historico_e_passa_contratos(servidor, monkeypatch):
    app, base = servidor
    n = logado(base)
    sid = novo_sindicato(n)
    _, revisao, _ = enviar_cct(n, sid, 'Asseio')
    campos = [('acao', 'salvar'), ('identificacao', 'Asseio'), ('nome_completo', 'SINDICATO DE EXEMPLO'),
              ('registro_mte', 'XX000001/2025'), ('vigencia_inicio', '01/01/2025'),
              ('vigencia_fim', '31/12/2099'), ('data_base', '01/01'), ('municipios', 'Recife/PE'),
              ('b_beneficio', 'PAF'), ('b_valor', '50,00'), ('b_pago_pela_empresa', 'sim'),
              ('b_parcela_empregado', ''), ('b_carga_horaria', ''), ('b_observacao', ''), ('b_clausula', '1'),
              ('b_beneficio', 'Seguro de vida'), ('b_valor', '9,00'), ('b_pago_pela_empresa', ''),
              ('b_parcela_empregado', ''), ('b_carga_horaria', ''), ('b_observacao', ''), ('b_clausula', '')]
    antiga = n.pedir(revisao, campos)[1].rsplit('/', 1)[1]
    n.pedir('/contratos/novo')
    assert contrato_novo(n, [('nome', 'Contrato A'), ('cct', antiga)])[0] == 200
    with app.state.banco_de_teste.conectar() as c:
        contrato = c.um('SELECT contrato_id FROM contrato_convencao WHERE convencao_id = ?', (int(antiga),))
    assert contrato

    pagina = n.pedir(f'/convencoes/{antiga}')[2]
    assert f'/convencoes/{antiga}/atualizar' in pagina and 'Comparar com a anterior' not in pagina
    n.pedir(f'/convencoes/{antiga}/atualizar')
    _, revisao, tela = n.pedir(f'/convencoes/{antiga}/atualizar', {}, TEXTO_PDF)
    assert revisao.startswith('/revisao/')
    assert 'item-novo' in tela and 'Seguro de vida' in tela and 'Valor antes: 50,00' in tela
    assert 'CONTRATO A' in tela and 'readonly' in tela

    def confirmar(inicio):
        n.pedir(revisao)
        return n.pedir(revisao, [
            ('acao', 'salvar'), ('identificacao', 'outro nome'), ('nome_completo', 'SINDICATO DE EXEMPLO'),
            ('registro_mte', 'XX000001/2026'), ('vigencia_inicio', inicio), ('vigencia_fim', '31/12/2099'),
            ('data_base', '01/01'), ('municipios', 'Recife/PE'), ('b_beneficio', 'PAF'), ('b_valor', '55,00'),
            ('b_pago_pela_empresa', 'sim'), ('b_parcela_empregado', ''), ('b_carga_horaria', ''),
            ('b_observacao', ''), ('b_clausula', '1'), ('mover_contratos', 'sim')])

    assert 'precisa começar depois' in confirmar('01/01/2025')[2]
    _, caminho, tela = confirmar('01/01/2026')          # períodos se cruzam, mas é uma atualização
    nova = caminho.rsplit('/', 1)[1]
    assert caminho.startswith('/convencoes/') and nova != antiga
    assert 'Histórico de alterações' in tela and 'Seguro de vida' in tela and 'de 50,00 para 55,00' in tela
    assert 'CCT ASSEIO' in tela                                          # o apelido não muda
    with app.state.banco_de_teste.conectar() as c:
        usadas = c.todos('SELECT convencao_id FROM contrato_convencao WHERE contrato_id = ?',
                         (contrato['contrato_id'],))
        assert [x['convencao_id'] for x in usadas] == [int(nova)]
        assert c.um("SELECT COUNT(*) AS n FROM historico WHERE acao = 'Atualizou CCT'")['n'] == 1

    comparacao = n.pedir(f'/convencoes/{nova}/comparar')[2]
    assert '+10,00%' in comparacao and 'Seguro de vida' in comparacao
    velha = n.pedir(f'/convencoes/{antiga}')[2]
    assert 'Versão anterior' not in velha                               # sem aviso no topo
    for acao in ('atualizar', 'comparar'):                  # nem o administrador atualiza ou compara a anterior
        assert f'/convencoes/{antiga}/{acao}' not in velha
        assert n.pedir(f'/convencoes/{antiga}/{acao}')[0] == 400
    assert f'/convencoes/{antiga}/editar' in velha                     # mas pode corrigi-la
    # editar a anterior não esbarra no cruzamento de períodos
    n.pedir(f'/convencoes/{antiga}/editar')
    assert n.pedir(f'/convencoes/{antiga}/editar', campos[1:])[1] == f'/convencoes/{antiga}'
    assert 'Seguro de vida' in velha and 'PAF' in velha                  # benefícios continuam à vista
    painel = n.pedir(f'/sindicatos/{sid}')[2]
    assert 'CCTs anteriores (1)' in painel and f'/convencoes/{antiga}' in painel
    atual = n.pedir(f'/convencoes/{nova}')[2]
    assert 'Versões anteriores (1)' in atual and f'href="/convencoes/{antiga}"' in atual
    assert f'/convencoes/{nova}/comparar' in atual

    # excluir a anterior mantém o histórico gravado
    n.pedir(f'/convencoes/{antiga}/excluir')
    n.pedir(f'/convencoes/{antiga}/excluir', {'confirmacao': 'EXCLUIR'})
    depois = n.pedir(f'/convencoes/{nova}')[2]
    assert 'Histórico de alterações' in depois and 'A CCT anterior foi excluída' in depois


def test_atualizar_cct_manualmente_e_somente_quem_edita(servidor):
    app, base = servidor
    n = logado(base)
    sid = novo_sindicato(n)
    _, revisao, _ = enviar_cct(n, sid, 'Asseio')
    linha = [('acao', 'salvar'), ('identificacao', 'Asseio'), ('nome_completo', 'SINDICATO DE EXEMPLO'),
             ('registro_mte', ''), ('vigencia_inicio', '01/01/2025'), ('vigencia_fim', '31/12/2025'),
             ('data_base', '01/01'), ('municipios', 'Recife/PE'), ('f_funcao', 'Zelador'), ('f_cbo', ''),
             ('f_salario', '2.000,00'), ('f_clausula', '')]
    antiga = n.pedir(revisao, linha)[1].rsplit('/', 1)[1]
    caminho = f'/convencoes/{antiga}/atualizar/manual'
    tela = n.pedir(caminho)[2]
    assert 'Zelador' in tela and 'Os campos vêm da CCT anterior' in tela
    dados_novos = [(k, {'vigencia_inicio': '01/01/2026', 'vigencia_fim': '31/12/2026',
                        'f_salario': '2.100,00'}.get(k, v)) for k, v in linha[1:]]
    _, destino, tela = n.pedir(caminho, dados_novos)
    assert destino.startswith('/convencoes/') and 'de 2.000,00 para 2.100,00' in tela

    n.pedir('/usuarios')
    n.pedir('/usuarios', {'nome': 'leitor', 'senha': SENHA, 'repetida': SENHA, 'permissao': 'leitura'})
    leitor, resposta = entrar_como(base, 'leitor', SENHA)
    assert resposta[1] == '/'
    nova = destino.rsplit('/', 1)[1]
    assert leitor.pedir(f'/convencoes/{nova}/comparar')[0] == 200
    assert leitor.pedir(f'/convencoes/{nova}/atualizar')[0] == 403
    assert 'Atualizar CCT' not in leitor.pedir(f'/convencoes/{nova}')[2]


def test_beneficio_com_percentual_sem_coluna_custeio(servidor):
    app, base = servidor
    n = logado(base)
    sid = novo_sindicato(n)
    _, revisao, tela = enviar_cct(n, sid, 'Asseio')
    assert 'placeholder="Ex.: 21,80 ou 30%"' in tela and '<th>Custeio</th>' not in tela
    campos = [('acao', 'salvar'), ('identificacao', 'Asseio'), ('nome_completo', 'SINDICATO X'), ('registro_mte', ''),
              ('vigencia_inicio', '01/01/2026'), ('vigencia_fim', '31/12/2099'), ('data_base', '01/01'),
              ('municipios', 'Recife/PE'), ('b_beneficio', 'Seguro de vida'), ('b_valor', ''), ('b_percentual', '5 %'),
              ('b_pago_pela_empresa', 'sim'), ('b_parcela_empregado', ''), ('b_carga_horaria', ''),
              ('b_observacao', ''), ('b_clausula', '')]
    _, caminho, tela = n.pedir(revisao, campos)
    assert '5%' in tela and 'Sem valor' not in tela and 'Pago pela empresa' not in tela
    cid = caminho.rsplit('/', 1)[1]
    with app.state.banco_de_teste.conectar() as c:
        b = json.loads(c.um('SELECT dados FROM convencoes')['dados'])['beneficios'][0]
    assert b['percentual'] == '5' and b['pago_pela_empresa'] == 'sim'          # o que já existia não se perde
    assert '5%' in n.pedir('/consultas?item=seguro')[2]
    relatorio = n.pedir('/relatorios?tipo=beneficios')[2]
    assert 'Custeio' not in relatorio and '<th>%</th>' in relatorio
    assert 'Benefício sem valor' not in n.pedir('/relatorios?tipo=pendencias')[2]
    assert 'data-voltar' in n.pedir(f'/convencoes/{cid}')[2] and 'data-voltar' not in n.pedir('/')[2]


def test_planilha_sugere_a_cct_pelas_cidades(servidor):
    app, base = servidor
    n = logado(base)
    cadastrar(n, '31/12/2099')                         # base: somente Água Preta
    cct = primeira_cct(app)
    n.pedir('/contratos/novo')
    limite = uuid.uuid4().hex
    partes = [f'--{limite}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
              for k, v in (('csrf', n.csrf), ('nome', 'Obra'))]
    partes.append(f'--{limite}\r\nContent-Disposition: form-data; name="planilha"; filename="q.xlsx"'
                  '\r\n\r\n'.encode() + planilha_de_teste() + f'\r\n--{limite}--\r\n'.encode())
    r = n.abrir(urllib.request.Request(base + '/contratos/novo', b''.join(partes),
                                       {'Content-Type': f'multipart/form-data; boundary={limite}'}))
    previa, html = urllib.parse.urlparse(r.url).path, r.read().decode()
    assert previa.startswith('/postos/')               # sem marcar CCT no primeiro passo
    assert f'value="{cct}" id="cct{cct}" checked' in html and 'Sugerida' in html
    assert 'Nenhuma CCT cadastrada alcança' in html
    n.pedir(previa)
    linhas = [('acao', 'salvar'), ('escolhe_cct', '1'), ('municipio', 'Água Preta'), ('uf', 'PE'),
              ('municipio', 'Santa Cruz'), ('uf', 'PE')]
    assert 'Marque pelo menos uma CCT' in n.pedir(previa, linhas)[2]
    n.pedir(previa)
    assert n.pedir(previa, linhas + [('cct', str(cct))])[1].endswith('/postos')
    with app.state.banco_de_teste.conectar() as c:
        assert [x['convencao_id'] for x in c.todos('SELECT convencao_id FROM contrato_convencao')] == [cct]


def test_duas_ccts_na_mesma_cidade_ficam_para_o_usuario(servidor):
    app, base = servidor
    n = logado(base)
    sid = cadastrar(n, '31/12/2099')
    _, revisao, _ = enviar_cct(n, sid, 'Vigilância')
    n.pedir(revisao, [('acao', 'salvar'), ('identificacao', 'Vigilância'), ('nome_completo', 'SINDICATO Y'),
                      ('registro_mte', ''), ('vigencia_inicio', '01/01/2026'), ('vigencia_fim', '31/12/2099'),
                      ('data_base', '01/01'), ('municipios', 'Água Preta/PE')])
    with app.state.banco_de_teste.conectar() as c:
        r = aplicacao._ccts_pelas_cidades(c, [{'municipio': 'ÁGUA PRETA', 'uf': 'PE'}], set())
    assert len(r['opcoes']) == 2 and not any(o['marcada'] for o in r['opcoes'])
    assert r['a_escolher'] == ['ÁGUA PRETA/PE']


def test_vincula_cct_cadastrada_depois_do_contrato(servidor):
    app, base = servidor
    n = logado(base)
    sid = cadastrar(n, '31/12/2099')                   # base: somente Água Preta
    primeira = primeira_cct(app)
    n.pedir('/contratos/novo')
    contrato_novo(n, [('nome', 'Obra'), ('cct', str(primeira))])
    with app.state.banco_de_teste.conectar() as c:
        kid = c.um('SELECT id FROM contratos')['id']
        aplicacao._gravar_postos(c, kid, [{'municipio': m, 'uf': 'PE', 'prefixo': '', 'dependencia': '',
                                           'tipo': '', 'servico': ''} for m in ('Água Preta', 'Xexéu')])
    tela = f'/contratos/{kid}/postos'
    assert 'Nenhuma CCT cadastrada alcança' in n.pedir(tela)[2]
    _, revisao, _ = enviar_cct(n, sid, 'Interior')     # cadastrada depois do contrato
    n.pedir(revisao, [('acao', 'salvar'), ('identificacao', 'Interior'), ('nome_completo', 'SINDICATO X'),
                      ('registro_mte', ''), ('vigencia_inicio', '01/01/2026'), ('vigencia_fim', '31/12/2099'),
                      ('data_base', '01/01'), ('municipios', 'Xexéu/PE')])
    with app.state.banco_de_teste.conectar() as c:
        nova = c.um('SELECT MAX(id) AS id FROM convencoes')['id']
    html = n.pedir(tela)[2]
    assert 'Atualizar vínculo' in html and f'name="cct" value="{nova}" checked' in html
    assert 'postos#atualizar' in n.pedir(f'/contratos/{kid}/ficha')[2]
    assert 'CCT vinculada ao contrato' in n.pedir(f'/contratos/{kid}/vincular-ccts', [('cct', str(nova))])[2]
    with app.state.banco_de_teste.conectar() as c:
        assert {x['convencao_id'] for x in c.todos('SELECT convencao_id FROM contrato_convencao')} == {primeira, nova}
    assert 'id="atualizar"' not in n.pedir(tela)[2]


def test_cadastra_e_exclui_posto_no_contrato(servidor):
    app, base = servidor
    n = logado(base)
    cadastrar(n, '31/12/2099')
    cct = primeira_cct(app)
    n.pedir('/contratos/novo')
    contrato_novo(n, [('nome', 'Obra'), ('cct', str(cct))])
    with app.state.banco_de_teste.conectar() as c:
        kid = c.um('SELECT id FROM contratos')['id']
    novo = f'/contratos/{kid}/postos/novo'
    n.pedir(novo)
    assert 'Informe a cidade' in n.pedir(novo, [('municipio', ''), ('uf', 'PE')])[2]
    campos = [('municipio', 'agua preta'), ('uf', 'pe'), ('dependencia', 'Agência 1'), ('prefixo', '10'),
              ('tipo', 'Agência'), ('servico', 'Limpeza')]
    assert n.pedir(novo, campos)[1].endswith(f'/contratos/{kid}/postos')
    n.pedir(novo)
    assert 'já está cadastrado' in n.pedir(novo, campos)[2]
    with app.state.banco_de_teste.conectar() as c:
        postos = c.todos('SELECT * FROM contrato_posto')
    assert len(postos) == 1 and postos[0]['dependencia'] == 'AGÊNCIA 1'
    tela = n.pedir(f'/contratos/{kid}/postos')[2]
    assert f'name="posto" value="{postos[0]["id"]}"' in tela and 'Excluir marcados' in tela
    exclusao = f'/contratos/{kid}/postos/excluir'
    n.pedir(f'/contratos/{kid}/postos')
    assert 'Não é possível desfazer' in n.pedir(exclusao, [('posto', str(postos[0]['id']))])[2]
    with app.state.banco_de_teste.conectar() as c:
        assert c.um('SELECT COUNT(*) AS n FROM contrato_posto')['n'] == 1      # só a confirmação apaga
    n.pedir(f'/contratos/{kid}/postos')
    n.pedir(exclusao, [('posto', str(postos[0]['id'])), ('confirmar', '1')])
    with app.state.banco_de_teste.conectar() as c:
        assert c.um('SELECT COUNT(*) AS n FROM contrato_posto')['n'] == 0


def test_item_que_sumiu_na_atualizacao_aguarda_validacao(servidor, monkeypatch):
    app, base = servidor
    n = logado(base)
    sid = novo_sindicato(n)
    _, revisao, _ = enviar_cct(n, sid, 'Asseio')
    campos = [('acao', 'salvar'), ('identificacao', 'Asseio'), ('nome_completo', 'SINDICATO DE EXEMPLO'),
              ('registro_mte', 'XX000001/2025'), ('vigencia_inicio', '01/01/2025'),
              ('vigencia_fim', '31/12/2099'), ('data_base', '01/01'), ('municipios', 'Recife/PE'),
              ('b_beneficio', 'PAF'), ('b_valor', '50,00'), ('b_pago_pela_empresa', ''), ('b_parcela_empregado', ''),
              ('b_carga_horaria', ''), ('b_observacao', ''), ('b_clausula', '1'),
              ('b_beneficio', 'Seguro de vida'), ('b_valor', '9,00'), ('b_pago_pela_empresa', ''),
              ('b_parcela_empregado', ''), ('b_carga_horaria', ''), ('b_observacao', ''), ('b_clausula', ''),
              ('c_tipo', 'Contribuição assistencial'), ('c_devido_por', 'empregado'), ('c_valor', ''),
              ('c_percentual', '2'), ('c_mes_desconto', ''), ('c_vencimento', ''), ('c_clausula', '')]
    antiga = n.pedir(revisao, campos)[1].rsplit('/', 1)[1]
    n.pedir(f'/convencoes/{antiga}/atualizar')
    _, revisao, tela = n.pedir(f'/convencoes/{antiga}/atualizar', {}, TEXTO_PDF)
    assert 'Decidir depois' in tela and 'validar_beneficios:' in tela
    n.pedir(revisao)
    nova_campos = [('acao', 'salvar'), ('identificacao', 'Asseio'), ('nome_completo', 'SINDICATO DE EXEMPLO'),
                   ('registro_mte', 'XX000001/2026'), ('vigencia_inicio', '01/01/2026'),
                   ('vigencia_fim', '31/12/2099'), ('data_base', '01/01'), ('municipios', 'Recife/PE'),
                   ('b_beneficio', 'PAF'), ('b_valor', '55,00'), ('b_pago_pela_empresa', ''),
                   ('b_parcela_empregado', ''), ('b_carga_horaria', ''), ('b_observacao', ''), ('b_clausula', '1')]
    nova = n.pedir(revisao, nova_campos)[1].rsplit('/', 1)[1]
    with app.state.banco_de_teste.conectar() as c:
        dados_ = json.loads(c.um('SELECT dados FROM convencoes WHERE id = ?', (int(nova),))['dados'])
    assert [b['beneficio'] for b in dados_['beneficios']] == ['PAF', 'Seguro de vida']
    assert dados_['beneficios'][1]['aguardando_exclusao'] and dados_['contribuicoes'][0]['aguardando_exclusao']
    tela = n.pedir(f'/convencoes/{nova}')[2]
    assert 'Aguardando exclusão' in tela and 'validar-exclusao' in tela and 'Seguro de vida' in tela
    # editar a CCT não perde nem mostra no formulário o que aguarda validação
    n.pedir(f'/convencoes/{nova}/editar')
    n.pedir(f'/convencoes/{nova}/editar', nova_campos[1:])
    with app.state.banco_de_teste.conectar() as c:
        dados_ = json.loads(c.um('SELECT dados FROM convencoes WHERE id = ?', (int(nova),))['dados'])
    assert len(dados_['beneficios']) == 2 and len(dados_['contribuicoes']) == 1
    validar = f'/convencoes/{nova}/validar-exclusao'
    n.pedir(f'/convencoes/{nova}')
    assert 'Nada foi alterado' in n.pedir(validar, [('acao', 'excluir')])[2]
    n.pedir(f'/convencoes/{nova}')
    assert 'Não é possível desfazer' in n.pedir(validar, [('acao', 'excluir'), ('item', 'beneficios:1')])[2]
    n.pedir(f'/convencoes/{nova}')
    n.pedir(validar, [('acao', 'excluir'), ('item', 'beneficios:1'), ('confirmar', '1')])
    n.pedir(f'/convencoes/{nova}')
    n.pedir(validar, [('acao', 'manter'), ('item', 'contribuicoes:0')])
    with app.state.banco_de_teste.conectar() as c:
        dados_ = json.loads(c.um('SELECT dados FROM convencoes WHERE id = ?', (int(nova),))['dados'])
    assert [b['beneficio'] for b in dados_['beneficios']] == ['PAF']
    assert dados_['contribuicoes'][0].get('aguardando_exclusao') is None
    assert 'Aguardando exclusão' not in n.pedir(f'/convencoes/{nova}')[2]

    # na atualização seguinte, a validação é feita na própria revisão
    n.pedir(f'/convencoes/{antiga}/excluir')                 # a primeira cruzaria com a terceira (até 2099)
    n.pedir(f'/convencoes/{antiga}/excluir', {'confirmacao': 'EXCLUIR'})
    monkeypatch.setattr(aplicacao, 'ler_cct', lambda *a: {**leitura_falsa(*a), 'registro_mte': 'XX000001/2027'})
    n.pedir(f'/convencoes/{nova}/atualizar')
    _, revisao, tela = n.pedir(f'/convencoes/{nova}/atualizar', {}, TEXTO_PDF)
    radios = dict(re.findall(r'name="(validar_(beneficios|contribuicoes):[0-9a-f]+)"', tela))
    assert sorted(radios.values()) == ['contribuicoes']        # a contribuição mantida não veio no PDF
    terceira = [(k, {'registro_mte': 'XX000001/2027', 'vigencia_inicio': '01/01/2027'}.get(k, v))
                for k, v in nova_campos]
    n.pedir(revisao)
    r = n.pedir(revisao, terceira + [(next(iter(radios)), 'excluir')])
    final = r[1].rsplit('/', 1)[1]
    with app.state.banco_de_teste.conectar() as c:
        dados_ = json.loads(c.um('SELECT dados FROM convencoes WHERE id = ?', (int(final),))['dados'])
        historico = c.um("SELECT alvo FROM historico WHERE acao = 'Atualizou CCT' ORDER BY id DESC")['alvo']
    assert dados_['contribuicoes'] == [] and 'Aguardando exclusão' not in n.pedir(f'/convencoes/{final}')[2]
    assert '1 excluído(s)' in historico

def test_logotipo_aparece_no_menu_e_sem_versao_2(servidor):
    app, base = servidor
    n = logado(base)
    pagina = n.pedir('/')[2]
    assert 'Versão 2' not in pagina and 'logo-empresa' not in pagina
    with app.state.banco_de_teste.conectar() as c:
        aplicacao.config.gravar(c, 'logo', __import__("base64").b64encode(b'\x89PNG\r\n\x1a\n123').decode())
        aplicacao.config.gravar(c, 'logo_tipo', 'image/png')
    assert 'src="/logo?v=' in n.pedir('/')[2]


def test_edicao_simultanea_avisa_e_nao_sobrescreve(servidor):
    app, base = servidor
    n = logado(base)
    sid = cadastrar(n, '31/12/2099')
    cid = primeira_cct(app)
    outro = logado(base)
    versao = lambda html: re.search(r'name="versao" value="([0-9a-f]+)"', html)[1]
    campos = [('acao', 'salvar'), ('identificacao', 'Asseio'), ('nome_completo', 'SINDICATO X'),
              ('registro_mte', 'XX000001/2026'), ('vigencia_inicio', '01/01/2020'), ('vigencia_fim', '31/12/2099'),
              ('data_base', '01/01'), ('municipios', 'Água Preta/PE'),
              ('f_funcao', 'Zelador'), ('f_cbo', ''), ('f_salario', '2.000,00'), ('f_clausula', '1')]
    # as duas pessoas abrem a mesma CCT; a primeira salva, a segunda recebe o aviso
    v1 = versao(n.pedir(f'/convencoes/{cid}/editar')[2])
    v2 = versao(outro.pedir(f'/convencoes/{cid}/editar')[2])
    assert v1 == v2
    assert n.pedir(f'/convencoes/{cid}/editar', campos + [('versao', v1)])[1] == f'/convencoes/{cid}'
    tela = outro.pedir(f'/convencoes/{cid}/editar', [(k, 'OUTRO' if k == 'nome_completo' else v)
                                                       for k, v in campos] + [('versao', v2)])[2]
    assert 'Outra pessoa salvou alterações nesta CCT' in tela
    with app.state.banco_de_teste.conectar() as c:
        assert c.um('SELECT nome_completo FROM convencoes WHERE id = ?', (cid,))['nome_completo'] == 'SINDICATO X'
    # reaberta, a tela traz a versão nova e salva normalmente
    v3 = versao(outro.pedir(f'/convencoes/{cid}/editar')[2])
    assert v3 != v2
    assert outro.pedir(f'/convencoes/{cid}/editar', campos + [('versao', v3)])[1] == f'/convencoes/{cid}'

    # sindicato
    s1 = versao(n.pedir(f'/sindicatos/{sid}/editar')[2])
    s2 = versao(outro.pedir(f'/sindicatos/{sid}/editar')[2])
    dados_s = {'codigo_dominio': '7', 'apelido': 'SÃO JOÃO', 'cnpj': CNPJ}
    assert n.pedir(f'/sindicatos/{sid}/editar', {**dados_s, 'apelido': 'NOVO', 'versao': s1})[1] == f'/sindicatos/{sid}'
    assert 'Outra pessoa salvou' in outro.pedir(f'/sindicatos/{sid}/editar', {**dados_s, 'versao': s2})[2]

    # contrato
    n.pedir('/contratos/novo')
    contrato_novo(n, [('nome', 'Banco'), ('cct', cid)])
    with app.state.banco_de_teste.conectar() as c:
        kid = c.um('SELECT id FROM contratos')['id']
    k1 = versao(n.pedir(f'/contratos/{kid}')[2])
    k2 = versao(outro.pedir(f'/contratos/{kid}')[2])
    assert n.pedir(f'/contratos/{kid}', [('nome', 'Banco 2'), ('cct', cid), ('versao', k1)])[1] == '/contratos'
    assert 'Outra pessoa salvou' in outro.pedir(f'/contratos/{kid}', [('nome', 'Banco 3'), ('cct', cid),
                                                                      ('versao', k2)])[2]
    with app.state.banco_de_teste.conectar() as c:
        assert c.um('SELECT nome FROM contratos')['nome'] == 'BANCO 2'


def test_contratos_passam_sozinhos_quando_a_nova_comeca(servidor):
    app, base = servidor
    n = logado(base)
    sid = novo_sindicato(n)
    _, revisao, _ = enviar_cct(n, sid, 'Asseio')
    fim = (aplicacao.date.today() + aplicacao.timedelta(days=20)).strftime('%d/%m/%Y')
    inicio_nova = (aplicacao.date.today() + aplicacao.timedelta(days=21)).strftime('%d/%m/%Y')
    linha = [('acao', 'salvar'), ('identificacao', 'Asseio'), ('nome_completo', 'SINDICATO DE EXEMPLO'),
             ('registro_mte', ''), ('vigencia_inicio', '01/01/2025'), ('vigencia_fim', fim),
             ('data_base', '01/01'), ('municipios', 'Recife/PE'), ('f_funcao', 'Zelador'), ('f_cbo', ''),
             ('f_salario', '2.000,00'), ('f_clausula', '')]
    antiga = n.pedir(revisao, linha)[1].rsplit('/', 1)[1]
    n.pedir('/contratos/novo')
    contrato_novo(n, [('nome', 'Contrato A'), ('cct', antiga)])
    assert 'CCTs a vencer em 60 dias' in n.pedir('/')[2] and '<b>1</b><span>CCTs a vencer' in n.pedir('/')[2]
    caminho = f'/convencoes/{antiga}/atualizar/manual'
    tela = n.pedir(caminho)[2]
    assert 'value="ao_iniciar" checked' in tela
    dados_novos = [(k, {'vigencia_inicio': inicio_nova, 'vigencia_fim': '31/12/2099'}.get(k, v)) for k, v in linha[1:]]
    nova = n.pedir(caminho, dados_novos + [('mover_contratos', 'ao_iniciar')])[1].rsplit('/', 1)[1]
    with app.state.banco_de_teste.conectar() as c:
        usada = lambda: c.um('SELECT convencao_id FROM contrato_convencao')['convencao_id']
        assert usada() == int(antiga)                         # a nova ainda não começou
    assert '<b>0</b><span>CCTs a vencer' in n.pedir('/')[2]    # já atualizada: sai do alerta
    with app.state.banco_de_teste.conectar() as c:            # o tempo passa: a nova começa
        c.executar("UPDATE convencoes SET ordem = '2000-01-01' WHERE id = ?", (int(nova),))
    aplicacao._AGENDADOS_CONFERIDOS.clear()                   # conferido a cada 30 min: a próxima conferência chegou
    n.pedir('/contratos')
    with app.state.banco_de_teste.conectar() as c:
        assert c.um('SELECT convencao_id FROM contrato_convencao')['convencao_id'] == int(nova)
        h = c.um('SELECT usuario, alvo FROM historico WHERE acao LIKE ?', ('%início da vigência',))
        assert h['usuario'] == 'sistema' and h['alvo'] == 'CONTRATO A'
        dados_ = json.loads(c.um('SELECT dados FROM convencoes WHERE id = ?', (int(nova),))['dados'])
    assert dados_['atualizacao']['mover_ao_iniciar'] is False and dados_['atualizacao']['contratos'] == ['CONTRATO A']


def test_relatorio_de_contribuicao_em_percentual_mostra_teto(servidor):
    app, base = servidor
    n = logado(base)
    sid = novo_sindicato(n)
    _, revisao, _ = enviar_cct(n, sid, 'Asseio')
    n.pedir(revisao, [('acao', 'salvar'), ('identificacao', 'Asseio'), ('nome_completo', 'SINDICATO X'),
                      ('registro_mte', ''), ('vigencia_inicio', '01/01/2026'), ('vigencia_fim', '31/12/2099'),
                      ('data_base', '01/01'), ('municipios', 'Recife/PE'),
                      ('c_tipo', 'ASSISTENCIAL'), ('c_devido_por', 'empregado'), ('c_valor', '50,96'),
                      ('c_percentual', '1'), ('c_mes_desconto', ''), ('c_vencimento', ''), ('c_clausula', ''),
                      ('c_tipo', 'FIXA'), ('c_devido_por', 'empresa'), ('c_valor', '31,00'),
                      ('c_percentual', ''), ('c_mes_desconto', ''), ('c_vencimento', ''), ('c_clausula', '')])
    tela = n.pedir('/relatorios?tipo=contribuicoes')[2]
    assert '<th>Teto (R$)</th>' in tela
    linha = re.search(r'Assistencial</td>(.*?)</tr>', tela, re.S)[1]
    celulas = re.findall(r'<td[^>]*>(.*?)</td>', linha, re.S)
    assert celulas[1].strip() == '' and celulas[2].strip().startswith('1') and celulas[3].strip() == '50,96'


def test_teto_do_desconto_cadastrado_a_parte(servidor):
    from gsv2 import comparar
    app, base = servidor
    n = logado(base)
    sid = novo_sindicato(n)
    _, revisao, html = enviar_cct(n, sid, 'Asseio')
    assert '<th>Teto (R$)</th>' in html and 'name="c_teto"' in html
    n.pedir(revisao, [('acao', 'salvar'), ('identificacao', 'Asseio'), ('nome_completo', 'SINDICATO X'),
                      ('registro_mte', ''), ('vigencia_inicio', '01/01/2026'), ('vigencia_fim', '31/12/2099'),
                      ('data_base', '01/01'), ('municipios', 'Recife/PE'),
                      ('c_tipo', 'NEGOCIAL'), ('c_devido_por', 'empregado'), ('c_valor', ''),
                      ('c_percentual', '40'), ('c_teto', 'R$ 120,00'), ('c_mes_desconto', ''), ('c_vencimento', ''),
                      ('c_clausula', ''),
                      ('c_tipo', 'FIXA'), ('c_devido_por', 'empresa'), ('c_valor', '31,00'),
                      ('c_percentual', ''), ('c_teto', ''), ('c_mes_desconto', ''), ('c_vencimento', ''),
                      ('c_clausula', '')])
    with app.state.banco_de_teste.conectar() as c:
        gravadas = json.loads(c.um('SELECT dados FROM convencoes')['dados'])['contribuicoes']
    assert gravadas[0]['teto'] == '120,00' and gravadas[0]['valor'] == '' and gravadas[1]['teto'] == ''
    tela = n.pedir('/relatorios?tipo=contribuicoes')[2]
    celulas = re.findall(r'<td[^>]*>(.*?)</td>', re.search(r'Negocial</td>(.*?)</tr>', tela, re.S)[1], re.S)
    assert celulas[1].strip() == '' and celulas[2].strip().startswith('40') and celulas[3].strip() == '120,00'
    cct = primeira_cct(app)
    assert 'teto R$ 120,00' in n.pedir(f'/convencoes/{cct}')[2]
    assert 'value="120,00"' in n.pedir(f'/convencoes/{cct}/editar')[2]
    # Gravação antiga (sem o campo) e a mesma contribuição no formato novo não contam como alteração.
    antiga = {'tipo': 'X', 'devido_por': 'empregado', 'valor': '50,96', 'percentual': '1'}
    nova = {**antiga, 'valor': '', 'teto': '50,96'}
    assert not comparar.comparar({'contribuicoes': [antiga]}, {'contribuicoes': [nova]})['contribuicoes']['alterados']


def test_padrao_de_escrita():
    assert dados.frase('CONTRIBUIÇÃO NEGOCIAL') == 'Contribuição negocial'
    assert dados.frase('PLANO DE ASSISTÊNCIA FAMILIAR (PAF)') == 'Plano de assistência familiar (PAF)'
    assert dados.frase('vale-alimentação') == 'Vale-alimentação' and dados.frase('FGTS sobre 13º') == 'FGTS sobre 13º'
    assert dados.dinheiro('25') == '25,00' and dados.dinheiro('R$ 1612,4') == '1.612,40'   # o R$ vem na exibição
    assert dados.com_reais('1,00 (opcional)') == 'R$ 1,00 (opcional)' and dados.com_reais('30,00 / 40,00') == 'R$ 30,00 / R$ 40,00'
    assert dados.com_reais('conforme tabela') == 'conforme tabela'
    assert dados.dinheiro('30 / 40,5') == '30,00 / 40,50' and dados.dinheiro('25 por dia') == '25,00 por dia'
    assert dados.dinheiro('conforme tabela') == 'conforme tabela'
    assert dados.percentual('1,5 %') == '1,5' and dados.com_pct('1 / 2') == '1% / 2%'


def test_padrao_ao_gravar_e_nos_cadastros_antigos(servidor):
    app, base = servidor
    n = logado(base)
    sid = novo_sindicato(n, apelido='sindicato de exemplo')
    _, revisao, _ = enviar_cct(n, sid, 'asseio capital')
    n.pedir(revisao, [('acao', 'salvar'), ('identificacao', 'asseio capital'), ('nome_completo', 'sindicato x'),
                      ('registro_mte', ''), ('vigencia_inicio', '01/01/2026'), ('vigencia_fim', '31/12/2099'),
                      ('data_base', '01/01'), ('municipios', 'Recife/PE'),
                      ('f_funcao', 'AUXILIAR DE LIMPEZA'), ('f_cbo', ''), ('f_salario', '1612,4'), ('f_clausula', ''),
                      ('b_beneficio', 'CESTA BÁSICA'), ('b_valor', '180'), ('b_percentual', ''),
                      ('b_pago_pela_empresa', ''), ('b_parcela_empregado', ''), ('b_carga_horaria', ''),
                      ('b_observacao', ''), ('b_clausula', ''),
                      ('c_tipo', 'CONTRIBUIÇÃO NEGOCIAL'), ('c_devido_por', 'empregado'), ('c_valor', ''),
                      ('c_percentual', '2 %'), ('c_teto', '50'), ('c_mes_desconto', ''), ('c_vencimento', ''),
                      ('c_clausula', '')])
    cct = primeira_cct(app)
    with app.state.banco_de_teste.conectar() as c:
        gravado = json.loads(c.um('SELECT dados FROM convencoes')['dados'])
        assert c.um('SELECT apelido FROM sindicatos')['apelido'] == 'SINDICATO DE EXEMPLO'
    assert gravado['identificacao'] == 'ASSEIO CAPITAL' and gravado['nome_completo'] == 'SINDICATO X'
    assert gravado['funcoes'][0] == {**gravado['funcoes'][0], 'funcao': 'Auxiliar de limpeza', 'salario': '1.612,40'}
    assert gravado['beneficios'][0]['beneficio'] == 'Cesta básica' and gravado['beneficios'][0]['valor'] == '180,00'
    c0 = gravado['contribuicoes'][0]
    assert (c0['tipo'], c0['percentual'], c0['teto']) == ('Contribuição negocial', '2', '50,00')
    tela = n.pedir(f'/convencoes/{cct}')[2]
    assert '2%' in tela and 'teto R$ 50,00' in tela
    assert 'value="2%"' in n.pedir(f'/convencoes/{cct}/editar')[2]
    assert '<td>2%</td>' in n.pedir('/relatorios?tipo=contribuicoes')[2]
    n.pedir('/contratos/novo')
    contrato_novo(n, [('nome', 'prefeitura de olinda'), ('cliente', 'município'), ('cct', str(cct))])
    with app.state.banco_de_teste.conectar() as c:
        assert c.um('SELECT nome, cliente FROM contratos') == {'nome': 'PREFEITURA DE OLINDA', 'cliente': 'MUNICÍPIO'}

    # Cadastros gravados antes do padrão: a tela já mostra no padrão e o administrador ajusta o banco.
    with app.state.banco_de_teste.conectar() as c:
        antigo = {**gravado, 'beneficios': [{**gravado['beneficios'][0], 'beneficio': 'VALE TRANSPORTE', 'valor': '7'}]}
        c.executar('UPDATE convencoes SET dados = ?', (json.dumps(antigo, ensure_ascii=False),))
        c.executar("UPDATE sindicatos SET apelido = 'antigo'")
        c.executar("UPDATE contratos SET nome = 'contrato antigo'")
    assert 'Vale transporte' in n.pedir(f'/convencoes/{cct}')[2]
    n.pedir('/configuracoes')
    assert 'Nada foi alterado' in n.pedir('/configuracoes/padronizar', {})[2]
    n.pedir('/configuracoes')
    assert 'Padronização concluída: 3 registro(s)' in n.pedir('/configuracoes/padronizar', {'confirmar': 'sim'})[2]
    with app.state.banco_de_teste.conectar() as c:
        assert c.um('SELECT apelido FROM sindicatos')['apelido'] == 'ANTIGO'
        assert c.um('SELECT nome FROM contratos')['nome'] == 'CONTRATO ANTIGO'
        b = json.loads(c.um('SELECT dados FROM convencoes')['dados'])['beneficios'][0]
    assert (b['beneficio'], b['valor']) == ('Vale transporte', '7,00')
    n.pedir('/configuracoes')
    assert 'concluída: 0 registro(s)' in n.pedir('/configuracoes/padronizar', {'confirmar': 'sim'})[2]
    leitor = Navegador(base)
    n.pedir('/usuarios')
    n.pedir('/usuarios', {'nome': 'leitor', 'permissao': 'leitura', 'senha': SENHA, 'repetida': SENHA})
    entrar_em(leitor, 'leitor')
    leitor.pedir('/')
    assert leitor.pedir('/configuracoes/padronizar', {'confirmar': 'sim'})[0] == 403


def test_consulta_mantem_sindicato_uf_e_municipio_ao_trocar_de_aba(servidor):
    _, base = servidor
    n = logado(base)
    tela = n.pedir('/consultas?tipo=beneficios&sindicato=EXEMPLO&uf=PE&municipio=Recife&item=PAF&vinculo=ativos')[2]
    assert ('href="?tipo=contribuicoes&amp;sindicato=EXEMPLO&amp;uf=PE&amp;municipio=Recife&amp;vinculo=ativos"'
            in tela)
    assert tela.index('name="sindicato"') < tela.index('class="abas"') < tela.index('name="item"')


def test_beneficio_por_dia_ou_mes_e_data_limite(servidor):
    app, base = servidor
    n = logado(base)
    sid = novo_sindicato(n)
    _, revisao, html = enviar_cct(n, sid, 'Asseio')
    assert '<th>Valor</th><th>Pago</th><th>Observação</th><th>Mais</th>' in html and 'name="b_periodicidade"' in html
    n.pedir(revisao, [('acao', 'salvar'), ('identificacao', 'Asseio'), ('nome_completo', 'SINDICATO X'),
                      ('registro_mte', ''), ('vigencia_inicio', '01/01/2026'), ('vigencia_fim', '31/12/2099'),
                      ('data_base', '01/01'), ('municipios', 'Recife/PE'),
                      ('b_beneficio', 'Vale-alimentação'), ('b_valor', '25'), ('b_percentual', ''),
                      ('b_periodicidade', 'dia'), ('b_data_limite', 'até o 5º dia útil'),
                      ('b_pago_pela_empresa', ''), ('b_parcela_empregado', ''), ('b_carga_horaria', ''),
                      ('b_observacao', ''), ('b_clausula', ''),
                      ('b_beneficio', 'Cesta básica'), ('b_valor', '180'), ('b_percentual', ''),
                      ('b_periodicidade', 'qualquer'), ('b_data_limite', ''),
                      ('b_pago_pela_empresa', ''), ('b_parcela_empregado', ''), ('b_carga_horaria', ''),
                      ('b_observacao', ''), ('b_clausula', '')])
    with app.state.banco_de_teste.conectar() as c:
        b = json.loads(c.um('SELECT dados FROM convencoes')['dados'])['beneficios']
    assert (b[0]['periodicidade'], b[0]['data_limite']) == ('dia', 'Até o 5º dia útil') and b[1]['periodicidade'] == ''
    cct = primeira_cct(app)
    tela = n.pedir(f'/convencoes/{cct}')[2]
    assert 'R$ 25,00 por dia' in tela and 'Pagamento até: <b>Até o 5º dia útil</b>' in tela
    assert '<option value="dia" selected>' in n.pedir(f'/convencoes/{cct}/editar')[2]
    rel = n.pedir('/relatorios?tipo=beneficios')[2]
    assert '<th>Valor por</th>' in rel and '<td>Dia</td>' in rel
    assert dados.periodicidade_lida('25,00 por dia trabalhado') == 'dia' and dados.periodicidade_lida('valor mensal') == 'mes'


def test_contribuicao_informa_desconto_de_filiados(servidor):
    app, base = servidor
    n = logado(base)
    sid = novo_sindicato(n)
    _, revisao, html = enviar_cct(n, sid, 'Asseio')
    assert 'name="c_filiados"' in html
    n.pedir(revisao, [('acao', 'salvar'), ('identificacao', 'Asseio'), ('nome_completo', 'SINDICATO X'),
                      ('registro_mte', ''), ('vigencia_inicio', '01/01/2026'), ('vigencia_fim', '31/12/2099'),
                      ('data_base', '01/01'), ('municipios', 'Recife/PE'),
                      ('c_tipo', 'Negocial'), ('c_devido_por', 'empregado'), ('c_filiados', 'sim'), ('c_valor', '30'),
                      ('c_percentual', ''), ('c_teto', ''), ('c_mes_desconto', ''), ('c_vencimento', ''), ('c_clausula', ''),
                      ('c_tipo', 'Assistencial'), ('c_devido_por', 'empregado'), ('c_filiados', 'talvez'),
                      ('c_valor', '10'), ('c_percentual', ''), ('c_teto', ''), ('c_mes_desconto', ''), ('c_vencimento', ''),
                      ('c_clausula', '')])
    with app.state.banco_de_teste.conectar() as c:
        gravadas = json.loads(c.um('SELECT dados FROM convencoes')['dados'])['contribuicoes']
    assert [x['filiados'] for x in gravadas] == ['sim', '']
    cct = primeira_cct(app)
    tela = n.pedir(f'/convencoes/{cct}')[2]
    assert '<th>Desconta de filiados</th>' in tela and '<td>Sim</td>' in tela and '<td>Não informado</td>' in tela
    assert '<option value="sim" selected>' in n.pedir(f'/convencoes/{cct}/editar')[2]
    rel = n.pedir('/relatorios?tipo=contribuicoes')[2]
    assert '<th>Desconta de filiados</th>' in rel
    assert '<th>Desconta de filiados</th>' in n.pedir('/consultas?tipo=contribuicoes')[2]



def test_valores_aparecem_com_rs_uma_vez_so(servidor):
    app, base = servidor
    n = logado(base)
    sid = novo_sindicato(n)
    _, revisao, _ = enviar_cct(n, sid, 'Asseio')
    n.pedir(revisao, [('acao', 'salvar'), ('identificacao', 'Asseio'), ('nome_completo', 'SINDICATO X'),
                      ('registro_mte', ''), ('vigencia_inicio', '01/01/2026'), ('vigencia_fim', '31/12/2099'),
                      ('data_base', '01/01'), ('municipios', 'Recife/PE'),
                      ('f_funcao', 'Porteiro'), ('f_cbo', ''), ('f_salario', ''), ('f_clausula', ''),
                      ('b_beneficio', 'Cesta básica'), ('b_valor', 'R$ 180'), ('b_percentual', ''),
                      ('b_pago_pela_empresa', ''), ('b_parcela_empregado', '12'), ('b_carga_horaria', ''),
                      ('b_observacao', ''), ('b_clausula', ''),
                      ('c_tipo', 'Negocial'), ('c_devido_por', 'empregado'), ('c_valor', 'R$ 30'),
                      ('c_percentual', ''), ('c_teto', ''), ('c_mes_desconto', 'maio'), ('c_vencimento', ''),
                      ('c_clausula', '')])
    tela = n.pedir(f'/convencoes/{primeira_cct(app)}')[2]
    assert 'R$ R$' not in tela and 'R$ 180,00' in tela and 'R$ 30,00' in tela
    assert 'Desconto do empregado: <b>R$ 12,00</b>' in tela and 'Não informado</td>' in tela   # salário vazio
    assert 'R$ 12,00' in n.pedir('/relatorios?tipo=beneficios')[2]


def test_cabecalho_fixo_encosta_no_topo_do_quadro_que_rola():
    css = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'gsv2', 'static', 'estilo.css'), encoding='utf-8').read()
    assert '.cartao{--topo:22px;' in css and 'padding:var(--topo) 24px' in css
    assert '.cartao.rolagem:not(.cabe)>table>thead th{top:calc(-1 * var(--topo))}' in css


def test_relatorio_de_contribuicoes_filtra_quem_deve(servidor):
    app, base = servidor
    n = logado(base)
    sid = novo_sindicato(n)
    _, revisao, _ = enviar_cct(n, sid, 'Asseio')
    n.pedir(revisao, [('acao', 'salvar'), ('identificacao', 'Asseio'), ('nome_completo', 'SINDICATO X'),
                      ('registro_mte', ''), ('vigencia_inicio', '01/01/2026'), ('vigencia_fim', '31/12/2099'),
                      ('data_base', '01/01'), ('municipios', 'Recife/PE'),
                      ('c_tipo', 'NEGOCIAL'), ('c_devido_por', 'empregado'), ('c_valor', '50,00'),
                      ('c_percentual', ''), ('c_mes_desconto', ''), ('c_vencimento', ''), ('c_clausula', ''),
                      ('c_tipo', 'PATRONAL'), ('c_devido_por', 'empresa'), ('c_valor', '31,00'),
                      ('c_percentual', ''), ('c_mes_desconto', ''), ('c_vencimento', ''), ('c_clausula', '')])
    tela = n.pedir('/relatorios?tipo=contribuicoes')[2]
    assert 'name="quem"' in tela and 'Negocial' in tela and 'Patronal' in tela
    tela = n.pedir('/relatorios?tipo=contribuicoes&quem=empregado')[2]
    assert 'Negocial' in tela and 'Patronal' not in tela and 'Devidas pelo empregado.' in tela
    assert 'quem=empregado' in tela                      # a planilha baixada respeita o filtro
    planilha = n.pedir('/relatorios?tipo=contribuicoes&quem=empresa&formato=csv')[2]
    assert 'Patronal' in planilha and 'Negocial' not in planilha
    assert 'name="quem"' not in n.pedir('/relatorios?tipo=beneficios')[2]
    assert 'name="quem"' in n.pedir('/relatorios?tipo=contribuicoes_contrato')[2]


def test_procurar_no_mediador_abre_a_consulta_com_o_cnpj(servidor):
    app, base = servidor
    n = logado(base)
    sid = cadastrar(n, '31/01/2020')
    url = 'https://mediador.trabalho.gov.br/sistemas/mediador/ConsultarInstColetivo'
    tela = n.pedir(f'/sindicatos/{sid}')[2]
    assert f'href="{url}" target="_blank" rel="noopener noreferrer" data-copiar="{CNPJ}">Procurar no Mediador' in tela
    inicio = n.pedir('/')[2]                              # CCT vencida: o alerta leva ao Mediador
    assert f'data-copiar="{CNPJ}"' in inicio and 'Procurar no Mediador' in inicio


def test_reuso_de_conexao_no_postgres():
    """A conexão é reaproveitada e, se o servidor a derrubar, outra é aberta sem erro para a tela."""
    url = os.environ.get('TEST_DATABASE_URL')
    if not url:
        pytest.skip('Só com PostgreSQL (TEST_DATABASE_URL).')
    import psycopg
    from gsv2 import db
    db.fechar_paradas()
    banco = db.Banco(url)
    with banco.conectar() as c:
        primeira = c.um('SELECT pg_backend_pid() AS pid')['pid']
    with banco.conectar() as c:
        assert c.um('SELECT pg_backend_pid() AS pid')['pid'] == primeira
    with psycopg.connect(url, autocommit=True) as outra:
        outra.execute('SELECT pg_terminate_backend(%s)', (primeira,))
    with banco.conectar() as c:
        assert c.um('SELECT pg_backend_pid() AS pid')['pid'] != primeira
    with pytest.raises(RuntimeError):
        with banco.conectar() as c:
            c.executar('SELECT 1')
            raise RuntimeError('desfaz')
    with banco.conectar() as c:      # a conexão devolvida após o erro está limpa
        assert c.um('SELECT 1 AS um')['um'] == 1
    db.fechar_paradas()


def test_exportar_e_importar_sindicatos_entre_empresas(servidor):
    app, base = servidor
    n = logado(base)
    outro_cnpj = '33.444.555/0001-81'
    sid = novo_sindicato(n, '10', 'ASSEIO RECIFE')
    _, revisao, _ = enviar_cct(n, sid, 'Asseio')
    campos = [('acao', 'salvar'), ('identificacao', 'Asseio'), ('nome_completo', 'SINDICATO DE EXEMPLO'),
              ('registro_mte', 'XX000001/2025'), ('vigencia_inicio', '01/01/2025'), ('vigencia_fim', '31/12/2025'),
              ('data_base', '01/01'), ('municipios', 'Recife/PE\nOlinda/PE'),
              ('b_beneficio', 'PAF'), ('b_valor', '50,00'), ('b_pago_pela_empresa', 'sim'),
              ('b_parcela_empregado', ''), ('b_carga_horaria', ''), ('b_observacao', ''), ('b_clausula', '1'),
              ('c_tipo', 'NEGOCIAL'), ('c_devido_por', 'empregado'), ('c_valor', '30,00'), ('c_percentual', ''),
              ('c_mes_desconto', 'maio'), ('c_vencimento', ''), ('c_clausula', '1')]
    antiga = n.pedir(revisao, campos)[1].rsplit('/', 1)[1]
    n.pedir('/contratos/novo')
    contrato_novo(n, [('nome', 'Contrato Secreto'), ('cct', antiga)])
    n.pedir(f'/convencoes/{antiga}/atualizar')
    _, revisao, _ = n.pedir(f'/convencoes/{antiga}/atualizar', {}, TEXTO_PDF)
    n.pedir(revisao)
    atualizada = [(k, {'registro_mte': 'XX000001/2026', 'vigencia_inicio': '01/01/2026',
                       'vigencia_fim': '31/12/2026', 'b_valor': '55,00'}.get(k, v)) for k, v in campos]
    nova = n.pedir(revisao, atualizada + [('mover_contratos', 'sim')])[1].rsplit('/', 1)[1]
    assert nova != antiga
    sid2 = novo_sindicato(n, '20', 'VIGILANTES', outro_cnpj)
    _, revisao, _ = enviar_cct(n, sid2, 'Vigilância')
    n.pedir(revisao, [*campos[:1], ('identificacao', 'Vigilância'), *campos[2:]])

    # Exportar: escolhe os dois; sem marcar nenhum, avisa.
    tela = n.pedir('/sindicatos/transferir')[2]
    assert 'ASSEIO RECIFE' in tela and 'VIGILANTES' in tela and 'data-marca-todos="sindicato"' in tela
    assert n.pedir('/sindicatos/transferir', {'acao': 'exportar'})[0] == 400
    status, _, arquivo = n.pedir('/sindicatos/transferir', [('acao', 'exportar'), ('sindicato', sid),
                                                           ('sindicato', sid2)])
    pacote = json.loads(arquivo)
    assert status == 200 and pacote['formato'] == 'gestor-sindical-v2/sindicatos'
    assert [s['apelido'] for s in pacote['sindicatos']] == ['ASSEIO RECIFE', 'VIGILANTES']
    assert len(pacote['sindicatos'][0]['ccts']) == 2
    assert 'CONTRATO SECRETO' not in arquivo.upper() and 'nao-pode-ser-gravado' not in arquivo
    with app.state.banco_de_teste.conectar() as c:
        assert c.um("SELECT alvo FROM historico WHERE acao = 'Exportou sindicatos'")['alvo'] == \
            'ASSEIO RECIFE, VIGILANTES'

    # Segunda empresa já tem os VIGILANTES (mesmo CNPJ), sem CCT.
    g, _ = entrar_geral(base)
    cadastrar_empresa(g)
    seg = Navegador(base)
    assert entrar_em(seg, 'admin', SENHA, OUTRA)[1] == '/'
    vig_seg = novo_sindicato(seg, '20', 'VIGILANTES DA SEGUNDA', outro_cnpj)
    seg.pedir('/sindicatos/transferir')
    assert 'não é uma exportação' in seg.pedir('/sindicatos/transferir', {'acao': 'importar'}, b'{"x": 1}',
                                                campo='arquivo', arquivo='x.json')[2]
    _, conferir, tela = seg.pedir('/sindicatos/transferir', {'acao': 'importar'}, arquivo.encode(),
                                  campo='arquivo', arquivo='s.json')
    assert conferir.startswith('/sindicatos/transferir/') and 'Nada foi gravado' in tela
    assert 'Novo cadastro com 2 CCT(s)' in tela and 'VIGILANTES DA SEGUNDA' in tela
    assert n.pedir(conferir)[0] == 404                       # a revisão é só de quem enviou
    assert seg.pedir(f'/revisao/{conferir.rsplit("/", 1)[1]}')[0] == 404
    status, caminho, tela = seg.pedir(conferir, [('acao', 'importar'), ('sindicato', '0'), ('sindicato', '1')])
    assert caminho == '/' and 'Importação concluída: 1 sindicato(s) novo(s) e 3 CCT(s) incluída(s).' in tela

    central = app.state.central
    with central.banco_de(central.por_cnpj(OUTRA)).conectar() as c:
        s = c.um("SELECT * FROM sindicatos WHERE cnpj = ?", (CNPJ,))
        assert s['apelido'] == 'ASSEIO RECIFE' and s['codigo_dominio'] == '10'
        ccts = c.todos('SELECT * FROM convencoes WHERE sindicato_id = ? ORDER BY ordem', (s['id'],))
        assert [v['registro_mte'] for v in ccts] == ['XX000001/2025', 'XX000001/2026']
        passo = json.loads(ccts[1]['dados'])['atualizacao']
        assert passo['anterior_id'] == ccts[0]['id'] and passo['contratos'] == []
        assert c.um('SELECT COUNT(*) AS n FROM convencao_municipio WHERE convencao_id = ?', (ccts[0]['id'],))['n'] == 2
        assert c.um('SELECT COUNT(*) AS n FROM sindicatos')['n'] == 2            # VIGILANTES não duplicou
        assert c.um('SELECT COUNT(*) AS n FROM convencoes WHERE sindicato_id = ?', (int(vig_seg),))['n'] == 1
        assert c.um('SELECT COUNT(*) AS n FROM contratos')['n'] == 0
        assert c.um('SELECT COUNT(*) AS n FROM historico WHERE acao LIKE ?', ('Importou%',))['n'] == 2
    painel = seg.pedir(f"/convencoes/{ccts[1]['id']}")[2]
    assert 'Versões anteriores (1)' in painel and 'PAF' in painel
    assert seg.pedir(conferir)[0] == 404                     # já concluída

    # Mandar o mesmo arquivo de novo não duplica nada.
    seg.pedir('/sindicatos/transferir')
    _, conferir, tela = seg.pedir('/sindicatos/transferir', {'acao': 'importar'}, arquivo.encode(),
                                  campo='arquivo', arquivo='s.json')
    assert tela.count('Nada a importar') == 2 and 'name="sindicato" value="0"' not in tela
    assert seg.pedir(conferir, [('acao', 'importar'), ('sindicato', '0')])[0] == 200
    with central.banco_de(central.por_cnpj(OUTRA)).conectar() as c:
        assert c.um('SELECT COUNT(*) AS n FROM convencoes')['n'] == 3


def test_importacao_recusa_codigo_dominio_de_outro_sindicato_e_quem_so_le():
    from gsv2 import transferencia, usuarios
    assert not usuarios.pode_acessar({'admin': 0, 'permissao': 'leitura'}, 'transferir_sindicatos', 'GET')
    assert not usuarios.pode_acessar({'admin': 0, 'permissao': 'leitura'}, 'conferir_transferencia', 'GET')
    with pytest.raises(ValueError, match='CNPJ inválido'):
        transferencia.ler(json.dumps({'formato': transferencia.FORMATO, 'versao': 1, 'sindicatos': [
            {'codigo_dominio': '1', 'apelido': 'X', 'cnpj': '11.111.111/1111-11', 'ccts': []}]}).encode())
    with pytest.raises(ValueError, match='Início da vigência'):
        transferencia.ler(json.dumps({'formato': transferencia.FORMATO, 'versao': 1, 'sindicatos': [
            {'codigo_dominio': '1', 'apelido': 'X', 'cnpj': CNPJ, 'ccts': [
                {'dados': {'identificacao': 'A', 'nome_completo': 'N', 'vigencia_inicio': 'x'}}]}]}).encode())


def test_leitura_com_ia_na_importacao_junta_com_as_regras(servidor, monkeypatch):
    app, base = servidor
    n = logado(base)
    sid = novo_sindicato(n)
    monkeypatch.delenv('GEMINI_API_KEY', raising=False)
    _, revisao, html = enviar_cct(n, sid)
    assert 'value="ia"' not in html and 'Leitura com IA' not in html
    monkeypatch.setenv('GEMINI_API_KEY', 'chave-de-teste')
    resposta = {'beneficios': [{'nome': 'PAF', 'clausula': 1, 'valor': '55,77', 'pagamento': 'mensal',
                                'observacao': 'Reduz com faltas no mês', 'trecho': 'férias coletivas'},
                               {'nome': 'Vale em dobro no Dia do Trabalhador', 'clausula': 1, 'valor': '43,60',
                                'pagamento': 'data', 'meses': 'maio', 'trecho': 'férias coletivas'}],
                'contribuicoes': [], 'funcoes': []}
    pedidos = []
    monkeypatch.setattr(aplicacao.ia, '_enviar', lambda corpo: pedidos.append(corpo) or {
        'candidates': [{'content': {'parts': [{'text': json.dumps(resposta)}]}}]})
    monkeypatch.setattr(aplicacao.ia, 'selecionar', lambda clausulas: [dict(c) for c in clausulas])
    status, revisao, html = enviar_cct(n, sid)
    assert status == 200 and len(pedidos) == 1
    assert 'Leitura com IA' in html and 'Reduz com faltas no mês' in html and 'Vale em dobro' in html
    assert '<option value="data" selected>' in html and 'value="maio"' in html
    assert '55,77' in html and '51,08 (dependentes' in html           # desconto do empregado veio da leitura por regras
    assert 'value="ia"' not in html                            # leitura com IA já feita
    with app.state.banco_de_teste.conectar() as c:
        assert not c.um('SELECT id FROM convencoes')
        assert c.um('SELECT acao FROM historico WHERE acao = ?', ('Leu a CCT com IA',))
    # se a IA falha, fica a leitura por regras, com o motivo e o botão para tentar de novo
    def falha(corpo):
        raise aplicacao.ia.ErroIA('Limite gratuito atingido.')
    monkeypatch.setattr(aplicacao.ia, '_enviar', falha)
    _, outra, html = enviar_cct(n, sid)
    assert 'Limite gratuito atingido.' in html and 'Tentar de novo a leitura com IA' in html
    salvar = [('acao', 'salvar'), ('identificacao', 'Asseio'), ('nome_completo', 'NOME REVISADO'),
              ('registro_mte', 'XX000001/2026'), ('vigencia_inicio', '01/01/2026'), ('vigencia_fim', '31/12/2026'),
              ('data_base', '01/01'), ('municipios', 'ÁGUA PRETA/PE'),
              ('b_beneficio', 'Vale em dobro'), ('b_valor', '43,60'), ('b_pagamento', 'data'), ('b_meses_pagamento', 'maio'),
              ('b_beneficio', 'Cesta'), ('b_valor', '100'), ('b_pagamento', 'mensal'), ('b_meses_pagamento', 'maio')]
    assert n.pedir(outra, salvar)[1].startswith('/convencoes/')
    with app.state.banco_de_teste.conectar() as c:
        gravado = json.loads(c.um('SELECT dados FROM convencoes')['dados'])
    assert 'segunda_leitura' not in gravado
    assert [(b['pagamento'], b['meses_pagamento']) for b in gravado['beneficios']] == [('data', 'maio'), ('mensal', '')]
    tela = n.pedir(f'/convencoes/{primeira_cct(app)}')[2]
    assert tela.index('Pagos todo mês') < tela.index('Pagos em data específica') and 'Data específica (Maio)' in tela
    assert 'Vale em dobro' in n.pedir('/relatorios?tipo=beneficios&mes=5')[2]
    assert 'Vale em dobro' not in n.pedir('/relatorios?tipo=beneficios&mes=6')[2]


def test_valor_e_percentual_no_mesmo_campo_da_revisao(servidor):
    app, base = servidor
    n = logado(base)
    sid = novo_sindicato(n)
    _, revisao, _ = enviar_cct(n, sid, 'Asseio')
    campos = [('acao', 'salvar'), ('identificacao', 'Asseio'), ('nome_completo', 'SINDICATO X'), ('registro_mte', ''),
              ('vigencia_inicio', '01/01/2026'), ('vigencia_fim', '31/12/2099'), ('data_base', '01/01'),
              ('municipios', 'Recife/PE'),
              ('b_beneficio', 'Auxílio creche'), ('b_valor', '30% / 150'), ('b_pagamento', 'mensal'),
              ('b_meses_pagamento', ''), ('b_observacao', ''), ('b_periodicidade', ''), ('b_data_limite', ''),
              ('b_parcela_empregado', ''), ('b_carga_horaria', ''), ('b_clausula', ''), ('b_pago_pela_empresa', ''),
              ('b_beneficio', 'Vale'), ('b_valor', '21,80'), ('b_pagamento', 'mensal'),
              ('b_meses_pagamento', ''), ('b_observacao', 'Reduz com faltas'), ('b_periodicidade', 'dia'),
              ('b_data_limite', ''), ('b_parcela_empregado', ''), ('b_carga_horaria', ''), ('b_clausula', ''),
              ('b_pago_pela_empresa', '')]
    _, caminho, _ = n.pedir(revisao, campos)
    with app.state.banco_de_teste.conectar() as c:
        b = json.loads(c.um('SELECT dados FROM convencoes')['dados'])['beneficios']
    assert [(x['valor'], x['percentual'], x['periodicidade']) for x in b] == [('150,00', '30', ''), ('21,80', '', 'dia')]
    editar = n.pedir(caminho + '/editar')[2]
    assert 'value="30% / 150,00"' in editar and 'Reduz com faltas' in editar


def test_adicionais_por_funcao_na_revisao_e_na_cct(servidor):
    app, base = servidor
    n = logado(base)
    sid = novo_sindicato(n)
    _, revisao, tela = enviar_cct(n, sid, 'Asseio')
    assert 'id="sec-adicionais"' in tela and 'name="tem_adicionais"' in tela
    campos = [('acao', 'salvar'), ('identificacao', 'Asseio'), ('nome_completo', 'SINDICATO X'), ('registro_mte', ''),
              ('vigencia_inicio', '01/01/2026'), ('vigencia_fim', '31/12/2099'), ('data_base', '01/01'),
              ('municipios', 'Recife/PE'), ('tem_adicionais', '1'),
              ('a_adicional', 'Insalubridade'), ('a_valor', '40%'), ('a_base', 'salário mínimo'),
              ('a_quem_recebe', 'Limpeza de banheiros públicos'), ('a_observacao', ''), ('a_clausula', '10'),
              ('a_adicional', 'Ajuda de custo'), ('a_valor', '150'), ('a_base', ''),
              ('a_quem_recebe', 'Encarregados'), ('a_observacao', 'Não integra o salário'), ('a_clausula', '13')]
    _, caminho, _ = n.pedir(revisao, campos)
    with app.state.banco_de_teste.conectar() as c:
        a = json.loads(c.um('SELECT dados FROM convencoes')['dados'])['adicionais']
    assert [(x['adicional'], x['valor'], x['percentual'], x['base']) for x in a] == [
        ('Insalubridade', '', '40', 'salário mínimo'), ('Ajuda de custo', '150,00', '', '')]
    pagina_cct = n.pedir(caminho)[2]
    assert 'data-aba="Adicionais"' in pagina_cct and 'Limpeza de banheiros públicos' in pagina_cct
    assert 'sobre salário mínimo' in pagina_cct
    # editar sem mexer mantém; formulário sem a seção (antigo) não apaga
    editar = n.pedir(caminho + '/editar')[2]
    assert 'value="40%"' in editar and 'Encarregados' in editar


def test_consulta_de_beneficios_mostra_observacao_e_pagamento(servidor):
    app, base = servidor
    n = logado(base)
    sid = novo_sindicato(n)
    _, revisao, _ = enviar_cct(n, sid, 'Asseio')
    vazio = {'b_percentual': '', 'b_data_limite': '', 'b_parcela_empregado': '', 'b_carga_horaria': '',
             'b_clausula': '68', 'b_pago_pela_empresa': ''}
    campos = [('acao', 'salvar'), ('identificacao', 'Asseio'), ('nome_completo', 'SINDICATO X'), ('registro_mte', ''),
              ('vigencia_inicio', '01/01/2026'), ('vigencia_fim', '31/12/2099'), ('data_base', '01/01'),
              ('municipios', 'Recife/PE'),
              ('b_beneficio', 'Vale alimentação / refeição'), ('b_valor', '43,60'), ('b_periodicidade', 'dia'),
              ('b_pagamento', 'data'), ('b_meses_pagamento', 'maio'), ('b_forma_pagamento', 'cartao_alimentacao'),
              ('b_observacao', 'Mais um tíquete a quem trabalhar no Dia do Trabalhador'), *vazio.items()]
    n.pedir(revisao, campos)
    html = n.pedir('/consultas?tipo=beneficios')[2]
    assert 'Mais um tíquete a quem trabalhar no dia do trabalhador' in html
    assert 'Pago: <b>Data específica (maio)</b>' in html or 'Pago: <b>Data específica (Maio)</b>' in html
    assert 'Forma: <b>Cartão alimentação</b>' in html
    assert 'R$ 43,60 por dia' not in html and 'R$ 43,60' in html
    rel = n.pedir('/relatorios?tipo=beneficios')[2]
    assert '<th>Observação</th>' in rel and 'Mais um tíquete a quem trabalhar no dia do trabalhador' in rel
    assert '<th>Forma de pagamento</th>' in rel and 'Cartão alimentação' in rel


def test_baixa_a_planilha_modelo_de_postos(servidor):
    import io
    import openpyxl
    from gsv2 import postos as pst
    app, base = servidor
    n = logado(base)
    assert 'href="/contratos/modelo-planilha"' in n.pedir('/contratos/novo')[2]
    r = n.abrir(urllib.request.Request(base + '/contratos/modelo-planilha'))
    conteudo = r.read()
    assert r.status == 200 and 'modelo_planilha_postos.xlsx' in r.headers['content-disposition']
    assert 'spreadsheetml' in r.headers['content-type'] and conteudo[:2] == b'PK'
    livro = openpyxl.load_workbook(io.BytesIO(conteudo))
    assert livro.sheetnames == ['Postos', 'Instruções']
    assert [c.value for c in livro['Postos'][1]] == list(pst.MODELO_COLUNAS)
    with pytest.raises(ValueError, match='Não encontrei postos'):       # em branco: nada a importar
        pst.ler_planilha(conteudo)
    livro['Postos'].append(['Recife', 'PE', '1234', '01', 'Agência Centro', 'Agência', 'Limpeza'])
    saida = io.BytesIO()
    livro.save(saida)
    lido = pst.ler_planilha(saida.getvalue())
    assert [(p['municipio'], p['uf'], p['prefixo'], p['dependencia'], p['servico']) for p in lido['postos']] == [
        ('RECIFE', 'PE', '1234-01', 'Agência Centro', 'Limpeza')]
    assert lido['ignoradas'] == ['Instruções (sem as colunas esperadas)']


def test_abrangencia_do_estado_inteiro_lista_as_cidades_do_ibge(servidor, monkeypatch):
    from gsv2 import municipios as mun
    app, base = servidor
    n = logado(base)
    sid = novo_sindicato(n)

    def so_o_estado(conteudo, cnpj):
        return {**leitura_falsa(conteudo, cnpj), 'avisos': [],
                'base_territorial': {'municipios': [], 'estados': ['PE'], 'categoria': 'teste', 'clausula': 2}}
    monkeypatch.setattr(aplicacao, 'ler_cct', so_o_estado)
    _, revisao, tela = enviar_cct(n, sid, 'Estado')
    assert 'Importe a base em Municípios' in tela                  # sem a base do IBGE, só o aviso
    with app.state.banco_de_teste.conectar() as c:
        mun.importar(c, [('2600203', 'ÁGUA PRETA', 'PE'), ('2616001', 'XEXÉU', 'PE'), ('3550308', 'SÃO PAULO', 'SP')])
    tela = n.pedir(revisao)[2]
    assert 'ÁGUA PRETA/PE' in tela and 'XEXÉU/PE' in tela and 'SÃO PAULO/SP' not in tela
    assert '2 município(s)' in tela and 'estado inteiro (PE)' in tela
    campos = [('acao', 'salvar'), ('identificacao', 'Estado'), ('nome_completo', 'SINDICATO X'), ('registro_mte', ''),
              ('vigencia_inicio', '01/01/2026'), ('vigencia_fim', '31/12/2099'), ('data_base', '01/01'),
              ('municipios', 'ÁGUA PRETA/PE\nXEXÉU/PE')]
    n.pedir(revisao, campos)
    with app.state.banco_de_teste.conectar() as c:
        dados = json.loads(c.um('SELECT dados FROM convencoes')['dados'])
        assert dados['municipios'] == ['ÁGUA PRETA/PE', 'XEXÉU/PE'] and 'estados_inteiros' not in dados


def test_logotipo_fica_guardado_no_navegador_ate_mudar(servidor):
    app, base = servidor
    n = logado(base)
    with app.state.banco_de_teste.conectar() as c:
        aplicacao.config.gravar(c, 'logo', __import__("base64").b64encode(b'\x89PNG\r\n\x1a\n123').decode())
        aplicacao.config.gravar(c, 'logo_tipo', 'image/png')
    endereco = re.search(r'src="(/logo\?v=[0-9a-f]+)"', n.pedir('/')[2])[1]
    r = n.abrir(urllib.request.Request(base + endereco))
    assert r.read() == b'\x89PNG\r\n\x1a\n123'
    assert 'immutable' in r.headers['Cache-Control'] and r.headers.get_all('Cache-Control') == [r.headers['Cache-Control']]
    try:
        n.abrir(urllib.request.Request(base + endereco, headers={'If-None-Match': r.headers['ETag']}))
        assert False, 'deveria responder 304'
    except urllib.error.HTTPError as e:
        assert e.code == 304
    with app.state.banco_de_teste.conectar() as c:
        aplicacao.config.gravar(c, 'logo', __import__("base64").b64encode(b'\x89PNG\r\n\x1a\noutro').decode())
    assert endereco not in n.pedir('/')[2]          # logotipo novo: endereço novo, o navegador busca de novo


def test_listas_nao_baixam_de_novo_a_cct_que_nao_mudou(tmp_path):
    from gsv2 import db, leves
    banco = db.Banco(f'sqlite:///{tmp_path / "l.db"}')
    banco.criar_tabelas()
    conteudo = {'identificacao': 'ASSEIO', 'beneficios': [], 'funcoes': [{'funcao': 'Zelador'}],
                'clausulas': [{'numero': 1, 'ordinal': 'PRIMEIRA', 'titulo': 'FÉRIAS', 'grupo': '',
                               'texto': 'texto longo ' * 500}]}
    with banco.conectar() as c:
        sid = c.inserir("INSERT INTO sindicatos (codigo_dominio, apelido, cnpj, busca) VALUES ('1', 'S', '1', '')", ())
        cid = c.inserir('INSERT INTO convencoes (sindicato_id, nome_completo, registro_mte, vigencia_inicio, '
                        "vigencia_fim, data_base, ordem, dados, busca, criado_em) VALUES (?, 'N', 'R', '', '', '', '', ?, '', '')",
                        (sid, json.dumps(conteudo)))
    baixadas = []

    class Contando:
        def __init__(self, c):
            self.c, self.origem = c, c.origem

        def todos(self, sql, parametros=()):
            linhas = self.c.todos(sql, parametros)
            baixadas.extend(1 for l in linhas if 'dados' in l)
            return linhas

    with banco.conectar() as c:
        v = leves.convencoes(Contando(c))[0]
        assert v['conteudo']['clausulas'] == [{'numero': 1, 'ordinal': 'PRIMEIRA', 'titulo': 'Férias', 'grupo': ''}]
        assert 'dados' not in v and v['conteudo']['funcoes'][0]['funcao'] == 'Zelador'
        v['conteudo']['funcoes'].clear()                       # alterar a cópia não muda o guardado
        assert leves.convencoes(Contando(c))[0]['conteudo']['funcoes'] and len(baixadas) == 1
        c.executar('UPDATE convencoes SET dados = ? WHERE id = ?',
                   (json.dumps({**conteudo, 'identificacao': 'LIMPEZA'}), cid))
        assert leves.convencoes(Contando(c))[0]['conteudo']['identificacao'] == 'LIMPEZA' and len(baixadas) == 2


def test_paginas_compactadas_e_estaticos_versionados_guardados(servidor):
    app, base = servidor
    n = logado(base)
    r = n.abrir(urllib.request.Request(base + '/', headers={'Accept-Encoding': 'gzip'}))
    assert r.headers['Content-Encoding'] == 'gzip'
    assert '<html' in __import__('gzip').decompress(r.read()).decode()
    css = n.abrir(urllib.request.Request(base + '/static/estilo.css?v=21'))
    assert 'immutable' in css.headers['Cache-Control'] and 'woff2' in css.read().decode()
    assert n.abrir(urllib.request.Request(base + '/static/estilo.css')).headers['Cache-Control'] == 'no-cache'
    fonte = n.abrir(urllib.request.Request(base + '/static/fontes/DMSans.woff2?v=1'))
    assert fonte.read(4) == b'wOF2' and 'immutable' in fonte.headers['Cache-Control']


def test_telas_mostram_titulo_e_situacao_das_ccts(servidor):
    app, base = servidor
    n = logado(base)
    sid = novo_sindicato(n)
    _, revisao, _ = enviar_cct(n, sid)
    n.pedir(revisao, [('acao', 'salvar'), ('identificacao', 'Asseio'), ('nome_completo', 'SINDICATO X'),
                      ('registro_mte', 'XX000001/2026'), ('vigencia_inicio', '01/01/2020'),
                      ('vigencia_fim', '31/12/2020'), ('data_base', '01/01'), ('municipios', 'Xexéu/PE'),
                      ('b_beneficio', 'PAF'), ('b_valor', '55,77'), ('b_pago_pela_empresa', 'sim'),
                      ('b_parcela_empregado', ''), ('b_carga_horaria', ''), ('b_observacao', ''), ('b_clausula', '1')])
    cid = primeira_cct(app)
    contrato_novo(n, [('nome', 'Hospital'), ('cct', cid)])
    assert '<title>Contratos | Gestor Sindical</title>' in n.pedir('/contratos')[2]
    assert '<title>Relatórios | Gestor Sindical</title>' in n.pedir('/relatorios')[2]
    lista = n.pedir('/contratos')[2]
    assert 'class="selo vencida"' in lista and 'CCT vencida em' not in lista
    with app.state.banco_de_teste.conectar() as c:
        kid = c.um('SELECT id FROM contratos')['id']
    painel = n.pedir(f'/convencoes/{cid}')[2]
    assert f'<a class="selo" href="/contratos/{kid}/ficha">HOSPITAL</a>' in painel


def test_contrato_escolhe_beneficios_e_adicionais_cotados(servidor):
    app, base = servidor
    n = logado(base)
    sid = novo_sindicato(n)
    _, revisao, _ = enviar_cct(n, sid)
    n.pedir(revisao, [('acao', 'salvar'), ('identificacao', 'Asseio'), ('nome_completo', 'SINDICATO X'),
                      ('registro_mte', 'XX000001/2026'), ('vigencia_inicio', '01/01/2026'),
                      ('vigencia_fim', '31/12/2099'), ('data_base', '01/01'), ('municipios', 'Xexéu/PE'),
                      ('b_beneficio', 'PAF'), ('b_valor', '55,77'), ('b_pago_pela_empresa', 'sim'),
                      ('b_parcela_empregado', ''), ('b_carga_horaria', ''), ('b_observacao', ''), ('b_clausula', '1'),
                      ('b_beneficio', 'Plano odontológico'), ('b_valor', '19,90'), ('b_pago_pela_empresa', 'sim'),
                      ('b_parcela_empregado', ''), ('b_carga_horaria', ''), ('b_observacao', ''), ('b_clausula', '2'),
                      ('tem_adicionais', '1'), ('a_adicional', 'Quebra de caixa'), ('a_valor', '150,00'), ('a_base', ''),
                      ('a_quem_recebe', 'Caixa'), ('a_observacao', ''), ('a_clausula', '3')])
    cid = primeira_cct(app)
    # Passo 1: dados e CCTs. Nada é salvo ainda; o passo 2 mostra os benefícios e adicionais.
    status, caminho, passo2 = n.pedir('/contratos/novo', [('nome', 'Hospital'), ('cct', cid)])
    assert caminho.startswith('/contratos/novo/itens/') and 'Salvar contrato' in passo2
    assert 'Quebra de caixa' in passo2 and 'Plano odontológico' in passo2 and passo2.count('name="usa"') == 3
    with app.state.banco_de_teste.conectar() as c:
        assert c.um('SELECT COUNT(*) AS n FROM contratos')['n'] == 0
    todos = re.findall(r'name="usa" value="([^"]+)"', passo2)
    assert len(todos) == 3
    deixa = [('usa', m) for m in todos if 'planoodontologico' not in m.lower() and 'quebradecaixa' not in m.lower()]
    assert len(deixa) == 1
    assert n.pedir(caminho, deixa)[1] == '/contratos'
    with app.state.banco_de_teste.conectar() as c:
        kid = c.um('SELECT id FROM contratos')['id']
        assert c.um('SELECT COUNT(*) AS n FROM contrato_item_fora')['n'] == 2
    assert n.pedir(caminho)[0] == 404                              # o rascunho foi usado
    marcas = n.pedir(f'/contratos/{kid}/itens')[2]
    assert marcas.count('name="usa"') == 3 and marcas.count(' checked') == 1

    def relatorio(tipo, extra=''):
        return n.pedir(f'/relatorios?tipo={tipo}&contrato={kid}{extra}')[2]

    beneficios = relatorio('beneficios_contrato')
    assert 'PAF' in beneficios and 'Plano odontológico' not in beneficios
    assert 'Quebra de caixa' not in relatorio('adicionais_contrato')
    assert 'Plano odontológico' in relatorio('beneficios_contrato', '&itens=fora')
    assert 'PAF' not in relatorio('beneficios_contrato', '&itens=fora')
    # O filtro dos relatórios por sindicato e das consultas lista os contratos para escolher um.
    por_contrato = n.pedir(f'/relatorios?tipo=beneficios&vinculo={kid}')[2]
    assert f'<option value="{kid}" selected>HOSPITAL</option>' in por_contrato
    assert 'PAF' in por_contrato and 'Plano odontológico' not in por_contrato
    assert 'Plano odontológico' in n.pedir(f'/relatorios?tipo=beneficios&vinculo={kid}&itens=fora')[2]
    assert 'Quebra de caixa' not in n.pedir(f'/relatorios?tipo=adicionais&vinculo={kid}')[2]
    assert 'Quebra de caixa' in n.pedir(f'/relatorios?tipo=adicionais&vinculo={kid}&itens=todos')[2]
    assert 'Plano odontológico' in n.pedir('/relatorios?tipo=beneficios&vinculo=todos')[2]
    assert '<td><b>Plano odontológico</b>' not in n.pedir('/consultas?vinculo=%s' % kid)[2]
    assert '<td><b>PAF</b>' in n.pedir('/consultas?vinculo=%s' % kid)[2]
    assert '>HOSPITAL<' in n.pedir('/consultas')[2] and 'Contratos vinculados' not in n.pedir('/consultas')[2]
    assert 'PAF' in n.pedir('/relatorios?tipo=beneficios&vinculo=9999')[2]        # contrato que não existe: sem filtro
    tudo = relatorio('beneficios_contrato', '&itens=todos')
    assert 'PAF' in tudo and 'Plano odontológico' in tudo and 'Cotado no contrato' in tudo
    assert 'Quebra de caixa' in relatorio('adicionais_contrato', '&itens=todos')
    assert 'name="itens"' in n.pedir('/relatorios?tipo=adicionais_contrato')[2]
    assert 'name="itens"' not in n.pedir('/relatorios?tipo=beneficios')[2]
    ficha = n.pedir(f'/contratos/{kid}/ficha')[2]
    assert 'fora da cotação' in ficha
    # Pela página do contrato já salvo: voltar a cotar tudo.
    assert n.pedir(f'/contratos/{kid}/itens', [('usa', m) for m in todos])[1] == f'/contratos/{kid}/ficha'
    assert 'Plano odontológico' in relatorio('beneficios_contrato') and 'Quebra de caixa' in relatorio('adicionais_contrato')
    assert f'/contratos/{kid}/itens' in n.pedir(f'/contratos/{kid}')[2]
    n.pedir(f'/contratos/{kid}/excluir')
    assert n.pedir(f'/contratos/{kid}/excluir', {})[0] == 200
    with app.state.banco_de_teste.conectar() as c:
        assert c.um('SELECT COUNT(*) AS n FROM contrato_item_fora')['n'] == 0


def test_consulta_une_beneficios_iguais_de_ccts_diferentes(servidor, monkeypatch):
    app, base = servidor
    n = logado(base)
    sid = novo_sindicato(n)

    def salvar(apelido, valor_extra):
        monkeypatch.setattr(aplicacao, 'ler_cct', lambda c, k: {**leitura_falsa(c, k), 'registro_mte': ''})
        _, revisao, _ = enviar_cct(n, sid, apelido)
        n.pedir(revisao, [
            ('acao', 'salvar'), ('identificacao', apelido), ('nome_completo', 'SINDICATO X'), ('registro_mte', ''),
            ('vigencia_inicio', '01/01/2026'), ('vigencia_fim', '31/12/2099'), ('data_base', '01/01'),
            ('municipios', ''), ('b_beneficio', 'PAF'), ('b_valor', '55,77'), ('b_pago_pela_empresa', ''),
            ('b_parcela_empregado', ''), ('b_carga_horaria', ''), ('b_observacao', ''), ('b_clausula', '7'),
            ('b_beneficio', 'Cesta básica'), ('b_valor', valor_extra), ('b_pago_pela_empresa', ''),
            ('b_parcela_empregado', ''), ('b_carga_horaria', ''), ('b_observacao', ''), ('b_clausula', '8')])

    salvar('Campinas', '100,00')
    salvar('Capital', '200,00')
    html = n.pedir('/consultas')[2]
    assert '3 resultado(s)' in html                                  # PAF igual nas duas, as cestas diferem
    linha_paf = next(l for l in html.split('<tr>') if '<b>PAF</b>' in l)
    assert 'Campinas' in linha_paf.upper().title() or 'CAMPINAS' in linha_paf.upper()
    assert 'CAPITAL' in linha_paf.upper() and linha_paf.count('cl. 7') == 2
    assert html.count('<b>PAF</b>') == 1 and html.count('<b>Cesta básica</b>') == 2


def test_lista_de_ccts_nao_traz_o_texto_das_clausulas(servidor):
    from gsv2 import leves
    app, base = servidor
    n = logado(base)
    sid = novo_sindicato(n)
    _, revisao, _ = enviar_cct(n, sid)
    n.pedir(revisao, [('acao', 'salvar'), ('identificacao', 'Asseio'), ('nome_completo', 'X'), ('registro_mte', ''),
                      ('vigencia_inicio', '01/01/2026'), ('vigencia_fim', '31/12/2099'), ('data_base', '01/01'),
                      ('municipios', 'Recife/PE')])
    leves.esquecer()
    with app.state.banco_de_teste.conectar() as c:
        [v] = leves.convencoes(c)
        inteiro = json.loads(c.um('SELECT dados FROM convencoes')['dados'])
    assert inteiro['clausulas'] and list(v['conteudo']) == list(inteiro)
    assert [x['titulo'] for x in v['conteudo']['clausulas']] == [x['titulo'] for x in inteiro['clausulas']]
    assert all('texto' not in x for x in v['conteudo']['clausulas'])
