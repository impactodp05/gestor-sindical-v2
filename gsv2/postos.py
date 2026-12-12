"""Postos do contrato: leitura da planilha de locais e cobertura pelas CCTs."""
import io
import re
import zipfile

from gsv2.dados import UFS, chave, limpar

LIMITE = 5 * 1024 * 1024
LIMITE_ABERTO = 40 * 1024 * 1024
MAX_LINHAS = 2000
# Quantidades de empregados, e-mail, telefone, CNPJ e endereço da planilha não são lidos para o sistema.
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


def _cabecalho(linhas):
    for i, linha in enumerate(linhas[:10]):
        colunas = {}
        for j, celula in enumerate(linha):
            nome = chave(_texto(celula, 60))
            if nome in _COLUNAS:
                colunas.setdefault(_COLUNAS[nome], j)
        if 'municipio' in colunas and 'uf' in colunas:
            return i, colunas
    return None


def _ler_aba(linhas, inicio, colunas):
    postos, avisos = [], []
    for n, linha in enumerate(linhas[inicio + 1:], start=inicio + 2):
        def campo(nome):
            j = colunas.get(nome)
            return _texto(linha[j]) if j is not None and j < len(linha) else ''

        municipio = nome_do_municipio(campo('municipio'))
        prefixo = '-'.join(x for x in (campo('prefixo'), campo('subprefixo')) if x)
        if not municipio:
            # Linhas vazias e de totais não têm local; só avisa quando há um local sem cidade.
            if campo('dependencia'):
                avisos.append(f'Linha {n}: sem cidade; não foi importada.')
            continue
        postos.append({'linha': n, 'prefixo': prefixo, 'dependencia': campo('dependencia'),
                       'tipo': campo('tipo'), 'servico': campo('servico'), 'municipio': municipio,
                       'uf': campo('uf').upper()})
    return postos, avisos


def ler_planilha(conteudo: bytes) -> dict:
    """Lê os locais das abas visíveis que tenham as colunas Cidade e UF."""
    import openpyxl

    if len(conteudo) > LIMITE:
        raise ValueError('A planilha passa de 5 MB.')
    try:
        with zipfile.ZipFile(io.BytesIO(conteudo)) as z:
            if sum(i.file_size for i in z.infolist()) > LIMITE_ABERTO:
                raise ValueError('A planilha é grande demais para ser lida.')
        livro = openpyxl.load_workbook(io.BytesIO(conteudo), read_only=True, data_only=True)
        postos, avisos, abas, ignoradas = [], [], [], []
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
            lidos, alertas = _ler_aba(linhas, *cabecalho)
            postos += lidos
            avisos += alertas
            abas.append(aba.title)
        livro.close()
    except ValueError:
        raise
    except Exception as e:
        raise ValueError('Não consegui abrir a planilha. Envie um arquivo do Excel no formato .xlsx.') from e
    if not postos:
        raise ValueError('Não encontrei postos. A planilha precisa das colunas Cidade e UF.')
    if len(abas) > 1:
        avisos.append(f"Foram somadas {len(abas)} abas: {', '.join(abas)}. Confira se é isso mesmo.")
    return {'postos': postos, 'avisos': avisos, 'abas': abas, 'ignoradas': ignoradas}


MODELO_COLUNAS = ('Cidade', 'UF', 'Prefixo', 'Subprefixo', 'Dependência', 'Tipo', 'Serviço')
MODELO_INSTRUCOES = (
    'Como preencher a planilha de postos',
    '',
    'Preencha a aba "Postos": uma linha para cada local de trabalho do contrato.',
    'Cidade e UF são obrigatórias (UF com duas letras, por exemplo PE). As demais colunas são opcionais.',
    'Prefixo e Subprefixo identificam o posto; juntos viram "prefixo-subprefixo".',
    'Dependência é o nome do local, Tipo é o tipo do posto e Serviço é o serviço contratado.',
    'Não coloque aqui quantidades de empregados, e-mails, telefones, CNPJs nem endereços: eles não são importados.',
    'Pode apagar ou acrescentar abas com as colunas Cidade e UF; abas ocultas e abas sem essas colunas são ignoradas.',
    'Exemplo de linha: Cidade = Recife, UF = PE, Prefixo = 1234, Subprefixo = 01, Dependência = Agência Centro, '
    'Tipo = Agência, Serviço = Limpeza.',
    'Salve como Excel (.xlsx) e envie em Contratos > Importar planilha. Você confere tudo antes de gravar.',
)


def modelo_planilha() -> bytes:
    """Planilha .xlsx em branco, com as colunas que a importação reconhece."""
    import openpyxl
    from openpyxl.styles import Font

    livro = openpyxl.Workbook()
    aba = livro.active
    aba.title = 'Postos'
    aba.append(list(MODELO_COLUNAS))
    for celula in aba[1]:
        celula.font = Font(bold=True)
    for letra, largura in zip('ABCDEFG', (28, 6, 12, 12, 34, 22, 26)):
        aba.column_dimensions[letra].width = largura
    aba.freeze_panes = 'A2'
    ajuda = livro.create_sheet('Instruções')
    for linha in MODELO_INSTRUCOES:
        ajuda.append([linha])
    ajuda['A1'].font = Font(bold=True, size=13)
    ajuda.column_dimensions['A'].width = 120
    saida = io.BytesIO()
    livro.save(saida)
    return saida.getvalue()


def uf_valida(uf):
    return uf in UFS


def carregar(c, contrato=0):
    return c.todos(
        'SELECT p.id, p.contrato_id, p.municipio_id, p.prefixo, p.dependencia, p.tipo, p.servico, m.nome AS municipio, m.uf FROM contrato_posto p JOIN municipios m ON m.id = p.municipio_id '
        'WHERE (? = 0 OR p.contrato_id = ?) ORDER BY m.uf, m.nome, p.dependencia, p.id', (contrato, contrato))


def cobertura(c):
    """{convencao_id: {municipio_id, ...}}"""
    saida = {}
    for x in c.todos('SELECT convencao_id, municipio_id FROM convencao_municipio'):
        saida.setdefault(x['convencao_id'], set()).add(x['municipio_id'])
    return saida


def manuais(c):
    """{(contrato_id, municipio_id): convencao_id} indicados pelo usuário."""
    return {(x['contrato_id'], x['municipio_id']): x['convencao_id']
            for x in c.todos('SELECT * FROM contrato_municipio_cct')}


def cobre_o_posto(posto, cct_id, cobre, indicados):
    """A CCT cobre pela base territorial ou por indicação do usuário neste contrato."""
    return (posto['municipio_id'] in cobre.get(cct_id, ())
            or indicados.get((posto['contrato_id'], posto['municipio_id'])) == cct_id)
