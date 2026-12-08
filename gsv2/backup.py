"""Cópia de segurança do banco. Contém todos os cadastros e as senhas codificadas."""
import json
import re
import sqlite3
import tempfile
from datetime import datetime
from pathlib import Path

TABELAS = ('usuarios', 'sindicatos', 'convencoes', 'contratos', 'municipios', 'contrato_sindicato',
           'contrato_convencao', 'convencao_municipio', 'contrato_posto', 'historico',
           'configuracoes', 'folha_conferida')
_NOME_DA_COPIA = re.compile(r'gsv2_\d{8}_\d{6}\.db')


def _copiar(origem, destino):
    """Cópia consistente mesmo com o sistema aberto."""
    de, para = sqlite3.connect(origem), sqlite3.connect(destino)
    try:
        de.backup(para)
    finally:
        para.close()
        de.close()


def exportar(banco):
    """(nome do arquivo, conteúdo, tipo) para o administrador baixar."""
    carimbo = datetime.now().strftime('%Y%m%d_%H%M%S')
    if not banco.postgres:
        with tempfile.TemporaryDirectory() as pasta:
            destino = Path(pasta) / 'copia.db'
            _copiar(banco.url, destino)
            return f'gsv2_{carimbo}.db', destino.read_bytes(), 'application/octet-stream'
    with banco.conectar() as c:
        tudo = {t: c.todos(f'SELECT * FROM {t}') for t in TABELAS}
    return f'gsv2_{carimbo}.json', json.dumps(tudo, ensure_ascii=False).encode(), 'application/json'


def copia_local(arquivo, pasta='backups', manter=30):
    """Copia o banco antes de o sistema abrir e guarda as últimas cópias feitas assim."""
    arquivo = Path(arquivo)
    if not arquivo.is_file():
        return None
    pasta = Path(pasta)
    pasta.mkdir(exist_ok=True)
    destino = pasta / f"gsv2_{datetime.now().strftime('%Y%m%d_%H%M%S')}.db"
    _copiar(arquivo, destino)
    antigas = sorted(p for p in pasta.iterdir() if _NOME_DA_COPIA.fullmatch(p.name))
    for velha in antigas[:-manter]:
        velha.unlink()
    return destino
