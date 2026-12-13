"""Comparação entre uma CCT e a que a substitui."""
import hashlib
import json
import re
from difflib import SequenceMatcher

from gsv2.dados import FORMAS_PAGAMENTO, PAGAMENTOS, chave, com_pct, meses_do_texto, sem_acento, valor_e_teto

CAMPOS_GERAIS = (('nome_completo', 'Nome completo'), ('registro_mte', 'Registro no MTE'),
                 ('vigencia_inicio', 'Início da vigência'), ('vigencia_fim', 'Fim da vigência'),
                 ('data_base', 'Data-base'))
# Por seção: campo com o nome do item, o que identifica o mesmo item nas duas e o que é comparado.
# O número da cláusula fica de fora, porque costuma mudar de um ano para o outro.
SECOES = {
    'beneficios': {'nome': 'beneficio', 'chave': ('beneficio',), 'campos': (
        ('valor', 'Valor'), ('percentual', 'Percentual'), ('periodicidade', 'Valor por'),
        ('pagamento', 'Pago'), ('forma_pagamento', 'Forma de pagamento'), ('meses_pagamento', 'Meses de pagamento'),
        ('data_limite', 'Pagamento até'), ('parcela_empregado', 'Desconto do empregado'),
        ('carga_horaria', 'Carga horária'))},
    'adicionais': {'nome': 'adicional', 'chave': ('adicional', 'quem_recebe'), 'campos': (
        ('valor', 'Valor'), ('percentual', 'Percentual'), ('base', 'Base de cálculo'),
        ('quem_recebe', 'Quem recebe'))},
    'contribuicoes': {'nome': 'tipo', 'chave': ('tipo', 'devido_por'), 'campos': (
        ('filiados', 'Desconta de filiados'), ('valor', 'Valor'), ('percentual', 'Percentual'), ('teto', 'Teto do desconto'), ('mes_desconto', 'Mês do desconto'),
        ('vencimento', 'Vencimento'))},
    'funcoes': {'nome': 'funcao', 'chave': ('funcao',), 'campos': (('salario', 'Salário'), ('cbo', 'CBO'))},
}
SEMELHANCA_MINIMA = 0.6


def _ler(item, campo):
    """Valor e teto da contribuição pela regra atual, para gravações antigas e novas se compararem."""
    if campo in ('valor', 'teto') and 'devido_por' in item:
        return valor_e_teto(item)[campo == 'teto']
    return item.get(campo)


def _texto(valor):
    return ' '.join(sem_acento(str(valor or '')).split())


def _igual(campo, a, b):
    if campo in ('pagamento', 'meses_pagamento') and (a is None or b is None):
        return True             # gravação anterior a estes campos
    if campo in ('mes_desconto', 'meses_pagamento'):
        ma, mb = meses_do_texto(a or ''), meses_do_texto(b or '')
        if ma or mb:
            return ma == mb
    return _texto(a) == _texto(b)


def _mostrar(campo, valor):
    if campo == 'percentual' and valor:
        return com_pct(valor)
    if campo == 'filiados':
        return {'sim': 'Sim', 'nao': 'Não'}.get(valor, 'Não informado')
    if campo == 'periodicidade':
        return {'dia': 'Dia', 'mes': 'Mês'}.get(valor, 'Não informado')
    if campo == 'forma_pagamento':
        return FORMAS_PAGAMENTO.get(valor, 'Não informado')
    if campo == 'pagamento':
        return PAGAMENTOS.get(valor, 'Não informado')
    return str(valor or '') or 'Não informado'


def _numero(texto):
    achado = re.fullmatch(r'\s*(?:R\$)?\s*(\d{1,3}(?:\.\d{3})*|\d+)(,\d+)?\s*', str(texto or ''))
    return float(achado[1].replace('.', '') + (achado[2] or '').replace(',', '.')) if achado else None


def _variacao(a, b):
    x, y = _numero(a), _numero(b)
    if not x or y is None:
        return ''
    return f'{(y - x) * 100 / x:+.2f}%'.replace('.', ',')


def _parear(antigos, novos, spec):
    """Índice do item antigo de cada item novo (ou None). Primeiro os idênticos, depois pela ordem."""
    def grupo(item):
        return tuple(chave(item.get(c, '')) for c in spec['chave'])

    def identico(a, b):
        return all(_igual(c, _ler(a, c), _ler(b, c)) for c, _ in spec['campos'])

    par, usados = [None] * len(novos), set()
    for exigir in (True, False):
        for i, novo in enumerate(novos):
            if par[i] is not None:
                continue
            for j, antigo in enumerate(antigos):
                if j not in usados and grupo(antigo) == grupo(novo) and (not exigir or identico(antigo, novo)):
                    par[i] = j
                    usados.add(j)
                    break
    return par


def _secao(antigos, novos, spec):
    par = _parear(antigos, novos, spec)
    marcas, alterados, incluidos = [], [], []
    for item, j in zip(novos, par):
        nome = item.get(spec['nome'], '')
        if j is None:
            marcas.append({'estado': 'novo', 'campos': []})
            incluidos.append(_resumir(item, spec))
            continue
        campos = [{'rotulo': rotulo, 'antes': _mostrar(c, _ler(antigos[j], c)), 'depois': _mostrar(c, _ler(item, c)),
                   'variacao': _variacao(_ler(antigos[j], c), _ler(item, c)) if c in ('valor', 'salario') else ''}
                  for c, rotulo in spec['campos'] if not _igual(c, _ler(antigos[j], c), _ler(item, c))]
        marcas.append({'estado': 'alterado' if campos else '', 'campos': campos})
        if campos:
            alterados.append({'nome': nome, 'campos': campos})
    removidos = [{**_resumir(a, spec), 'marca': marca_do_item(a)} for j, a in enumerate(antigos) if j not in par]
    return {'novos': incluidos, 'alterados': alterados, 'removidos': removidos, 'marcas': marcas}


def marca_do_item(item) -> str:
    """Identifica um item da CCT anterior pela forma como estava gravado."""
    limpo = {k: v for k, v in item.items() if k != 'aguardando_exclusao'}
    return hashlib.sha256(json.dumps(limpo, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:12]


def sobras(antiga, nova, nome):
    """Itens da CCT antiga sem correspondente na nova, para ficarem aguardando validação."""
    antigos = antiga.get(nome, [])
    pareados = set(_parear(antigos, nova.get(nome, []), SECOES[nome]))
    return [a for j, a in enumerate(antigos) if j not in pareados]


def _resumir(item, spec):
    detalhes = [f'{rotulo}: {_mostrar(c, _ler(item, c))}' for c, rotulo in spec['campos'] if _ler(item, c)]
    nome = item.get(spec['nome'], '')
    if spec['nome'] == 'tipo':
        nome += ' (empresa)' if item.get('devido_por') == 'empresa' else ' (empregado)'
    return {'nome': nome, 'detalhes': '; '.join(detalhes)}


def _clausulas(antigas, novas):
    if not antigas or not novas:
        return None             # cadastro manual não tem texto de cláusulas para comparar
    par, usadas = [None] * len(novas), set()
    for i, nova in enumerate(novas):
        iguais = [j for j, a in enumerate(antigas) if j not in usadas and chave(a['titulo']) == chave(nova['titulo'])]
        if iguais:
            par[i] = next((j for j in iguais if _texto(antigas[j]['texto']) == _texto(nova['texto'])), iguais[0])
            usadas.add(par[i])
    for i, nova in enumerate(novas):            # título reescrito: procura pelo texto parecido
        if par[i] is not None:
            continue
        melhor, nota = None, SEMELHANCA_MINIMA
        for j, antiga in enumerate(antigas):
            if j in usadas:
                continue
            m = SequenceMatcher(None, _texto(antiga['texto']).split(), _texto(nova['texto']).split(), autojunk=False)
            if m.real_quick_ratio() >= nota and m.quick_ratio() >= nota and m.ratio() >= nota:
                melhor, nota = j, m.ratio()
        if melhor is not None:
            par[i] = melhor
            usadas.add(melhor)

    def rotulo(x):
        return {'numero': x['numero'], 'titulo': x['titulo'], 'texto': x['texto']}

    marcas, alteradas, incluidas = [], [], []
    for nova, j in zip(novas, par):
        if j is None:
            marcas.append({'estado': 'novo', 'antes': None})
            incluidas.append(rotulo(nova))
        elif (_texto(antigas[j]['texto']) != _texto(nova['texto'])
              or chave(antigas[j]['titulo']) != chave(nova['titulo'])):
            marcas.append({'estado': 'alterado', 'antes': rotulo(antigas[j])})
            alteradas.append({**rotulo(nova), 'antes': rotulo(antigas[j])})
        else:
            marcas.append({'estado': '', 'antes': None})
    return {'novos': incluidas, 'alterados': alteradas, 'marcas': marcas,
            'removidos': [rotulo(a) for j, a in enumerate(antigas) if j not in usadas]}


def comparar(antiga: dict, nova: dict) -> dict:
    gerais = {campo: {'rotulo': rotulo, 'antes': antiga.get(campo) or 'Não informado',
                      'depois': nova.get(campo) or 'Não informado'}
              for campo, rotulo in CAMPOS_GERAIS if not _igual(campo, antiga.get(campo), nova.get(campo))}
    antes = {chave(m): m for m in antiga.get('municipios', [])}
    depois = {chave(m): m for m in nova.get('municipios', [])}
    saida = {'gerais': gerais,
             'municipios': {'novos': [m for k, m in depois.items() if k not in antes],
                            'removidos': [m for k, m in antes.items() if k not in depois]},
             'clausulas': _clausulas(antiga.get('clausulas', []), nova.get('clausulas', []))}
    for nome, spec in SECOES.items():
        saida[nome] = _secao(antiga.get(nome, []), nova.get(nome, []), spec)
    return saida


def para_historico(resultado: dict) -> dict:
    """O que fica gravado na atualização: sem os textos das cláusulas, que continuam nas duas CCTs."""
    saida = {'gerais': list(resultado['gerais'].values()), 'municipios': resultado['municipios']}
    for nome in SECOES:
        saida[nome] = {k: resultado[nome][k] for k in ('novos', 'alterados', 'removidos')}
    clausulas = resultado['clausulas']
    saida['clausulas'] = clausulas and {
        k: [f"{x['numero']}. {x['titulo']}" for x in clausulas[k]] for k in ('novos', 'alterados', 'removidos')}
    return saida


def contagem(resultado: dict) -> str:
    """Frase curta para a lista de histórico do sistema."""
    partes = []
    for nome, rotulo in (('beneficios', 'benefícios'), ('adicionais', 'adicionais'), ('contribuicoes', 'contribuições'),
                         ('funcoes', 'funções'), ('clausulas', 'cláusulas')):
        x = resultado.get(nome)
        if x and any(x[k] for k in ('novos', 'alterados', 'removidos')):
            partes.append(f"{rotulo} +{len(x['novos'])} ~{len(x['alterados'])} -{len(x['removidos'])}")
    return ', '.join(partes) or 'sem mudanças nos itens'
