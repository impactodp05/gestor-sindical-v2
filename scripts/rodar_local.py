"""Roda no próprio computador, com banco SQLite (arquivo gsv2.db).

Uso: python -m scripts.rodar_local   e abra http://localhost:8000
"""
import getpass
import os

import uvicorn

from gsv2 import config
from gsv2.app import criar_app
from gsv2.backup import copia_local
from gsv2.db import Banco


def copia_extra(banco):
    """Segunda cópia na pasta escolhida em Configurações; uma falha não impede o sistema de abrir."""
    with banco.conectar() as c:
        pasta = config.carregar(c)['pasta_copias']
    if not pasta:
        return
    try:
        if config.erro_de_pasta(pasta):
            raise OSError('pasta não encontrada')
        print(f'Cópia também criada em: {copia_local(banco.url, pasta)}')
    except OSError as e:
        print(f'ATENÇÃO: não foi possível copiar para {pasta} ({e}).')


def main():
    url = os.environ.get('DATABASE_URL', 'sqlite:///gsv2.db')
    banco = Banco(url)
    if not banco.postgres:
        copia = copia_local(banco.url)     # antes de qualquer atualização do banco
        if copia:
            print(f'Cópia de segurança criada: {copia}')
    banco.criar_tabelas()
    if not banco.postgres:
        copia_extra(banco)
    with banco.conectar() as c:
        existe = c.um('SELECT id FROM usuarios')
    admin = None
    if not existe:
        usuario = input('Crie o nome de usuário: ').strip()
        senha = getpass.getpass('Crie uma senha (10 caracteres ou mais): ')
        admin = (usuario, senha)
    uvicorn.run(criar_app(url, admin=admin, desenvolvimento=True), host='127.0.0.1', port=8000)


if __name__ == '__main__':
    main()
