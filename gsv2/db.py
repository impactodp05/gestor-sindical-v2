"""Banco de dados: PostgreSQL em produção, SQLite para uso local e testes."""
import hashlib
import sqlite3
import threading
import time
from contextlib import contextmanager

# Conexões PostgreSQL guardadas para reuso dentro do mesmo processo. Abrir uma conexão nova custa
# várias idas e voltas até o servidor (TLS e senha); reusar custa uma só (o SELECT 1 de conferência).
REUSO_MAXIMO = 8            # conexões paradas guardadas por banco
REUSO_SEGUNDOS = 240        # parada há mais tempo que isso é fechada (o Neon desliga após 5 min)
_paradas = {}               # url -> [(conexão, quando foi devolvida)]
_trava = threading.Lock()


def _pegar_parada(url):
    agora = time.monotonic()
    while True:
        with _trava:
            lista = _paradas.get(url)
            if not lista:
                return None
            con, quando = lista.pop()
        if agora - quando > REUSO_SEGUNDOS or con.closed:
            _fechar(con)
            continue
        try:
            con.execute('SELECT 1')     # confere se o servidor ainda aceita esta conexão
            return con
        except Exception:
            _fechar(con)


def _devolver(url, con):
    from psycopg import pq
    if con.closed or con.info.transaction_status != pq.TransactionStatus.IDLE:
        _fechar(con)
        return
    with _trava:
        lista = _paradas.setdefault(url, [])
        if len(lista) < REUSO_MAXIMO:
            lista.append((con, time.monotonic()))
            return
    _fechar(con)


def _fechar(con):
    try:
        con.close()
    except Exception:
        pass


def fechar_paradas():
    """Fecha as conexões guardadas (usado nos testes e ao apagar um banco)."""
    with _trava:
        todas = [con for lista in _paradas.values() for con, _ in lista]
        _paradas.clear()
    for con in todas:
        _fechar(con)

TABELAS = (
    '''CREATE TABLE IF NOT EXISTS usuarios (
        id {pk}, usuario TEXT NOT NULL UNIQUE, senha TEXT NOT NULL, admin INTEGER NOT NULL DEFAULT 0,
        permissao TEXT NOT NULL DEFAULT 'leitura', ativo INTEGER NOT NULL DEFAULT 1,
        tema TEXT NOT NULL DEFAULT 'claro', cor_principal TEXT NOT NULL DEFAULT '',
        cor_destaque TEXT NOT NULL DEFAULT '', letra TEXT NOT NULL DEFAULT 'normal')''',
    '''CREATE TABLE IF NOT EXISTS sindicatos (
        id {pk}, codigo_dominio TEXT NOT NULL UNIQUE, apelido TEXT NOT NULL,
        cnpj TEXT NOT NULL UNIQUE, busca TEXT NOT NULL)''',
    '''CREATE TABLE IF NOT EXISTS convencoes (
        id {pk}, sindicato_id INTEGER NOT NULL REFERENCES sindicatos(id),
        nome_completo TEXT NOT NULL, registro_mte TEXT NOT NULL,
        vigencia_inicio TEXT NOT NULL, vigencia_fim TEXT NOT NULL, data_base TEXT NOT NULL,
        ordem TEXT NOT NULL, dados TEXT NOT NULL, busca TEXT NOT NULL, criado_em TEXT NOT NULL)''',
    '''CREATE TABLE IF NOT EXISTS contratos (
        id {pk}, nome TEXT NOT NULL, chave TEXT NOT NULL UNIQUE, ativo INTEGER NOT NULL DEFAULT 1,
        numero TEXT NOT NULL DEFAULT '', cliente TEXT NOT NULL DEFAULT '',
        inicio TEXT NOT NULL DEFAULT '', fim TEXT NOT NULL DEFAULT '')''',
    '''CREATE TABLE IF NOT EXISTS contrato_sindicato (
        contrato_id INTEGER NOT NULL REFERENCES contratos(id),
        sindicato_id INTEGER NOT NULL REFERENCES sindicatos(id),
        PRIMARY KEY (contrato_id, sindicato_id))''',
    '''CREATE TABLE IF NOT EXISTS contrato_convencao (
        contrato_id INTEGER NOT NULL REFERENCES contratos(id),
        convencao_id INTEGER NOT NULL REFERENCES convencoes(id),
        PRIMARY KEY (contrato_id, convencao_id))''',
    # Benefícios e adicionais das CCTs que o contrato NÃO cota (o que não está aqui vale).
    '''CREATE TABLE IF NOT EXISTS contrato_item_fora (
        contrato_id INTEGER NOT NULL REFERENCES contratos(id), sindicato_id INTEGER NOT NULL,
        tipo TEXT NOT NULL, item TEXT NOT NULL,
        PRIMARY KEY (contrato_id, sindicato_id, tipo, item))''',
    '''CREATE TABLE IF NOT EXISTS municipios (
        id {pk}, codigo_ibge TEXT NOT NULL, nome TEXT NOT NULL, uf TEXT NOT NULL,
        chave TEXT NOT NULL UNIQUE)''',
    '''CREATE TABLE IF NOT EXISTS convencao_municipio (
        convencao_id INTEGER NOT NULL REFERENCES convencoes(id),
        municipio_id INTEGER NOT NULL REFERENCES municipios(id),
        PRIMARY KEY (convencao_id, municipio_id))''',
    '''CREATE TABLE IF NOT EXISTS contrato_posto (
        id {pk}, contrato_id INTEGER NOT NULL REFERENCES contratos(id),
        municipio_id INTEGER NOT NULL REFERENCES municipios(id),
        prefixo TEXT NOT NULL, dependencia TEXT NOT NULL, tipo TEXT NOT NULL, servico TEXT NOT NULL,
        quadro TEXT NOT NULL)''',
    # CCT indicada pelo usuário para um município que não está na base territorial dela.
    '''CREATE TABLE IF NOT EXISTS contrato_municipio_cct (
        contrato_id INTEGER NOT NULL REFERENCES contratos(id),
        municipio_id INTEGER NOT NULL REFERENCES municipios(id),
        convencao_id INTEGER NOT NULL REFERENCES convencoes(id),
        PRIMARY KEY (contrato_id, municipio_id))''',
    '''CREATE TABLE IF NOT EXISTS historico (
        id {pk}, quando TEXT NOT NULL, usuario TEXT NOT NULL, acao TEXT NOT NULL, alvo TEXT NOT NULL)''',
    '''CREATE TABLE IF NOT EXISTS configuracoes (nome TEXT PRIMARY KEY, valor TEXT NOT NULL)''',
    '''CREATE TABLE IF NOT EXISTS folha_conferida (
        contrato_id INTEGER NOT NULL REFERENCES contratos(id), ano INTEGER NOT NULL, mes INTEGER NOT NULL,
        usuario TEXT NOT NULL, quando TEXT NOT NULL, assinatura TEXT NOT NULL,
        PRIMARY KEY (contrato_id, ano, mes))''',
    # Leitura aguardando revisão. Guarda o texto extraído, nunca o PDF.
    # Arquivos da base aberta do Mediador já lidos: só o que é dos sindicatos cadastrados e as
    # partes de cada instrumento. Um arquivo só é lido de novo quando o Ministério o atualiza.
    '''CREATE TABLE IF NOT EXISTS base_aberta_arquivos (
        nome TEXT PRIMARY KEY, alterado TEXT NOT NULL, cnpjs TEXT NOT NULL, achados TEXT NOT NULL,
        partes TEXT NOT NULL, lido_em TEXT NOT NULL)''',
    '''CREATE TABLE IF NOT EXISTS rascunhos (
        token TEXT PRIMARY KEY, usuario_id INTEGER NOT NULL, dados TEXT NOT NULL,
        criado_em TEXT NOT NULL)''',
)


def _md5(texto):
    """O md5() do PostgreSQL, para o SQLite (uso local e testes)."""
    return None if texto is None else hashlib.md5(str(texto).encode()).hexdigest()


class _Conexao:
    def __init__(self, con, postgres, origem=''):
        self._con, self._postgres = con, postgres
        self.postgres = postgres
        self.origem = origem        # identifica o banco (para guardar em memória o que já foi lido dele)

    def executar(self, sql, parametros=()):
        if self._postgres:
            sql = sql.replace('?', '%s')
        return self._con.execute(sql, parametros)

    def executar_varios(self, sql, lista):
        if not lista:
            return
        if self._postgres:
            with self._con.cursor() as cursor:
                cursor.executemany(sql.replace('?', '%s'), lista)
        else:
            self._con.executemany(sql, lista)

    def todos(self, sql, parametros=()):
        return [dict(l) for l in self.executar(sql, parametros).fetchall()]

    def um(self, sql, parametros=()):
        linhas = self.todos(sql, parametros)
        return linhas[0] if linhas else None

    def inserir(self, sql, parametros):
        return self.todos(sql + ' RETURNING id', parametros)[0]['id']


class Banco:
    def __init__(self, url: str):
        self.postgres = url.startswith(('postgres://', 'postgresql://', 'postgresql+psycopg://'))
        if self.postgres:
            self.url = url.replace('postgresql+psycopg://', 'postgresql://')
        elif url.startswith('sqlite:///'):
            self.url = url[len('sqlite:///'):]
        else:
            raise ValueError('DATABASE_URL deve começar com postgresql:// ou sqlite:///')

    @contextmanager
    def conectar(self):
        """Uma transação: grava tudo ou nada."""
        if self.postgres:
            import psycopg
            from psycopg.rows import dict_row
            con = _pegar_parada(self.url) or psycopg.connect(self.url, row_factory=dict_row)
        else:
            con = sqlite3.connect(self.url, timeout=15)
            con.row_factory = sqlite3.Row
            con.execute('PRAGMA foreign_keys = ON')
            con.create_function('md5', 1, _md5, deterministic=True)
        try:
            yield _Conexao(con, self.postgres, self.url)
            con.commit()
        except BaseException:
            try:
                con.rollback()
            except Exception:
                _fechar(con)
            raise
        finally:
            if self.postgres:
                _devolver(self.url, con)
            else:
                con.close()

    def criar_tabelas(self):
        """Só cria o que falta; nunca apaga nem altera dados existentes."""
        pk = 'SERIAL PRIMARY KEY' if self.postgres else 'INTEGER PRIMARY KEY AUTOINCREMENT'
        with self.conectar() as c:
            for tabela in TABELAS:
                c.executar(tabela.format(pk=pk))
            # Bancos criados antes desta versão recebem as colunas; os registros continuam.
            self._acrescentar(c, 'contratos', 'ativo', 'INTEGER NOT NULL DEFAULT 1')
            self._acrescentar(c, 'usuarios', 'admin', 'INTEGER NOT NULL DEFAULT 0')
            self._acrescentar(c, 'usuarios', 'permissao', "TEXT NOT NULL DEFAULT 'leitura'")
            self._acrescentar(c, 'usuarios', 'ativo', 'INTEGER NOT NULL DEFAULT 1')
            self._acrescentar(c, 'usuarios', 'tema', "TEXT NOT NULL DEFAULT 'claro'")
            self._acrescentar(c, 'usuarios', 'cor_principal', "TEXT NOT NULL DEFAULT ''")
            self._acrescentar(c, 'usuarios', 'cor_destaque', "TEXT NOT NULL DEFAULT ''")
            self._acrescentar(c, 'usuarios', 'letra', "TEXT NOT NULL DEFAULT 'normal'")
            for coluna in ('numero', 'cliente', 'inicio', 'fim'):
                self._acrescentar(c, 'contratos', coluna, "TEXT NOT NULL DEFAULT ''")
            # O primeiro usuário, criado na instalação, é o administrador.
            c.executar("UPDATE usuarios SET admin = 1, permissao = 'edicao', ativo = 1 "
                       'WHERE id = (SELECT MIN(id) FROM usuarios) '
                       'AND NOT EXISTS (SELECT 1 FROM usuarios WHERE admin = 1)')

    def _acrescentar(self, c, tabela, coluna, tipo):
        if self.postgres:
            c.executar(f'ALTER TABLE {tabela} ADD COLUMN IF NOT EXISTS {coluna} {tipo}')
        elif coluna not in [x['name'] for x in c.todos(f'PRAGMA table_info({tabela})')]:
            c.executar(f'ALTER TABLE {tabela} ADD COLUMN {coluna} {tipo}')
