"""Relatórios: cada um vira uma lista de colunas e linhas, para tela, impressão ou planilha."""
import csv
import hashlib
import io
import re
from decimal import Decimal, InvalidOperation

from gsv2 import itens_contrato as itc
from gsv2.postos import cobre_o_posto
from gsv2.dados import (FILIADOS, PERIODICIDADES, beneficio_no_mes, forma_do_beneficio, pagamento_do_beneficio, chave, com_pct, com_reais, data_iso, decimo_terceiro, meses_da_contribuicao, meses_do_ano, valor_do_beneficio,
                        valor_da_contribuicao, valor_e_teto)

# código: (nome, usa filtro de contrato, usa filtro de mês)
TIPOS = {
    'beneficios': ('Benefícios por sindicato', False, True),
    'adicionais': ('Adicionais por sindicato', False, False),
    'contribuicoes': ('Contribuições por sindicato', False, True),
    'pisos': ('Funções e salários por sindicato', False, False),
    'folha': ('Folha do mês', True, True),
    'sindicatos_contrato': ('Sindicatos e CCTs por contrato', True, False),
    'beneficios_contrato': ('Benefícios por contrato', True, True),
    'adicionais_contrato': ('Adicionais por contrato', True, False),
    'contribuicoes_contrato': ('Contribuições por contrato', True, True),
    'pisos_contrato': ('Funções e salários por contrato', True, False),
    'postos': ('Postos e municípios por contrato', True, False),
    'reajuste': ('Comparativo de reajuste', False, False),
    'vencimentos': ('Vencimentos e datas-base', False, False),
    'pendencias': ('Pendências a resolver', False, False),
}
NOTAS = {
    'folha': 'Contratos conforme o filtro. O ano não é considerado: o mês vale para a vigência da CCT. '
             'Linhas "Conferir o mês" são contribuições sem mês identificado.',
    'reajuste': 'Compara a CCT mais nova com a anterior de mesmo sindicato e mesmo apelido. Funções e '
                'benefícios são ligados pelo nome.',
}
GRUPOS = (
    ('Sindicatos e CCTs', ('beneficios', 'adicionais', 'contribuicoes', 'pisos', 'reajuste')),
    ('Contratos', ('folha', 'sindicatos_contrato', 'beneficios_contrato', 'adicionais_contrato', 'contribuicoes_contrato',
                   'pisos_contrato', 'postos')),
    ('Prazos e acompanhamento', ('vencimentos', 'pendencias')),
)
# Relatórios por sindicato que podem mostrar só as CCTs escolhidas em contratos.
COM_VINCULO = ('beneficios', 'adicionais', 'contribuicoes', 'pisos')
# Relatórios por contrato que separam o que o contrato cota do que a CCT traz e ele não usa.
COM_ITENS = ('beneficios_contrato', 'adicionais_contrato')
ITENS = (('cotados', 'Só os cotados no contrato'), ('fora', 'Só os não cotados'), ('todos', 'Todos da CCT'))
CCT = ('Sindicato', 'CCT', 'Registro MTE', 'Vigência')


def _cct(s, v):
    return [s['apelido'], v['identificacao'] or 'Sem apelido', v['registro_mte'],
            f"{v['vigencia_inicio']} a {v['vigencia_fim']}"]


def _beneficios(v, mes, entra=None):
    for b in v['conteudo']['beneficios']:
        if not beneficio_no_mes(b, mes) or (entra and not entra('beneficio', b)):
            continue
        unico = b.get('pagamento') in ('data', 'semestral', 'anual', 'ocorrencia') and b.get('periodicidade') == 'dia'
        yield [b['beneficio'], b['valor'], com_pct(b.get('percentual', '')),
               '' if unico else PERIODICIDADES.get(b.get('periodicidade', ''), '').replace('por ', '').capitalize(),
               pagamento_do_beneficio(b), forma_do_beneficio(b), b.get('data_limite', ''),
               com_reais(b.get('parcela_empregado', '')), b.get('carga_horaria', ''), b.get('observacao', ''),
               b.get('clausula', '')]


def _adicionais(v, mes, entra=None):
    for a in v['conteudo'].get('adicionais') or []:
        if entra and not entra('adicional', a):
            continue
        yield [a['adicional'], a.get('quem_recebe', ''), valor_do_beneficio(a), com_pct(a.get('percentual', '')),
               a.get('base', ''), a.get('observacao', ''), a.get('clausula', '')]


def _contribuicoes(v, mes, quem=''):
    for x in v['conteudo']['contribuicoes']:
        if quem and x['devido_por'] != quem:
            continue
        if mes and str(mes) not in {str(m) for m in meses_da_contribuicao(x)}:
            continue
        valor, teto = valor_e_teto(x)
        yield [x['tipo'], x['devido_por'].capitalize(), FILIADOS.get(x.get('filiados', ''), ''), valor, com_pct(x.get('percentual', '')), teto,
               meses_do_ano(x.get('mes_desconto', '')), decimo_terceiro(x.get('mes_desconto', '')),
               x.get('vencimento', ''), x.get('clausula', '')]


def _pisos(v, mes):
    for f in v['conteudo']['funcoes']:
        yield [f['funcao'], f.get('cbo', ''), f['salario']]


DETALHES = {
    'beneficios': (('Benefício', 'Valor (R$)', '%', 'Valor por', 'Pago', 'Forma de pagamento', 'Pagamento até', 'Desconto do empregado', 'Carga horária', 'Observação', 'Cláusula'),
                   _beneficios),
    'adicionais': (('Adicional', 'Quem recebe', 'Valor', '%', 'Base de cálculo', 'Observação', 'Cláusula'),
                   _adicionais),
    'contribuicoes': (('Contribuição', 'Devida por', 'Desconta de filiados', 'Valor (R$)', '%', 'Teto (R$)', 'Mês do desconto', '13º salário', 'Vencimento',
                       'Cláusula'), _contribuicoes),
    'pisos': (('Função', 'CBO', 'Salário (R$)'), _pisos),
}


def dinheiro(texto):
    """'R$ 2.000,00' para Decimal; None se não for um valor."""
    limpo = str(texto or '').replace('R$', '').strip()
    if not re.fullmatch(r'\d{1,3}(?:\.?\d{3})*(?:,\d{1,2})?', limpo):
        return None
    try:
        return Decimal(limpo.replace('.', '').replace(',', '.'))
    except InvalidOperation:
        return None


def _reais(valor):
    return f'{valor:,.2f}'.replace(',', 'X').replace('.', ',').replace('X', '.')


def _folha(escolhidos, sindicato, mes):
    linhas = []
    for k in escolhidos:
        for x in k['vinculos']:
            s = x['sindicato']
            if sindicato and s['id'] != sindicato:
                continue
            for v in x['ccts']:
                estado = 'Substituída' if v['substituida'] else (v['situacao'] or {}).get('texto', '')
                inicio = [k['nome'], s['apelido'], v['identificacao'] or 'Sem apelido', estado]
                for c in v['conteudo']['contribuicoes']:
                    meses = meses_da_contribuicao(c)
                    if meses and mes not in meses:
                        continue
                    acao = 'Descontar do empregado' if c['devido_por'] == 'empregado' else 'Pagar pela empresa'
                    if not meses:
                        acao = f'Conferir o mês ({acao.lower()})'
                    valor = valor_da_contribuicao(c)
                    linhas.append([*inicio, acao, c['tipo'], valor, c.get('vencimento', ''),
                                   c.get('clausula', '')])
                if mes <= 12:
                    for b in v['conteudo']['beneficios']:
                        if b.get('parcela_empregado') and beneficio_no_mes(b, mes) \
                                and itc.usado(k, s['id'], 'beneficio', b):
                            linhas.append([*inicio, 'Desconto de benefício', b['beneficio'],
                                           com_reais(b['parcela_empregado']), '', b.get('clausula', '')])
    return ['Contrato', 'Sindicato', 'CCT', 'Situação da CCT', 'O que fazer', 'Item', 'Valor', 'Vencimento',
            'Cláusula'], linhas


def _postos(escolhidos, sindicato, postos, cobre, indicados):
    linhas = []
    for k in escolhidos:
        ccts = [(x['sindicato'], v) for x in k['vinculos'] for v in x['ccts']
                if not sindicato or x['sindicato']['id'] == sindicato]
        for p in (p for p in postos if p['contrato_id'] == k['id']):
            nomes = [f"{s['apelido']}, {v['identificacao'] or 'sem apelido'}"
                     + ('' if p['municipio_id'] in cobre.get(v['id'], ()) else ' (vínculo manual)')
                     for s, v in ccts if cobre_o_posto(p, v['id'], cobre, indicados)]
            linhas.append([k['nome'], p['municipio'], p['uf'], p['prefixo'], p['dependencia'], p['tipo'],
                           p['servico'],
                           ' | '.join(nomes) or 'Nenhuma CCT do contrato'])
    return ['Contrato', 'Município', 'UF', 'Prefixo', 'Dependência', 'Tipo', 'Serviço',
            'CCT do contrato que cobre o município'], linhas


def _linhas_por_cotacao(k, sid, v, sindicato, linhas_de, mes, itens, antes):
    """Linhas de benefícios ou adicionais da CCT só com o que o contrato cota, só com o que não cota, ou todas."""
    saida = []
    for situacao in ((True, False) if itens == 'todos' else (itens == 'cotados',)):
        def entra(t, x_, situacao=situacao):
            return itc.usado(k, sid, t, x_) == situacao
        saida += [[*antes, *_cct(sindicato, v), *linha, *(['Sim' if situacao else 'Não'] if itens == 'todos' else [])]
                  for linha in linhas_de(v, mes, entra)]
    return saida


def _itens(v):
    """{(tipo, nome, repetição): (rótulo, valor)} para ligar uma CCT à outra."""
    saida, vistos = {}, {}
    pares = [('Salário', f['funcao'], f['salario']) for f in v['conteudo']['funcoes']] + \
            [('Benefício', b['beneficio'], valor_do_beneficio(b) if b.get('percentual') else b.get('valor', '')) for b in v['conteudo']['beneficios']]
    for tipo, nome, valor in pares:
        base = (tipo, chave(nome))
        vistos[base] = vistos.get(base, 0) + 1
        saida[(*base, vistos[base])] = (nome, valor)
    return saida


def _reajuste(unioes, convencoes, sindicato):
    grupos = {}
    for v in convencoes:
        if not sindicato or v['sindicato_id'] == sindicato:
            grupos.setdefault((v['sindicato_id'], chave(v['identificacao'])), []).append(v)
    linhas = []
    for (sid, _), grupo in sorted(grupos.items(), key=lambda g: (chave(unioes[g[0][0]]['apelido']), g[0][1])):
        if len(grupo) < 2:
            continue
        anterior, atual = sorted(grupo, key=lambda v: (data_iso(v['vigencia_inicio']), v['id']))[-2:]
        antes, depois = _itens(anterior), _itens(atual)
        inicio = [unioes[sid]['apelido'], atual['identificacao'] or 'Sem apelido',
                  f"{anterior['vigencia_inicio']} a {anterior['vigencia_fim']}",
                  f"{atual['vigencia_inicio']} a {atual['vigencia_fim']}"]
        for k in [*depois, *(k for k in antes if k not in depois)]:
            nome = (depois.get(k) or antes.get(k))[0]
            velho = antes[k][1] if k in antes else ''
            novo = depois[k][1] if k in depois else ''
            a, b = dinheiro(velho), dinheiro(novo)
            if k not in antes:
                variacao = 'Só na atual'
            elif k not in depois:
                variacao = 'Só na anterior'
            else:
                variacao = _reais((b - a) * 100 / a) if a and b is not None else ''
            linhas.append([*inicio, k[0], nome, velho, novo, variacao])
    return ['Sindicato', 'CCT', 'Vigência anterior', 'Vigência atual', 'Tipo', 'Item', 'Valor anterior',
            'Valor atual', 'Variação (%)'], linhas


def gerar(tipo, sindicatos, convencoes, contratos, sindicato=0, contrato=0, mes=0, postos=(), cobre=None, indicados=None,
          quem='', itens='cotados', vinculado=None):
    """`convencoes` já traz 'substituida' e 'situacao'; `contratos` já filtrados por situação."""
    unioes = {s['id']: s for s in sindicatos}
    atuais = sorted((v for v in convencoes if not v['substituida'] and (not sindicato or v['sindicato_id'] == sindicato)),
                    key=lambda v: (chave(unioes[v['sindicato_id']]['apelido']), chave(v['identificacao'])))
    escolhidos = [k for k in contratos if (not contrato or k['id'] == contrato)
                  and (not sindicato or any(x['sindicato']['id'] == sindicato for x in k['vinculos']))]
    base = tipo.replace('_contrato', '')
    cobre = cobre or {}

    if tipo == 'folha':
        return _folha(escolhidos, sindicato, mes)
    if tipo == 'postos':
        return _postos(escolhidos, sindicato, postos, cobre, indicados or {})
    if tipo == 'reajuste':
        return _reajuste(unioes, convencoes, sindicato)

    def detalhe(nome):
        colunas, linhas_de = DETALHES[nome]
        if nome == 'contribuicoes' and quem:
            return colunas, lambda v, mes: _contribuicoes(v, mes, quem)
        return colunas, linhas_de

    if tipo in DETALHES:
        colunas, linhas_de = detalhe(tipo)
        if vinculado and tipo in ('beneficios', 'adicionais'):        # contrato escolhido no filtro
            itens = itens if itens in dict(ITENS) else 'cotados'
            linhas = []
            for v in atuais:
                linhas += _linhas_por_cotacao(vinculado, v['sindicato_id'], v, unioes[v['sindicato_id']], linhas_de, mes,
                                              itens, [])
            return [*CCT, *colunas, *(['Cotado no contrato'] if itens == 'todos' else [])], linhas
        return [*CCT, *colunas], [[*_cct(unioes[v['sindicato_id']], v), *linha]
                                  for v in atuais for linha in linhas_de(v, mes)]

    if tipo == 'sindicatos_contrato':
        linhas = []
        for k in escolhidos:
            for x in k['vinculos']:
                s = x['sindicato']
                if sindicato and s['id'] != sindicato:
                    continue
                inicio = [k['nome'], 'Ativo' if k['ativo'] else 'Inativo', s['codigo_dominio'], s['cnpj']]
                for v in x['ccts']:
                    estado = 'Substituída' if v['substituida'] else (v['situacao'] or {}).get('texto', '')
                    linhas.append([*inicio, *_cct(s, v), v['data_base'], estado])
                if not x['ccts']:
                    linhas.append([*inicio, s['apelido'], 'CCT não escolhida', '', '', '', ''])
        return ['Contrato', 'Situação do contrato', 'Código Domínio', 'CNPJ', *CCT, 'Data-base',
                'Situação da CCT'], linhas

    if base in DETALHES:
        colunas, linhas_de = detalhe(base)
        linhas = []
        itens = itens if itens in dict(ITENS) else 'cotados'
        separa = tipo in COM_ITENS
        for k in escolhidos:
            for x in k['vinculos']:
                if sindicato and x['sindicato']['id'] != sindicato:
                    continue
                sid = x['sindicato']['id']
                for v in x['ccts']:
                    if not separa:
                        linhas += [[k['nome'], *_cct(x['sindicato'], v), *linha] for linha in linhas_de(v, mes)]
                        continue
                    linhas += _linhas_por_cotacao(k, sid, v, x['sindicato'], linhas_de, mes, itens, [k['nome']])
        return ['Contrato', *CCT, *colunas, *(['Cotado no contrato'] if separa and itens == 'todos' else [])], linhas

    if tipo == 'vencimentos':
        linhas = []
        for v in sorted(atuais, key=lambda v: data_iso(v['vigencia_fim'])):
            usam = [k['nome'] for k in contratos
                    if any(c['id'] == v['id'] for x in k['vinculos'] for c in x['ccts'])]
            linhas.append([*_cct(unioes[v['sindicato_id']], v), v['data_base'],
                           (v['situacao'] or {}).get('texto', ''), ', '.join(usam)])
        return [*CCT, 'Data-base', 'Situação', 'Contratos que usam'], linhas

    linhas = []
    for s in sorted(sindicatos, key=lambda s: chave(s['apelido'])):
        if (not sindicato or s['id'] == sindicato) and not any(v['sindicato_id'] == s['id'] for v in convencoes):
            linhas.append(['Sindicato', s['apelido'], 'Nenhuma CCT cadastrada'])
    for v in atuais:
        alvo = f"{unioes[v['sindicato_id']]['apelido']}, {v['identificacao'] or v['registro_mte'] or 'sem apelido'}"
        if not v['identificacao']:
            linhas.append(['CCT', alvo, 'Sem apelido'])
        if v['situacao'] and v['situacao']['estado'] in ('vencida', 'proxima'):
            linhas.append(['CCT', alvo, v['situacao']['texto']])
        for b in v['conteudo']['beneficios']:
            if not b['valor'] and not b.get('percentual'):
                linhas.append(['CCT', alvo, f"Benefício sem valor: {b['beneficio']}"])
        for x in v['conteudo']['contribuicoes']:
            if x['devido_por'] == 'empregado' and not x.get('mes_desconto'):
                linhas.append(['CCT', alvo, f"Contribuição sem mês de desconto: {x['tipo']}"])
    for k in escolhidos:
        if k['ativo']:
            linhas += [['Contrato', k['nome'], p] for p in k['pendencias']]
    return ['Onde', 'Cadastro', 'O que falta ou exige atenção'], linhas


def para_tela(colunas, linhas, um_contrato=False):
    """Na tela, junta os dados da CCT numa coluna e tira o que não acrescenta. A planilha sai completa."""
    colunas = list(colunas)
    juntar = [colunas.index(n) for n in ('Registro MTE', 'Vigência') if 'CCT' in colunas and n in colunas]
    fora = set(juntar)
    if um_contrato and 'Contrato' in colunas:
        fora.add(colunas.index('Contrato'))
    fora |= {i for i in range(len(colunas)) if linhas and not any(str(linha[i] or '') for linha in linhas)}
    ficam = [i for i in range(len(colunas)) if i not in fora]
    saida = []
    for linha in linhas:
        saida.append([(linha[i], [linha[j] for j in juntar if linha[j]] if colunas[i] == 'CCT' else [])
                      for i in ficam])
    return [colunas[i] for i in ficam], saida


def assinatura(linhas) -> str:
    """Muda quando os itens da folha mudam; ignora a contagem de dias da situação da CCT."""
    base = sorted('|'.join(str(v) for i, v in enumerate(linha) if i != 3) for linha in linhas)
    return hashlib.sha256('\n'.join(base).encode()).hexdigest()


def planilha(colunas, linhas) -> bytes:
    """CSV que o Excel em português abre direto."""
    def seguro(valor):
        texto = str(valor or '')
        if re.fullmatch(r'-[\d.]+(,\d+)?', texto):     # número negativo não é fórmula
            return texto
        # Evita que um texto vindo da CCT seja executado como fórmula.
        return "'" + texto if texto.startswith(('=', '+', '-', '@', '\t', '\r')) else texto

    saida = io.StringIO()
    escritor = csv.writer(saida, delimiter=';', lineterminator='\r\n')
    escritor.writerow(colunas)
    escritor.writerows([seguro(v) for v in linha] for linha in linhas)
    return saida.getvalue().encode('utf-8-sig')
