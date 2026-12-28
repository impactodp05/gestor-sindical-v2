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


def test_junta_a_leitura_da_ia_com_a_das_regras(monkeypatch):
    monkeypatch.setenv('GEMINI_API_KEY', 'chave-de-teste')
    pedidos = []
    monkeypatch.setattr(ia, '_enviar', lambda corpo: pedidos.append(corpo) or resposta({
        'beneficios': [
            {'nome': 'Auxílio creche', 'clausula': 2, 'valor': '150,00', 'pagamento': 'mensal',
             'observacao': 'Só para filhos até 6 anos', 'trecho': 'Auxílio de R$ 150,00 por mês.'},
            {'nome': 'Inventado', 'clausula': 99, 'valor': '10,00', 'trecho': ''}],
        'contribuicoes': [{'nome': 'Negocial', 'clausula': 3, 'valor': '', 'percentual': '1',
                           'devido_por': 'empregado', 'trecho': 'texto que não está na cláusula'}],
        'funcoes': [{'funcao': 'Zelador', 'salario': '1.800,00', 'clausula': 3}]}))
    lido = ia.ler(CLAUSULAS, ['Cesta básica'])
    assert 'Cesta básica' in pedidos[0]['systemInstruction']['parts'][0]['text']
    dados = {'clausulas': CLAUSULAS, 'funcoes': [],
             'beneficios': [{'beneficio': 'AUXÍLIO CRECHE', 'clausula': '2', 'valor': '150,00',
                             'parcela_empregado': 'R$ 5,00', 'conferir': True}],
             'contribuicoes': [{'tipo': 'Negocial', 'clausula': '3', 'valor': '', 'percentual': '2',
                                'devido_por': 'empregado', 'conferir': False}]}
    resumo = ia.juntar(dados, lido)
    creche = dados['beneficios']
    assert len(creche) == 1 and creche[0]['beneficio'] == 'Auxílio creche' and creche[0]['origem'] == 'ia'
    assert (creche[0]['pagamento'], creche[0]['parcela_empregado'], creche[0]['conferir']) == ('mensal', 'R$ 5,00', False)
    assert creche[0]['observacao'] == 'Só para filhos até 6 anos'
    # contribuição: a IA leu 1% e as regras 2%; ficam as duas, para conferir
    assert sorted((c['percentual'], c['conferir']) for c in dados['contribuicoes']) == [('1', True), ('2', True)]
    assert [x['situacao'] for x in resumo['divergencias']] == ['Valor diferente', 'Só na leitura por regras']
    assert dados['funcoes'] == [{'funcao': 'Zelador', 'cbo': '', 'salario': '1.800,00', 'clausula': '3'}]
    assert resumo['itens'] == 3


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


def test_pedido_pede_pouco_raciocinio_e_campos_em_ordem(monkeypatch):
    monkeypatch.delenv('GEMINI_MODELO', raising=False)
    corpo = ia.montar_pedido(ia.selecionar(CLAUSULAS))
    assert corpo['generationConfig']['thinkingConfig'] == {'thinkingLevel': 'low'}
    beneficio = corpo['generationConfig']['responseSchema']['properties']['beneficios']['items']
    assert beneficio['propertyOrdering'][:3] == ['nome', 'clausula', 'valor']
    assert 'somente o número' in beneficio['properties']['valor']['description']
    monkeypatch.setenv('GEMINI_MODELO', 'gemini-2.5-flash')
    assert ia.montar_pedido([])['generationConfig']['thinkingConfig'] == {'thinkingBudget': 1024}


def test_sobrecarga_tenta_de_novo_uma_vez(monkeypatch):
    import urllib.error
    monkeypatch.setenv('GEMINI_API_KEY', 'chave-de-teste')
    monkeypatch.setattr(ia, 'ESPERA', 0)
    tentativas = []

    def sobrecarregado(*a, **k):
        tentativas.append(1)
        raise urllib.error.HTTPError('https://exemplo', 503, 'Service Unavailable', {}, None)
    monkeypatch.setattr(ia.urllib.request, 'urlopen', sobrecarregado)
    with pytest.raises(ia.ErroIA, match='sobrecarregado'):
        ia.ler(CLAUSULAS)
    assert len(tentativas) == 2


def test_adicionais_da_ia_nomes_numerados_e_teto(monkeypatch):
    monkeypatch.setenv('GEMINI_API_KEY', 'chave-de-teste')
    clausulas = [{'numero': 10, 'titulo': 'INSALUBRIDADE', 'texto': '20% do salário mínimo aos empregados de hospitais.'},
                 {'numero': 15, 'titulo': 'CESTA BÁSICA I', 'texto': 'Cesta de R$ 151,91.'},
                 {'numero': 16, 'titulo': 'CESTA BÁSICA II', 'texto': 'Cesta de R$ 315,00.'},
                 {'numero': 58, 'titulo': 'CONTRIBUIÇÃO NEGOCIAL', 'texto': '1,5% limitado a R$ 55,00.'}]
    monkeypatch.setattr(ia, '_enviar', lambda corpo: resposta({
        'beneficios': [{'nome': 'Cesta básica', 'clausula': 15, 'valor': '151,91', 'trecho': 'Cesta de R$ 151,91.'},
                       {'nome': 'Cesta básica', 'clausula': 16, 'valor': '315,00', 'trecho': 'Cesta de R$ 315,00.'}],
        'adicionais': [{'nome': 'Insalubridade', 'clausula': 10, 'percentual': '20', 'base': 'salário mínimo',
                        'quem_recebe': 'Limpeza em hospitais', 'trecho': '20% do salário mínimo'}],
        'contribuicoes': [{'nome': 'Negocial', 'clausula': 58, 'percentual': '1,5', 'teto': '55,00',
                           'devido_por': 'empregado', 'trecho': '1,5% limitado a R$ 55,00.'}],
        'funcoes': []}))
    dados = {'clausulas': clausulas, 'funcoes': [], 'beneficios': [],
             'adicionais': [{'adicional': 'INSALUBRIDADE', 'percentual': '20', 'clausula': '10', 'conferir': True},
                            {'adicional': 'INSALUBRIDADE', 'percentual': '20', 'clausula': '10', 'conferir': True}],
             'contribuicoes': [{'tipo': 'Negocial', 'clausula': '58', 'valor': '55,00', 'percentual': '1,5',
                                'devido_por': 'empregado', 'conferir': False}]}
    ia.juntar(dados, ia.ler(clausulas))
    assert [b['beneficio'] for b in dados['beneficios']] == ['Cesta básica I', 'Cesta básica II']
    from gsv2.dados import frase
    assert frase('CESTA BÁSICA I') == 'Cesta básica I'
    assert [(a['adicional'], a['quem_recebe'], a['conferir']) for a in dados['adicionais']] == [
        ('Insalubridade', 'Limpeza em hospitais', False)]
    c = dados['contribuicoes'][0]
    assert (c['valor'], c['percentual'], c['teto']) == ('', '1,5', '55,00')


def test_adicionais_repetidos_viram_uma_linha():
    from gsv2.dados import unificar_adicionais
    dados = {'adicionais': [
        {'adicional': 'Insalubridade', 'percentual': '20', 'base': 'salário mínimo', 'quem_recebe': 'Limpeza em hospitais',
         'observacao': 'Exceto áreas administrativas', 'clausula': '10'},
        {'adicional': 'Insalubridade', 'percentual': '40', 'base': 'salário mínimo', 'quem_recebe': 'Isolamentos',
         'observacao': '', 'clausula': '10'},
        {'adicional': 'INSALUBRIDADE', 'percentual': '20', 'base': 'Salário mínimo', 'quem_recebe': 'Desentupimento',
         'observacao': '', 'clausula': '10', 'conferir': True},
        {'adicional': 'Insalubridade', 'percentual': '40', 'base': 'salário mínimo', 'quem_recebe': 'Coveiros',
         'observacao': 'Não cumulativo', 'clausula': '10'}]}
    unificar_adicionais(dados)
    assert [(a['percentual'], a['quem_recebe'], a['observacao'], a['conferir']) for a in dados['adicionais']] == [
        ('20', 'Limpeza em hospitais; Desentupimento', 'Exceto áreas administrativas', True),
        ('40', 'Isolamentos; Coveiros', 'Não cumulativo', False)]


def test_forma_de_pagamento_da_ia_so_aceita_valores_conhecidos():
    from gsv2 import ia
    b = ia._beneficio_da_ia({'nome': 'Vale', 'forma_pagamento': 'cartao_gift'}, '10')
    assert b['forma_pagamento'] == 'cartao_gift'
    assert ia._beneficio_da_ia({'nome': 'Vale', 'forma_pagamento': 'pix'}, '10')['forma_pagamento'] == ''


def test_falha_de_rede_tenta_de_novo_e_depois_avisa(monkeypatch):
    import urllib.error
    monkeypatch.setenv('GEMINI_API_KEY', 'chave-de-teste')
    monkeypatch.setattr(ia, 'ESPERA', 0)
    tentativas = []

    def cai(*a, **k):
        tentativas.append(1)
        raise TimeoutError('demorou')
    monkeypatch.setattr(ia.urllib.request, 'urlopen', cai)
    with pytest.raises(ia.ErroIA, match='rede ou demora'):
        ia.ler(CLAUSULAS)
    assert len(tentativas) == 2


def test_demora_do_modelo_principal_cai_no_reserva(monkeypatch):
    import io
    monkeypatch.setenv('GEMINI_API_KEY', 'chave-de-teste')
    monkeypatch.delenv('GEMINI_MODELO', raising=False)
    monkeypatch.setattr(ia, 'ESPERA', 0)
    pedidos, esperas, corpos = [], [], []

    def responde(pedido, **k):
        pedidos.append(pedido.full_url)
        esperas.append(k['timeout'])
        corpos.append(json.loads(pedido.data))
        if len(pedidos) == 1:
            raise TimeoutError('demorou')
        return io.BytesIO(json.dumps({'candidates': [{'content': {'parts': [{'text': '{}'}]}}]}).encode())
    monkeypatch.setattr(ia.urllib.request, 'urlopen', responde)
    ia.ler(CLAUSULAS)
    assert ia.MODELO_PADRAO in pedidos[0] and ia.MODELO_RESERVA in pedidos[1]
    assert esperas == [ia.TEMPO_PRINCIPAL, ia.TEMPO]
    principal, reserva = [(c['generationConfig']['thinkingConfig'], c['systemInstruction']['parts'][0]['text'])
                          for c in corpos]
    assert principal[0] == {'thinkingLevel': 'low'} and ia.REFORCO not in principal[1]
    assert reserva[0] == {'thinkingLevel': 'medium'} and reserva[1] == principal[1] + ia.REFORCO
