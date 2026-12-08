"""Postos do contrato: leitura da planilha de quadro por local e cobertura pelas CCTs."""
import io
import json
import re
import zipfile

from gsv2.dados import UFS, chave, limpar

LIMITE = 5 * 1024 * 1024
LIMITE_ABERTO = 40 * 1024 * 1024
MAX_LINHAS = 2000
_CARGA = re.compile(r'(?:FUNCION[AÁ]RIOS?\s*)?(\d{1,2}(?:/\d{2})?)\s*H', re.I)
# E-mail, telefone, CNPJ e endereço da planilha não são lidos para o sistema.
_COLUNAS = {'CIDADE': 'municipio', 'UF': 'uf', 'PREFIXO': 'prefixo', 'SUBPREFIXO': 'subprefixo',
            'DEPENDENCIA': 'dependencia', 'TIPO': 'tipo', 'SERVICO': 'servico'}


def _texto(valor, limite=120):
    if isinstance(valor, float) and valor.is_integer():
        valor = int(valor)
    return limpar('' if valor is None else valor, limite)


def nome_do_municipio(texto):
    texto = limpar(texto, 100).upper()
    texto = re.sub(r'\bSTA(?:\.\s*|\s+)', 'SANTA ', texto)
    return re.sub(r'\bSTO(?:\.\s*|\s+)', 'SANTO ', texto)


def numero(valor):
    """Quantidade sem casas desnecessárias: 3, 0,5."""
    return str(int(valor)) if float(valor).is_integer() else f'{valor:.2f}'.replace('.', ',')


def _ordem_da_carga(carga):
    return -int(carga.split('/')[0].rstrip('h')), carga


def texto_do_quadro(quadro):
    return '; '.join(f'{numero(quadro[k])} x {k}' for k in sorted(quadro, key=_ordem_da_carga))


def somar(postos):
    total = {}
    for p in postos:
        for carga, qtd in p['quadro'].items():
            total[carga] = total.get(carga, 0) + qtd
    return {k: total[k] for k in sorted(total, key=_ordem_da_carga)}


def _cabecalho(linhas):
    for i, linha in enumerate(linhas[:10]):
        colunas, cargas = {}, {}
        for j, celula in enumerate(linha):
            texto = _texto(celula, 60)
            if chave(texto) in _COLUNAS:
                colunas.setdefault(_COLUNAS[chave(texto)], j)
            achou = _CARGA.fullmatch(texto)
            if achou:
                cargas[j] = f'{achou[1]}h'
        if 'municipio' in colunas and 'uf' in colunas and cargas:
            return i, colunas, cargas
    return None


def _ler_aba(linhas, inicio, colunas, cargas):
    postos, avisos, totais = [], [], {}
    for n, linha in enumerate(linhas[inicio + 1:], start=inicio + 2):
        def campo(nome):
            j = colunas.get(nome)
            return _texto(linha[j]) if j is not None and j < len(linha) else ''

        quadro, estranhas = {}, []
        for j, carga in cargas.items():
            valor = linha[j] if j < len(linha) else None
            if isinstance(valor, (int, float)) and not isinstance(valor, bool):
                if 0 < valor <= 10000:
                    quadro[carga] = quadro.get(carga, 0) + valor
                elif valor:
                    estranhas.append(carga)
            elif _texto(valor):
                estranhas.append(carga)
        municipio = nome_do_municipio(campo('municipio'))
        if not municipio:
            if quadro and not campo('dependencia'):
                totais = quadro           # linha de totais no fim da planilha
            elif quadro:
                avisos.append(f'Linha {n}: sem cidade; não foi importada.')
            continue
        if estranhas:
            avisos.append(f"Linha {n}: quantidade não reconhecida em {', '.join(estranhas)}.")
        if not quadro:
            avisos.append(f'Linha {n}: nenhum empregado informado.')
        prefixo = '-'.join(x for x in (campo('prefixo'), campo('subprefixo')) if x)
        postos.append({'linha': n, 'prefixo': prefixo, 'dependencia': campo('dependencia'),
                       'tipo': campo('tipo'), 'servico': campo('servico'), 'municipio': municipio,
                       'uf': campo('uf').upper(), 'quadro': quadro})
    return postos, avisos, totais


def ler_planilha(conteudo: bytes) -> dict:
    """Lê as abas visíveis que tenham Cidade, UF e colunas de carga horária."""
    import openpyxl

    if len(conteudo) > LIMITE:
        raise ValueError('A planilha passa de 5 MB.')
    try:
        with zipfile.ZipFile(io.BytesIO(conteudo)) as z:
            if sum(i.file_size for i in z.infolist()) > LIMITE_ABERTO:
                raise ValueError('A planilha é grande demais para ser lida.')
        livro = openpyxl.load_workbook(io.BytesIO(conteudo), read_only=True, data_only=True)
        postos, avisos, abas, ignoradas, totais = [], [], [], [], {}
        for aba in livro.worksheets:
            if aba.sheet_state != 'visible':
                ignoradas.append(f'{aba.title} (oculta)')
                continue
            linhas = []
            for linha in aba.iter_rows(max_col=100, values_only=True):
                linhas.append(linha)
                if len(linhas) > MAX_LINHAS:
                    raise ValueError(f'A aba {aba.title} tem mais de {MAX_LINHAS} linhas.')
            cabecalho = _cabecalho(linhas)
            if not cabecalho:
                ignoradas.append(f'{aba.title} (sem as colunas esperadas)')
                continue
            lidos, alertas, soma = _ler_aba(linhas, *cabecalho)
            postos += lidos
            avisos += alertas
            for k, v in soma.items():
                totais[k] = totais.get(k, 0) + v
            abas.append(aba.title)
        livro.close()
    except ValueError:
        raise
    except Exception as e:
        raise ValueError('Não consegui abrir a planilha. Envie um arquivo do Excel no formato .xlsx.') from e
    if not postos:
        raise ValueError('Não encontrei postos. A planilha precisa das colunas Cidade, UF e quantidades '
                         'por carga horária (por exemplo, 44h ou 30h).')
    if len(abas) > 1:
        avisos.append(f"Foram somadas {len(abas)} abas: {', '.join(abas)}. Confira se é isso mesmo.")
    soma = somar(postos)
    conferencia = ''
    if totais:
        if all(abs(soma.get(k, 0) - totais.get(k, 0)) < 0.001 for k in set(soma) | set(totais)):
            conferencia = 'A soma confere com a linha de totais da planilha.'
        else:
            avisos.append(f'A soma lida ({texto_do_quadro(soma)}) é diferente da linha de totais da '
                          f'planilha ({texto_do_quadro(totais)}). Confira antes de salvar.')
    return {'postos': postos, 'avisos': avisos, 'abas': abas, 'ignoradas': ignoradas,
            'conferencia': conferencia}


def uf_valida(uf):
    return uf in UFS


def carregar(c, contrato=0):
    linhas = c.todos(
        'SELECT p.*, m.nome AS municipio, m.uf FROM contrato_posto p JOIN municipios m ON m.id = p.municipio_id '
        'WHERE (? = 0 OR p.contrato_id = ?) ORDER BY m.uf, m.nome, p.dependencia, p.id', (contrato, contrato))
    for p in linhas:
        p['quadro'] = json.loads(p['quadro'])
        p['empregados'] = sum(p['quadro'].values())
    return linhas


def cobertura(c):
    """{convencao_id: {municipio_id, ...}}"""
    saida = {}
    for x in c.todos('SELECT convencao_id, municipio_id FROM convencao_municipio'):
        saida.setdefault(x['convencao_id'], set()).add(x['municipio_id'])
    return saida
