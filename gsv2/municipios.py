"""Cadastro de municípios: base do IBGE e vínculo com as convenções."""
import gzip
import json
import urllib.request

from gsv2.dados import chave, separar_municipio

URL_IBGE = 'https://servicodados.ibge.gov.br/api/v1/localidades/municipios'
MINIMO = 5500          # o Brasil tem cerca de 5.570; menos que isso é arquivo incompleto
LIMITE = 12 * 1024 * 1024


def baixar_ibge() -> bytes:
    pedido = urllib.request.Request(URL_IBGE, headers={'User-Agent': 'GestorSindical/2'})
    with urllib.request.urlopen(pedido, timeout=60) as resposta:
        return resposta.read(LIMITE)


def interpretar(conteudo: bytes):
    """Lê o JSON do IBGE e devolve [(codigo, NOME, UF)]."""
    try:
        if conteudo[:2] == b'\x1f\x8b':
            conteudo = gzip.decompress(conteudo)
        itens = json.loads(conteudo.decode('utf-8-sig'))
        saida = []
        for m in itens:
            if m.get('microrregiao'):
                uf = m['microrregiao']['mesorregiao']['UF']['sigla']
            else:      # municípios novos vêm sem microrregião
                uf = m['regiao-imediata']['regiao-intermediaria']['UF']['sigla']
            codigo = str(int(m['id']))
            nome = ' '.join(str(m['nome']).split()).upper()
            if len(codigo) != 7 or not separar_municipio(f'{nome}/{uf}'):
                raise ValueError
            saida.append((codigo, nome, uf))
    except (ValueError, KeyError, TypeError, AttributeError, OSError) as e:
        raise ValueError('O arquivo não está no formato de municípios do IBGE.') from e
    if len(saida) < MINIMO:
        raise ValueError(f'A lista veio incompleta ({len(saida)} municípios). Nada foi alterado.')
    return saida


def importar(c, lista):
    """Acrescenta o que falta e completa os já existentes; não apaga nem duplica."""
    existentes = {m['chave'] for m in c.todos('SELECT chave FROM municipios')}
    novos, atualizar = {}, {}
    for codigo, nome, uf in lista:
        k = f'{chave(nome)}/{uf}'
        if k in existentes:
            atualizar[k] = (codigo, nome, k)
        else:
            novos[k] = (codigo, nome, uf, k)
    c.executar_varios('UPDATE municipios SET codigo_ibge = ?, nome = ? WHERE chave = ?', list(atualizar.values()))
    c.executar_varios('INSERT INTO municipios (codigo_ibge, nome, uf, chave) VALUES (?, ?, ?, ?)',
                      list(novos.values()))
    return len(novos), len(atualizar)


def obter(c, nome, uf):
    """Id do município, criando-o (sem código IBGE) se ainda não existir."""
    k = f'{chave(nome)}/{uf}'
    achado = c.um('SELECT id FROM municipios WHERE chave = ?', (k,))
    if achado:
        return achado['id']
    return c.inserir('INSERT INTO municipios (codigo_ibge, nome, uf, chave) VALUES (?, ?, ?, ?)',
                     ('', nome, uf, k))


def vincular(c, convencao_id, textos):
    c.executar('DELETE FROM convencao_municipio WHERE convencao_id = ?', (convencao_id,))
    ids = {obter(c, *partes) for partes in map(separar_municipio, textos) if partes}
    for mid in sorted(ids):
        c.executar('INSERT INTO convencao_municipio (convencao_id, municipio_id) VALUES (?, ?)',
                   (convencao_id, mid))


def vincular_pendentes(c):
    """Cadastros feitos antes deste módulo ganham o vínculo, sem alterar os dados."""
    for v in c.todos('SELECT id, dados FROM convencoes v WHERE NOT EXISTS '
                     '(SELECT 1 FROM convencao_municipio x WHERE x.convencao_id = v.id)'):
        vincular(c, v['id'], json.loads(v['dados']).get('municipios', []))


def sem_codigo(c, textos):
    """Nomes que não batem com a base do IBGE (só faz sentido depois de importá-la)."""
    if not c.um("SELECT id FROM municipios WHERE codigo_ibge <> '' LIMIT 1"):
        return []
    oficiais = {m['chave'] for m in c.todos("SELECT chave FROM municipios WHERE codigo_ibge <> ''")}
    faltam = []
    for texto in textos:
        partes = separar_municipio(texto)
        if not partes or f'{chave(partes[0])}/{partes[1]}' not in oficiais:
            faltam.append(texto)
    return faltam
