"""Relatórios: cada um vira uma lista de colunas e linhas, para tela, impressão ou planilha."""
import csv
import io

from gsv2.dados import chave, data_iso, meses_da_contribuicao

# código: (nome, usa filtro de contrato, usa filtro de mês)
TIPOS = {
    'beneficios': ('Benefícios por sindicato', False, False),
    'contribuicoes': ('Contribuições por sindicato', False, True),
    'pisos': ('Funções e salários por sindicato', False, False),
    'sindicatos_contrato': ('Sindicatos e CCTs por contrato', True, False),
    'beneficios_contrato': ('Benefícios por contrato', True, False),
    'contribuicoes_contrato': ('Contribuições por contrato', True, True),
    'pisos_contrato': ('Funções e salários por contrato', True, False),
    'vencimentos': ('Vencimentos e datas-base', False, False),
    'pendencias': ('Pendências a resolver', False, False),
}
CCT = ('Sindicato', 'CCT', 'Registro MTE', 'Vigência')


def _cct(s, v):
    return [s['apelido'], v['identificacao'] or 'Sem apelido', v['registro_mte'],
            f"{v['vigencia_inicio']} a {v['vigencia_fim']}"]


def _beneficios(v, mes):
    for b in v['conteudo']['beneficios']:
        yield [b['beneficio'], b['valor'], 'Empresa' if b.get('pago_pela_empresa') else '',
               b.get('parcela_empregado', ''), b.get('carga_horaria', ''), b.get('clausula', '')]


def _contribuicoes(v, mes):
    for x in v['conteudo']['contribuicoes']:
        if mes and str(mes) not in {str(m) for m in meses_da_contribuicao(x)}:
            continue
        yield [x['tipo'], x['devido_por'].capitalize(), x['valor'], x.get('percentual', ''),
               x.get('mes_desconto', ''), x.get('vencimento', ''), x.get('clausula', '')]


def _pisos(v, mes):
    for f in v['conteudo']['funcoes']:
        yield [f['funcao'], f.get('cbo', ''), f['salario']]


DETALHES = {
    'beneficios': (('Benefício', 'Valor (R$)', 'Custeio', 'Desconto do empregado', 'Carga horária', 'Cláusula'),
                   _beneficios),
    'contribuicoes': (('Contribuição', 'Devida por', 'Valor (R$)', '%', 'Mês do desconto', 'Vencimento',
                       'Cláusula'), _contribuicoes),
    'pisos': (('Função', 'CBO', 'Salário (R$)'), _pisos),
}


def gerar(tipo, sindicatos, convencoes, contratos, sindicato=0, contrato=0, mes=0):
    """`convencoes` já traz 'substituida' e 'situacao'; `contratos` já filtrados por situação."""
    unioes = {s['id']: s for s in sindicatos}
    atuais = sorted((v for v in convencoes if not v['substituida'] and (not sindicato or v['sindicato_id'] == sindicato)),
                    key=lambda v: (chave(unioes[v['sindicato_id']]['apelido']), chave(v['identificacao'])))
    escolhidos = [k for k in contratos if (not contrato or k['id'] == contrato)
                  and (not sindicato or any(x['sindicato']['id'] == sindicato for x in k['vinculos']))]
    base = tipo.replace('_contrato', '')

    if tipo in DETALHES:
        colunas, linhas_de = DETALHES[tipo]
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
        colunas, linhas_de = DETALHES[base]
        linhas = []
        for k in escolhidos:
            for x in k['vinculos']:
                if sindicato and x['sindicato']['id'] != sindicato:
                    continue
                for v in x['ccts']:
                    linhas += [[k['nome'], *_cct(x['sindicato'], v), *linha] for linha in linhas_de(v, mes)]
        return ['Contrato', *CCT, *colunas], linhas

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
            if not b['valor']:
                linhas.append(['CCT', alvo, f"Benefício sem valor: {b['beneficio']}"])
        for x in v['conteudo']['contribuicoes']:
            if x['devido_por'] == 'empregado' and not x.get('mes_desconto'):
                linhas.append(['CCT', alvo, f"Contribuição sem mês de desconto: {x['tipo']}"])
    for k in escolhidos:
        if k['ativo']:
            linhas += [['Contrato', k['nome'], p] for p in k['pendencias']]
    return ['Onde', 'Cadastro', 'O que falta ou exige atenção'], linhas


def planilha(colunas, linhas) -> bytes:
    """CSV que o Excel em português abre direto."""
    def seguro(valor):
        texto = str(valor or '')
        # Evita que um texto vindo da CCT seja executado como fórmula.
        return "'" + texto if texto.startswith(('=', '+', '-', '@', '\t', '\r')) else texto

    saida = io.StringIO()
    escritor = csv.writer(saida, delimiter=';', lineterminator='\r\n')
    escritor.writerow(colunas)
    escritor.writerows([seguro(v) for v in linha] for linha in linhas)
    return saida.getvalue().encode('utf-8-sig')
