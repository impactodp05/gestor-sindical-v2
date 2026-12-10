"""Cadastro central de empresas. Cada empresa tem o seu próprio banco de dados.

O banco central guarda só o necessário para o login: CNPJ, nome, onde fica o banco de cada empresa e
o administrador geral. Nunca guarda endereço com senha: o nome do banco é combinado com o endereço
principal em tempo de execução.

- SQLite (uso local): central.db ao lado do banco principal; empresas novas em empresas/<cnpj>.db.
- PostgreSQL: o banco do DATABASE_URL é o central; cada empresa ganha um banco gsv2_emp_<cnpj>.
"""
import json
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from gsv2 import backup as bkp
from gsv2 import config
from gsv2 import municipios as mun
from gsv2 import usuarios as usr
from gsv2.dados import cnpj_valido, limpar
from gsv2.db import Banco
from gsv2.leitor import so_digitos
from gsv2.seguranca import gerar_hash

TABELAS = (
    '''CREATE TABLE IF NOT EXISTS gerais (id {pk}, usuario TEXT NOT NULL UNIQUE, senha TEXT NOT NULL)''',
    '''CREATE TABLE IF NOT EXISTS empresas (
        id {pk}, cnpj TEXT NOT NULL UNIQUE, nome TEXT NOT NULL, banco TEXT NOT NULL UNIQUE,
        ativa INTEGER NOT NULL DEFAULT 1, criada_em TEXT NOT NULL)''',
    '''CREATE TABLE IF NOT EXISTS historico_geral (
        id {pk}, quando TEXT NOT NULL, usuario TEXT NOT NULL, acao TEXT NOT NULL, alvo TEXT NOT NULL)''',
)


def _agora():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def erro_de_empresa(nome, cnpj):
    if not nome:
        return 'Informe o nome da empresa.'
    if not cnpj_valido(cnpj):
        return 'CNPJ inválido. Confira os 14 números.'
    return ''


# Número fixo e arbitrário da trava do PostgreSQL usada na abertura do sistema.
TRAVA_DE_ABERTURA = 72_001_2026


class Central:
    def __init__(self, url):
        self.principal = Banco(url)
        self.postgres = self.principal.postgres
        if self.postgres:
            self.banco = self.principal
        else:
            arquivo = Path(self.principal.url)
            self.pasta, self.arquivo_principal = arquivo.parent, arquivo.name
            if self.arquivo_principal.lower() == 'central.db':
                raise ValueError('O banco principal não pode se chamar central.db.')
            self.banco = Banco(f"sqlite:///{self.pasta / 'central.db'}")

    @contextmanager
    def abertura_exclusiva(self):
        """Com vários processos (WEB_CONCURRENCY), um prepara os bancos por vez: CREATE TABLE e
        ALTER TABLE simultâneos no PostgreSQL podem falhar com chave duplicada no catálogo."""
        if not self.postgres:
            yield
            return
        import psycopg
        with psycopg.connect(self.principal.url, autocommit=True) as con:
            con.execute('SELECT pg_advisory_lock(%s)', (TRAVA_DE_ABERTURA,))
            try:
                yield
            finally:
                con.execute('SELECT pg_advisory_unlock(%s)', (TRAVA_DE_ABERTURA,))

    def preparar(self):
        pk = 'SERIAL PRIMARY KEY' if self.postgres else 'INTEGER PRIMARY KEY AUTOINCREMENT'
        with self.banco.conectar() as c:
            for tabela in TABELAS:
                c.executar(tabela.format(pk=pk))

    # ------------------------------------------------------------ consultas
    def lista(self):
        with self.banco.conectar() as c:
            return c.todos('SELECT * FROM empresas ORDER BY nome, id')

    def empresa(self, eid):
        with self.banco.conectar() as c:
            return c.um('SELECT * FROM empresas WHERE id = ?', (eid,))

    def por_cnpj(self, cnpj):
        with self.banco.conectar() as c:
            return c.um('SELECT * FROM empresas WHERE cnpj = ?', (so_digitos(cnpj),))

    def historico(self, limite=30):
        with self.banco.conectar() as c:
            return c.todos('SELECT * FROM historico_geral ORDER BY id DESC LIMIT ?', (limite,))

    def registrar(self, c, usuario, acao, alvo=''):
        c.executar('INSERT INTO historico_geral (quando, usuario, acao, alvo) VALUES (?, ?, ?, ?)',
                   (_agora(), usuario, acao, alvo[:300]))

    # ------------------------------------------------------------ bancos
    def banco_de(self, empresa):
        """Banco da empresa. Nunca cria um arquivo vazio no lugar de um que sumiu."""
        nome = empresa['banco']
        if self.postgres:
            partes = urlsplit(self.principal.url)
            return Banco(urlunsplit(partes._replace(path='/' + nome)))
        arquivo = self.pasta / nome
        if not arquivo.is_file():
            raise FileNotFoundError(f'Banco da empresa não encontrado: {arquivo}')
        return Banco(f'sqlite:///{arquivo}')

    def prefixo_da_copia(self, empresa):
        """Nome das cópias de cada empresa; a dos dados originais continua gsv2_data.db."""
        if not self.postgres and empresa['banco'] == self.arquivo_principal:
            return 'gsv2'
        return f"gsv2_{empresa['cnpj']}"

    def principal_tem_usuarios(self):
        """Há dados de uma instalação anterior, ainda sem empresa cadastrada?"""
        if self.postgres or not Path(self.principal.url).is_file():
            return False
        with self.principal.conectar() as c:
            if not c.um("SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'usuarios'"):
                return False
            return bool(c.um('SELECT id FROM usuarios'))

    def _nome_de_banco(self, cnpj):
        usados = {e['banco'] for e in self.lista()}
        base = f'gsv2_emp_{cnpj}' if self.postgres else f'empresas/{cnpj}'
        sufixo, numero = '', 1
        while True:
            nome = base + sufixo + ('' if self.postgres else '.db')
            if nome not in usados:
                return nome
            numero += 1
            sufixo = f'_{numero}'

    def _criar_banco(self, nome):
        if self.postgres:
            import psycopg
            # CREATE DATABASE não pode rodar dentro de transação. O nome é formado só por dígitos.
            with psycopg.connect(self.principal.url, autocommit=True) as con:
                if not con.execute('SELECT 1 FROM pg_database WHERE datname = %s', (nome,)).fetchone():
                    con.execute(f'CREATE DATABASE "{nome}"')
            return self.banco_de({'banco': nome})
        arquivo = self.pasta / nome
        arquivo.parent.mkdir(exist_ok=True)
        return Banco(f'sqlite:///{arquivo}')

    # ------------------------------------------------------------ cadastro
    def cadastrar(self, nome, cnpj, admin, senha, quem, principal=False):
        """Cria o banco da empresa e o administrador dela. Devolve o id. ValueError explica a recusa.

        principal=True usa o banco principal (a primeira empresa de uma instalação local), mantendo
        os dados e usuários que já estiverem nele.
        """
        nome, cnpj = limpar(nome, 120), so_digitos(cnpj)
        erro = erro_de_empresa(nome, cnpj)
        if erro:
            raise ValueError(erro)
        if self.por_cnpj(cnpj):
            raise ValueError('Já existe uma empresa com este CNPJ.')
        aproveitar = principal and self.principal_tem_usuarios()
        admin = (admin or '').strip().lower()
        if not aproveitar:
            erro = usr.erro_de_nome(admin) or usr.erro_de_senha(senha, senha)
            if erro:
                raise ValueError(erro)
        if principal and not self.postgres:
            banco_nome, banco = self.arquivo_principal, self.principal
        else:
            banco_nome = self._nome_de_banco(cnpj)
            banco = self._criar_banco(banco_nome)
        banco.criar_tabelas()
        with banco.conectar() as c:
            if not aproveitar:
                if c.um('SELECT id FROM usuarios'):
                    raise ValueError('Já existe um banco com dados para este CNPJ que não está no cadastro. '
                                     'Nada foi alterado.')
                c.executar("INSERT INTO usuarios (usuario, senha, admin, permissao) VALUES (?, ?, 1, 'edicao')",
                           (admin, gerar_hash(senha)))
            if not config.carregar(c)['empresa']:
                config.gravar(c, 'empresa', nome)
        with self.banco.conectar() as c:
            eid = c.inserir('INSERT INTO empresas (cnpj, nome, banco, criada_em) VALUES (?, ?, ?, ?)',
                            (cnpj, nome, banco_nome, _agora()))
            self.registrar(c, quem, 'Cadastrou empresa', f'{nome} ({cnpj})')
        return eid

    def alterar(self, eid, nome, cnpj, ativa, quem):
        nome, cnpj = limpar(nome, 120), so_digitos(cnpj)
        erro = erro_de_empresa(nome, cnpj)
        if erro:
            raise ValueError(erro)
        outra = self.por_cnpj(cnpj)
        if outra and outra['id'] != eid:
            raise ValueError('Já existe uma empresa com este CNPJ.')
        with self.banco.conectar() as c:
            c.executar('UPDATE empresas SET nome = ?, cnpj = ?, ativa = ? WHERE id = ?',
                       (nome, cnpj, 1 if ativa else 0, eid))
            self.registrar(c, quem, 'Alterou empresa', f"{nome} ({cnpj}), {'ativa' if ativa else 'inativa'}")

    def atualizar_bancos(self):
        """Na abertura: acrescenta o que falta em cada banco. Devolve as empresas com problema."""
        falhas = []
        for empresa in self.lista():
            try:
                banco = self.banco_de(empresa)
                banco.criar_tabelas()
                with banco.conectar() as c:
                    mun.vincular_pendentes(c)
            except Exception as e:      # um banco com defeito não derruba as outras empresas
                falhas.append((empresa['nome'], str(e).splitlines()[0] if str(e) else type(e).__name__))
        return falhas

    def exportar(self):
        """Cópia do cadastro central: (nome, conteúdo, tipo)."""
        if not self.postgres:
            nome, conteudo, tipo = bkp.exportar(self.banco)
            return nome.replace('gsv2_', 'central_', 1), conteudo, tipo
        with self.banco.conectar() as c:
            tudo = {t: c.todos(f'SELECT * FROM {t}') for t in ('gerais', 'empresas', 'historico_geral')}
        carimbo = datetime.now().strftime('%Y%m%d_%H%M%S')
        return f'central_{carimbo}.json', json.dumps(tudo, ensure_ascii=False).encode(), 'application/json'
