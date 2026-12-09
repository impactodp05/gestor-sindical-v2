"""Busca geral: sindicatos, CCTs, contratos, municípios, postos e cláusulas."""
import json

from gsv2.dados import chave

LIMITE = 30


def procurar(c, termo: str):
    """[(grupo, [(texto, detalhe, endereço)], há mais)] ignorando acentos e maiúsculas."""
    alvo = chave(termo)
    if len(alvo) < 2:
        return []

    def contem(*textos):
        return any(alvo in chave(t) for t in textos)

    apelidos, sindicatos = {}, []
    for s in c.todos('SELECT * FROM sindicatos ORDER BY apelido'):
        apelidos[s['id']] = s['apelido']
        if contem(s['apelido'], s['codigo_dominio'], s['cnpj']):
            sindicatos.append((s['apelido'], f"Código {s['codigo_dominio']}, CNPJ {s['cnpj']}",
                               f"/sindicatos/{s['id']}"))
    ccts, clausulas = [], []
    for v in c.todos('SELECT * FROM convencoes ORDER BY sindicato_id, ordem DESC'):
        dados = json.loads(v['dados'])
        nome = f"{apelidos[v['sindicato_id']]}, {dados.get('identificacao') or 'sem apelido'}"
        vigencia = f"{v['vigencia_inicio']} a {v['vigencia_fim']}"
        if contem(dados.get('identificacao', ''), v['registro_mte'], v['nome_completo']):
            ccts.append((nome, f"{v['registro_mte']} {vigencia}".strip(), f"/convencoes/{v['id']}"))
        for x in dados.get('clausulas', []):
            if contem(x['titulo']):
                clausulas.append((x['titulo'], f"{nome} ({vigencia}), cláusula {x['numero']}",
                                  f"/convencoes/{v['id']}/clausulas?n={x['numero']}"))
    contratos = [(k['nome'], ' '.join(x for x in (k['numero'], k['cliente']) if x),
                  f"/contratos/{k['id']}/ficha")
                 for k in c.todos('SELECT * FROM contratos ORDER BY nome')
                 if contem(k['nome'], k['numero'], k['cliente'])]
    municipios = [(f"{m['nome']}/{m['uf']}", '', f"/municipios/{m['id']}")
                  for m in c.todos('SELECT * FROM municipios ORDER BY uf, nome') if contem(m['nome'])]
    postos = [(p['dependencia'] or p['prefixo'], f"{p['contrato']}, prefixo {p['prefixo']}",
               f"/contratos/{p['contrato_id']}/postos")
              for p in c.todos('SELECT p.*, k.nome AS contrato FROM contrato_posto p '
                               'JOIN contratos k ON k.id = p.contrato_id ORDER BY k.nome, p.dependencia')
              if contem(p['dependencia'], p['prefixo'])]
    grupos = (('Sindicatos', sindicatos), ('Convenções', ccts), ('Contratos', contratos),
              ('Postos', postos), ('Municípios', municipios), ('Cláusulas', clausulas))
    return [(nome, itens[:LIMITE], len(itens) > LIMITE) for nome, itens in grupos if itens]
