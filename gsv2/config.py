"""Configurações gerais, alteradas só pelo administrador."""
import base64
from pathlib import Path

from gsv2.dados import BENEFICIOS_PADRAO, chave, limpar

LIMITE_LOGO = 300 * 1024
PADRAO = {'alerta_dias': 60, 'dias_vale': 22, 'empresa': '', 'logo': '', 'logo_tipo': '',
          'pasta_copias': '', 'beneficios': list(BENEFICIOS_PADRAO)}


def carregar(c) -> dict:
    valores = {x['nome']: x['valor'] for x in c.todos('SELECT nome, valor FROM configuracoes')}
    cfg = dict(PADRAO)
    for nome in ('empresa', 'logo', 'logo_tipo', 'pasta_copias'):
        cfg[nome] = valores.get(nome, '')
    for nome, maximo in (('alerta_dias', 365), ('dias_vale', 31)):
        texto = valores.get(nome, '')
        if texto.isdigit() and 1 <= int(texto) <= maximo:
            cfg[nome] = int(texto)
    lista = [x for x in valores.get('beneficios', '').split('\n') if x]
    cfg['beneficios'] = lista or list(BENEFICIOS_PADRAO)
    return cfg


def gravar(c, nome, valor):
    c.executar('DELETE FROM configuracoes WHERE nome = ?', (nome,))
    c.executar('INSERT INTO configuracoes (nome, valor) VALUES (?, ?)', (nome, str(valor)))


def lista_de_beneficios(texto: str):
    """Um por linha, sem repetir."""
    saida, vistos = [], set()
    for linha in str(texto or '').split('\n'):
        nome = limpar(linha, 80)
        if chave(nome) and chave(nome) not in vistos:
            vistos.add(chave(nome))
            saida.append(nome)
    return saida[:60]


def ler_logo(conteudo: bytes):
    """(tipo, base64) de uma imagem PNG ou JPG pequena."""
    if len(conteudo) > LIMITE_LOGO:
        raise ValueError('O logotipo deve ter no máximo 300 KB.')
    if conteudo.startswith(b'\x89PNG\r\n\x1a\n'):
        tipo = 'image/png'
    elif conteudo.startswith(b'\xff\xd8\xff'):
        tipo = 'image/jpeg'
    else:
        raise ValueError('O logotipo precisa ser uma imagem PNG ou JPG.')
    return tipo, base64.b64encode(conteudo).decode()


def erro_de_pasta(texto: str) -> str:
    if texto and not (Path(texto).is_absolute() and Path(texto).is_dir()):
        return 'Informe o caminho completo de uma pasta que já exista neste computador.'
    return ''
