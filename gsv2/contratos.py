"""Vínculo entre contratos e a CCT específica que cada um segue."""
from datetime import date

from gsv2.dados import chave, data_iso, situacao


def sucessora(cct, convencoes):
    """CCT mais nova, de mesmo sindicato e apelido, que substituiu a informada."""
    if not cct['substituida']:
        return None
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
    por_id = {v['id']: v for v in convencoes}
    unioes = c.todos('SELECT contrato_id, sindicato_id FROM contrato_sindicato')
    escolhas = c.todos('SELECT contrato_id, convencao_id FROM contrato_convencao')
    for k in contratos:
        ids = {x['convencao_id'] for x in escolhas if x['contrato_id'] == k['id']}
        k['vinculos'], k['pendencias'], k['pode_atualizar'] = [], [], False
        for s in sorted((sindicatos[x['sindicato_id']] for x in unioes if x['contrato_id'] == k['id']),
                        key=lambda s: chave(s['apelido'])):
            ccts = [v for v in convencoes if v['id'] in ids and v['sindicato_id'] == s['id']]
            k['vinculos'].append({'sindicato': s, 'ccts': ccts})
            if not ccts:
                k['pendencias'].append(f"{s['apelido']}: escolher a CCT")
            for v in ccts:
                nome = f"{s['apelido']}, {v['identificacao'] or 'sem apelido'}"
                if v['substituida']:
                    k['pode_atualizar'] = True
                    nova = sucessora(por_id[v['id']], convencoes)
                    k['pendencias'].append(f"{nome}: há CCT nova ({nova['vigencia_inicio']} a {nova['vigencia_fim']})")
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
