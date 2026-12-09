"""Roda no próprio computador, com bancos SQLite.

Uso:  python -m scripts.rodar_local                      abre o sistema em http://localhost:8000
      python -m scripts.rodar_local --nova-senha-geral   define senha nova do administrador geral

Arquivos: central.db (empresas e administrador geral), gsv2.db (primeira empresa) e
empresas/<cnpj>.db (as demais).
"""
import getpass
import os
import sys
from pathlib import Path

import uvicorn

from gsv2 import config
from gsv2 import usuarios as usr
from gsv2.app import criar_app
from gsv2.backup import copia_local
from gsv2.empresas import Central, erro_de_empresa
from gsv2.leitor import so_digitos
from gsv2.seguranca import gerar_hash


def copia_extra(banco, prefixo='gsv2'):
    """Segunda cópia na pasta escolhida em Configurações; uma falha não impede o sistema de abrir."""
    with banco.conectar() as c:
        pasta = config.carregar(c)['pasta_copias']
    if not pasta:
        return
    try:
        if config.erro_de_pasta(pasta):
            raise OSError('pasta não encontrada')
        print(f'Cópia também criada em: {copia_local(banco.url, pasta, prefixo=prefixo)}')
    except OSError as e:
        print(f'ATENÇÃO: não foi possível copiar para {pasta} ({e}).')


def copiar_tudo(central):
    """Antes de qualquer atualização: o cadastro central e o banco de cada empresa."""
    feitas = [copia_local(central.banco.url, prefixo='central')]
    empresas = central.lista() if Path(central.banco.url).is_file() else []
    if not any(e['banco'] == central.arquivo_principal for e in empresas):
        feitas.append(copia_local(central.principal.url))
    for e in empresas:
        feitas.append(copia_local(central.pasta / e['banco'], prefixo=central.prefixo_da_copia(e)))
    for copia in filter(None, feitas):
        print(f'Cópia de segurança criada: {copia}')


def perguntar_acesso(titulo):
    print(f'\n{titulo}')
    while True:
        nome = input('  Nome de usuário: ').strip().lower()
        erro = usr.erro_de_nome(nome)
        if not erro:
            break
        print('  ' + erro)
    while True:
        senha = getpass.getpass('  Senha (10 caracteres ou mais; não aparece ao digitar): ')
        erro = usr.erro_de_senha(senha, getpass.getpass('  Repita a senha: '))
        if not erro:
            return nome, senha
        print('  ' + erro)


def perguntar_empresa(ha_dados):
    print('\nPrimeira empresa')
    if ha_dados:
        print('  Os cadastros e usuários que já existem passam a ser desta empresa.')
    while True:
        nome = input('  Nome da empresa: ').strip()
        cnpj = so_digitos(input('  CNPJ: '))
        erro = erro_de_empresa(nome, cnpj)
        if not erro:
            break
        print('  ' + erro)
    dados = {'nome': nome, 'cnpj': cnpj}
    if not ha_dados:
        dados['usuario'], dados['senha'] = perguntar_acesso('Administrador desta empresa')
    return dados


def nova_senha_geral(central):
    with central.banco.conectar() as c:
        gerais = c.todos('SELECT id, usuario FROM gerais ORDER BY id')
    if not gerais:
        print('Ainda não há administrador geral. Abra o sistema normalmente.')
        return
    print(f"Administrador geral: {gerais[0]['usuario']}")
    while True:
        senha = getpass.getpass('Senha nova (10 caracteres ou mais): ')
        erro = usr.erro_de_senha(senha, getpass.getpass('Repita a senha: '))
        if not erro:
            break
        print(erro)
    with central.banco.conectar() as c:
        c.executar('UPDATE gerais SET senha = ? WHERE id = ?', (gerar_hash(senha), gerais[0]['id']))
        central.registrar(c, gerais[0]['usuario'], 'Senha geral redefinida no computador')
    print('Senha alterada.')


def main():
    url = os.environ.get('DATABASE_URL', 'sqlite:///gsv2.db')
    central = Central(url)
    if not central.postgres:
        copiar_tudo(central)
    central.preparar()
    if '--nova-senha-geral' in sys.argv:
        nova_senha_geral(central)
        return
    admin = primeira = None
    with central.banco.conectar() as c:
        tem_geral = c.um('SELECT id FROM gerais')
    if not tem_geral:
        admin = perguntar_acesso('Administrador geral (você): é quem cadastra as empresas')
    if not central.lista() and not central.postgres:
        primeira = perguntar_empresa(central.principal_tem_usuarios())
    app = criar_app(url, admin=admin, desenvolvimento=True, primeira=primeira)
    if not central.postgres:
        for e in central.lista():
            try:
                copia_extra(central.banco_de(e), central.prefixo_da_copia(e))
            except FileNotFoundError as erro:
                print(f'ATENÇÃO: {erro}')
    print('\nEmpresas:            http://localhost:8000/entrar')
    print('Administração geral: http://localhost:8000/geral/entrar\n')
    uvicorn.run(app, host='127.0.0.1', port=8000)


if __name__ == '__main__':
    main()
