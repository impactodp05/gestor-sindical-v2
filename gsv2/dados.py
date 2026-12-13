"""Normalização, validação e conversão entre leitura, formulário e banco."""
import json
import re
from datetime import date
from itertools import zip_longest

from gsv2.leitor import desconto_do_vale, jornada_do_vale, sem_acento, so_digitos

UFS = ('AC AL AM AP BA CE DF ES GO MA MG MS MT PA PB PE PI PR RJ RN RO RR RS SC SE SP TO').split()

BENEFICIOS_PADRAO = (
    'Vale alimentação / refeição', 'Cesta básica', 'Prêmio assiduidade', 'Plano de saúde',
    'Plano odontológico', 'Seguro de vida', 'Benefício social (familiar / sindical)', 'PQM', 'PAF')

CAMPOS_FUNCAO = ('funcao', 'cbo', 'salario', 'clausula')
CAMPOS_BENEFICIO = ('beneficio', 'valor', 'percentual', 'periodicidade', 'pagamento', 'meses_pagamento', 'data_limite',
                    'forma_pagamento', 'pago_pela_empresa',
                    'parcela_empregado', 'carga_horaria', 'observacao', 'clausula')
PERIODICIDADES = {'dia': 'por dia', 'mes': 'por mês'}
# Com que frequência o benefício é pago (o valor pode ser por dia e o pagamento mensal).
PAGAMENTOS = {'mensal': 'Mensal', 'semestral': 'Semestral', 'anual': 'Anual', 'data': 'Data específica',
              'ocorrencia': 'Quando ocorrer'}
# Como o benefício chega ao empregado.
FORMAS_PAGAMENTO = {'folha': 'Em folha de pagamento', 'dinheiro': 'Em dinheiro',
                    'cartao_alimentacao': 'Cartão alimentação', 'cartao_gift': 'Cartão gift'}
# Contribuição: o desconto vale também para os empregados filiados ao sindicato?
FILIADOS = {'sim': 'Sim', 'nao': 'Não'}
# Adicionais pagos a certas funções ou condições (insalubridade, periculosidade, noturno, ajuda de custo...).
CAMPOS_ADICIONAL = ('adicional', 'valor', 'percentual', 'base', 'quem_recebe', 'observacao', 'clausula')
CAMPOS_CONTRIBUICAO = ('tipo', 'devido_por', 'filiados', 'valor', 'percentual', 'teto', 'mes_desconto', 'vencimento', 'clausula')


def chave(texto: str) -> str:
    """Compara ignorando acentos, maiúsculas, pontuação e espaços."""
    return re.sub(r'[^A-Z0-9]', '', sem_acento(texto or ''))


def limpar(texto, limite=300) -> str:
    return ' '.join(str(texto or '').split())[:limite]


# ---- Padrão de escrita -------------------------------------------------------------------------
# Cadastros (sindicato, apelidos, contratos, postos, cidades) em MAIÚSCULAS; conteúdo da CCT
# (benefícios, contribuições, funções, títulos de cláusula) só com a primeira letra maiúscula;
# valores no formato 0,00; percentuais guardados sem o sinal, que é acrescentado na exibição.
SIGLAS = set("""PAF PQM PLR PPR FGTS INSS CCT ACT CBO EPI EPIS CIPA SESMT VT VA VR DSR CLT MTE PIS IRRF CNPJ CPF UF RH
              TST TRT PCMSO PPRA PGR LTCAT ASO CTPS SAT RAT SENAI SESI SESC SENAC SEST SENAT SEBRAE INCRA FAT SUS
              EAD PCD LGPD NR II III IV VI VII VIII IX XI XII XIII XIV XV""".split())
_NUMERO = r'(?:\d{1,3}(?:\.\d{3})+|\d+)(?:,\d{1,2})?'


def maiusculas(texto, limite=300) -> str:
    return limpar(texto, limite).upper()


def frase(texto) -> str:
    """'CONTRIBUIÇÃO NEGOCIAL' -> 'Contribuição negocial'. Siglas conhecidas, o que está entre
    parênteses em maiúsculas e siglas digitadas num texto em minúsculas continuam em maiúsculas."""
    texto = ' '.join(str(texto or '').split())
    misto = any(ch.islower() for ch in texto)
    dentro, saida = 0, []
    for parte in re.split(r'(\W+)', texto):
        if not parte or not parte[0].isalnum():
            dentro += parte.count('(') - parte.count(')')
            saida.append(parte)
            continue
        letras = [ch for ch in parte if ch.isalpha()]
        sigla = bool(letras) and parte.isupper() and (
            sem_acento(parte) in SIGLAS or dentro > 0 or (misto and len(letras) >= 2))
        saida.append(parte if sigla else parte.lower())
    final = re.sub(r'(?<=\s)i$', 'I', ''.join(saida))     # "Cesta básica I": o I do fim é numeral
    for i, ch in enumerate(final):
        if ch.isalpha():
            return final[:i] + ch.upper() + final[i + 1:]
        if ch.isdigit():
            break
    return final


def _reais(numero: str) -> str:
    inteiro, _, centavos = numero.partition(',')
    inteiro = f"{int(inteiro.replace('.', '')):,}".replace(',', '.')
    return f'{inteiro},{(centavos + "00")[:2]}'


def dinheiro(texto) -> str:
    """'25' -> '25,00'; 'R$ 1612,4' -> '1.612,40'; '30 / R$ 40' -> '30,00 / 40,00';
    '25 por dia' -> '25,00 por dia'. O 'R$' sai do número e é posto na exibição.
    Texto sem número no início fica como está."""
    texto = limpar(texto)
    partes = re.split(r'\s+/\s+', texto)
    if all(re.fullmatch(rf'(?:R\$\s*)?{_NUMERO}', p) for p in partes):
        return ' / '.join(_reais(re.search(_NUMERO, p)[0]) for p in partes)
    achado = re.match(rf'(?:R\$\s*)?({_NUMERO})(?=\s|$)', texto)
    if achado:
        return _reais(achado[1]) + texto[achado.end():]
    return texto


def com_reais(texto) -> str:
    """Para exibir um valor que pode vir com texto: '1,00 (opcional)' -> 'R$ 1,00 (opcional)'."""
    partes = re.split(r'\s+/\s+', limpar(texto))
    return ' / '.join(f'R$ {p}' if p[:1].isdigit() else p for p in partes if p)


def percentual(texto) -> str:
    """Guarda sem o sinal: '1,5 %' -> '1,5'; '1% / 2%' -> '1 / 2'."""
    partes = [p.replace('%', '').strip() for p in re.split(r'\s*/\s*', limpar(texto))]
    return ' / '.join(p for p in partes if p)


def com_pct(texto) -> str:
    """Para exibir: '1 / 2' -> '1% / 2%'."""
    return ' / '.join(f'{p}%' for p in re.split(r'\s*/\s*', percentual(texto)) if p)


def padronizar_conteudo(dados: dict) -> dict:
    """Aplica o padrão de escrita ao conteúdo de uma CCT (gravado, lido do PDF ou do formulário)."""
    dados = dict(dados)
    for campo in ('identificacao', 'nome_completo', 'registro_mte'):
        if campo in dados:
            dados[campo] = maiusculas(dados[campo], 400)
    regras = {
        'funcoes': {'funcao': frase, 'salario': dinheiro},
        'beneficios': {'beneficio': frase, 'valor': dinheiro, 'percentual': percentual,
                       'parcela_empregado': dinheiro, 'carga_horaria': frase, 'observacao': frase,
                       'data_limite': frase},
        'adicionais': {'adicional': frase, 'valor': dinheiro, 'percentual': percentual, 'quem_recebe': frase,
                       'observacao': frase},
        'contribuicoes': {'tipo': frase, 'valor': dinheiro, 'teto': dinheiro, 'percentual': percentual,
                          'vencimento': frase},
        'clausulas': {'titulo': frase},
    }
    for secao, campos in regras.items():
        if isinstance(dados.get(secao), list):
            dados[secao] = [{**x, **{c: f(x[c]) for c, f in campos.items() if x.get(c)}} for x in dados[secao]]
    return dados


def ler_conteudo(texto: str) -> dict:
    return padronizar_conteudo(json.loads(texto))


def cnpj_valido(cnpj: str) -> bool:
    n = so_digitos(cnpj)
    if len(n) != 14 or len(set(n)) == 1:
        return False
    pesos = (6, 5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2)
    for tamanho in (12, 13):
        resto = sum(int(d) * p for d, p in zip(n[:tamanho], pesos[13 - tamanho:])) % 11
        if int(n[tamanho]) != (0 if resto < 2 else 11 - resto):
            return False
    return True


def formatar_cnpj(cnpj: str) -> str:
    n = so_digitos(cnpj)
    return f'{n[:2]}.{n[2:5]}.{n[5:8]}/{n[8:12]}-{n[12:]}'


def data_iso(texto: str) -> str:
    """'dd/mm/aaaa' para 'aaaa-mm-dd'; vazio se não for uma data real."""
    m = re.fullmatch(r'(\d{2})/(\d{2})/(\d{4})', texto or '')
    if not m:
        return ''
    try:
        return date(int(m[3]), int(m[2]), int(m[1])).isoformat()
    except ValueError:
        return ''


def municipios(texto: str):
    """Um por linha (ou separados por vírgula), em maiúsculas, sem repetir."""
    saida, vistos = [], set()
    texto = re.sub(r'(/[A-Za-z]{2})\.?\s+e\s+', r'\1\n', texto or '')
    for item in re.split(r'[\n,;]+', texto):
        nome = ' '.join(item.split()).strip(' .').upper()
        if nome and chave(nome) not in vistos:
            vistos.add(chave(nome))
            saida.append(nome)
    return saida


def periodicidade_lida(texto) -> str:
    """'dia' ou 'mes' quando o próprio valor já diz; vazio quando não diz."""
    limpo = sem_acento(texto or '')
    if re.search(r'POR DIA|DIARI|AO DIA', limpo):
        return 'dia'
    if re.search(r'POR MES|MENSA|AO MES', limpo):
        return 'mes'
    return ''


def valor_do_beneficio(b: dict) -> str:
    """'5%', 'R$ 10,00 por dia', os dois ou vazio."""
    valor = com_reais(b.get('valor'))
    if valor and b.get('periodicidade') in PERIODICIDADES and not periodicidade_lida(b['valor']) \
            and not (b['periodicidade'] == 'dia' and b.get('pagamento') in ('data', 'semestral', 'anual', 'ocorrencia')):
        valor += ' ' + PERIODICIDADES[b['periodicidade']]
    return ' / '.join(t for t in (com_pct(b['percentual']) if b.get('percentual') else '', valor) if t)


def valor_para_editar(b: dict) -> str:
    """Valor e percentual num campo só: '30%', '21,80', '30% / 150,00'."""
    return ' / '.join(t for t in (com_pct(b['percentual']) if b.get('percentual') else '', b.get('valor') or '') if t)


def _separar_valor_e_percentual(b: dict):
    """Do campo único da revisão: o que tem % vai para o percentual; o resto, para o valor."""
    partes = [p for p in re.split(r'\s+/\s+', b.get('valor') or '') if p.strip()]
    b['percentual'] = ' / '.join(p.replace('%', '').strip() for p in partes if '%' in p)
    b['valor'] = ' / '.join(p for p in partes if '%' not in p)


def pagamento_do_beneficio(b: dict) -> str:
    """'Mensal', 'Semestral (janeiro, julho)', 'Em data específica (maio)' ou vazio."""
    nome = PAGAMENTOS.get(b.get('pagamento', ''), '')
    meses = meses_do_ano(b.get('meses_pagamento', '')) if b.get('meses_pagamento') else ''
    return f'{nome} ({meses})' if nome and meses else nome


def forma_do_beneficio(b: dict) -> str:
    return FORMAS_PAGAMENTO.get(b.get('forma_pagamento', ''), '')


GRUPOS_DE_PAGAMENTO = (('mensal', 'Pagos todo mês'), ('semestral', 'Pagos por semestre'),
                       ('anual', 'Pagos uma vez por ano'), ('data', 'Pagos em data específica'),
                       ('ocorrencia', 'Pagos quando ocorre o fato'), ('', 'Forma de pagamento não informada'))


def grupos_de_beneficios(beneficios) -> list:
    """[(rótulo, itens)] na ordem: mensais, semestrais, anuais, data específica, quando ocorrer, sem forma."""
    grupos = []
    for chave_, rotulo in GRUPOS_DE_PAGAMENTO:
        itens = [b for b in beneficios if (b.get('pagamento') if b.get('pagamento') in PAGAMENTOS else '') == chave_]
        if itens:
            grupos.append((rotulo, itens))
    return grupos


def beneficio_no_mes(b: dict, mes) -> bool:
    """Benefício semestral, anual ou de data específica só entra nos meses informados."""
    if not mes or b.get('pagamento') not in ('semestral', 'anual', 'data'):
        return True
    meses = meses_do_texto(b.get('meses_pagamento', ''))
    return not meses or int(mes) in meses


def valor_e_teto(c: dict) -> tuple:
    """(valor, teto) da contribuição. Gravações antigas não têm o campo teto: nelas, com percentual,
    o valor gravado era o teto do desconto."""
    if 'teto' in c:
        return c.get('valor') or '', c.get('teto') or ''
    if c.get('percentual') and c.get('valor'):
        return '', c['valor']
    return c.get('valor') or '', ''


def valor_da_contribuicao(c: dict) -> str:
    """'1%, teto R$ 50,96', 'R$ 31,00' ou vazio."""
    valor, teto = valor_e_teto(c)
    partes = [com_pct(c['percentual']) if c.get('percentual') else '', com_reais(valor),
              f'teto {com_reais(teto)}' if teto else '']
    return ', '.join(p for p in partes if p)


def sugerir_vale(dados: dict) -> bool:
    """Em cadastros antigos, sugere desconto e jornada do vale a partir das cláusulas salvas."""
    textos = {str(c['numero']): ' '.join(c['texto'].split()) for c in dados.get('clausulas', [])}
    sugeriu = False
    for b in dados['beneficios']:
        if 'carga_horaria' in b or not b['beneficio'].startswith('Vale'):
            continue
        texto = textos.get(b.get('clausula'), '')
        desconto, jornada = desconto_do_vale(texto), jornada_do_vale(texto)
        b['carga_horaria'] = jornada
        b['parcela_empregado'] = b.get('parcela_empregado') or desconto
        if desconto or jornada:
            b['conferir'] = sugeriu = True
    return sugeriu


def separar_municipio(texto: str):
    """'ÁGUA PRETA/PE' vira (nome, uf); None se faltar a UF."""
    m = re.fullmatch(r'\s*(.+?)\s*[/-]\s*([A-Za-z]{2})\s*', texto or '')
    if not m or m[2].upper() not in UFS:
        return None
    return ' '.join(m[1].split()).upper(), m[2].upper()


def unificar_adicionais(dados: dict) -> None:
    """Adicionais da mesma cláusula com o mesmo nome, valor, percentual e base viram uma linha só; quem recebe e as
    observações das linhas repetidas são somados."""
    juntos, saida = {}, []
    for a in dados.get('adicionais', []):
        if a.get('aguardando_exclusao'):
            saida.append(a)
            continue
        k = (*(chave(a.get(c)) for c in ('adicional', 'valor', 'percentual', 'base')), str(a.get('clausula')))
        if k not in juntos:
            juntos[k] = dict(a)
            saida.append(juntos[k])
            continue
        alvo = juntos[k]
        for campo in ('quem_recebe', 'observacao'):
            partes = [p for p in (alvo.get(campo, ''), a.get(campo, '')) if p]
            if len(partes) == 2 and chave(partes[1]) in chave(partes[0]):
                partes = partes[:1]
            alvo[campo] = '; '.join(partes)
        alvo['conferir'] = bool(alvo.get('conferir') or a.get('conferir'))
    dados['adicionais'] = saida


def pagamento_unico_sem_por_dia(dados: dict) -> None:
    """Pago uma vez (data, semestre, ano, ocorrência): o valor é o do pagamento, não "por dia"."""
    for b in dados.get('beneficios', []):
        if b.get('pagamento') in ('data', 'semestral', 'anual', 'ocorrencia') and b.get('periodicidade') == 'dia':
            b['periodicidade'] = ''


def da_leitura(lido: dict) -> dict:
    dados = _da_leitura(lido)
    distinguir_nomes(dados)
    pagamento_unico_sem_por_dia(dados)
    unificar_adicionais(dados)
    return padronizar_conteudo(dados)


_SUFIXO = re.compile(r'^(.*?)\s*[-–]?\s*\b(I{1,3}|IV|V|VI{1,3}|[A-D]|\d{1,2})\s*$')


def distinguir_nomes(dados: dict) -> None:
    """Benefícios com o mesmo nome vindos de cláusulas numeradas ("Cesta básica I" e "Cesta básica II")
    ganham o número da cláusula no nome, para não parecerem repetidos."""
    titulos = {str(c.get('numero')): ' '.join(str(c.get('titulo', '')).split()) for c in dados.get('clausulas', [])}
    grupos = {}
    for b in dados.get('beneficios', []):
        grupos.setdefault(chave(b.get('beneficio')), []).append(b)
    for itens in grupos.values():
        if len({str(b.get('clausula')) for b in itens}) < 2:
            continue
        for b in itens:
            m = _SUFIXO.match(titulos.get(str(b.get('clausula')), ''))
            if m and m.group(1) and not chave(b['beneficio']).endswith(chave(m.group(2))):
                b['beneficio'] = f"{b['beneficio']} {m.group(2).upper()}"


def _da_leitura(lido: dict) -> dict:
    """Converte o resultado do leitor para o formato revisado e gravado."""
    beneficios = []
    for grupo in lido['beneficios']:
        for i in grupo['itens']:
            parcela = i.get('parcela_empregado')
            texto = ''
            if parcela:
                notas = [n for n, vale in (('dependentes', parcela['dependentes']),
                                           ('opcional', parcela['opcional'])) if vale]
                texto = f"R$ {parcela['valor']}" + (f" ({', '.join(notas)})" if notas else '')
            texto = texto or i.get('desconto_vale', '')
            beneficios.append({
                'beneficio': grupo['beneficio'], 'valor': i['valor'], 'percentual': i.get('percentual', ''),
                'periodicidade': i.get('periodicidade') or periodicidade_lida(i['valor']),
                'pagamento': i.get('pagamento', ''), 'meses_pagamento': i.get('meses_pagamento', ''),
                'data_limite': i.get('data_limite', ''),
                'forma_pagamento': i.get('forma_pagamento', ''),
                'pago_pela_empresa': 'sim' if i['pago_pela_empresa'] else '',
                'parcela_empregado': texto, 'carga_horaria': i.get('carga_horaria', ''),
                'observacao': i['titulo'],
                'clausula': str(i['clausula']), 'conferir': i['conferir']})
    contribuicoes = [{
        'tipo': c['tipo'], 'devido_por': c['devido_por'],
        'valor': ' / '.join(c['valores']), 'percentual': ' / '.join(c['percentuais']), 'teto': c.get('teto', ''),
        'mes_desconto': c['mes_desconto'], 'vencimento': c['vencimento'],
        'clausula': str(c['clausula']), 'conferir': c['conferir']} for c in lido['contribuicoes']]
    return {
        **{k: lido[k] for k in ('nome_completo', 'registro_mte', 'vigencia_inicio', 'vigencia_fim',
                                'data_base', 'partes', 'avisos', 'clausulas')},
        'municipios': lido['base_territorial']['municipios'],
        'categoria': lido['base_territorial']['categoria'],
        'estados_inteiros': lido['base_territorial'].get('estados', []),
        'funcoes': [{**f, 'clausula': str(f['clausula'])} for f in lido['funcoes']],
        'beneficios': beneficios, 'contribuicoes': contribuicoes,
        'adicionais': [{**{k: a.get(k, '') for k in CAMPOS_ADICIONAL}, 'clausula': str(a['clausula']),
                        'conferir': a.get('conferir', True)} for a in lido.get('adicionais', [])],
    }


def _linhas(form, prefixo, campos, obrigatorio):
    colunas = [form.getlist(f'{prefixo}_{c}') for c in campos]
    saida = []
    # Coluna que não veio no envio fica vazia, em vez de descartar as linhas.
    for valores in zip_longest(*colunas, fillvalue=''):
        linha = {c: limpar(v, 1000 if c in ('quem_recebe', 'observacao') else 300) for c, v in zip(campos, valores)}
        if linha[obrigatorio]:
            saida.append(linha)
    return saida


def do_formulario(form, base: dict) -> dict:
    """Aplica o que o usuário revisou sobre a leitura; cláusulas não mudam."""
    dados = dict(base)
    dados.pop('estados_inteiros', None)         # a lista de municípios enviada já traz o que foi expandido
    dados['identificacao'] = limpar(form.get('identificacao'), 80)
    for campo in ('nome_completo', 'registro_mte', 'vigencia_inicio', 'vigencia_fim', 'data_base'):
        dados[campo] = limpar(form.get(campo), 400)
    dados['municipios'] = municipios(form.get('municipios'))
    dados['funcoes'] = _linhas(form, 'f', CAMPOS_FUNCAO, 'funcao')
    dados['beneficios'] = _linhas(form, 'b', CAMPOS_BENEFICIO, 'beneficio')
    dados['contribuicoes'] = _linhas(form, 'c', CAMPOS_CONTRIBUICAO, 'tipo')
    if form.get('tem_adicionais'):          # formulário com a seção de adicionais
        dados['adicionais'] = _linhas(form, 'a', CAMPOS_ADICIONAL, 'adicional')
        for a in dados['adicionais']:
            _separar_valor_e_percentual(a)
    else:
        dados['adicionais'] = list(base.get('adicionais', []))
    if not form.getlist('b_percentual'):         # revisão nova: valor e percentual no mesmo campo
        for b in dados['beneficios']:
            _separar_valor_e_percentual(b)
    for x in (*dados['beneficios'], *dados['contribuicoes'], *dados['adicionais']):
        x['percentual'] = percentual(x.get('percentual', ''))          # o sinal é acrescentado na exibição
    sem_teto = not form.getlist('c_teto')     # formulário antigo: mantém a leitura de antes
    for b in dados['beneficios']:
        b['periodicidade'] = b['periodicidade'] if b['periodicidade'] in PERIODICIDADES else ''
        b['pagamento'] = b['pagamento'] if b['pagamento'] in PAGAMENTOS else ''
        b['forma_pagamento'] = b['forma_pagamento'] if b['forma_pagamento'] in FORMAS_PAGAMENTO else ''
        b['meses_pagamento'] = b['meses_pagamento'] if b['pagamento'] in ('semestral', 'anual', 'data') else ''
    for c in dados['contribuicoes']:
        c['filiados'] = c['filiados'] if c['filiados'] in FILIADOS else ''
        if sem_teto:
            del c['teto']
        else:
            c['teto'] = c['teto'].replace('R$', '').strip()
        c['devido_por'] = 'empregado' if c['devido_por'] == 'empregado' else 'empresa'
        c['mes_desconto'] = texto_dos_meses(c['mes_desconto'])
    for nome in SECOES_VALIDAVEIS:      # fora do formulário, mas não se perdem ao salvar
        dados[nome] += [x for x in base.get(nome, []) if x.get('aguardando_exclusao')]
    # As partes (CNPJ e nome) ficam: é por elas que a busca na base aberta reconhece esta CCT.
    dados['avisos'] = []
    dados['partes'] = [{'nome': limpar(p.get('nome'), 300), 'cnpj': limpar(p.get('cnpj'), 20)}
                       for p in base.get('partes') or [] if isinstance(p, dict) and p.get('cnpj')]
    return padronizar_conteudo(dados)


# Itens que sumiram de uma CCT nova ficam à espera de a pessoa validar a exclusão.
SECOES_VALIDAVEIS = ('beneficios', 'adicionais', 'contribuicoes')


def sem_aguardando(itens):
    return [x for x in itens if not x.get('aguardando_exclusao')]


def aguardando_exclusao(dados):
    """(seção, posição, item) de tudo o que espera validação."""
    return [(nome, i, x) for nome in SECOES_VALIDAVEIS for i, x in enumerate(dados.get(nome, []))
            if x.get('aguardando_exclusao')]


def erros_da_convencao(dados: dict):
    erros = []
    if not dados.get('identificacao'):
        erros.append('Dê um apelido à CCT, por exemplo: Asseio, Interior ou Montadoras.')
    if not dados['nome_completo']:
        erros.append('Preencha o nome completo do sindicato.')
    for campo, rotulo in (('vigencia_inicio', 'Início da vigência'), ('vigencia_fim', 'Fim da vigência')):
        if not data_iso(dados[campo]):
            erros.append(f'{rotulo}: use uma data no formato dd/mm/aaaa.')
    inicio, fim = data_iso(dados['vigencia_inicio']), data_iso(dados['vigencia_fim'])
    if inicio and fim and fim < inicio:
        erros.append('O fim da vigência é anterior ao início.')
    return erros


def busca_da_convencao(dados: dict) -> str:
    termos = [dados.get('identificacao', ''), dados['nome_completo'], dados['registro_mte'], *dados['municipios'],
              *[f['funcao'] for f in dados['funcoes']]]
    return '|'.join(chave(t) for t in termos)


MESES_FILTRO = ('Janeiro', 'Fevereiro', 'Março', 'Abril', 'Maio', 'Junho', 'Julho', 'Agosto', 'Setembro',
                'Outubro', 'Novembro', 'Dezembro', '13º salário (1ª parcela)', '13º salário (2ª parcela)')
# 13 e 14 são as duas parcelas do 13º salário. Texto curto gravado a partir da seleção.
TEXTO_DO_MES = MESES_FILTRO[:12] + ('13º (1ª parcela)', '13º (2ª parcela)')
_NOMES = tuple(sem_acento(m) for m in MESES_FILTRO[:12])
_DECIMO = r'\b13\s*(?:[ºO°]|SAL)(?:\s*SALARIO)?|DECIMO[\s-]+TERCEIRO(?:\s+SALARIO)?'


# No texto sem acentos, 1ª vira 1A e 1º vira 1O.
_PRIMEIRA = r'(?<!\d)(?:1\s*[AO°]|PRIMEIRA)(?:\s*(?:E|/)\s*(?:2\s*[AO°]|SEGUNDA))?\s*PARCELA'
_SEGUNDA = r'(?<!\d)(?:2\s*[AO°]|SEGUNDA)\s*PARCELA'


def _meses_citados(texto: str) -> set:
    """Meses (1 a 12) e parcelas do 13º (13 e 14) escritos em um texto já sem acentos."""
    achados = set()
    if re.search(_DECIMO, texto):
        # Sem dizer a parcela, valem as duas.
        parcelas = {n for n, padrao in ((13, _PRIMEIRA), (14, _SEGUNDA)) if re.search(padrao, texto)}
        achados |= parcelas or {13, 14}
        texto = re.sub(_DECIMO, ' ', texto)
    nome = '|'.join(_NOMES)
    for de, ate in re.findall(rf'\b({nome})\s+(?:A|ATE)\s+({nome})\b', texto):
        achados.update(range(_NOMES.index(de) + 1, _NOMES.index(ate) + 2))
    achados.update(i for i, m in enumerate(_NOMES, 1) if re.search(rf'\b(?:{m}|{m[:3]}(?=/))\b', texto))
    # Datas numéricas: 10/03/2026 ou 03/2026.
    achados.update(int(m) for m in re.findall(r'(?<!\d)(?:\d{1,2}/)?(0?[1-9]|1[0-2])/20\d\d', texto))
    return achados


def meses_da_contribuicao(item: dict) -> set:
    """Usa o mês do desconto; na contribuição da empresa sem ele, o do vencimento."""
    texto = item.get('mes_desconto', '')
    if not texto and item.get('devido_por') == 'empresa':
        texto = item.get('vencimento', '')
    texto = ' '.join(sem_acento(texto).split())
    partes = re.split(r'\b(?:EXCETO|MENOS|SALVO)\b', texto, maxsplit=1)
    meses = _meses_citados(partes[0])
    if re.search(r'TODO MES|TODOS OS MESES|MENSAL|CADA MES', partes[0]):
        meses |= set(range(1, 13))
    return meses - (_meses_citados(partes[1]) if len(partes) > 1 else set())


def meses_do_texto(texto) -> set:
    return meses_da_contribuicao({'mes_desconto': texto or ''})


def texto_dos_meses(texto) -> str:
    """Meses reconhecidos, sempre escritos do mesmo jeito; se nenhum, o texto original."""
    meses = meses_do_texto(texto)
    if not meses:
        return texto or ''
    partes = ['Todos os meses'] if set(range(1, 13)) <= meses else []
    partes += [TEXTO_DO_MES[m - 1] for m in sorted(meses) if m > 12 or not partes or partes[0] != 'Todos os meses']
    return ', '.join(partes)


def meses_do_ano(texto) -> str:
    """Só os meses de janeiro a dezembro, para a coluna separada do 13º."""
    meses = meses_do_texto(texto)
    if not meses:
        return texto or ''
    if set(range(1, 13)) <= meses:
        return 'Todos os meses'
    return ', '.join(TEXTO_DO_MES[m - 1] for m in sorted(meses) if m <= 12)


def decimo_terceiro(texto) -> str:
    """'Não', '1ª parcela', '2ª parcela' ou '1ª e 2ª parcelas'; vazio se nada foi informado."""
    if not texto:
        return ''
    parcelas = meses_do_texto(texto) & {13, 14}
    return {(): 'Não', (13,): '1ª parcela', (14,): '2ª parcela',
            (13, 14): '1ª e 2ª parcelas'}[tuple(sorted(parcelas))]


def periodos_cruzam(a: dict, b: dict) -> bool:
    ai, af = data_iso(a['vigencia_inicio']), data_iso(a['vigencia_fim'])
    bi, bf = data_iso(b['vigencia_inicio']), data_iso(b['vigencia_fim'])
    return bool(ai and af and bi and bf and ai <= bf and bi <= af)


def anterior_de(v):
    """Número da CCT que esta atualizou, quando criada pelo botão Atualizar CCT."""
    return (v.get('conteudo', {}).get('atualizacao') or {}).get('anterior_id')


def substituidas(convencoes, hoje: date) -> set:
    """CCTs vencidas que já têm sucessora (mesmo sindicato, mesma identificação e início
    posterior) e as atualizadas por outra que já começou. As demais continuam valendo
    para alertas e consultas."""
    inicios = {}
    for v in convencoes:
        grupo = (v['sindicato_id'], chave(v['identificacao']))
        inicios[grupo] = max(inicios.get(grupo, ''), data_iso(v['vigencia_inicio']))
    vencidas = {v['id'] for v in convencoes
                if '' < data_iso(v['vigencia_fim']) < hoje.isoformat()
                and data_iso(v['vigencia_inicio']) < inicios[(v['sindicato_id'], chave(v['identificacao']))]}
    atualizadas = {anterior_de(v) for v in convencoes if data_iso(v['vigencia_inicio']) <= hoje.isoformat()}
    return vencidas | (atualizadas - {None})


def nomes_das_ccts(convencoes, sindicatos) -> dict:
    """Como cada CCT aparece em buscas e listas: só pelo apelido. O sindicato ou o
    registro entram apenas quando, sem eles, duas CCTs ficariam iguais na tela."""
    donos, atuais = {}, {}
    for v in convencoes:
        apelido = chave(v['identificacao'])
        donos.setdefault(apelido, set()).add(v['sindicato_id'])
        if not v['substituida']:
            grupo = (v['sindicato_id'], apelido)
            atuais[grupo] = atuais.get(grupo, 0) + 1
    nomes = {}
    for v in convencoes:
        apelido, sindicato = chave(v['identificacao']), sindicatos[v['sindicato_id']]
        if not apelido:
            nome = f'Sem apelido ({sindicato})'
        elif len(donos[apelido]) > 1:
            nome = f"{v['identificacao']} ({sindicato})"
        else:
            nome = v['identificacao']
        if not v['substituida'] and atuais[(v['sindicato_id'], apelido)] > 1 and v['registro_mte']:
            nome += f", registro {v['registro_mte']}"
        nomes[v['id']] = nome
    return nomes


def situacao(inicio: str, fim: str, hoje: date, prazo: int = 60):
    """Posição de hoje dentro da vigência, para a régua do painel."""
    i, f = data_iso(inicio), data_iso(fim)
    if not (i and f):
        return None
    i, f = date.fromisoformat(i), date.fromisoformat(f)
    if hoje < i:
        return {'estado': 'futura', 'texto': 'Ainda não começou', 'pct': 0}
    if hoje > f:
        return {'estado': 'vencida', 'texto': f'Vencida há {(hoje - f).days} dias', 'pct': 100}
    dias = (f - hoje).days
    pct = round(100 * (hoje - i).days / max((f - i).days, 1))
    texto = 'Vence hoje' if dias == 0 else f'Vence em {dias} dias'
    return {'estado': 'proxima' if dias <= prazo else 'vigente', 'texto': texto, 'pct': pct}


_QUALIFICA = (('IGUAL OU SUPERIOR A', 'a partir de'), ('IGUAL OU INFERIOR A', 'até'), ('SUPERIOR A', 'acima de'),
              ('ACIMA DE', 'acima de'), ('MAIS DE', 'acima de'), ('INFERIOR A', 'abaixo de'), ('ATE', 'até'),
              ('A PARTIR DE', 'a partir de'), ('MINIMA DE', 'a partir de'), ('MINIMO DE', 'a partir de'))
_HORAS = re.compile(r'(' + '|'.join(q for q, _ in _QUALIFICA) + r')?\s*\b(\d{1,3})\s*(?:\([^)]*\)\s*)?'
                    r'(?:HORAS?\b|HS?\b)')


def resumir_jornada(texto: str) -> str:
    """Resumo de um trecho de cláusula sobre jornada. Vazio quando o texto já é curto ou
    quando resumir poderia esconder informação (valores diferentes ou muitas condições)."""
    if len(texto or '') <= 60:
        return ''
    limpo = ' '.join(sem_acento(texto).split())
    if 'R$' in limpo or '%' in limpo or re.search(r'EXCETO|SALVO|PROPORCIONA|SABADO|DOMINGO|FERIADO|PLANTAO|NOTURN|EXTRA|NAO ', limpo):
        return ''
    escala = bool(re.search(r'12\s*X\s*36', limpo))
    sem_escala = re.sub(r'12\s*X\s*36(?:\s*HORAS)?', ' ', limpo)
    achados = _HORAS.findall(sem_escala)
    # Qualquer menção a horas que não foi entendida (por extenso, por exemplo) impede o resumo.
    if len(achados) > 1 or len(re.findall(r'\bHORAS?\b', sem_escala)) > len(achados) or not (achados or escala):
        return ''
    partes = []
    if achados:
        qualifica, horas = achados[0]
        periodos = [rotulo for padrao, rotulo in ((r'\bMENSA|POR MES', 'por mês'), (r'SEMANA', 'por semana'),
                                                  (r'DIARI|POR DIA', 'por dia'))
                    if re.search(padrao, re.sub(r'REPOUSOS? SEMANA\w*|DESCANSOS? SEMANA\w*', ' ', limpo))]
        partes.append(' '.join(x for x in (dict(_QUALIFICA).get(qualifica, ''), f'{horas} h',
                                           periodos[0] if len(periodos) == 1 else '') if x))
    if escala:
        partes.append('escala 12x36')
    resumo = ' ou '.join(partes)
    return resumo[0].upper() + resumo[1:]
