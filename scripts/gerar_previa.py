"""Gera uma página HTML local com o que o leitor extraiu de cada CCT.

Uso: python -m scripts.gerar_previa saida.html arquivo.pdf CNPJ [arquivo.pdf CNPJ ...]
"""
import json
import sys
from pathlib import Path

from gsv2.leitor import ler_cct

MODELO = Path(__file__).with_name('previa.html')


def main(argv):
    saida, pares = argv[0], argv[1:]
    dados = [ler_cct(Path(a).read_bytes(), c) for a, c in zip(pares[::2], pares[1::2])]
    for d, c in zip(dados, pares[1::2]):
        d['cnpj'] = c
    carga = json.dumps(dados, ensure_ascii=False).replace('<', '\\u003c')
    Path(saida).write_text(MODELO.read_text(encoding='utf-8').replace('__DADOS__', carga), encoding='utf-8')


if __name__ == '__main__':
    main(sys.argv[1:])
