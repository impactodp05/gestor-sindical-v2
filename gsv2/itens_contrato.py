"""Benefícios e adicionais que cada contrato realmente cota.

Por padrão tudo o que a CCT traz vale para o contrato. O que o usuário desmarca fica guardado como
"fora do contrato", por sindicato e item, e continua valendo quando a CCT é atualizada."""
from gsv2.dados import chave, valor_do_beneficio

TIPOS = {'beneficio': ('beneficios', 'Benefícios'), 'adicional': ('adicionais', 'Adicionais por função')}


def chave_do_item(tipo, x) -> str:
    if tipo == 'beneficio':
        return chave(x.get('beneficio'))
    return f"{chave(x.get('adicional'))}-{chave(x.get('quem_recebe'))}"


def carregar(c) -> dict:
    """{contrato_id: {(sindicato_id, tipo, item)}} do que ficou fora de cada contrato."""
    fora = {}
    for x in c.todos('SELECT contrato_id, sindicato_id, tipo, item FROM contrato_item_fora'):
        fora.setdefault(x['contrato_id'], set()).add((x['sindicato_id'], x['tipo'], x['item']))
    return fora


def usado(k, sindicato_id, tipo, x) -> bool:
    return (sindicato_id, tipo, chave_do_item(tipo, x)) not in k.get('fora', ())


def itens_do_contrato(k) -> list:
    """Todos os benefícios e adicionais das CCTs do contrato, com a marca de uso."""
    saida = []
    for v in (v for x in k['vinculos'] for v in x['ccts']):
        s = next(x['sindicato'] for x in k['vinculos'] if v in x['ccts'])
        for tipo, (secao, rotulo) in TIPOS.items():
            for x in v['conteudo'].get(secao) or []:
                nome = x.get('beneficio') if tipo == 'beneficio' else x.get('adicional')
                saida.append({'sindicato': s, 'cct': v, 'tipo': tipo, 'rotulo': rotulo, 'nome': nome,
                              'detalhe': x.get('quem_recebe', '') if tipo == 'adicional' else '',
                              'valor': valor_do_beneficio(x), 'clausula': x.get('clausula', ''),
                              'aguardando': bool(x.get('aguardando_exclusao')),
                              'valor_marca': f"{s['id']}:{tipo}:{chave_do_item(tipo, x)}",
                              'usado': usado(k, s['id'], tipo, x)})
    return saida


def gravar(c, contrato_id, itens, marcados) -> int:
    """Guarda como 'fora' o que não veio marcado. Devolve quantos itens ficaram fora."""
    c.executar('DELETE FROM contrato_item_fora WHERE contrato_id = ?', (contrato_id,))
    fora = {tuple(i['valor_marca'].split(':', 2)) for i in itens if i['valor_marca'] not in marcados}
    for sid, tipo, item in sorted(fora):
        c.executar('INSERT INTO contrato_item_fora (contrato_id, sindicato_id, tipo, item) VALUES (?, ?, ?, ?)',
                   (contrato_id, int(sid), tipo, item))
    return len(fora)
