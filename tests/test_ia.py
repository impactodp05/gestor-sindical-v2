import json

import pytest

from gsv2 import ia


def resposta(dados):
    return {'candidates': [{'content': {'parts': [{'text': json.dumps(dados)}]}}]}


CLAUSULAS = [
    {'numero': 1, 'titulo': 'FÉRIAS', 'texto': 'Férias coletivas conforme a lei.'},
    {'numero': 2, 'titulo': 'AUXÍLIO CRECHE', 'texto': 'Auxílio de R$ 150,00 por mês. Dúvidas: fulano@exemplo.com, CPF 123.456.789-09.'},
    {'numero': 3, 'titulo': 'CONTRIBUIÇÃO NEGOCIAL', 'texto': 'Desconto de 1% (um por cento) do salário.'},
]


def test_desligada_sem_chave(monkeypatch):
    monkeypatch.delenv('GEMINI_API_KEY', raising=False)
    assert not ia.ativa()
    with pytest.raises(ia.ErroIA):
        ia.ler(CLAUSULAS)


def test_envia_so_clausulas_com_valor_e_sem_dados_pessoais():
    enviadas = ia.selecionar(CLAUSULAS)
    assert [c['numero'] for c in enviadas] == [2, 3]
    texto = json.dumps(ia.montar_pedido(enviadas), ensure_ascii=False)
    assert 'fulano@' not in texto and '123.456.789-09' not in texto and 'Férias coletivas' not in texto
    assert 'R$ 150,00' in texto


def test_compara_e_aponta_o_que_falta_ou_difere(monkeypatch):
    monkeypatch.setenv('GEMINI_API_KEY', 'chave-de-teste')
    pedidos = []
    monkeypatch.setattr(ia, '_enviar', lambda corpo: pedidos.append(corpo) or resposta({
        'beneficios': [{'nome': 'Auxílio creche', 'clausula': 2, 'valor': '150,00', 'percentual': '',
                        'trecho': 'Auxílio de R$ 150,00 por mês.'}],
        'contribuicoes': [{'nome': 'Negocial', 'clausula': 3, 'valor': '', 'percentual': '1',
                           'devido_por': 'empregado', 'trecho': 'texto que não está na cláusula'},
                          {'nome': 'Inventada', 'clausula': 99, 'valor': '10,00', 'percentual': '',
                           'devido_por': 'empresa', 'trecho': ''}]}))
    lido = ia.ler(CLAUSULAS)
    assert len(pedidos) == 1 and lido['enviadas'] == 2
    dados = {'clausulas': CLAUSULAS, 'beneficios': [],
             'contribuicoes': [{'tipo': 'Negocial', 'clausula': '3', 'valor': '', 'percentual': '2'}]}
    r = ia.comparar(dados, lido)
    assert [(x['clausula'], x['situacao']) for x in r['divergencias']] == [('2', 'Não está na lista'),
                                                                           ('3', 'Valor diferente')]
    assert r['divergencias'][0]['trecho_confere'] and not r['divergencias'][1]['trecho_confere']
    dados['beneficios'] = [{'beneficio': 'Auxílio creche', 'clausula': '2', 'valor': '150,00', 'percentual': ''}]
    dados['contribuicoes'][0]['percentual'] = '1'
    assert ia.comparar(dados, lido) == {'divergencias': [], 'concordam': 2, 'enviadas': 2}


def test_limite_gratuito_vira_mensagem(monkeypatch):
    import urllib.error
    monkeypatch.setenv('GEMINI_API_KEY', 'chave-de-teste')

    def recusa(*a, **k):
        raise urllib.error.HTTPError('https://exemplo', 429, 'Too Many Requests', {}, None)
    monkeypatch.setattr(ia.urllib.request, 'urlopen', recusa)
    with pytest.raises(ia.ErroIA, match='limite gratuito'):
        ia.ler(CLAUSULAS)


def test_erro_do_google_aparece_na_mensagem(monkeypatch):
    import io
    import urllib.error
    monkeypatch.setenv('GEMINI_API_KEY', '"chave-de-teste" ')
    assert ia.chave() == 'chave-de-teste'

    def corpo(reason, message):
        return io.BytesIO(json.dumps({'error': {'code': 400, 'message': message,
                                                'details': [{'reason': reason}] if reason else []}}).encode())

    for reason, message, esperado in (('API_KEY_INVALID', 'API key not valid.', 'não aceitou a chave'),
                                      ('', 'Invalid JSON payload received.', 'Invalid JSON payload')):
        def recusa(*a, **k):
            raise urllib.error.HTTPError('https://exemplo', 400, 'Bad Request', {}, corpo(reason, message))
        monkeypatch.setattr(ia.urllib.request, 'urlopen', recusa)
        with pytest.raises(ia.ErroIA, match=esperado):
            ia.ler(CLAUSULAS)
