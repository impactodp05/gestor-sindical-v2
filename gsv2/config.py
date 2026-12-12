"""Configurações gerais, alteradas só pelo administrador."""
import base64
import hashlib
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageChops

from gsv2.dados import BENEFICIOS_PADRAO, chave, limpar

LIMITE_LOGO = 300 * 1024          # o que fica gravado
LIMITE_ENVIO_LOGO = 5 * 1024 * 1024
LADO_MAXIMO_LOGO = 800
TAMANHOS_LOGO = {'pequeno': 'Pequeno', 'medio': 'Médio', 'grande': 'Grande'}
PADRAO = {'alerta_dias': 60, 'empresa': '', 'logo': '', 'logo_marca': '', 'logo_tipo': '', 'logo_tamanho': 'medio',
          'pasta_copias': '', 'beneficios': list(BENEFICIOS_PADRAO)}


def carregar(c, com_logo=False) -> dict:
    """O logotipo (até 300 KB) só vem do banco quando pedido; nas demais telas basta a marca dele,
    que muda quando a imagem muda e serve para o navegador guardar a imagem."""
    if com_logo:
        valores = {x['nome']: x['valor'] for x in c.todos('SELECT nome, valor FROM configuracoes')}
    else:
        valores = {x['nome']: x['valor'] for x in c.todos(
            "SELECT nome, CASE WHEN nome = 'logo' AND valor <> '' THEN md5(valor) ELSE valor END AS valor "
            'FROM configuracoes')}
    cfg = dict(PADRAO)
    for nome in ('empresa', 'logo', 'logo_tipo', 'pasta_copias'):
        cfg[nome] = valores.get(nome, '')
    marca = valores.get('logo', '')
    cfg['logo_marca'] = (hashlib.md5(marca.encode()).hexdigest() if com_logo and marca else marca)[:12]
    if not com_logo:
        cfg['logo'] = ''
    if valores.get('logo_tamanho') in TAMANHOS_LOGO:
        cfg['logo_tamanho'] = valores['logo_tamanho']
    texto = valores.get('alerta_dias', '')
    if texto.isdigit() and 1 <= int(texto) <= 365:
        cfg['alerta_dias'] = int(texto)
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


def recortar_margens(img):
    """Tira a margem lisa (branca, transparente ou da cor do canto) em volta do desenho."""
    rgba = img.convert('RGBA')
    canto = rgba.getpixel((0, 0))
    if canto[3] < 16:
        caixa = rgba.getchannel('A').point(lambda a: 255 if a > 16 else 0).getbbox()
    else:
        fundo = Image.new('RGB', rgba.size, canto[:3])
        diferenca = ImageChops.difference(rgba.convert('RGB'), fundo).convert('L')
        caixa = diferenca.point(lambda p: 255 if p > 24 else 0).getbbox()
    if not caixa:
        return img
    folga = max(2, round(max(caixa[2] - caixa[0], caixa[3] - caixa[1]) * 0.03))
    caixa = (max(0, caixa[0] - folga), max(0, caixa[1] - folga),
             min(img.width, caixa[2] + folga), min(img.height, caixa[3] + folga))
    return img.crop(caixa)


def ler_logo(conteudo: bytes, cortar: bool = True):
    """(tipo, base64) de uma imagem PNG ou JPG, sem as margens e reduzida para caber no limite gravado."""
    if len(conteudo) > LIMITE_ENVIO_LOGO:
        raise ValueError('O logotipo deve ter no máximo 5 MB.')
    if not (conteudo.startswith(b'\x89PNG\r\n\x1a\n') or conteudo.startswith(b'\xff\xd8\xff')):
        raise ValueError('O logotipo precisa ser uma imagem PNG ou JPG.')
    try:
        img = Image.open(BytesIO(conteudo))
        if img.format not in ('PNG', 'JPEG') or img.width * img.height > 40_000_000:
            raise ValueError
        img.load()
    except Exception as e:
        raise ValueError('Não foi possível abrir a imagem. Envie um PNG ou JPG válido.') from e
    img = img.convert('RGBA') if img.mode in ('P', 'LA', 'RGBA') else img.convert('RGB')
    if cortar:
        img = recortar_margens(img)
    lado = LADO_MAXIMO_LOGO
    while True:
        copia = img.copy()
        copia.thumbnail((lado, lado))
        saida = BytesIO()
        copia.save(saida, 'PNG', optimize=True)
        if saida.tell() <= LIMITE_LOGO or lado <= 200:
            break
        lado = int(lado * 0.75)
    if saida.tell() > LIMITE_LOGO:
        raise ValueError('O logotipo ficou grande demais mesmo reduzido. Envie uma imagem mais simples.')
    return 'image/png', base64.b64encode(saida.getvalue()).decode()


def erro_de_pasta(texto: str) -> str:
    if texto and not (Path(texto).is_absolute() and Path(texto).is_dir()):
        return 'Informe o caminho completo de uma pasta que já exista neste computador.'
    return ''
