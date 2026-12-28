"""Busca na base aberta do Mediador, com um arquivo do mesmo formato feito aqui (sem internet)."""
import csv
import io
import zipfile
from datetime import date

from gsv2 import app as aplicacao
from gsv2 import base_aberta as ba
from test_web import CNPJ, cadastrar, logado, primeira_cct, servidor  # noqa: F401 (fixture)

COLUNAS = ['NRCNPJ', 'NORazaoSocial', 'NOResponsavelLegal', 'NOLogradouro', 'NRLogradouro', 'NOBairro', 'NRCEP',
           'NOLocalidade', 'SGUF', 'NRDDD1', 'NRTelefone1', 'NRDDD2', 'NRTelefone2', 'EEEntidade', 'NRDiaDatabase',
           'NRMesDataBase', 'NOMunicipio_Assembleia', 'SGUF_Assembleia', 'DTAssembleia', 'DSCategoria',
           'DTInicioVigenciaInstrumentoColetivo', 'DTFimVigenciaInstrumentoColetivo', 'NOTituloClausula',
           'DSClausula', 'NOGrupo', 'NOSubGrupo', 'TPInstrumentoColetivo', 'NRRequerimento', 'NRRegistro', 'DTRegistro']
LABORAL = '11222333000181'          # o CNPJ de test_web
PATRONAL = '99888777000100'
OUTRO_PATRONAL = '55444333000122'

CLAUSULAS = [
    ('PISO SALARIAL', '<p>Ficam fixados os pisos:</p><table><tr><td><b>FUNÇÃO</b></td><td><b>SALÁRIO</b></td></tr>'
                      '<tr><td>Zelador</td><td>R$ 2.300,00</td></tr><tr><td>Porteiro</td><td>R$ 2.100,00</td></tr></table>',
     'Salários, Reajustes e Pagamento', 'Piso Salarial'),
    ('CONTRIBUIÇÃO NEGOCIAL', '<p>As empresas descontarão do salário dos empregados\r\nR$ 35,00 nos meses de maio.</p>',
     'Relações Sindicais', 'Contribuições Sindicais'),
    ('ABRANGÊNCIA', '<p>A presente Convenção Coletiva de Trabalho abrangerá a(s) categoria(s) <b>teste</b>, com '
                    'abrangência territorial em <b>Água Preta/PE e Recife/PE</b>.</p>', '', ''),
    ('VIGÊNCIA E DATA-BASE', '<p>As partes fixam a vigência da presente Convenção Coletiva de Trabalho no período de '
                             '01º de janeiro de 2027 a 31 de dezembro de 2027 e a data-base da categoria em 01º de janeiro.</p>',
     '', ''),
]


def linha(cnpj, nome, registro, tipo, titulo, texto, grupo, subgrupo, inicio='2027/01/01', fim='2027/12/31'):
    valores = dict.fromkeys(COLUNAS, '')
    valores.update(NRCNPJ=cnpj, NORazaoSocial=nome, NRDiaDatabase='1', NRMesDataBase='1', DSCategoria='teste',
                   DTInicioVigenciaInstrumentoColetivo=inicio, DTFimVigenciaInstrumentoColetivo=fim,
                   NOTituloClausula=titulo, DSClausula=texto, NOGrupo=grupo, NOSubGrupo=subgrupo,
                   TPInstrumentoColetivo=tipo, NRRequerimento='MR000001/2027', NRRegistro=registro,
                   DTRegistro='2027/01/20')
    return [valores[c] for c in COLUNAS]


def arquivo_do_mes():
    saida = io.StringIO()
    w = csv.writer(saida, delimiter=';', lineterminator='\r\n')
    w.writerow(COLUNAS)
    for cnpj, nome in ((LABORAL, 'SINDICATO LABORAL'), (PATRONAL, 'SINDICATO PATRONAL')):
        for c in CLAUSULAS:                       # a mesma cláusula repete para cada parte
            w.writerow(linha(cnpj, nome, 'PE000010/2027', 'Convenção Coletiva', *c))
    w.writerow(linha(OUTRO_PATRONAL, 'OUTRO PATRONAL', 'PE000011/2027', 'Convenção Coletiva', *CLAUSULAS[2]))
    w.writerow(linha(LABORAL, 'SINDICATO LABORAL', 'PE000011/2027', 'Convenção Coletiva', *CLAUSULAS[2]))
    w.writerow(linha(LABORAL, 'SINDICATO LABORAL', 'PE000012/2027', 'Acordo Coletivo', *CLAUSULAS[0]))
    w.writerow(linha('12345678000199', 'NINGUÉM', 'PE000013/2027', 'Convenção Coletiva', *CLAUSULAS[0]))
    memoria = io.BytesIO()
    with zipfile.ZipFile(memoria, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('DadosAbertosMEDIADOR_2027-01.csv', '﻿' + saida.getvalue())
    memoria.seek(0)
    return memoria


def test_procura_so_os_sindicatos_cadastrados_e_junta_as_partes():
    partes = {}
    achados = ba.procurar(arquivo_do_mes(), ['11.222.333/0001-81'], partes)
    assert set(achados) == {'PE000010/2027', 'PE000011/2027'}        # acordo e outros sindicatos ficam de fora
    cct = achados['PE000010/2027']
    assert set(cct['partes']) == {LABORAL, PATRONAL}                  # o patronal vem das outras linhas
    assert len(cct['clausulas']) == 4                                 # sem repetir por parte
    assert 'R$ 35,00' in ba.html_da_clausula(cct['clausulas'][1])                  # quebra de linha dentro das aspas
    assert partes['PE000013/2027'] == {'12345678000199': 'NINGUÉM'}


def test_leitura_igual_a_do_pdf():
    cct = ba.procurar(arquivo_do_mes(), [LABORAL])['PE000010/2027']
    lido = ba.para_leitura(cct, CNPJ)
    assert lido['nome_completo'] == 'SINDICATO LABORAL' and lido['registro_mte'] == 'PE000010/2027'
    assert (lido['vigencia_inicio'], lido['vigencia_fim'], lido['data_base']) == ('01/01/2027', '31/12/2027', '01/01')
    assert [c['titulo'] for c in lido['clausulas']][:2] == ['VIGÊNCIA E DATA-BASE', 'ABRANGÊNCIA']
    assert lido['clausulas'][0]['ordinal'] == 'PRIMEIRA'
    assert lido['base_territorial']['municipios'] == ['ÁGUA PRETA/PE', 'RECIFE/PE']
    assert {(f['funcao'], f['salario']) for f in lido['funcoes']} == {('Zelador', '2.300,00'), ('Porteiro', '2.100,00')}
    assert [(c['valores'], c['devido_por']) for c in lido['contribuicoes']] == [(['35,00'], 'empregado')]
    assert {p['cnpj'] for p in lido['partes']} == {'11.222.333/0001-81', '99.888.777/0001-00'}


def test_ordinais():
    assert [ba.ordinal(n) for n in (1, 10, 11, 23, 100, 101)] == [
        'PRIMEIRA', 'DÉCIMA', 'DÉCIMA PRIMEIRA', 'VIGÉSIMA TERCEIRA', 'CENTÉSIMA', 'CENTÉSIMA PRIMEIRA']


def test_classifica_pelo_par_de_sindicatos():
    achados = ba.procurar(arquivo_do_mes(), [LABORAL])
    s = {'id': 1, 'cnpj': CNPJ}
    cct = {'id': 7, 'registro_mte': 'PE000001/2026', 'vigencia_inicio': '01/01/2026', 'vigencia_fim': '31/12/2026',
           'conteudo': {'municipios': ['ÁGUA PRETA/PE'], 'categoria': 'teste'}}
    hoje = date(2027, 2, 1)
    # sem as partes da CCT cadastrada: liga pelos municípios e pela categoria
    assert ba.classificar(achados['PE000010/2027'], s, [cct], set(), hoje)['acao'] == 'atualizar'
    # com as partes conhecidas: só a do mesmo patronal atualiza; a outra é outra CCT
    partes = {'PE000001/2026': {LABORAL, PATRONAL}}
    assert ba.classificar(achados['PE000010/2027'], s, [cct], set(), hoje, partes)['cct_id'] == 7
    outra = ba.classificar(achados['PE000011/2027'], s, [cct], set(), hoje, partes)
    assert outra['acao'] == 'nova' and not outra['ligada']
    assert ba.classificar(achados['PE000010/2027'], s, [cct], {'PE000010/2027'}, hoje) is None   # já cadastrada


def test_busca_na_tela_e_revisao(servidor, monkeypatch):
    app, base = servidor
    monkeypatch.setattr(ba, '_abridor', lambda: None)
    monkeypatch.setattr(ba, 'listar_arquivos', lambda abridor, meses: [
        {'nome': 'DadosAbertosMEDIADOR_2027-01.zip', 'caminho': '/x', 'tamanho': 1, 'alterado': '2027-01-25T00:00:00Z',
         'mes': (2027, 1)}])
    baixados = []
    monkeypatch.setattr(ba, 'baixar', lambda abridor, arquivo, destino: (baixados.append(arquivo['nome']),
                                                                       destino.write(arquivo_do_mes().read())))
    monkeypatch.setattr(aplicacao, 'INICIAR_BUSCA', aplicacao._rodar_busca)
    n = logado(base)
    cadastrar(n, '31/12/2026')                       # SÃO JOÃO, Asseio, Água Preta/PE
    assert 'href="/mediador"' in n.pedir('/')[2]
    tela = n.pedir('/mediador')[2]
    assert 'Buscar agora' in tela
    assert n.pedir('/mediador/buscar', {'meses': '2'}, csrf=False)[0] == 403
    status, caminho, tela = n.pedir('/mediador/buscar', {'meses': '2'})
    assert caminho == '/mediador'
    # a CCT cadastrada não tem as partes guardadas: as duas ligam pelos municípios e pela categoria
    assert '2 novidade(s) para as CCTs cadastradas' in tela and 'PE000010/2027' in tela and 'OUTRO PATRONAL' in tela
    assert 'value="atualizar:' in tela and ' selected>Atualizar a CCT ASSEIO, 2020' in tela
    assert 'atualizado pelo Ministério em 25/01/2027' in tela
    assert 'PE000012/2027' not in tela                   # acordo coletivo
    # o resultado da busca não repete o texto das cláusulas (só o da abrangência)
    with app.state.banco_de_teste.conectar() as c:
        achado = aplicacao._ler_busca(c)['achados']['PE000010/2027']
    assert {x['titulo'] for x in achado['clausulas'] if 'z' in x} == {'ABRANGÊNCIA'}
    cid = primeira_cct(app)
    _, caminho, tela = n.pedir('/mediador/revisar', {'registro': 'PE000010/2027', 'sindicato': '1',
                                                     'destino': f'atualizar:{cid}'})
    assert caminho.startswith('/revisao/')
    assert 'PE000010/2027' in tela and '2.300,00' in tela and 'ÁGUA PRETA/PE' in tela
    with app.state.banco_de_teste.conectar() as c:
        assert c.um("SELECT COUNT(*) AS n FROM convencoes")['n'] == 1     # nada gravado antes da revisão
        assert c.um("SELECT COUNT(*) AS n FROM historico WHERE acao LIKE 'Buscou CCTs%'")['n'] == 1
    assert n.pedir('/mediador/revisar', {'registro': 'XX', 'sindicato': '1', 'destino': 'nova'})[0] == 404
    # salvando a revisão, as partes ficam guardadas e a outra CCT deixa de ser ligada a esta
    campos = [('acao', 'salvar'), ('identificacao', 'Asseio'), ('nome_completo', 'SINDICATO LABORAL'),
              ('registro_mte', 'PE000010/2027'), ('vigencia_inicio', '01/01/2027'), ('vigencia_fim', '31/12/2027'),
              ('data_base', '01/01'), ('municipios', 'Água Preta/PE'), ('mover_contratos', 'sim')]
    assert n.pedir(caminho, campos)[1].startswith('/convencoes/')
    tela = n.pedir('/mediador')[2]
    assert '0 novidade(s)' in tela and 'PE000010/2027' not in tela
    assert 'outra(s) CCT(s) vigente(s)' in tela and 'PE000011/2027' in tela
    # a segunda busca usa o arquivo já lido, porque o Ministério não o atualizou
    assert len(baixados) == 1
    tela = n.pedir('/mediador/buscar', {'meses': '1'})[2]
    assert len(baixados) == 1 and '(1 já lido(s) antes e sem mudança)' in tela and 'PE000011/2027' in tela
    # um sindicato novo faz o arquivo ser lido de novo
    n.pedir('/sindicatos/novo')
    n.pedir('/sindicatos/novo', {'codigo_dominio': '55', 'apelido': 'PATRONAL', 'cnpj': '99.888.777/0001-00'})
    n.pedir('/mediador/buscar', {'meses': '1'})
    assert len(baixados) == 2


def test_blocos_pequenos_dao_o_mesmo_resultado(monkeypatch):
    """Blocos menores que um registro: o leitor junta pedaços até achar o começo do próximo."""
    partes_grande, partes_pequeno = {}, {}
    grande = ba.procurar(arquivo_do_mes(), [LABORAL], partes_grande)
    monkeypatch.setattr(ba, 'BLOCO', 64)
    pequeno = ba.procurar(arquivo_do_mes(), [LABORAL], partes_pequeno)
    assert pequeno == grande and partes_pequeno == partes_grande
    ba.devolver_memoria()


def test_busca_de_antes_de_reiniciar_aparece_como_interrompida(servidor, monkeypatch):
    app, base = servidor
    monkeypatch.setattr(aplicacao, 'INICIAR_BUSCA', lambda *a: None)       # a busca não chega a terminar
    n = logado(base)
    cadastrar(n, '31/12/2026')
    tela = n.pedir('/mediador/buscar', {'meses': '1'})[2]
    assert 'interrompida' not in tela                                       # ainda rodando neste processo
    monkeypatch.setattr(aplicacao, 'PROCESSO', 'outro')                     # o sistema reiniciou
    tela = n.pedir('/mediador')[2]
    assert 'interrompida' in tela and 'Buscar agora' in tela
