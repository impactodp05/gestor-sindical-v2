"""Conteúdo das CCTs para listas, buscas e relatórios, sem o texto das cláusulas.

As telas de lista precisam do conteúdo de todas as CCTs, mas não do texto das cláusulas, que é
quase todo o tamanho gravado. Aqui cada CCT só é baixada do banco quando muda: o banco informa a
marca (md5) do conteúdo gravado e a versão leve fica guardada em memória, em texto compacto.
"""
import json
import threading

from gsv2.dados import ler_conteudo

COLUNAS = ('id, sindicato_id, nome_completo, registro_mte, vigencia_inicio, vigencia_fim, data_base, '
           'ordem, busca, criado_em, md5(dados) AS marca')
_LOTE = 50
# No PostgreSQL o texto das cláusulas já é retirado no banco, para não trafegar (e mantém a ordem dos campos).
_LEVE_NO_BANCO = '''(SELECT json_object_agg(d.key, CASE
    WHEN d.key = 'clausulas' AND json_typeof(d.value) = 'array' THEN COALESCE((
        SELECT json_agg(json_build_object('numero', x.v -> 'numero', 'ordinal', x.v -> 'ordinal',
                                          'titulo', x.v -> 'titulo', 'grupo', x.v -> 'grupo') ORDER BY x.n)
        FROM json_array_elements(d.value) WITH ORDINALITY AS x(v, n)), '[]'::json)
    ELSE d.value END)::text FROM json_each(convencoes.dados::json) AS d)'''
_guardados = {}            # (banco, id) -> (marca, conteúdo leve em JSON)
_trava = threading.Lock()


def leve(conteudo: dict) -> dict:
    """O conteúdo sem o texto das cláusulas (ficam número, título e grupo)."""
    return {**conteudo, 'clausulas': [{k: x.get(k) for k in ('numero', 'ordinal', 'titulo', 'grupo')}
                                      for x in conteudo.get('clausulas') or []]}


def convencoes(c, where='', parametros=(), ordem='ordem DESC, id DESC'):
    """Linhas de convencoes (sem a coluna dados) com 'conteudo' leve. Cada chamada devolve cópias
    novas, que podem ser alteradas à vontade."""
    linhas = c.todos(f'SELECT {COLUNAS} FROM convencoes {where} ORDER BY {ordem}', parametros)
    origem = getattr(c, 'origem', '')
    with _trava:
        faltam = [v['id'] for v in linhas if _guardados.get((origem, v['id']), ('',))[0] != v['marca']]
    coluna = _LEVE_NO_BANCO if getattr(c, 'postgres', False) else 'dados'
    for i in range(0, len(faltam), _LOTE):
        lote = faltam[i:i + _LOTE]
        marcas = ', '.join('?' * len(lote))
        for x in c.todos(f'SELECT id, md5(dados) AS marca, {coluna} AS dados FROM convencoes WHERE id IN ({marcas})', lote):
            texto = json.dumps(leve(ler_conteudo(x['dados'])), ensure_ascii=False, separators=(',', ':'))
            with _trava:
                _guardados[(origem, x['id'])] = (x['marca'], texto)
    with _trava:
        textos = {v['id']: _guardados.get((origem, v['id'])) for v in linhas}
        if not where:           # lista completa: esquece as CCTs que deixaram de existir
            existem = set(textos)
            for k in [k for k in _guardados if k[0] == origem and k[1] not in existem]:
                del _guardados[k]
    saida = []
    for v in linhas:
        guardado = textos[v['id']]
        if not guardado:        # excluída entre uma consulta e outra
            continue
        v['conteudo'] = json.loads(guardado[1])
        v.pop('marca', None)
        saida.append(v)
    return saida


def esquecer(origem=None):
    """Apaga o que está guardado (de um banco ou de todos)."""
    with _trava:
        for k in [k for k in _guardados if origem is None or k[0] == origem]:
            del _guardados[k]
