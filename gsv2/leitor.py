"""Leitura de CCT em PDF com texto (padrão Sistema Mediador), sem IA e sem custo.

O PDF é lido em memória e não é gravado. Tudo o que é extraído é uma SUGESTÃO
para revisão: o que não for reconhecido fica vazio, nunca é inventado.
"""
from __future__ import annotations

import io
import re
import unicodedata

import pdfplumber

# Depois de "R$" o valor pode vir sem ponto no milhar ("R$ 1234,56") ou sem centavos ("R$ 1.234").
DINHEIRO = re.compile(r'R\$\s*(\d{1,3}(?:\.\d{3})+(?:,\d{2})?|\d+(?:,\d{2})?)(?!\d|[.,]\d)'
                      r'|(?<![\d.,])(\d{1,3}(?:\.\d{3})*,\d{2})(?=\s*\([^)]*?rea(?:l|is))')
PERCENTUAL = re.compile(r'(\d{1,3}(?:,\d+)?)\s*%')
# Percentual só por extenso ("dez por cento"); quando há "10%" na mesma frase, vale o número.
_UNIDADES = {'um': 1, 'uma': 1, 'dois': 2, 'duas': 2, 'tres': 3, 'quatro': 4, 'cinco': 5, 'seis': 6, 'sete': 7,
             'oito': 8, 'nove': 9}
_DEZ_A_DEZENOVE = {'dez': 10, 'onze': 11, 'doze': 12, 'treze': 13, 'catorze': 14, 'quatorze': 14, 'quinze': 15,
                   'dezesseis': 16, 'dezessete': 17, 'dezoito': 18, 'dezenove': 19}
_DEZENAS = {'vinte': 20, 'trinta': 30, 'quarenta': 40, 'cinquenta': 50, 'sessenta': 60, 'setenta': 70,
            'oitenta': 80, 'noventa': 90}
_PALAVRA_NUMERO = '|'.join(sorted({*_UNIDADES, *_DEZ_A_DEZENOVE, *_DEZENAS, 'cem'}, key=len, reverse=True))
_POR_EXTENSO = re.compile(rf'\b((?:{_PALAVRA_NUMERO})(?:\s+e\s+(?:{_PALAVRA_NUMERO}))?)\s+por\s+cento\b', re.I)
CNPJ = re.compile(r'\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2}')
# O mesmo CNPJ quando a linha do PDF quebra no meio dele ("00.000.000/0000-" e "00" na linha de baixo):
# aceita espaço entre qualquer dígito ou sinal. Depois de achado, os espaços são retirados.
CNPJ_QUEBRADO = r'\s*'.join(re.escape(ch) if not ch.isdigit() else r'\d' for ch in '00.000.000/0000-00')
MESES = ('janeiro', 'fevereiro', 'março', 'abril', 'maio', 'junho', 'julho',
         'agosto', 'setembro', 'outubro', 'novembro', 'dezembro')
_MES = '|'.join(MESES)


def _numero_por_extenso(texto: str):
    total = 0
    for palavra in re.split(r'\s+e\s+', sem_acento(texto).lower()):
        valor = {**_UNIDADES, **_DEZ_A_DEZENOVE, **_DEZENAS, 'cem': 100}.get(palavra.strip())
        if valor is None:
            return None
        total += valor
    return total if 0 < total <= 100 else None


def percentuais(texto: str) -> list:
    """'10%' -> ['10']; só 'dez por cento' (sem número) -> ['10']."""
    achados = PERCENTUAL.findall(texto)
    if achados:
        return achados
    numeros = (_numero_por_extenso(m.group(1)) for m in _POR_EXTENSO.finditer(texto))
    return [str(n) for n in numeros if n]


def sem_acento(texto: str) -> str:
    return ''.join(c for c in unicodedata.normalize('NFKD', texto or '') if not unicodedata.combining(c)).upper()


def so_digitos(texto: str) -> str:
    return re.sub(r'\D', '', texto or '')


# ---------------------------------------------------------------- PDF -> linhas
def _cabecalho_rodape(t: str) -> bool:
    return bool(re.match(r'^\d{2}/\d{2}/\d{2,4},? \d{2}:\d{2}\b', t)
                or re.match(r'^https?://\S*mediador/Resumo', t, re.I))


def ler_pdf(conteudo: bytes):
    """Devolve (linhas, tabelas) na ordem de leitura."""
    linhas, tabelas = [], []
    with pdfplumber.open(io.BytesIO(conteudo)) as pdf:
        if len(pdf.pages) > 200:
            raise ValueError('PDF com mais de 200 páginas.')
        for n, pagina in enumerate(pdf.pages):
            for l in pagina.extract_text_lines():
                t = ' '.join(l['text'].split())
                if not t or _cabecalho_rodape(t):
                    continue
                centro = (l['x0'] + l['x1']) / 2
                linhas.append({'pag': n, 'top': l['top'], 'x0': l['x0'], 'texto': t,
                               'centrada': abs(centro - pagina.width / 2) < 12 and l['x0'] > 70})
            for tab in pagina.find_tables():
                tabelas.append({'pag': n, 'top': tab.bbox[1], 'linhas': tab.extract()})
            # Solta os objetos da página já lida; sem isso a memória cresce página a página.
            pagina.close()
    if sum(len(l['texto']) for l in linhas) < 500:
        raise ValueError('O PDF não tem texto selecionável (parece digitalizado).')
    return linhas, tabelas


# ---------------------------------------------------------------- cláusulas
_INICIO = re.compile(r'^CL[ÁA]USULA\s+([A-ZÀ-Ú ]+?)\s*[-–]\s*(.+)$')


def separar_clausulas(linhas):
    preambulo, clausulas, grupo, atual = [], [], '', None
    anterior = None

    # Título de seção é o texto centralizado que vem imediatamente antes de uma
    # cláusula. Texto centralizado no meio da cláusula (quadros) é preservado.
    de_secao = set()
    for i, l in enumerate(linhas):
        if _INICIO.match(l['texto']):
            j = i - 1
            while j >= 0 and i - j <= 3 and linhas[j]['centrada'] and len(linhas[j]['texto']) < 110 \
                    and not linhas[j]['texto'].endswith(('.', ';', ':', ',')):
                de_secao.add(j)
                j -= 1

    for i, l in enumerate(linhas):
        t = l['texto']
        m = _INICIO.match(t)
        if m:
            atual = {'numero': len(clausulas) + 1, 'ordinal': m.group(1).strip(),
                     'titulo': m.group(2).strip(), 'grupo': grupo, 'linhas': [],
                     'inicio': (l['pag'], l['top'])}
            clausulas.append(atual)
            anterior = l
            continue
        if atual and (t == '}' or t == 'ANEXOS'):
            break
        continua_titulo = (atual and not atual['linhas'] and anterior and l['pag'] == anterior['pag']
                           and l['top'] - anterior['top'] <= 18 and t == t.upper() and len(t) < 110
                           and not re.search(r'[.;:]$|\d,\d{2}', t))
        if continua_titulo:
            atual['titulo'] += ' ' + t
            anterior = l
            continue
        if i in de_secao and atual:
            grupo = t
            continue
        (atual['linhas'] if atual else preambulo).append(l)
        anterior = l
    for c in clausulas:
        c['titulo'] = ' '.join(c['titulo'].split())
        c['texto'] = _paragrafos(c['linhas'])
    return preambulo, clausulas


def _paragrafos(linhas) -> str:
    saida, ant = [], None
    for l in linhas:
        novo = (ant is None or l['pag'] == ant['pag'] and l['top'] - ant['top'] > 17
                or re.match(r'^(Par[áa]grafo|PAR[ÁA]GRAFO|§|[a-z]\)|[IVX]+ ?[-–]|\d+[.)\-] )', l['texto']))
        if novo:
            saida.append(l['texto'])
        else:
            saida[-1] += ' ' + l['texto']
        ant = l
    return '\n'.join(saida)


def _corrido(clausula) -> str:
    return ' '.join(clausula['texto'].split())


# ---------------------------------------------------------------- identificação
def partes_do_preambulo(preambulo):
    texto = ' '.join(l['texto'] for l in preambulo)
    texto = re.split(r'celebram a presente', texto)[0]
    texto = re.split(r'mediador/\.?', texto)[-1]
    partes = []
    for trecho in re.split(r';\s*(?:E\s+)?', texto):
        m = re.search(r'^\s*(?:E\s+)?(.+?),?\s*CNPJ\s*n\.?\s*(' + CNPJ_QUEBRADO + ')', trecho)
        if m:
            partes.append({'nome': m.group(1).strip(' ,'), 'cnpj': re.sub(r'\s', '', m.group(2))})
    return partes


def identificacao(preambulo, clausulas, cnpj_informado):
    topo = ' '.join(l['texto'] for l in preambulo)
    partes = partes_do_preambulo(preambulo)
    alvo = next((p for p in partes if so_digitos(p['cnpj']) == so_digitos(cnpj_informado)), None)
    reg = re.search(r'REGISTRO NO MTE:\s*([A-Z]{2}\d+/\d{4})', topo)
    dados = {'nome_completo': alvo['nome'] if alvo else '', 'partes': partes,
             'registro_mte': reg.group(1) if reg else '',
             'vigencia_inicio': '', 'vigencia_fim': '', 'data_base': ''}
    vig = next((c for c in clausulas if 'VIGENCIA' in sem_acento(c['titulo'])), None)
    if vig:
        t = _corrido(vig)
        data = r'(\d{1,2})º? de (' + _MES + r') (?:de )?(\d{4})'
        m = re.search(r'per[íi]odo de ' + data + r' a ' + data, t, re.I)
        if m:
            d1, m1, a1, d2, m2, a2 = m.groups()
            dados['vigencia_inicio'] = f'{int(d1):02d}/{MESES.index(m1.lower()) + 1:02d}/{a1}'
            dados['vigencia_fim'] = f'{int(d2):02d}/{MESES.index(m2.lower()) + 1:02d}/{a2}'
        m = re.search(r'data-base da categoria em (\d{1,2})º? de (' + _MES + ')', t, re.I)
        if m:
            dados['data_base'] = f'{int(m.group(1)):02d}/{MESES.index(m.group(2).lower()) + 1:02d}'
    return dados


UF_NOMES = {'AC': 'ACRE', 'AL': 'ALAGOAS', 'AP': 'AMAPA', 'AM': 'AMAZONAS', 'BA': 'BAHIA', 'CE': 'CEARA',
            'DF': 'DISTRITO FEDERAL', 'ES': 'ESPIRITO SANTO', 'GO': 'GOIAS', 'MA': 'MARANHAO', 'MT': 'MATO GROSSO',
            'MS': 'MATO GROSSO DO SUL', 'MG': 'MINAS GERAIS', 'PA': 'PARA', 'PB': 'PARAIBA', 'PR': 'PARANA',
            'PE': 'PERNAMBUCO', 'PI': 'PIAUI', 'RJ': 'RIO DE JANEIRO', 'RN': 'RIO GRANDE DO NORTE',
            'RS': 'RIO GRANDE DO SUL', 'RO': 'RONDONIA', 'RR': 'RORAIMA', 'SC': 'SANTA CATARINA',
            'SP': 'SAO PAULO', 'SE': 'SERGIPE', 'TO': 'TOCANTINS'}
_UF_DO_NOME = {nome: uf for uf, nome in UF_NOMES.items()}
_NOMES_DE_ESTADO = '|'.join(sorted(_UF_DO_NOME, key=len, reverse=True))
# "PE", "Pernambuco", "Estado de Pernambuco", "todo o Estado de São Paulo", "todos os municípios do Estado de SP".
_ESTADO_INTEIRO = re.compile(
    r'(?:(?:TODO|TODOS|TODA)\s+(?:O|OS|A)?\s*(?:TERRITORIO|MUNICIPIOS?|EXTENSAO)?\s*(?:DO|DE|DA)?\s*)?'
    r'(?:(?:O\s+)?ESTADOS?\s+(?:DE|DO|DA)\s+)?(' + _NOMES_DE_ESTADO + r'|' + '|'.join(UF_NOMES) + r')')


def estado_do_item(texto):
    """UF quando o item é só um estado inteiro ("PE", "Estado de Pernambuco"); vazio nos demais."""
    t = sem_acento(' '.join((texto or '').split())).strip(' .;')
    achou = _ESTADO_INTEIRO.fullmatch(t)
    if not achou:
        return ''
    return achou.group(1) if achou.group(1) in UF_NOMES else _UF_DO_NOME.get(achou.group(1), '')


def base_territorial(clausulas):
    c = next((c for c in clausulas if 'ABRANGENCIA' in sem_acento(c['titulo'])), None)
    if not c:
        return {'categoria': '', 'municipios': [], 'estados': [], 'clausula': None}
    t = _corrido(c)
    m = re.search(r'abrang[êe]ncia territorial em\s+(.+)$', t, re.I)
    lista = m.group(1).strip().rstrip('.') if m else ''
    lista = re.sub(r'(/[A-Z]{2})\s+e\s+', r'\1, ', lista)
    municipios, estados = [], []
    for item in lista.split(','):
        achou = re.fullmatch(r'\s*(.+?)\s*/\s*([A-Z]{2})\s*\.?', item)
        if achou:
            nome = ' '.join(achou.group(1).split()).upper() + '/' + achou.group(2)
            if nome not in municipios:
                municipios.append(nome)
            continue
        fim = re.split(r'\.\s', item.strip(), maxsplit=1)           # "PE. Parágrafo único ..." termina a lista
        for parte in re.split(r'\s+E\s+', fim[0], flags=re.I):      # "PE e SP"
            uf = estado_do_item(parte)
            if uf and uf not in estados:
                estados.append(uf)
        if len(fim) > 1:
            break
    if not municipios and not estados:      # "A convenção abrange todo o Estado de São Paulo."
        for achou in re.finditer(r'\bESTADOS?\s+(?:DE|DO|DA)\s+(' + _NOMES_DE_ESTADO + r')\b', sem_acento(t)):
            uf = _UF_DO_NOME[achou.group(1)]
            if uf not in estados:
                estados.append(uf)
    cat = re.search(r'categoria\(s\)\s*(.+?)\s*,\s*com abrang', t, re.I)
    return {'categoria': cat.group(1).strip(' "“”') if cat else '', 'municipios': municipios,
            'estados': estados, 'clausula': c['numero']}


# ---------------------------------------------------------------- funções e salários
_VALOR_SOLTO = re.compile(r'^(?:R\$)?\s*(\d{1,3}(?:\.\d{3})*,\d{2})$')
_LINHA_CBO = re.compile(r'(?<!\d)(\d{4}(?:-\d{2})?)\s+(\d{1,3}(?:\.\d{3})*,\d{2})(?!\d)')


def _clausula_em(clausulas, posicao):
    anteriores = [c for c in clausulas if c['inicio'] <= posicao]
    return anteriores[-1] if anteriores else None


def _clausula_salarial(c) -> bool:
    titulo = sem_acento(c['titulo'])
    return bool(re.search(r'PISO|SALARIO NORMATIVO|TABELA SALARIAL|SALARIOS NORMATIVOS', titulo)) \
        and 'REDUZIDA' not in titulo


def funcoes_salarios(clausulas, tabelas):
    achados, com_tabela = [], set()
    ultima = None
    for tab in tabelas:
        c = _clausula_em(clausulas, (tab['pag'], tab['top']))
        # tabela que continua na página seguinte permanece na mesma cláusula
        if not c or not (_clausula_salarial(c) or c is ultima):
            continue
        for linha in tab['linhas']:
            celulas = [' '.join((x or '').split()) for x in linha]
            valor = next((m for m in (_VALOR_SOLTO.match(x) for x in reversed(celulas)) if m), None)
            nome = next((x for x in celulas if re.search(r'[A-Za-zÀ-ú]{3}', x) and not _VALOR_SOLTO.match(x)), '')
            if valor and nome:
                achados.append({'funcao': nome, 'salario': valor.group(1), 'cbo': '', 'clausula': c['numero']})
                com_tabela.add(c['numero'])
                ultima = c
    # Tabelas sem bordas: agrupa linhas próximas e procura "CBO  salário".
    for c in clausulas:
        if not _clausula_salarial(c) or c['numero'] in com_tabela:
            continue
        blocos, ant = [], None
        for l in c['linhas']:
            if ant and l['pag'] == ant['pag'] and l['top'] - ant['top'] <= 13:
                blocos[-1].append(l['texto'])
            else:
                blocos.append([l['texto']])
            ant = l
        for bloco in blocos:
            texto = ' '.join(bloco)
            valores = _LINHA_CBO.findall(texto)
            if len(valores) == 1:
                nome = ' '.join(_LINHA_CBO.sub(' ', texto).split())
                achados.append({'funcao': nome, 'salario': valores[0][1], 'cbo': valores[0][0],
                                'clausula': c['numero']})
    # Sem tabela: funções escritas no texto, uma por item ("A) PORTEIRO:" e o valor "R$ ..." logo abaixo).
    com_achado = {f['clausula'] for f in achados}
    for c in clausulas:
        if _clausula_salarial(c) and c['numero'] not in com_achado:
            achados.extend(_funcoes_em_texto(c) or _piso_unico(c))
    return achados


def _piso_unico(c):
    """Cláusula de piso com um único valor ("o piso salarial será de R$ 1.700,00") vira uma função
    com o nome da cláusula."""
    valores = {a or b for a, b in DINHEIRO.findall(_corrido(c))}
    if len(valores) != 1:
        return []
    return [{'funcao': ' '.join(c['titulo'].split()).strip(' .-–'), 'salario': valores.pop(), 'cbo': '',
             'clausula': c['numero']}]


_ITEM_DE_FUNCAO = re.compile(r'^(?:[A-Z]{1,2}\d{0,2}\)|\d{1,2}\s*[.)\-–]|[a-z]\))\s*(.+)$')
_VALOR_NO_INICIO = re.compile(r'^R\$\s*(\d{1,3}(?:\.\d{3})*,\d{2})')


def _em_maiusculas(texto) -> bool:
    letras = [ch for ch in texto if ch.isalpha()]
    return len(letras) >= 3 and sum(ch.isupper() for ch in letras) / len(letras) > 0.8


def _separar_funcoes(nome):
    """'MECÂNICO, PEDREIRO, GARAGISTA (MANOBRISTA)' vira uma função por vírgula (fora de parênteses)."""
    partes, atual, nivel = [], '', 0
    for ch in nome:
        nivel += (ch == '(') - (ch == ')')
        if ch == ',' and nivel == 0:
            partes.append(atual)
            atual = ''
        else:
            atual += ch
    partes.append(atual)
    return [p for p in (' '.join(x.split()).strip(' :.;-–') for x in partes) if p]


def _funcoes_em_texto(c):
    """Funções listadas em itens no texto da cláusula de piso. O primeiro valor depois do nome é o
    salário; linhas de explicação ("Assim considerados...", "Composição: ...") são ignoradas."""
    achados, nome = [], ''
    for linha in (l['texto'].strip() for l in c['linhas']):      # linhas do PDF, sem juntar parágrafos
        item = _ITEM_DE_FUNCAO.match(linha)
        if item and _em_maiusculas(DINHEIRO.split(item.group(1))[0]):
            resto = item.group(1)
            valor = re.search(r'R\$\s*(\d{1,3}(?:\.\d{3})*,\d{2})', resto)
            nome = resto[:valor.start()] if valor else resto
            if valor:
                achados += [{'funcao': f, 'salario': valor.group(1), 'cbo': '', 'clausula': c['numero']}
                            for f in _separar_funcoes(nome)]
                nome = ''
            continue
        valor = _VALOR_NO_INICIO.match(linha)
        if nome and valor:
            achados += [{'funcao': f, 'salario': valor.group(1), 'cbo': '', 'clausula': c['numero']}
                        for f in _separar_funcoes(nome)]
            nome = ''
        elif nome and _em_maiusculas(linha) and not DINHEIRO.search(linha):
            nome += ' ' + linha                     # nome que continua na linha de baixo
    return achados if len(achados) >= 2 else []


# ---------------------------------------------------------------- benefícios
BENEFICIOS = (
    # rótulo, padrão no título, padrão no texto (usado só se nenhum título servir)
    ('Vale alimentação / refeição', r'ALIMENTACAO(?! PARA)|REFEIC(?:AO|OES)(?! E DESCANSO)|LANCHE', None),
    ('Cesta básica', r'CESTA', None),
    ('Prêmio assiduidade', r'ASSIDUIDADE', r'PREMIO (?:DE )?ASSIDUIDADE'),
    ('Plano de saúde', r'SAUDE(?! E SEGURANCA)|PLANO MEDICO|ASSISTENCIA MEDICA|CONSULTA MEDICA|PROTECAO SOCIAL',
     r'PLANO DE SAUDE|ASSISTENCIA MEDICA'),
    ('Plano odontológico', r'ODONTO', r'(?:PLANO|ASSISTENCIA) ODONTOLOGIC'),
    ('Seguro de vida', r'SEGURO (?:DE VIDA|OBRIGATORIO|EM GRUPO|DE ACIDENTES PESSOAIS)', r'CONTRATAR(?:AO)? .{0,20}SEGURO DE VIDA'),
    ('Benefício social (familiar / sindical)', r'BENEFICIO SOCIAL|BENEFICIO FAMILIAR|PLANO DE BENEFICIO', None),
    ('PQM', r'\bPQM\b|QUALIFICACAO PROFISSIONAL E MARKETING', None),
    ('PAF', r'\bPAF\b|(?:PROGRAMA|PLANO) DE (?:ASSISTENCIA|AMPARO|APOIO) (?:AO )?FAMILIAR', None),
)

# Só marca o custeio pela empresa quando a redação é explícita.
_PAGO_PELA_EMPRESA = re.compile(
    r'empresas,?[^.;]{0,80}?\b(?:recolher[ãa]o|pagar[ãa]o|contribuir[ãa]o)|cabendo [àa]s empresas[^.;]{0,60}?contribuir|suportad[ao] (?:exclusivamente|integralmente) pelas empresas', re.I)


def _trechos_com_valor(texto):
    trechos = []
    for frase in re.split(r'(?<=[.;:])\s+(?=[A-ZÀ-Ú•a-z])', texto):
        valores = [a or b for a, b in DINHEIRO.findall(frase)]
        achados = percentuais(frase)
        if valores or achados:
            trechos.append({'valores': valores, 'percentuais': achados, 'trecho': frase[:320]})
    return trechos


# Teto de salário para ter direito ("quem ganha até R$ X") não é o valor do benefício.
_TETO_SALARIAL = re.compile(r'(?:ganh\w+|perceb\w+|sal[áa]rios?|remunera[çc][ãa]o)\s[^.;]{0,25}?'
                            r'(?:at[ée]|superior(?:es)?|acima|inferior(?:es)?)\b[^.;$]{0,30}(?:R\$\s*)?$', re.I)


def _valor_do_beneficio(texto):
    for m in DINHEIRO.finditer(texto):
        if not _TETO_SALARIAL.search(texto[max(0, m.start() - 90):m.start()]):
            return m.group(1) or m.group(2)
    return ''


# "10% do salário", "5% (cinco por cento) sobre o piso": percentual calculado sobre uma base.
_BASE_DO_PERCENTUAL = re.compile(r'^\s*(?:\([^)]{0,40}\)\s*)?(?:sobre|d[oae]s?|calculad[oa] sobre)\s+(?:o |a |os |as )?'
                                 r'(?:valor |respectiv[oa] )?(?:sal[áa]rio|piso|remunera|folha|vencimento|menor)', re.I)


def _percentual_do_beneficio(texto):
    """Percentual do benefício quando a redação diz sobre o que ele incide. Desconto do empregado,
    reajuste e multa não contam."""
    for frase in re.split(r'(?<=[.;])\s+', texto):
        for m in PERCENTUAL.finditer(frase):
            antes = frase[max(0, m.start() - 80):m.start()]
            if re.search(r'descont|reajust|multa|corrig|limitad|at[ée]\s*$', antes, re.I):
                continue
            if _BASE_DO_PERCENTUAL.match(frase[m.end():]):
                return m.group(1)
        if not PERCENTUAL.search(frase):
            for m in _POR_EXTENSO.finditer(frase):
                numero = _numero_por_extenso(m.group(1))
                if numero and _BASE_DO_PERCENTUAL.match(frase[m.end():]) \
                        and not re.search(r'descont|reajust|multa', frase[max(0, m.start() - 80):m.start()], re.I):
                    return str(numero)
    return ''


def _parcela_do_empregado(texto):
    """Valor do benefício descontado do empregado (ex.: dependentes no PAF)."""
    for frase in re.split(r'(?<=[.;])\s+(?=[A-ZÀ-Ú])', texto):
        valor = DINHEIRO.search(frase)
        if valor and re.search(r'empregad[oa]', frase, re.I) and re.search(r'descontad[oa] (?:em folha|do sal[áa]rio)', frase, re.I):
            return {'valor': valor.group(1) or valor.group(2),
                    'opcional': bool(re.search(r'desejar|optar|op[çc][ãa]o|facultativ', frase, re.I)),
                    'dependentes': bool(re.search(r'dependente', frase, re.I))}
    return None


def _concede(texto, padrao):
    """Sem título próprio, citar o benefício não basta: a cláusula precisa trazer
    um valor ou obrigar a concedê-lo na mesma frase."""
    plano = sem_acento(texto)
    if not re.search(padrao, plano):
        return False
    if DINHEIRO.search(texto):
        return True
    return any(re.search(padrao, frase) and re.search(r'(?:CONCEDER|FORNECER|CONTRATAR|OFERECER|DISPONIBILIZAR|MANTER)AO', frase)
               for frase in re.split(r'(?<=[.;])\s+', plano))


def desconto_do_vale(texto):
    """Quanto pode ser descontado do empregado pelo vale (ex.: "até 20%")."""
    m = re.search(r'descont[^.]{0,160}?((?:at[ée]\s+)?(?:R\$\s*\d[\d.]*,\d{2}|\d{1,2}(?:,\d+)?\s*%))', texto, re.I)
    return ' '.join(m.group(1).split()) if m else ''


def jornada_do_vale(texto):
    """Trecho que condiciona o valor à carga horária; é sugestão para revisão."""
    m = re.search(r'(?:que (?:cumpram|cumprem|laboram|laborarem|trabalham|trabalharem)|jornada (?:di[áa]ria |mensal |semanal )?'
                  r'(?:de|em|superior|inferior|igual))[^.;]{0,200}?hora[^.;]{0,90}', texto, re.I)
    if not m:
        return ''
    trecho = re.split(r',\s*isto [ée]|\)\s+aux[íi]lio|\s+aux[íi]lio[- ]', m.group(0))[0]
    if trecho.count('(') > trecho.count(')'):
        trecho += ')'
    return ' '.join(trecho.split()).strip(' ,')[:240]


def jornada_do_premio(texto):
    """Frases que trazem valor e carga horária juntos (ex.: metade para 4 horas)."""
    frases = [f for f in re.split(r'(?<=[.;])\s+(?=[A-ZÀ-Ú])', texto)
              if DINHEIRO.search(f) and re.search(r'\bhoras?\b', f, re.I)]
    junto = ' '.join(' '.join(frases).split())
    return junto[:420] if junto else jornada_do_vale(texto)


_PRAZO_DIA_UTIL = re.compile(r'at[ée]\s+o\s+(\d{1,2})\s*[º°o]?\s*(?:\([^)]{0,20}\)\s*)?dia\s+[úu]til', re.I)
_PRAZO_DIA = re.compile(r'at[ée]\s+o\s+dia\s+(\d{1,2})\b', re.I)
_ENTREGA = re.compile(r'fornec|pag|entreg|cr[ée]dit|concess|conced|disponibiliz|repass', re.I)


def data_de_pagamento(texto):
    """Prazo para pagar ou fornecer o benefício: '5º dia útil' ou 'dia 10'. Só frases que falam
    em fornecer, pagar, entregar ou creditar contam."""
    for frase in re.split(r'(?<=[.;])\s+', texto):
        if not _ENTREGA.search(frase):
            continue
        m = _PRAZO_DIA_UTIL.search(frase)
        if m:
            return f'{int(m.group(1))}º dia útil'
        m = _PRAZO_DIA.search(frase)
        if m and 1 <= int(m.group(1)) <= 31:
            return f'dia {int(m.group(1))}'
    return ''


def periodicidade_do_valor(texto, valor):
    """'dia' ou 'mes' quando escrito logo depois do valor ("R$ 33,00/dia", "por mês")."""
    i = texto.find(valor)
    if i < 0:
        return ''
    depois = sem_acento(texto[i + len(valor):i + len(valor) + 30])
    if re.match(r'\s*(?:\([^)]*\)\s*)?(?:/\s*DIA|POR DIA|AO DIA|DIARI)', depois):
        return 'dia'
    if re.match(r'\s*(?:\([^)]*\)\s*)?(?:/\s*MES|POR MES|AO MES|MENSA)', depois):
        return 'mes'
    return ''


# "Jornada de 120h mensais (04h diárias) – R$ 20,63/dia": um valor por carga horária.
_VALOR_POR_JORNADA = re.compile(r'^(.{0,120}?(?:jornada|hora|\d+\s*h\b|12\s*x\s*36).{0,80}?)\s*[–\-:]\s*'
                                r'R\$\s*(\d{1,3}(?:\.\d{3})*,\d{2})', re.I)


def valores_por_jornada(c):
    linhas = [_VALOR_POR_JORNADA.match(l.strip()) for l in c['texto'].split('\n')]
    achados = [(' '.join(m.group(1).split()).strip(' –-:'), m.group(2)) for m in linhas if m]
    return achados if len(achados) >= 2 else []


def beneficios(clausulas):
    saida = []
    com_titulo_proprio = {c['numero'] for c in clausulas for nome, no_titulo, _ in BENEFICIOS
                          if re.match(r'PAF|PQM|Benefício social', nome) and re.search(no_titulo, sem_acento(c['titulo']))}
    for rotulo, no_titulo, no_texto in BENEFICIOS:
        achadas = [c for c in clausulas if re.search(no_titulo, sem_acento(c['titulo']))
                   and 'CONTRIBUICAO' not in sem_acento(c['titulo'])]
        origem = 'título'
        if not achadas and no_texto:
            achadas = [c for c in clausulas if c['numero'] not in com_titulo_proprio
                       and _concede(_corrido(c), no_texto)]
            origem = 'texto'
        itens = []
        for c in achadas:
            trechos = _trechos_com_valor(_corrido(c))
            principal = _valor_do_beneficio(_corrido(c))
            prazo = data_de_pagamento(_corrido(c))
            por_jornada = valores_por_jornada(c) if rotulo.startswith(('Vale', 'Cesta')) else []
            if por_jornada:
                for jornada, valor in por_jornada:
                    itens.append({'clausula': c['numero'], 'titulo': c['titulo'], 'valor': valor,
                                  'periodicidade': periodicidade_do_valor(c['texto'], valor),
                                  'data_limite': prazo, 'pago_pela_empresa': False, 'parcela_empregado': None,
                                  'desconto_vale': desconto_do_vale(_corrido(c)) if rotulo.startswith('Vale') else '',
                                  'carga_horaria': jornada, 'percentual': '', 'pagamento': 'mensal', 'trechos': trechos[:6],
                                  'conferir': origem == 'texto'})
                continue
            pct = '' if rotulo.startswith('Vale') else _percentual_do_beneficio(_corrido(c))
            itens.append({'clausula': c['numero'], 'titulo': c['titulo'], 'valor': principal, 'percentual': pct,
                          'pagamento': 'mensal',
                          'periodicidade': periodicidade_do_valor(_corrido(c), principal) if principal else '',
                          'data_limite': prazo,
                          'pago_pela_empresa': bool(re.search(r'sa[úu]de|odontol|social|PQM|PAF', rotulo, re.I)
                                                    and _PAGO_PELA_EMPRESA.search(_corrido(c))),
                          'parcela_empregado': _parcela_do_empregado(_corrido(c)),
                          'desconto_vale': desconto_do_vale(_corrido(c)) if rotulo.startswith('Vale') else '',
                          'carga_horaria': (jornada_do_vale(_corrido(c)) if rotulo.startswith('Vale')
                                            else jornada_do_premio(_corrido(c)) if rotulo.startswith('Prêmio') else ''),
                          'trechos': trechos[:6],
                          'conferir': origem == 'texto' or not (principal or pct)})
        saida.append({'beneficio': rotulo, 'itens': itens})
    usadas = {i['clausula'] for e in saida for i in e['itens']}
    return _unir_compartilhados(saida) + _outros_beneficios(clausulas, usadas)


# Auxílios e gratificações com valor que não se encaixam nos benefícios acima viram um benefício
# com o nome da própria cláusula, marcado para conferir.
# Participação nos lucros ou resultados entra mesmo sem valor escrito (as regras costumam ficar num acordo à parte).
_PARTICIPACAO = re.compile(r'\bPLR\b|\bPPR\b|PARTICIPACAO NOS (?:LUCROS|RESULTADOS)')
# Pagamento extra num dia do ano ("Dia do Trabalhador em Asseio", "Dia do Comerciário").
_DIA_DA_CATEGORIA = re.compile(r'\bDIA D[OA]S? (?:TRABALHADOR|COMERCIARI|CATEGORIA|PROFISSIONA|VIGILANTE|MOTORISTA|'
                               r'EMPREGAD|SERVIDOR|BANCARI|METALURGIC|VIGIA|PORTEIR|GARI|FAXINEIR|ZELADOR)')
_OUTRO_BENEFICIO = re.compile(r'AUXILIO|CRECHE|FUNERAL|\bPLR\b|\bPPR\b|PARTICIPACAO NOS (?:LUCROS|RESULTADOS)|ABONO|'
                              r'EDUCACIONAL|BOLSA DE ESTUDO')
_NAO_E_BENEFICIO = re.compile(r'CONTRIBUICAO|MENSALIDADE|MULTA|DOENCA|ACIDENTE DE TRABALHO|PREVIDENCI')


def _primeiro_mes(texto):
    m = re.search(r'\d{1,2}\s*(?:º|°|o)?\s*de\s+(' + _MES + ')', texto, re.I)
    return m.group(1).lower() if m else ''


def _outros_beneficios(clausulas, usadas):
    saida = []
    for c in clausulas:
        titulo = sem_acento(c['titulo'])
        dia_da_categoria = bool(_DIA_DA_CATEGORIA.search(titulo))
        if c['numero'] in usadas or not (_OUTRO_BENEFICIO.search(titulo) or dia_da_categoria) \
                or _NAO_E_BENEFICIO.search(titulo):
            continue
        texto = _corrido(c)
        valor, pct = _valor_do_beneficio(texto), _percentual_do_beneficio(texto)
        if not (valor or pct or _PARTICIPACAO.search(titulo)):
            continue
        saida.append({'beneficio': ' '.join(c['titulo'].split()).strip(' .-–'), 'outro': True, 'itens': [{
            'clausula': c['numero'], 'titulo': c['titulo'], 'valor': valor, 'percentual': pct,
            'pagamento': ('data' if dia_da_categoria else 'ocorrencia' if 'FUNERAL' in titulo
                          else 'mensal' if re.search(r'CRECHE|EDUCACIONAL', titulo) else ''),
            'meses_pagamento': _primeiro_mes(texto) if dia_da_categoria else '',
            'periodicidade': periodicidade_do_valor(texto, valor) if valor else '',
            'data_limite': data_de_pagamento(texto), 'pago_pela_empresa': False, 'parcela_empregado': None,
            'desconto_vale': '', 'carga_horaria': '', 'trechos': _trechos_com_valor(texto)[:6], 'conferir': True}]})
    return saida


# ---------------------------------------------------------------- adicionais por função
# Verbas pagas a quem exerce certa função ou trabalha em certa condição: insalubridade,
# periculosidade, adicional noturno, acúmulo de função, quebra de caixa, ajuda de custo etc.
_ADICIONAL = re.compile(r'INSALUBR|PERICULOS|\bADICIONA|NOTURNO|ACUMULO DE FUNC|QUEBRA DE CAIXA|AJUDA DE CUSTO|'
                        r'GRATIFICAC|DUPLA FUNC|DESVIO DE FUNC|TRABALHO EM ALTURA|PENOSIDADE|SOBREAVISO')
_NAO_E_ADICIONAL = re.compile(r'CONTRIBUICAO|MULTA|HORAS? EXTRA|BANCO DE HORAS')
_BASES = (('salário mínimo', r'SALARIO MINIMO'), ('piso salarial', r'\bPISO'),
          ('salário contratual', r'SALARIO CONTRATUAL|SALARIO BASE|SALARIO NOMINAL|PROPRIO SALARIO|RESPECTIVO SALARIO'),
          ('remuneração', r'REMUNERACAO'), ('hora normal', r'HORA (?:NORMAL|DIURNA)'))
_QUEM = re.compile(r'\b(?:aos?|as|para (?:os|as)?)\s+(?:empregad[oa]s?|trabalhador(?:es|as)?|funcion[aá]ri[oa]s?)\s+'
                   r'(?:que\s+)?([^;:.]{10,180})', re.I)


def _base_de_calculo(trecho):
    t = sem_acento(trecho)
    return next((nome for nome, rx in _BASES if re.search(rx, t)), '')


def _partes_do_adicional(texto):
    """Divide a cláusula nos itens numerados ("1.)", "2)") ou em frases; cada parte com % ou R$ vira um item."""
    partes = re.split(r'(?:^|\s)\d{1,2}(?:\.\d)?\s?\.?\)\s|;\s', texto)
    return [p.strip() for p in partes if p and (PERCENTUAL.search(p) or DINHEIRO.search(p))]


def adicionais(clausulas) -> list:
    saida = []
    for c in clausulas:
        titulo = sem_acento(c['titulo'])
        if not _ADICIONAL.search(titulo) or _NAO_E_ADICIONAL.search(titulo):
            continue
        nome = ' '.join(c['titulo'].split()).strip(' .-–')
        texto = _corrido(c)
        vistos = set()
        for parte in _partes_do_adicional(texto)[:8]:
            pct = PERCENTUAL.search(parte)
            din = DINHEIRO.search(parte)
            valor = (din.group(1) or din.group(2)) if din else ''
            percentual = pct.group(1) if pct else ''
            quem = _QUEM.search(parte)
            chave_item = (valor, percentual, quem.group(1)[:60] if quem else '')
            if chave_item in vistos:
                continue
            vistos.add(chave_item)
            saida.append({'adicional': nome, 'valor': valor, 'percentual': percentual,
                          'base': _base_de_calculo(parte) if percentual else '',
                          'quem_recebe': ' '.join(quem.group(1).split()) if quem else '',
                          'observacao': '', 'clausula': c['numero'], 'conferir': True})
    return saida


def _unir_compartilhados(entradas):
    """Um mesmo valor, na mesma cláusula, cobrindo dois benefícios aparece uma só vez."""
    donos = {}
    for e in entradas:
        for i in e['itens']:
            donos.setdefault((i['clausula'], i['valor']), []).append((e['beneficio'], i))
    saida, feitos = [], set()
    for e in entradas:
        proprios = []
        for i in e['itens']:
            chave = (i['clausula'], i['valor'])
            if len({nome for nome, _ in donos[chave]}) == 1:      # vários valores iguais do mesmo benefício
                proprios.append(i)
            elif chave not in feitos:
                feitos.add(chave)
                nomes = [nome for nome, _ in donos[chave]]
                rotulo = ('Plano de saúde e odontológico' if nomes == ['Plano de saúde', 'Plano odontológico']
                          else ' e '.join(nomes))
                item = dict(i, conferir=all(x['conferir'] for _, x in donos[chave]))
                saida.append({'beneficio': rotulo, 'itens': [item]})
        # Categoria sem nada na CCT continua listada; a que foi unida não se repete.
        if proprios or not e['itens']:
            saida.append({'beneficio': e['beneficio'], 'itens': proprios})
    return saida


# ---------------------------------------------------------------- contribuições
_INCLUI_13 = re.compile(r'(?:inclusive|incluindo|inclu[íi]d[oa])[^.;]{0,40}?(?:13\s*[º°]|13\s*sal|d[ée]cimo[\s-]terceiro)', re.I)


def _meses_de_desconto(texto):
    meses = _meses_do_texto(texto)
    return f'{meses}, inclusive 13º salário' if meses and _INCLUI_13.search(texto) else meses


def _meses_do_texto(texto):
    """Só afirma o mês quando a redação é explícita; senão, fica pendente."""
    m = re.search(r'descont[^.]{0,200}?(?:de cada m[êe]s|mensalmente)[^.]{0,40}?a partir de (' + _MES + r') de (\d{4})', texto, re.I)
    if m:
        return f'Todo mês, a partir de {m.group(1).lower()}/{m.group(2)}'
    m = re.search(r'nos meses de:?\s*((?:(?:' + _MES + r')(?:\s*,\s*|\s+e\s+)?)+)(?: de (\d{4}))?', texto, re.I)
    if m:
        nomes = re.findall(_MES, m.group(1), re.I)
        return ', '.join(n.lower() for n in nomes) + (f' de {m.group(2)}' if m.group(2) else '')
    m = re.search(r'descontar[^.]{0,120}?(?:no|sobre o) sal[áa]rio do m[êe]s de (' + _MES + r') de (\d{4})', texto, re.I)
    if m:
        return f'{m.group(1).lower()}/{m.group(2)}'
    return ''


def _vencimento(texto):
    m = re.search(r'(?:at[ée](?: o)? dia|vencendo no dia)\s+\d{1,2}[^.;,]*', texto, re.I)
    return ' '.join(m.group(0).split())[:200] if m else ''


def _titulo_de_contribuicao(titulo: str) -> bool:
    t = sem_acento(titulo)
    return bool(re.search(r'CONTRIBUICAO|CONTRIBUICOES|MENSALIDADE|TAXA (?:ASSISTENCIAL|NEGOCIAL)|CUSTEIO', t)
                and not re.search(r'OPOSICAO|APOSENTADORIA|PREVIDENCI', t))


def _desconta_do_empregado(texto: str) -> bool:
    return bool(re.search(r'descont(?:ar(?:[ãa]o)?|ad[oa]s?|o)\b[^.]{0,160}?(?:empregad|trabalhador|folha|sal[áa]rio)', texto, re.I))


_TETO = re.compile(r'(?:[il]{1,2}mit\w*|teto|m[aá]xim\w*|n[aã]o (?:podendo|poder[aá]) (?:ultrapassar|exceder))[^.;]{0,40}?'
                   r'(?:' + DINHEIRO.pattern + ')', re.I)


def contribuicoes(clausulas):
    """Contribuições, separadas por quem deve: 'empregado' (desconto) ou 'empresa'."""
    de_beneficio = {i['clausula'] for b in beneficios(clausulas) for i in b['itens']}
    saida = []
    for c in clausulas:
        texto = _corrido(c)
        pelo_titulo = _titulo_de_contribuicao(c['titulo'])
        pelo_texto = (re.search(r'empresas (?:recolher[ãa]o|pagar[ãa]o)[^.]{0,160}?(?:mensalmente|por empregado|por trabalhador|t[íi]tulo de)', texto, re.I)
                      and DINHEIRO.search(texto))
        if not (pelo_titulo or pelo_texto):
            continue
        patronal = 'PATRONAL' in sem_acento(c['titulo'])
        do_empregado = not patronal and _desconta_do_empregado(texto)
        # Custeio de benefício pela empresa fica só em Benefícios.
        if c['numero'] in de_beneficio and not pelo_titulo and not do_empregado:
            continue
        base = re.search(r'[^.]*?(?:descontar|recolher|pagar)[^.]*(?:\.\d{3}[^.]*)*(?:,\d{2}[^.]*)*', texto, re.I)
        frase = base.group(0) if base else texto[:600]
        valores = [a or b for a, b in DINHEIRO.findall(frase)] or [a or b for a, b in DINHEIRO.findall(texto)][:1]
        pcts = percentuais(frase)[:1]
        teto = _TETO.search(texto)
        teto = (teto.group(1) or teto.group(2)) if teto else ''
        if teto:          # "1,5% ... limitado a R$ 55,00": o valor é o teto, não um valor fixo
            valores = [v for v in valores if v != teto]
        saida.append({
            'clausula': c['numero'], 'tipo': c['titulo'],
            'devido_por': 'empregado' if do_empregado else 'empresa',
            # Título de contribuição sem "patronal" e sem desconto reconhecido: confirmar quem paga.
            'conferir': pelo_titulo and not patronal and not do_empregado,
            'valores': valores[:2],
            'percentuais': pcts, 'teto': teto,
            'mes_desconto': _meses_de_desconto(texto) if do_empregado else '',
            'vencimento': _vencimento(texto),
        })
    return saida


# ---------------------------------------------------------------- conferência
_SEM_ITEM = re.compile(r'MULTA|PENALIDADE|DESCUMPRIMENTO|REAJUSTE|CORRECAO SALARIAL')


def valores_nao_aproveitados(clausulas, resultado) -> list:
    """'12. Auxílio creche (R$ 150,00)' para cada cláusula com R$ que nenhuma lista usou."""
    usadas = {f['clausula'] for f in resultado['funcoes']}
    usadas |= {i['clausula'] for b in resultado['beneficios'] for i in b['itens']}
    usadas |= {c['clausula'] for c in resultado['contribuicoes']}
    usadas |= {a['clausula'] for a in resultado.get('adicionais', [])}
    saida = []
    for c in clausulas:
        if c['numero'] in usadas or _SEM_ITEM.search(sem_acento(c['titulo'])):
            continue
        valores = [a or b for a, b in DINHEIRO.findall(_corrido(c))]
        if valores:
            saida.append(f"{c['numero']}. {' '.join(c['titulo'].split()).capitalize()} (R$ {valores[0]})")
    return saida


# ---------------------------------------------------------------- entrada única
def ler_cct(conteudo: bytes, cnpj_informado: str) -> dict:
    linhas, tabelas = ler_pdf(conteudo)
    preambulo, clausulas = separar_clausulas(linhas)
    if not clausulas:
        raise ValueError('Não encontrei cláusulas no formato "CLÁUSULA PRIMEIRA - ...".')
    return analisar(identificacao(preambulo, clausulas, cnpj_informado), clausulas, tabelas)


def analisar(resultado: dict, clausulas, tabelas) -> dict:
    """Completa a identificação com o que se extrai das cláusulas (PDF ou base aberta)."""
    resultado['base_territorial'] = base_territorial(clausulas)
    resultado['funcoes'] = funcoes_salarios(clausulas, tabelas)
    resultado['beneficios'] = beneficios(clausulas)
    resultado['contribuicoes'] = contribuicoes(clausulas)
    resultado['adicionais'] = adicionais(clausulas)
    resultado['clausulas'] = [{k: c[k] for k in ('numero', 'ordinal', 'titulo', 'grupo', 'texto')} for c in clausulas]
    avisos = []
    # Conferência: todo valor presente na cláusula de piso deve virar uma função.
    for c in clausulas:
        if not _clausula_salarial(c):
            continue
        na_tabela = sum(1 for f in resultado['funcoes'] if f['clausula'] == c['numero'])
        candidatos = sum(1 for l in c['linhas'] if _LINHA_CBO.search(l['texto']))
        if na_tabela < candidatos:
            avisos.append(f'Cláusula {c["numero"]}: {candidatos - na_tabela} linha(s) de salário não reconhecida(s).')
    if not resultado['nome_completo']:
        avisos.append('O CNPJ informado não corresponde a nenhuma das partes desta CCT.')
    for campo, rotulo in (('vigencia_inicio', 'Vigência'), ('data_base', 'Data-base')):
        if not resultado[campo]:
            avisos.append(f'{rotulo} não identificada.')
    base = resultado['base_territorial']
    if base.get('estados'):
        avisos.append('A abrangência é o estado inteiro (' + ', '.join(base['estados']) + '): os municípios são '
                      'listados a partir da base do IBGE. Confira.')
    elif not base['municipios']:
        avisos.append('Base territorial não individualizada (confira a cláusula de abrangência).')
    if not resultado['funcoes']:
        avisos.append('Tabela de funções e salários não reconhecida.')
    sobra = valores_nao_aproveitados(clausulas, resultado)
    if sobra:
        avisos.append('Cláusulas com valor em R$ que não entraram em benefícios, adicionais, contribuições nem funções '
                      '(confira se falta algum item): ' + '; '.join(sobra) + '.')
    resultado['avisos'] = avisos
    return resultado
