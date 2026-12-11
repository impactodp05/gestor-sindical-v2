"""Busca geral: sindicatos, CCTs, contratos, municípios, postos e cláusulas."""
import json
from datetime import date

from gsv2.dados import chave, ler_conteudo, nomes_das_ccts, substituidas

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
    linhas = c.todos('SELECT * FROM convencoes ORDER BY sindicato_id, ordem DESC')
    for v in linhas:
        v['conteudo'] = ler_conteudo(v['dados'])
        v['identificacao'] = v['conteudo'].get('identificacao', '')
    antigas = substituidas(linhas, date.today())
    for v in linhas:
        v['substituida'] = v['id'] in antigas
    nomes = nomes_das_ccts(linhas, apelidos)
    for v in linhas:
        nome, estado = nomes[v['id']], 'Substituída' if v['substituida'] else ''
        if contem(v['identificacao'], v['registro_mte'], v['nome_completo']):
            ccts.append((nome, estado, f"/convencoes/{v['id']}"))
        for x in v['conteudo'].get('clausulas', []):
            if contem(x['titulo']):
                detalhe = f"{nome}{', substituída' if estado else ''}, cláusula {x['numero']}"
                clausulas.append((x['titulo'], detalhe, f"/convencoes/{v['id']}/clausulas?n={x['numero']}"))
    contratos = [(k['nome'], ' '.join(x for x in (k['numero'], k['cliente']) if x),
                  f"/contratos/{k['id']}/ficha")
                 for k in c.todos('SELECT * FROM contratos ORDER BY nome')
                 if contem(k['nome'], k['numero'], k['cliente'])]
    municipios = [(f"{m['nome']}/{m['uf']}", '', f"/municipios/{m['id']}")
                  for m in c.todos('SELECT * FROM municipios ORDER BY uf, nome') if contem(m['nome'], f"{m['nome']}/{m['uf']}")]
    postos = [(p['dependencia'] or p['prefixo'], f"{p['contrato']}, prefixo {p['prefixo']}",
               f"/contratos/{p['contrato_id']}/postos")
              for p in c.todos('SELECT p.*, k.nome AS contrato FROM contrato_posto p '
                               'JOIN contratos k ON k.id = p.contrato_id ORDER BY k.nome, p.dependencia')
              if contem(p['dependencia'], p['prefixo'])]
    grupos = (('Sindicatos', sindicatos), ('Convenções', ccts), ('Contratos', contratos),
              ('Postos', postos), ('Municípios', municipios), ('Cláusulas', clausulas))
    return [(nome, itens[:LIMITE], len(itens) > LIMITE) for nome, itens in grupos if itens]
