"""Cópia de segurança do banco. Contém todos os cadastros e as senhas codificadas."""
import json
import re
import sqlite3
import tempfile
from datetime import datetime
from pathlib import Path

TABELAS = ('usuarios', 'sindicatos', 'convencoes', 'contratos', 'municipios', 'contrato_sindicato',
           'contrato_convencao', 'convencao_municipio', 'contrato_posto', 'contrato_municipio_cct', 'historico',
           'configuracoes', 'folha_conferida', 'contrato_item_fora')


def _copiar(origem, destino):
    """Cópia consistente mesmo com o sistema aberto."""
    de, para = sqlite3.connect(origem), sqlite3.connect(destino)
    try:
        de.backup(para)
    finally:
        para.close()
        de.close()


def exportar(banco, prefixo='gsv2'):
    """(nome do arquivo, conteúdo, tipo) para o administrador baixar."""
    carimbo = datetime.now().strftime('%Y%m%d_%H%M%S')
    if not banco.postgres:
        with tempfile.TemporaryDirectory() as pasta:
            destino = Path(pasta) / 'copia.db'
            _copiar(banco.url, destino)
            return f'{prefixo}_{carimbo}.db', destino.read_bytes(), 'application/octet-stream'
    with banco.conectar() as c:
        tudo = {t: c.todos(f'SELECT * FROM {t}') for t in TABELAS}
    return f'{prefixo}_{carimbo}.json', json.dumps(tudo, ensure_ascii=False).encode(), 'application/json'


def copia_local(arquivo, pasta='backups', manter=30, prefixo='gsv2'):
    """Copia o banco antes de o sistema abrir e guarda as últimas cópias feitas assim."""
    arquivo = Path(arquivo)
    if not arquivo.is_file():
        return None
    pasta = Path(pasta)
    pasta.mkdir(exist_ok=True)
    destino = pasta / f"{prefixo}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.db"
    _copiar(arquivo, destino)
    # O padrão exige exatamente data e hora, para uma empresa nunca apagar a cópia de outra.
    padrao = re.compile(re.escape(prefixo) + r'_\d{8}_\d{6}\.db')
    antigas = sorted(p for p in pasta.iterdir() if padrao.fullmatch(p.name))
    for velha in antigas[:-manter]:
        velha.unlink()
    return destino
