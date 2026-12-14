"""Vínculo entre contratos e a CCT específica que cada um segue."""
from datetime import date

from gsv2 import itens_contrato
from gsv2.dados import anterior_de, chave, data_iso, situacao


def sucessora(cct, convencoes):
    """CCT mais nova, de mesmo sindicato e apelido, que substituiu a informada."""
    if not cct['substituida']:
        return None
    atual, vistas = cct, {cct['id']}
    while True:                       # atualizações registradas valem mais que o apelido
        proxima = next((v for v in convencoes if anterior_de(v) == atual['id'] and v['id'] not in vistas), None)
        if not proxima:
            break
        atual = proxima
        vistas.add(atual['id'])
    if atual is not cct:
        return atual
    grupo = [v for v in convencoes if v['sindicato_id'] == cct['sindicato_id']
             and chave(v['identificacao']) == chave(cct['identificacao'])]
    return max(grupo, key=lambda v: (data_iso(v['vigencia_inicio']), v['id']))


def prazo_do_contrato(k, prazo):
    """Situação do contrato pela data final; None se não informada."""
    if not data_iso(k['fim']):
        return None
    inicio = k['inicio'] if data_iso(k['inicio']) else '01/01/1900'
    return situacao(inicio, k['fim'], date.today(), prazo)


def montar(c, convencoes, prazo=60):
    """Contratos com os sindicatos, as CCTs escolhidas e o que precisa de atenção."""
    contratos = c.todos('SELECT * FROM contratos ORDER BY nome')
    sindicatos = {s['id']: s for s in c.todos('SELECT * FROM sindicatos')}
    unioes = c.todos('SELECT contrato_id, sindicato_id FROM contrato_sindicato')
    escolhas = c.todos('SELECT contrato_id, convencao_id FROM contrato_convencao')
    fora = itens_contrato.carregar(c)
    for k in contratos:
        ids = {x['convencao_id'] for x in escolhas if x['contrato_id'] == k['id']}
        k['vinculos'], k['pendencias'], k['pode_atualizar'] = [], [], False
        k['fora'] = fora.get(k['id'], set())
        for s in sorted((sindicatos[x['sindicato_id']] for x in unioes if x['contrato_id'] == k['id']),
                        key=lambda s: chave(s['apelido'])):
            ccts = [v for v in convencoes if v['id'] in ids and v['sindicato_id'] == s['id']]
            k['vinculos'].append({'sindicato': s, 'ccts': ccts})
            if not ccts:
                k['pendencias'].append(f"{s['apelido']}: escolher a CCT")
            for v in ccts:
                nome = v['nome_curto']
                if v['substituida']:
                    k['pode_atualizar'] = True
                    k['pendencias'].append(f'{nome}: há CCT nova')
                elif v['situacao'] and v['situacao']['estado'] == 'vencida':
                    k['pendencias'].append(f'{nome}: CCT vencida em {v["vigencia_fim"]}')
        if not k['vinculos']:
            k['pendencias'].append('Sem sindicato e CCT vinculados')
        k['prazo'] = prazo_do_contrato(k, prazo)
        if k['prazo'] and k['prazo']['estado'] == 'vencida':
            k['pendencias'].append(f"Contrato encerrado em {k['fim']}")
        elif k['prazo'] and k['prazo']['estado'] == 'proxima':
            k['pendencias'].append(f"Contrato termina em {k['fim']}")
    return contratos


VINCULOS = (('', 'Todas as CCTs'), ('ativos', 'De qualquer contrato ativo'), ('inativos', 'De qualquer contrato inativo'),
            ('todos', 'De qualquer contrato'))


def contrato_do_filtro(contratos, vinculo):
    """O contrato escolhido no filtro (o valor é o id dele); None se o filtro não for um contrato."""
    return next((k for k in contratos if str(k['id']) == str(vinculo)), None) if str(vinculo).isdigit() else None


def filtro_valido(contratos, vinculo) -> bool:
    return vinculo in dict(VINCULOS) or contrato_do_filtro(contratos, vinculo) is not None


def ccts_com_contrato(contratos, convencoes, situacao='todos') -> set:
    """Ids das CCTs escolhidas em algum contrato (ativos, inativos ou todos) ou num contrato específico (situacao
    com o id dele). Quando o contrato ainda aponta para uma CCT já substituída, a CCT nova que a substituiu também conta."""
    ids = set()
    unico = contrato_do_filtro(contratos, situacao)
    for k in contratos:
        if unico:
            if k is not unico:
                continue
        elif situacao != 'todos' and bool(k['ativo']) != (situacao == 'ativos'):
            continue
        for x in k['vinculos']:
            for v in x['ccts']:
                ids.add(v['id'])
                nova = sucessora(v, convencoes)
                if nova:
                    ids.add(nova['id'])
    return ids
