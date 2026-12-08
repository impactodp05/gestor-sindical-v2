"""Roda no próprio computador, com banco SQLite (arquivo gsv2.db).

Uso: python -m scripts.rodar_local   e abra http://localhost:8000
"""
import getpass
import os

import uvicorn

from gsv2.app import criar_app
from gsv2.backup import copia_local
from gsv2.db import Banco


def main():
    url = os.environ.get('DATABASE_URL', 'sqlite:///gsv2.db')
    banco = Banco(url)
    if not banco.postgres:
        copia = copia_local(banco.url)     # antes de qualquer atualização do banco
        if copia:
            print(f'Cópia de segurança criada: {copia}')
    banco.criar_tabelas()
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
