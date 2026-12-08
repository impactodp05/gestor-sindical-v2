"""Cores e tema escolhidos por cada usuário."""
import re

TEMAS = {'claro': 'Claro', 'escuro': 'Escuro'}
PRINCIPAL, DESTAQUE = '#0f172a', '#f59e0b'


def cor_valida(cor: str) -> bool:
    return bool(re.fullmatch(r'#[0-9a-fA-F]{6}', cor or ''))


def _rgb(cor):
    return [int(cor[i:i + 2], 16) for i in (1, 3, 5)]


def _hex(rgb):
    return '#' + ''.join(f'{round(v):02x}' for v in rgb)


def _misturar(cor, outra, parte):
    return _hex([a + (b - a) * parte for a, b in zip(_rgb(cor), _rgb(outra))])


def contraste(a: str, b: str) -> float:
    def luz(cor):
        canais = [v / 255 for v in _rgb(cor)]
        r, g, bl = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in canais]
        return 0.2126 * r + 0.7152 * g + 0.0722 * bl
    claro, escuro = sorted((luz(a), luz(b)), reverse=True)
    return (claro + 0.05) / (escuro + 0.05)


def _ajustar(cor, rumo, referencia, minimo):
    """Aproxima a cor de `rumo` só o necessário para o texto continuar legível."""
    for passo in range(21):
        nova = _misturar(cor, rumo, passo / 20)
        if contraste(nova, referencia) >= minimo:
            return nova
    return rumo


def css(principal: str, destaque: str) -> str:
    principal = principal.lower() if cor_valida(principal) else PRINCIPAL
    destaque = destaque.lower() if cor_valida(destaque) else DESTAQUE
    # A principal recebe texto branco; a de destaque recebe texto na cor principal.
    principal = _ajustar(principal, '#000000', '#ffffff', 8)
    destaque = _ajustar(destaque, '#ffffff', principal, 4.5)
    return (f':root{{--noite:{principal};--noite2:{_misturar(principal, "#ffffff", 0.08)};'
            f'--latao:{destaque};--latao-claro:{_misturar(destaque, "#ffffff", 0.6)}}}\n')
