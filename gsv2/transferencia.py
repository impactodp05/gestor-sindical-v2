"""Exportar sindicatos com as CCTs para um arquivo e importar esse arquivo em outra empresa.

Vão no arquivo o cadastro do sindicato e, de cada CCT, o que está gravado: cláusulas, funções,
benefícios, contribuições, base territorial, termos aditivos e o histórico de atualizações.
Contratos e postos são da empresa e não vão. O PDF original nunca foi guardado, então também não vai.
"""
import json
import re
from datetime import datetime, timezone

from gsv2 import dados as d

FORMATO = 'gestor-sindical-v2/sindicatos'
VERSAO = 1
LIMITE = 15 * 1024 * 1024
LIMITE_SINDICATOS = 500
LIMITE_CCTS = 200                   # por sindicato

CAMPOS_TEXTO = ('nome_completo', 'registro_mte', 'vigencia_inicio', 'vigencia_fim', 'data_base')
LISTAS = {'funcoes': d.CAMPOS_FUNCAO, 'beneficios': d.CAMPOS_BENEFICIO, 'adicionais': d.CAMPOS_ADICIONAL, 'contribuicoes': d.CAMPOS_CONTRIBUICAO,
          'clausulas': (), 'partes': (), 'aditivos': (), 'avisos': ()}
# Ficam fora do arquivo: dados de trabalho da tela de revisão.
FORA = ('sindicato', 'sindicato_id', 'convencao_id', 'substitui', 'mover_contratos', 'validacao')
_ESCALAR = (str, int, float, bool, type(None))


def _sem_dados_da_empresa(conteudo: dict) -> dict:
    """Tira do histórico de atualização o que é da empresa de origem (nomes de contratos)."""
    conteudo = {k: v for k, v in conteudo.items() if k not in FORA}
    passo = conteudo.get('atualizacao')
    if isinstance(passo, dict):
        conteudo['atualizacao'] = {**passo, 'contratos': [], 'mover_ao_iniciar': False}
    return conteudo


def exportar(c, ids, empresa='') -> dict:
    """Pacote com os sindicatos escolhidos e todas as CCTs de cada um (inclusive as anteriores)."""
    pacote = {'formato': FORMATO, 'versao': VERSAO,
              'gerado_em': datetime.now(timezone.utc).isoformat(timespec='seconds'),
              'origem': empresa, 'sindicatos': []}
    for sid in sorted(set(ids)):
        s = c.um('SELECT * FROM sindicatos WHERE id = ?', (sid,))
        if not s:
            continue
        ccts = []
        for v in c.todos('SELECT * FROM convencoes WHERE sindicato_id = ? ORDER BY ordem, id', (sid,)):
            ccts.append({'id': v['id'], **{k: v[k] for k in CAMPOS_TEXTO},
                         'dados': _sem_dados_da_empresa(json.loads(v['dados']))})
        pacote['sindicatos'].append({k: s[k] for k in ('codigo_dominio', 'apelido', 'cnpj')} | {'ccts': ccts})
    return pacote


def nome_do_arquivo(pacote) -> str:
    n = len(pacote['sindicatos'])
    carimbo = datetime.now().strftime('%Y%m%d_%H%M%S')
    return f'sindicatos_{n}_{carimbo}.json'


# ---------------------------------------------------------------- leitura do arquivo enviado
def _erro(texto):
    return ValueError(f'O arquivo não pode ser importado: {texto}')


def _conferir_cct(v, onde):
    if not isinstance(v, dict) or not isinstance(v.get('dados'), dict):
        raise _erro(f'CCT sem dados em {onde}.')
    conteudo = dict(v['dados'])
    for campo in CAMPOS_TEXTO:
        valor = conteudo.get(campo, v.get(campo, ''))
        if not isinstance(valor, str):
            raise _erro(f'campo {campo} inválido em {onde}.')
        conteudo[campo] = valor
    for campo in ('identificacao', 'categoria'):
        if not isinstance(conteudo.get(campo, ''), str):
            raise _erro(f'campo {campo} inválido em {onde}.')
    municipios = conteudo.get('municipios', [])
    if not isinstance(municipios, list) or not all(isinstance(m, str) for m in municipios):
        raise _erro(f'base territorial inválida em {onde}.')
    for lista, campos in LISTAS.items():
        itens = conteudo.get(lista, [])
        if not isinstance(itens, list):
            raise _erro(f'{lista} inválido em {onde}.')
        if campos:
            if not all(isinstance(x, dict) for x in itens):
                raise _erro(f'{lista} inválido em {onde}.')
            itens = [{**{k: '' for k in campos}, **x} for x in itens]
            if any(not isinstance(x[k], _ESCALAR) for x in itens for k in campos):
                raise _erro(f'{lista} inválido em {onde}.')
        conteudo[lista] = itens
    if any(not isinstance(x, dict) or not isinstance(x.get('numero'), (int, str)) for x in conteudo['clausulas']):
        raise _erro(f'cláusulas inválidas em {onde}.')
    if any(not isinstance(x, dict) for x in conteudo['aditivos']):
        raise _erro(f'termos aditivos inválidos em {onde}.')
    passo = conteudo.get('atualizacao')
    if passo is not None and not isinstance(passo, dict):
        raise _erro(f'histórico de atualização inválido em {onde}.')
    conteudo = d.padronizar_conteudo(_sem_dados_da_empresa(conteudo))
    erros = d.erros_da_convencao(conteudo)
    if erros:
        raise _erro(f'{onde}: {erros[0]}')
    origem = v.get('id')
    return {'id': origem if isinstance(origem, int) else None, 'dados': conteudo}


def ler(conteudo: bytes) -> dict:
    """Confere o arquivo inteiro antes de mostrar qualquer coisa. Recusa o que não foi gerado pelo sistema."""
    if len(conteudo) > LIMITE:
        raise ValueError('O arquivo passa de 15 MB.')
    try:
        pacote = json.loads(conteudo.decode('utf-8-sig'))
    except (UnicodeDecodeError, ValueError):
        raise ValueError('O arquivo enviado não é uma exportação de sindicatos do Gestor Sindical.') from None
    if not isinstance(pacote, dict) or pacote.get('formato') != FORMATO:
        raise ValueError('O arquivo enviado não é uma exportação de sindicatos do Gestor Sindical.')
    if pacote.get('versao') != VERSAO:
        raise ValueError('Este arquivo foi gerado por outra versão do sistema e não pode ser lido.')
    lista = pacote.get('sindicatos')
    if not isinstance(lista, list) or not lista:
        raise _erro('nenhum sindicato no arquivo.')
    if len(lista) > LIMITE_SINDICATOS:
        raise _erro(f'mais de {LIMITE_SINDICATOS} sindicatos.')
    saida = []
    for i, s in enumerate(lista, 1):
        if not isinstance(s, dict):
            raise _erro(f'sindicato {i} inválido.')
        cad = {k: d.maiusculas(s.get(k) if isinstance(s.get(k), str) else '', 80)
               for k in ('codigo_dominio', 'apelido', 'cnpj')}
        onde = cad['apelido'] or f'sindicato {i}'
        if not (cad['codigo_dominio'] and cad['apelido']) or not d.cnpj_valido(cad['cnpj']):
            raise _erro(f'cadastro incompleto ou CNPJ inválido em {onde}.')
        cad['cnpj'] = d.formatar_cnpj(cad['cnpj'])
        ccts = s.get('ccts', [])
        if not isinstance(ccts, list) or len(ccts) > LIMITE_CCTS:
            raise _erro(f'lista de CCTs inválida em {onde}.')
        cad['ccts'] = [_conferir_cct(v, f'{onde}, CCT {j}') for j, v in enumerate(ccts, 1)]
        saida.append(cad)
    origem = pacote.get('origem') if isinstance(pacote.get('origem'), str) else ''
    return {'origem': d.limpar(origem, 120), 'sindicatos': saida}


# ---------------------------------------------------------------- conferência com o que já existe
def _mesma_cct(v, existentes):
    """A CCT do arquivo que já está cadastrada: pelo registro no MTE ou, sem registro, pelo apelido e período."""
    dados = v['dados']
    for e in existentes:
        if dados['registro_mte'] and dados['registro_mte'] == e['registro_mte']:
            return e
        if (not dados['registro_mte'] and d.chave(dados.get('identificacao', '')) == d.chave(e['identificacao'])
                and dados['vigencia_inicio'] == e['vigencia_inicio'] and dados['vigencia_fim'] == e['vigencia_fim']):
            return e
    return None


def _existentes(c, sid):
    linhas = c.todos('SELECT id, registro_mte, vigencia_inicio, vigencia_fim, dados FROM convencoes '
                     'WHERE sindicato_id = ?', (sid,))
    for e in linhas:
        e['identificacao'] = json.loads(e.pop('dados')).get('identificacao', '')
    return linhas


def duplicidades(c, cad, ignorar=0) -> list:
    """Sindicatos já cadastrados que repetem o código Domínio, o apelido ou o CNPJ de cad.
    O apelido é comparado sem acento, caixa, pontuação e espaços. Devolve uma frase por campo repetido."""
    achados = []
    linhas = c.todos('SELECT id, codigo_dominio, apelido, cnpj FROM sindicatos WHERE id <> ?', (ignorar or 0,))
    testes = (('codigo_dominio', 'o código Domínio', lambda x: d.chave(x)),
              ('apelido', 'o apelido', lambda x: d.chave(x)),
              ('cnpj', 'o CNPJ', lambda x: re.sub(r'\D', '', x or '')))
    for campo, nome, norma in testes:
        valor = norma(cad.get(campo))
        if not valor:
            continue
        outro = next((s for s in linhas if norma(s[campo]) == valor), None)
        if outro:
            achados.append({'campo': campo, 'id': outro['id'], 'apelido': outro['apelido'],
                            'texto': f"{nome[0].upper()}{nome[1:]} {cad.get(campo)} já é usado por "
                                     f"{outro['apelido']} (código {outro['codigo_dominio']}, CNPJ {outro['cnpj']})."})
    return achados


def planejar(c, pacote) -> list:
    """Para cada sindicato do arquivo: novo, já cadastrado (só as CCTs que faltam entram) ou impedido."""
    plano, vistos = [], {'cnpj': set(), 'codigo_dominio': set(), 'apelido': set()}
    for i, s in enumerate(pacote['sindicatos']):
        item = {'indice': i, 'apelido': s['apelido'], 'cnpj': s['cnpj'], 'codigo_dominio': s['codigo_dominio'],
                'ccts': [], 'novas': 0, 'iguais': 0, 'situacao': 'novo', 'motivo': '', 'destino': None}
        atual = c.um('SELECT id, apelido FROM sindicatos WHERE cnpj = ?', (s['cnpj'],))
        existentes = []
        chaves = {'cnpj': s['cnpj'], 'codigo_dominio': d.chave(s['codigo_dominio']), 'apelido': d.chave(s['apelido'])}
        nomes = {'cnpj': 'CNPJ', 'codigo_dominio': 'Código Domínio', 'apelido': 'Apelido'}
        repetidos = [f"{nomes[k]} {s[k]} repetido no próprio arquivo." for k in ('codigo_dominio', 'apelido', 'cnpj')
                     if chaves[k] in vistos[k]]
        if repetidos:
            item.update(situacao='impedido', motivo=' '.join(repetidos))
        elif atual:
            item.update(situacao='existente', destino={'id': atual['id'], 'apelido': atual['apelido']})
            existentes = _existentes(c, atual['id'])
        else:
            outros = duplicidades(c, s)
            if outros:
                item.update(situacao='impedido', motivo=' '.join(x['texto'] for x in outros))
        for k, v in chaves.items():
            vistos[k].add(v)
        for v in s['ccts']:
            ja = _mesma_cct(v, existentes)
            item['iguais' if ja else 'novas'] += 1
            item['ccts'].append({'apelido': v['dados'].get('identificacao', ''),
                                 'registro': v['dados']['registro_mte'],
                                 'vigencia': f"{v['dados']['vigencia_inicio']} a {v['dados']['vigencia_fim']}",
                                 'ja_existe': bool(ja)})
        if item['situacao'] == 'existente' and not item['novas']:
            item.update(situacao='sem_novidade', motivo='Todas as CCTs do arquivo já estão cadastradas.')
        plano.append(item)
    return plano


def importar(c, pacote, indices, gravar_sindicato, gravar_cct) -> list:
    """Grava os sindicatos escolhidos. Devolve um resumo por sindicato.

    gravar_sindicato(c, cadastro) -> id; gravar_cct(c, sid, dados) -> id (ValueError quando não cabe)."""
    resumo = []
    plano = {p['indice']: p for p in planejar(c, pacote)}
    for i in sorted(set(indices)):
        p = plano.get(i)
        if not p or p['situacao'] in ('impedido', 'sem_novidade'):
            continue
        s = pacote['sindicatos'][i]
        if p['destino']:
            sid, novo = p['destino']['id'], False
        else:
            sid, novo = gravar_sindicato(c, {k: s[k] for k in ('codigo_dominio', 'apelido', 'cnpj')}), True
        existentes = _existentes(c, sid)
        ids = {}                # id no arquivo -> id gravado aqui
        incluidas, puladas = [], []
        ordem = sorted(s['ccts'], key=lambda v: (d.data_iso(v['dados']['vigencia_inicio']), v['id'] or 0))
        for v in ordem:
            ja = _mesma_cct(v, existentes)
            if ja:
                if v['id'] is not None:
                    ids[v['id']] = ja['id']
                continue
            dados = json.loads(json.dumps(v['dados']))
            passo = dados.get('atualizacao')
            if passo:
                passo['anterior_id'] = ids.get(passo.get('anterior_id'))     # sem a anterior, fica sem vínculo
            nome = f"{dados.get('identificacao') or 'sem apelido'} ({dados['vigencia_inicio']} a {dados['vigencia_fim']})"
            try:
                cid = gravar_cct(c, sid, dados)
            except ValueError as e:
                puladas.append(f'{nome}: {e}')
                continue
            if v['id'] is not None:
                ids[v['id']] = cid
            existentes.append({'id': cid, 'registro_mte': dados['registro_mte'],
                               'vigencia_inicio': dados['vigencia_inicio'], 'vigencia_fim': dados['vigencia_fim'],
                               'identificacao': dados.get('identificacao', '')})
            incluidas.append(nome)
        resumo.append({'sid': sid, 'apelido': s['apelido'] if novo else p['destino']['apelido'], 'novo': novo,
                       'incluidas': incluidas, 'puladas': puladas, 'iguais': p['iguais']})
    return resumo
