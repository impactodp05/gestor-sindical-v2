"""Leitura de CCT em PDF com texto (padrão Sistema Mediador), sem IA e sem custo.

O PDF é lido em memória e não é gravado. Tudo o que é extraído é uma SUGESTÃO
para revisão: o que não for reconhecido fica vazio, nunca é inventado.
"""
from __future__ import annotations

import io
import re
import unicodedata

import pdfplumber

DINHEIRO = re.compile(r'R\$\s*(\d{1,3}(?:\.\d{3})*,\d{2})|(?<![\d.,])(\d{1,3}(?:\.\d{3})*,\d{2})(?=\s*\([^)]*?rea(?:l|is))')
PERCENTUAL = re.compile(r'(\d{1,3}(?:,\d+)?)\s*%')
CNPJ = re.compile(r'\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2}')
# O mesmo CNPJ quando a linha do PDF quebra no meio dele ("00.000.000/0000-" e "00" na linha de baixo):
# aceita espaço entre qualquer dígito ou sinal. Depois de achado, os espaços são retirados.
CNPJ_QUEBRADO = r'\s*'.join(re.escape(ch) if not ch.isdigit() else r'\d' for ch in '00.000.000/0000-00')
MESES = ('janeiro', 'fevereiro', 'março', 'abril', 'maio', 'junho', 'julho',
         'agosto', 'setembro', 'outubro', 'novembro', 'dezembro')
_MES = '|'.join(MESES)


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


def base_territorial(clausulas):
    c = next((c for c in clausulas if 'ABRANGENCIA' in sem_acento(c['titulo'])), None)
    if not c:
        return {'categoria': '', 'municipios': [], 'clausula': None}
    t = _corrido(c)
    m = re.search(r'abrang[êe]ncia territorial em\s+(.+)$', t, re.I)
    lista = m.group(1).strip().rstrip('.') if m else ''
    lista = re.sub(r'(/[A-Z]{2})\s+e\s+', r'\1, ', lista)
    municipios = []
    for item in lista.split(','):
        achou = re.fullmatch(r'\s*(.+?)\s*/\s*([A-Z]{2})\s*\.?', item)
        if achou:
            nome = ' '.join(achou.group(1).split()).upper() + '/' + achou.group(2)
            if nome not in municipios:
                municipios.append(nome)
    cat = re.search(r'categoria\(s\)\s*(.+?)\s*,\s*com abrang', t, re.I)
    return {'categoria': cat.group(1).strip(' "“”') if cat else '', 'municipios': municipios,
            'clausula': c['numero']}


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
    return achados


# ---------------------------------------------------------------- benefícios
BENEFICIOS = (
    # rótulo, padrão no título, padrão no texto (usado só se nenhum título servir)
    ('Vale alimentação / refeição', r'ALIMENTACAO(?! PARA)|REFEICAO(?! E DESCANSO)|LANCHE', None),
    ('Cesta básica', r'CESTA', None),
    ('Prêmio assiduidade', r'ASSIDUIDADE', r'PREMIO (?:DE )?ASSIDUIDADE'),
    ('Plano de saúde', r'SAUDE(?! E SEGURANCA)|PLANO MEDICO|ASSISTENCIA MEDICA|CONSULTA MEDICA|PROTECAO SOCIAL',
     r'PLANO DE SAUDE|ASSISTENCIA MEDICA'),
    ('Plano odontológico', r'ODONTO', r'(?:PLANO|ASSISTENCIA) ODONTOLOGIC'),
    ('Seguro de vida', r'SEGURO DE VIDA', r'CONTRATAR(?:AO)? .{0,20}SEGURO DE VIDA'),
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
        percentuais = PERCENTUAL.findall(frase)
        if valores or percentuais:
            trechos.append({'valores': valores, 'percentuais': percentuais, 'trecho': frase[:320]})
    return trechos


# Teto de salário para ter direito ("quem ganha até R$ X") não é o valor do benefício.
_TETO_SALARIAL = re.compile(r'(?:ganh\w+|perceb\w+|sal[áa]rios?|remunera[çc][ãa]o)\s[^.;]{0,25}?'
                            r'(?:at[ée]|superior(?:es)?|acima|inferior(?:es)?)\b[^.;$]{0,30}(?:R\$\s*)?$', re.I)


def _valor_do_beneficio(texto):
    for m in DINHEIRO.finditer(texto):
        if not _TETO_SALARIAL.search(texto[max(0, m.start() - 90):m.start()]):
            return m.group(1) or m.group(2)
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
            itens.append({'clausula': c['numero'], 'titulo': c['titulo'], 'valor': principal,
                          'pago_pela_empresa': bool(re.search(r'sa[úu]de|odontol|social|PQM|PAF', rotulo, re.I)
                                                    and _PAGO_PELA_EMPRESA.search(_corrido(c))),
                          'parcela_empregado': _parcela_do_empregado(_corrido(c)),
                          'desconto_vale': desconto_do_vale(_corrido(c)) if rotulo.startswith('Vale') else '',
                          'carga_horaria': (jornada_do_vale(_corrido(c)) if rotulo.startswith('Vale')
                                            else jornada_do_premio(_corrido(c)) if rotulo.startswith('Prêmio') else ''),
                          'trechos': trechos[:6],
                          'conferir': origem == 'texto' or not principal})
        saida.append({'beneficio': rotulo, 'itens': itens})
    return _unir_compartilhados(saida)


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
            if len(donos[chave]) == 1:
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
        saida.append({
            'clausula': c['numero'], 'tipo': c['titulo'],
            'devido_por': 'empregado' if do_empregado else 'empresa',
            # Título de contribuição sem "patronal" e sem desconto reconhecido: confirmar quem paga.
            'conferir': pelo_titulo and not patronal and not do_empregado,
            'valores': valores[:2],
            'percentuais': PERCENTUAL.findall(frase)[:1],
            'mes_desconto': _meses_de_desconto(texto) if do_empregado else '',
            'vencimento': _vencimento(texto),
        })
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
    if not resultado['base_territorial']['municipios']:
        avisos.append('Base territorial não individualizada (confira a cláusula de abrangência).')
    if not resultado['funcoes']:
        avisos.append('Tabela de funções e salários não reconhecida.')
    resultado['avisos'] = avisos
    return resultado
