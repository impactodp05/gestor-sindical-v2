from gsv2 import leitor


def linha(texto, top, centrada=False, pag=1):
    return {'pag': pag, 'top': top, 'x0': 150 if centrada else 40, 'texto': texto, 'centrada': centrada}


def test_titulo_de_secao_vira_grupo():
    _, c = leitor.separar_clausulas([
        linha('CLÁUSULA PRIMEIRA - VIGÊNCIA', 10), linha('Texto da primeira.', 30),
        linha('Salários, Reajustes e Pagamento', 60, True),
        linha('CLÁUSULA SEGUNDA - PISO', 90), linha('Texto da segunda.', 110)])
    assert c[1]['grupo'] == 'Salários, Reajustes e Pagamento'
    assert 'Salários' not in c[0]['texto']


def test_quadro_centralizado_fica_na_clausula():
    _, c = leitor.separar_clausulas([
        linha('CLÁUSULA PRIMEIRA - BENEFÍCIOS', 10), linha('Resumo abaixo.', 30),
        linha('RESUMO DOS BENEFÍCIOS', 60, True), linha('Natalidade R$ 550,00.', 80)])
    assert 'RESUMO DOS BENEFÍCIOS' in c[0]['texto']


def test_assinaturas_e_anexos_ficam_de_fora():
    _, c = leitor.separar_clausulas([
        linha('CLÁUSULA PRIMEIRA - FORO', 10), linha('Fica eleito o foro.', 30),
        linha('}', 60), linha('FULANO DE TAL', 80), linha('ANEXOS', 100)])
    assert 'FULANO' not in c[0]['texto']


def test_vencimento():
    assert leitor._vencimento('recolher até o dia 10 de cada mês.') == 'até o dia 10 de cada mês'
    assert leitor._vencimento('boleto vencendo no dia 10 de março de 2026.') == 'vencendo no dia 10 de março de 2026'


def clausula(numero, titulo, texto):
    return {'numero': numero, 'titulo': titulo, 'texto': texto}


def test_valor_unico_para_saude_e_odonto_nao_duplica():
    r = leitor.beneficios([clausula(1, 'PROTEÇÃO SOCIAL', 'Plano odontológico e médico ao custo de R$ 37,09.')])
    nomes = [b['beneficio'] for b in r]
    assert 'Plano de saúde e odontológico' in nomes
    assert 'Plano de saúde' not in nomes and 'Plano odontológico' not in nomes
    assert sum(i['valor'] == '37,09' for b in r for i in b['itens']) == 1


def test_contribuicoes_separadas_e_pqm_somente_em_beneficios():
    clausulas = [
        clausula(1, 'CONTRIBUIÇÃO ASSISTENCIAL PATRONAL', 'As empresas recolherão R$ 12,00.'),
        clausula(2, 'PROGRAMA DE QUALIFICAÇÃO PROFISSIONAL E MARKETING PQM',
                 'As empresas recolherão, mensalmente, R$ 16,20 por empregado.'),
        clausula(3, 'CONTRIBUIÇÃO NEGOCIAL', 'As empresas descontarão dos empregados R$ 30,00.')]
    r = leitor.contribuicoes(clausulas)
    assert [(c['clausula'], c['devido_por']) for c in r] == [(1, 'empresa'), (3, 'empregado')]
    pqm = next(b for b in leitor.beneficios(clausulas) if b['beneficio'] == 'PQM')
    assert pqm['itens'][0]['valor'] == '16,20' and pqm['itens'][0]['pago_pela_empresa']


def test_paf_separado_com_parcela_da_empresa_e_do_empregado():
    r = leitor.beneficios([clausula(1, 'PROGRAMA DE ASSISTÊNCIA FAMILIAR (PAF)', (
        'A assistência médica cabe ao sindicato, cabendo às empresas, obrigatoriamente, contribuir com R$ 55,77. '
        'O Empregado que desejar incluir dependentes contribuirá com R$ 51,08, que será descontada em folha.'))])
    paf = next(b for b in r if b['beneficio'] == 'PAF')['itens'][0]
    assert (paf['valor'], paf['pago_pela_empresa']) == ('55,77', True)
    assert paf['parcela_empregado'] == {'valor': '51,08', 'opcional': True, 'dependentes': True}
    assert not any(i for b in r if b['beneficio'] == 'Plano de saúde' for i in b['itens'])


def test_mencao_incidental_nao_vira_plano_de_saude():
    def saude(texto):
        r = leitor.beneficios([clausula(1, 'TRANSFERÊNCIAS DE TRABALHADORES', texto)])
        return next(b for b in r if b['beneficio'] == 'Plano de saúde')['itens']

    assert not saude('Não há que se falar em manutenção de plano de saúde diferenciado.')
    assert saude('As empresas fornecerão plano de saúde aos empregados.')


def test_desconto_e_jornada_do_vale():
    mg = 'Aos empregados que laborarem em jornada mensal igual ou superior a 190 horas. Faculta-se o desconto em folha do percentual de até 20% (vinte por cento) do valor.'
    sp = 'VALOR EM REAIS R$ 21,80 Desconto de até R$ 1,46'
    assert leitor.desconto_do_vale(mg) == 'até 20%'
    assert leitor.desconto_do_vale(sp) == 'até R$ 1,46'
    assert '190 horas' in leitor.jornada_do_vale(mg)


def test_teto_salarial_nao_e_o_valor_do_beneficio():
    from gsv2.leitor import _valor_do_beneficio, jornada_do_premio, jornada_do_vale
    texto = ('Os trabalhadores que ganharem até o valor de R$ 2.500,00 receberão prêmio assiduidade '
             'no valor de R$ 300,00. Aos empregados que laboram 4 (quatro) horas por dia, R$ 150,00.')
    assert _valor_do_beneficio(texto) == '300,00'
    assert 'laboram 4' in jornada_do_vale(texto)
    assert 'R$ 150,00' in jornada_do_premio(texto)
    assert _valor_do_beneficio('O salário não sofre desconto. O vale será de até R$ 20,00.') == '20,00'


def test_meses_da_contribuicao():
    from gsv2.dados import meses_da_contribuicao as meses
    from gsv2.leitor import _meses_de_desconto

    def de(texto, quem='empregado', vencimento=''):
        return meses({'mes_desconto': texto, 'devido_por': quem, 'vencimento': vencimento})

    assert de('Todo mês, a partir de janeiro/2026') == set(range(1, 13))
    assert de('mensalmente, inclusive 13º salário') == set(range(1, 15))
    assert de('Todos os meses, exceto março e 13º') == set(range(1, 13)) - {3}
    assert de('fevereiro, maio, agosto, novembro de 2026') == {2, 5, 8, 11}
    assert de('13º salário') == de('Décimo terceiro') == {13, 14}
    assert de('1ª parcela do 13º salário') == de('13º (1ª parcela)') == {13}
    assert de('segunda parcela do décimo terceiro') == de('13º (2ª parcela)') == {14}
    assert de('13º salário, 1ª e 2ª parcelas') == {13, 14}
    from gsv2.dados import texto_dos_meses as texto
    assert texto('ABRIL, OUTUBRO') == 'Abril, Outubro'
    assert texto('Todo mês, a partir de janeiro/2026') == 'Todos os meses'
    assert texto('mensalmente, inclusive 13º') == 'Todos os meses, 13º (1ª parcela), 13º (2ª parcela)'
    for pronto in ('Maio, 13º (2ª parcela)', 'Todos os meses, 13º (1ª parcela)'):
        assert texto(pronto) == pronto
    assert texto('após a assinatura') == 'após a assinatura' and texto('') == ''
    from gsv2.dados import decimo_terceiro, meses_do_ano
    combinado = 'Abril, 13º (2ª parcela)'
    assert meses_do_ano(combinado) == 'Abril' and decimo_terceiro(combinado) == '2ª parcela'
    assert meses_do_ano('13º (1ª parcela)') == '' and decimo_terceiro('Maio') == 'Não'
    assert decimo_terceiro('13º salário') == '1ª e 2ª parcelas' and decimo_terceiro('') == ''
    assert de('março a maio') == {3, 4, 5}
    assert de('', 'empresa', 'vencendo no dia 10 de março de 2026') == {3}
    assert de('', 'empresa', 'até o dia 13 do mês subsequente') == set()
    assert de('', 'empregado', 'até o dia 10 de maio') == set()     # vencimento não é o desconto
    texto = 'Descontar de cada mês, a partir de janeiro de 2026, inclusive sobre o 13º salário.'
    assert _meses_de_desconto(texto).endswith('inclusive 13º salário')


def test_cnpj_quebrado_entre_linhas_do_preambulo():
    preambulo = [linha('SIND DOS EMPREGADOS EM ASSEIO, CNPJ n. 11.222.333/0001-', 10),
                 linha('81, neste ato representado; E SIND DAS EMPRESAS, CNPJ n. 45.723.', 20),
                 linha('174/0001-10, neste ato representado; E SIND TERCEIRO, CNPJ n. 04.252.011/0001-10;', 30),
                 linha('celebram a presente', 40)]
    partes = leitor.partes_do_preambulo(preambulo)
    assert [p['cnpj'] for p in partes] == ['11.222.333/0001-81', '45.723.174/0001-10', '04.252.011/0001-10']
    assert partes[0]['nome'] == 'SIND DOS EMPREGADOS EM ASSEIO'
    assert leitor.identificacao(preambulo, [], '11222333000181')['nome_completo'] == 'SIND DOS EMPREGADOS EM ASSEIO'


def clausula_com_linhas(numero, titulo, linhas):
    return {'numero': numero, 'titulo': titulo, 'inicio': (0, 0), 'linhas': [linha(t, 10 * i) for i, t in enumerate(linhas)],
            'texto': '\n'.join(linhas)}


def test_funcoes_e_salarios_escritos_no_texto_sem_tabela():
    c = clausula_com_linhas(3, 'PISO SALARIAL', [
        'Parágrafo primeiro: Fica assegurada a remuneração básica de R$ 1.752,85 (um mil...).',
        'A) PESSOAL ADMINISTRATIVO:',
        'Assim considerados os empregados que trabalham em serviços administrativos.',
        'R$ 1.910,81 (um mil, novecentos e dez reais e oitenta e um centavos)',
        'Composição: piso salarial de R$ 1.958,75 (um mil...)',
        'R$ 391,75 (trezentos...), a título de adicional de insalubridade.',
        'F) MECÂNICO, GARAGISTA COM HABILITAÇÃO (MANOBRISTA), MARCENEIRO DE',
        'MANUTENÇÃO E CONSERVAÇÃO',
        'R$ 1.977,73 (um mil, novecentos e setenta e sete reais e setenta e três centavos)',
        'R$ 1.797,87 (um mil...) N) OFICCE BOY OU CONTÍNUO:',
        'A2) INSTRUTOR DE INFORMÁTICA: R$ 3.948,20',
    ])
    achados = [(f['funcao'], f['salario']) for f in leitor.funcoes_salarios([c], [])]
    assert achados == [('PESSOAL ADMINISTRATIVO', '1.910,81'), ('MECÂNICO', '1.977,73'),
                       ('GARAGISTA COM HABILITAÇÃO (MANOBRISTA)', '1.977,73'),
                       ('MARCENEIRO DE MANUTENÇÃO E CONSERVAÇÃO', '1.977,73'),
                       ('INSTRUTOR DE INFORMÁTICA', '3.948,20')]
    # Um item só não vira lista de funções; com valor único, vira o piso da cláusula.
    assert leitor.funcoes_salarios([clausula_com_linhas(4, 'PISO SALARIAL', ['a) zelador: R$ 1.000,00'])], []) == \
        [{'funcao': 'PISO SALARIAL', 'salario': '1.000,00', 'cbo': '', 'clausula': 4}]


def test_data_de_pagamento_e_valor_por_jornada_do_vale():
    assert leitor.data_de_pagamento('As empresas fornecerão vale alimentação antecipadamente, até o 5º (quinto) dia útil.') == '5º dia útil'
    assert leitor.data_de_pagamento('O valor será repassado às entidades até o dia 10 de cada mês.') == 'dia 10'
    assert leitor.data_de_pagamento('A jornada vai até o dia 10 de cada mês.') == ''
    c = clausula_com_linhas(12, 'VALE ALIMENTAÇÃO', [
        'Será fornecido vale alimentação por dia trabalhado, nos seguintes valores:',
        'Jornada superior a 180h mensais (8h diárias) – R$ 33,00/dia',
        'Jornada 12x36 – R$ 33,00/dia',
        'Jornada de 120h mensais (04h diárias) – R$ 20,63/dia',
        'Parágrafo terceiro: As empresas fornecerão vale alimentação até o 5º (quinto) dia útil.'])
    vale = next(b for b in leitor.beneficios([c]) if b['beneficio'].startswith('Vale'))
    assert [(i['carga_horaria'], i['valor'], i['periodicidade'], i['data_limite']) for i in vale['itens']] == [
        ('Jornada superior a 180h mensais (8h diárias)', '33,00', 'dia', '5º dia útil'),
        ('Jornada 12x36', '33,00', 'dia', '5º dia útil'),
        ('Jornada de 120h mensais (04h diárias)', '20,63', 'dia', '5º dia útil')]


def test_valores_sem_ponto_no_milhar_ou_sem_centavos_e_percentual_por_extenso():
    assert [a or b for a, b in leitor.DINHEIRO.findall('R$ 1234,56 e R$ 1.500 e R$ 30.')] == ['1234,56', '1.500', '30']
    assert not leitor.DINHEIRO.findall('R$ 1.234,567')
    assert leitor.percentuais('10% (dez por cento)') == ['10']
    assert leitor.percentuais('vinte e cinco por cento do salário') == ['25']


def test_percentual_do_beneficio_sobre_o_salario():
    r = leitor.beneficios([clausula(1, 'PRÊMIO ASSIDUIDADE',
                                    'Será pago prêmio de 10% (dez por cento) sobre o salário-base.')])
    premio = next(b for b in r if b['beneficio'] == 'Prêmio assiduidade')['itens'][0]
    assert (premio['valor'], premio['percentual'], premio['conferir']) == ('', '10', False)
    # desconto do empregado não é o percentual do benefício
    r = leitor.beneficios([clausula(1, 'VALE ALIMENTAÇÃO',
                                    'Valor de R$ 25,00, com desconto de até 20% do valor do salário.')])
    assert next(b for b in r if b['beneficio'].startswith('Vale'))['itens'][0]['percentual'] == ''


def test_auxilios_fora_da_lista_viram_outros_beneficios():
    r = leitor.beneficios([
        clausula(1, 'AUXÍLIO CRECHE', 'As empresas pagarão auxílio-creche de R$ 150,00 por mês.'),
        clausula(2, 'AUXÍLIO DOENÇA', 'Complementação de R$ 100,00.'),
        clausula(3, 'AUXÍLIO FUNERAL', 'Em caso de falecimento, a empresa prestará assistência.')])
    outros = [b for b in r if b.get('outro')]
    assert [(b['beneficio'], b['itens'][0]['valor'], b['itens'][0]['conferir']) for b in outros] == \
        [('AUXÍLIO CRECHE', '150,00', True)]


def test_aviso_de_clausula_com_valor_nao_aproveitado():
    clausulas = [clausula(1, 'DIÁRIAS DE VIAGEM', 'Será paga diária de R$ 80,00.'),
                 clausula(2, 'MULTA', 'Multa de R$ 500,00 por infração.'),
                 clausula(3, 'CESTA BÁSICA', 'Cesta no valor de R$ 120,00.')]
    for c in clausulas:
        c.update(linhas=[], ordinal='', grupo='')
    r = leitor.analisar({'nome_completo': 'X', 'vigencia_inicio': '01/01/2026', 'data_base': '01/01'}, clausulas, [])
    aviso = next(a for a in r['avisos'] if a.startswith('Cláusulas com valor'))
    assert '1. Diárias de viagem (R$ 80,00)' in aviso
    assert 'Multa' not in aviso and 'Cesta' not in aviso


def test_piso_com_valor_unico_vira_funcao():
    c = clausula(4, 'PISO SALARIAL', 'Os pisos salariais de admissão serão de R$ 1.700,00 (mil e setecentos reais).')
    c['linhas'] = [{'pag': 1, 'top': 10, 'x0': 40, 'texto': c['texto'], 'centrada': False}]
    assert leitor.funcoes_salarios([c], []) == [{'funcao': 'PISO SALARIAL', 'salario': '1.700,00', 'cbo': '', 'clausula': 4}]
    c['texto'] += ' Para os demais, R$ 1.800,00.'
    assert leitor.funcoes_salarios([c], []) == []


def test_ppr_e_plr_entram_como_beneficio_mesmo_sem_valor():
    r = leitor.beneficios([
        clausula(13, 'PPR - PROGRAMA DE PARTICIPAÇÃO NOS RESULTADOS',
                 'As empresas implantarão programa de participação nos resultados, conforme a Lei 10.101/2000.'),
        clausula(14, 'PARTICIPAÇÃO NOS LUCROS', 'Será paga PLR de R$ 500,00 em março.')])
    outros = [(b['beneficio'], b['itens'][0]['valor'], b['itens'][0]['conferir']) for b in r if b.get('outro')]
    assert outros == [('PPR - PROGRAMA DE PARTICIPAÇÃO NOS RESULTADOS', '', True),
                      ('PARTICIPAÇÃO NOS LUCROS', '500,00', True)]


def test_dia_do_trabalhador_vira_beneficio_em_data_especifica():
    r = leitor.beneficios([
        clausula(68, 'DIA DO TRABALHADOR EM ASSEIO E CONSERVAÇÃO',
                 'Pelo dia 16 de maio, as empresas concederão mais um tíquete refeição, totalizando R$ 43,60.'),
        clausula(69, 'DIA DO PAGAMENTO', 'O salário será pago até o 5º dia útil, sob pena de multa de R$ 10,00.')])
    outros = [b for b in r if b.get('outro')]
    assert len(outros) == 1
    item = outros[0]['itens'][0]
    assert (item['valor'], item['pagamento'], item['meses_pagamento']) == ('43,60', 'data', 'maio')


def test_adicionais_por_funcao_e_teto_da_contribuicao():
    cls = [clausula(10, 'INSALUBRIDADE', 'As empresas pagarão: 1.) 20% (vinte por cento) do salário mínimo federal aos '
                    'empregados que prestam serviços de limpeza em hospitais; 2.) 40% (quarenta por cento) do salário '
                    'mínimo federal aos empregados que prestam serviços em isolamentos.'),
           clausula(12, 'ADICIONAL POR ACÚMULO DE FUNÇÕES', 'Terá direito ao adicional de 20% (vinte por cento) do '
                    'respectivo salário contratual.'),
           clausula(13, 'AJUDA DE CUSTO', 'Ajuda de custo de R$ 150,00 aos encarregados.'),
           clausula(58, 'CONTRIBUIÇÃO ASSISTENCIAL NEGOCIAL', 'As empresas ficam obrigadas a descontar, mensalmente do '
                    'salário de cada trabalhador, 1,5% (um e meio por cento), Iimitado a RS55,00 (cinquenta e cinco reais).')]
    a = leitor.adicionais(cls)
    assert [(x['adicional'], x['percentual'], x['valor'], x['base'], x['clausula']) for x in a] == [
        ('INSALUBRIDADE', '20', '', 'salário mínimo', 10), ('INSALUBRIDADE', '40', '', 'salário mínimo', 10),
        ('ADICIONAL POR ACÚMULO DE FUNÇÕES', '20', '', 'salário contratual', 12), ('AJUDA DE CUSTO', '', '150,00', '', 13)]
    assert a[0]['quem_recebe'].startswith('prestam serviços de limpeza em hospitais')
    assert not any(b['beneficio'] == 'AJUDA DE CUSTO' for b in leitor.beneficios(cls))
    c = leitor.contribuicoes(cls)[0]
    assert (c['valores'], c['percentuais'], c['teto']) == ([], ['1,5'], '55,00')


def test_abrangencia_so_com_o_estado():
    def base(texto):
        return leitor.base_territorial([clausula(2, 'ABRANGÊNCIA', texto)])
    assert base('com abrangência territorial em PE.')['estados'] == ['PE']
    assert base('categoria(s) "x", com abrangência territorial em Todo o Estado de São Paulo.')['estados'] == ['SP']
    assert base('com abrangência territorial em SP, RJ e MG. Outra frase, SE aplicam.')['estados'] == ['SP', 'RJ', 'MG']
    assert base('com abrangência territorial em Mato Grosso do Sul')['estados'] == ['MS']
    assert base('A convenção abrange todo o Estado do Rio Grande do Sul, para a categoria.')['estados'] == ['RS']
    misto = base('com abrangência territorial em Recife/PE, SP')
    assert (misto['municipios'], misto['estados']) == (['RECIFE/PE'], ['SP'])
    lista = base('com abrangência territorial em Abreu e Lima/PE, Água Preta/PE e Xexéu/PE')
    assert lista['municipios'] == ['ABREU E LIMA/PE', 'ÁGUA PRETA/PE', 'XEXÉU/PE'] and lista['estados'] == []
    assert base('texto sem nada')['estados'] == []


def test_ler_pdf_solta_cada_pagina_lida(monkeypatch):
    """Sem fechar a página, a memória de um PDF grande passa dos 512 MB do servidor."""
    fechadas = []

    class Pagina:
        width = 600

        def __init__(self, n):
            self.n = n

        def extract_text_lines(self):
            return [{'text': f'CLÁUSULA PRIMEIRA - TEXTO {self.n} ' + 'x' * 300, 'x0': 40, 'x1': 500, 'top': 10}]

        def find_tables(self):
            return []

        def close(self):
            fechadas.append(self.n)

    class Pdf:
        pages = [Pagina(0), Pagina(1)]

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(leitor.pdfplumber, 'open', lambda arquivo: Pdf())
    linhas, _ = leitor.ler_pdf(b'%PDF')
    assert len(linhas) == 2 and fechadas == [0, 1]
