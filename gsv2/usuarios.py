"""Usuários: só o administrador cadastra; cada um tem leitura ou edição."""
import re

PERMISSOES = {'leitura': 'Somente leitura', 'edicao': 'Leitura e edição'}
SENHA_MINIMA = 10
# Telas que quem só lê pode abrir. Tudo o que não está aqui exige edição.
TELAS_DE_LEITURA = {'inicio', 'painel_sindicato', 'painel_convencao', 'clausulas', 'contratos',
                    'consultas', 'sugestoes', 'municipios', 'municipio', 'relatorios', 'postos', 'ficha_contrato', 'busca_geral',
                    'logo', 'comparar_cct'}
# Ações sobre a própria conta, liberadas a qualquer pessoa logada.
PROPRIA_CONTA = {'sair', 'minha_senha', 'aparencia', 'tema_css'}


def pode_editar(u) -> bool:
    return bool(u['admin']) or u['permissao'] == 'edicao'


def pode_acessar(u, tela: str, metodo: str) -> bool:
    return pode_editar(u) or tela in PROPRIA_CONTA or (tela in TELAS_DE_LEITURA and metodo in ('GET', 'HEAD'))


def marca_da_sessao(u) -> str:
    """Muda quando a senha muda, o que encerra as sessões abertas com a senha anterior."""
    return u['senha'][-16:]


def erro_de_nome(nome: str) -> str:
    if not re.fullmatch(r'[a-z0-9._-]{3,40}', nome):
        return 'Nome de usuário: de 3 a 40 letras sem acento, números, ponto, hífen ou sublinhado.'
    return ''


def erro_de_senha(senha: str, repetida: str) -> str:
    if not SENHA_MINIMA <= len(senha) <= 200:
        return f'A senha precisa ter pelo menos {SENHA_MINIMA} caracteres.'
    if senha != repetida:
        return 'As duas senhas não são iguais.'
    return ''
