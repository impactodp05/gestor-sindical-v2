"""Busca de CCTs e termos aditivos na base aberta do Sistema Mediador (MTE).

O Ministério publica, em dados.gov.br, um arquivo por mês (ZIP com um CSV) com cada
instrumento registrado: partes (CNPJ e razão social), tipo, registro, vigência e o texto
de cada cláusula. Os arquivos ficam numa pasta pública do OneDrive do Ministério.

Aqui só se baixa o arquivo, se separam os instrumentos dos sindicatos cadastrados e se
monta a mesma leitura que o PDF gera. Nada é gravado sem a revisão do usuário.
"""
from __future__ import annotations

import base64
import csv
import ctypes
import gc
import html
import http.cookiejar
import io
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
import zlib
from datetime import date
from difflib import SequenceMatcher
from html.parser import HTMLParser

from gsv2 import leitor
from gsv2.dados import chave, data_iso, formatar_cnpj
from gsv2.leitor import sem_acento, so_digitos

PAGINA = 'https://dados.gov.br/dados/conjuntos-dados/sistema-mediador'
LINK_DA_PASTA = ('https://mtegovbr-my.sharepoint.com/:f:/g/personal/carlos_graciano_trabalho_gov_br/'
                 'IgAil0exqdLaSadXJ3VTEoD8AQBMNNBc3JiMVfqEO1A2Jfc?e=OnFUMA')
SITE = 'https://mtegovbr-my.sharepoint.com/personal/carlos_graciano_trabalho_gov_br'
PASTA = '/personal/carlos_graciano_trabalho_gov_br/Documents/MEDIADOR'
ARQUIVO_DO_MES = re.compile(r'^DadosAbertosMEDIADOR_(\d{4})-(\d{2})(?:_parte\d+)?\.zip$', re.I)
TEMPO = 120

# Ordem dos grupos no documento do Mediador (o CSV não traz o número da cláusula).
GRUPOS = ('Salários, Reajustes e Pagamento', 'Gratificações, Adicionais, Auxílios e Outros',
          'Contrato de Trabalho – Admissão, Demissão, Modalidades',
          'Relações de Trabalho – Condições de Trabalho, Normas de Pessoal e Estabilidades',
          'Jornada de Trabalho – Duração, Distribuição, Controle, Faltas', 'Férias e Licenças',
          'Saúde e Segurança do Trabalhador', 'Relações Sindicais', 'Disposições Gerais')


# ---------------------------------------------------------------- download
def _com_tentativas(funcao, tentativas=3):
    """A pasta do Ministério às vezes derruba a conexão; tenta de novo antes de desistir."""
    for tentativa in range(tentativas):
        try:
            return funcao()
        except urllib.error.HTTPError:
            raise
        except (OSError, urllib.error.URLError):
            if tentativa == tentativas - 1:
                raise
            time.sleep(5 * (tentativa + 1))


def _abridor():
    """Abre o link público da pasta para receber o cookie de acesso anônimo."""
    abridor = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    abridor.addheaders = [('User-Agent', 'Mozilla/5.0 (GestorSindical)')]
    _com_tentativas(lambda: abridor.open(LINK_DA_PASTA, timeout=TEMPO).read())
    return abridor


def _api(abridor, caminho):
    pedido = urllib.request.Request(SITE + caminho, headers={'Accept': 'application/json;odata=nometadata'})

    def pedir():
        with abridor.open(pedido, timeout=TEMPO) as r:
            return json.load(r)['value']
    return _com_tentativas(pedir)


def meses_para_buscar(hoje: date, quantos: int):
    """Os 'quantos' meses mais recentes, do mais novo para o mais antigo."""
    ano, mes, saida = hoje.year, hoje.month, []
    for _ in range(quantos):
        saida.append((ano, mes))
        ano, mes = (ano, mes - 1) if mes > 1 else (ano - 1, 12)
    return saida


def listar_arquivos(abridor, meses):
    """Arquivos ZIP dos meses pedidos (um mês pode vir em partes)."""
    saida = []
    for ano in sorted({a for a, _ in meses}, reverse=True):
        pasta = urllib.parse.quote(f'{PASTA}/{ano}', safe='')
        try:
            itens = _api(abridor, f"/_api/web/GetFolderByServerRelativeUrl('{pasta}')/Files"
                                  '?$select=Name,Length,ServerRelativeUrl,TimeLastModified')
        except urllib.error.HTTPError as e:
            if e.code == 404:
                continue
            raise
        for i in itens:
            m = ARQUIVO_DO_MES.match(i['Name'])
            if m and (int(m[1]), int(m[2])) in meses:
                saida.append({'nome': i['Name'], 'caminho': i['ServerRelativeUrl'], 'tamanho': int(i['Length']),
                              'alterado': i['TimeLastModified'], 'mes': (int(m[1]), int(m[2]))})
    return sorted(saida, key=lambda a: (a['mes'], a['nome']), reverse=True)


def baixar(abridor, arquivo, destino):
    caminho = urllib.parse.quote(arquivo['caminho'], safe='')
    url = f"{SITE}/_api/web/GetFileByServerRelativeUrl('{caminho}')/$value"

    def copiar():
        destino.seek(0)
        destino.truncate()
        with abridor.open(url, timeout=TEMPO) as r:
            while True:
                bloco = r.read(1024 * 1024)
                if not bloco:
                    break
                destino.write(bloco)
        destino.flush()
    _com_tentativas(copiar)


# ---------------------------------------------------------------- leitura do arquivo
_FIM_DO_REGISTRO = re.compile(rb';([A-Z]{2,4}\d{4,8}/\d{4});(?:\d{4}/\d{2}/\d{2})?\s*$')
_INICIO_DO_REGISTRO = re.compile(rb'\n(\d{14});([^;\r\n]*);')
# Fim de um registro (número do instrumento) e, se vier logo depois, o começo do próximo (CNPJ e nome).
_VIRADA = re.compile(rb';([A-Z]{2,4}\d{4,8}/\d{4});[\d/]*(?:\r?\n(?:(\d{14});([^;\r\n]*);)?|$)')
# Blocos de 1 MB: com 16 MB a leitura chegava a 250 MB de memória e derrubava o servidor
# gratuito (512 MB); com 1 MB fica em uns 15 MB além do sistema, e não fica mais lenta.
BLOCO = 1024 * 1024


def _blocos(binario):
    """O CSV em blocos grandes, cada um terminando no fim de um registro."""
    resto = b''
    while True:
        lido = binario.read(BLOCO)
        resto += lido
        if not lido:
            if resto:
                yield resto
            return
        corte = None
        for m in _INICIO_DO_REGISTRO.finditer(resto, max(0, len(resto) - BLOCO)):
            corte = m.start() + 1
        if corte is None:
            continue                # registro maior que o pedaço olhado: lê mais
        yield resto[:corte]
        resto = resto[corte:]


def _linhas_dos_cnpjs(binario, cnpjs, partes):
    """Só os registros do CSV cujo primeiro campo é um dos CNPJs. Um registro pode ocupar
    várias linhas quando o texto da cláusula tem quebras dentro das aspas.

    De todos os registros, guarda em 'partes' só o CNPJ e o nome de quem assina cada
    instrumento (registro -> {cnpj: nome}). Tudo é procurado com expressões regulares em
    blocos grandes: no plano gratuito o processador é o gargalo, e ler linha por linha
    em Python custava o dobro."""
    alvo = re.compile(rb'\n(?:' + b'|'.join(re.escape(c.encode()) for c in sorted(cnpjs)) + rb');') if cnpjs else None
    primeiro = True
    for bloco in _blocos(binario):
        if primeiro:
            fim_cabecalho = bloco.find(b'\n')
            yield bloco[:fim_cabecalho + 1]
            bloco, primeiro = bloco[fim_cabecalho:], False      # mantém o '\n' antes do 1º registro
        else:
            bloco = b'\n' + bloco
        if alvo:
            for m in alvo.finditer(bloco):
                proximo = _INICIO_DO_REGISTRO.search(bloco, m.end())
                yield bloco[m.start() + 1:proximo.start() + 1 if proximo else len(bloco)]
        atual = _INICIO_DO_REGISTRO.match(bloco)
        cnpj, nome = (atual.group(1), atual.group(2)) if atual else (None, None)
        for registro, prox_cnpj, prox_nome in _VIRADA.findall(bloco):
            if cnpj:
                nomes = partes.setdefault(registro, {})
                if cnpj not in nomes:
                    nomes[cnpj] = nome
            # sem o começo do próximo logo em seguida, ele não é atribuído (melhor faltar que errar)
            cnpj, nome = prox_cnpj or None, prox_nome


def _decodificar_partes(partes):
    for registro in [r for r in partes if isinstance(r, bytes)]:
        nomes = partes.pop(registro)
        destino = partes.setdefault(registro.decode(), {})
        for cnpj, nome in nomes.items():
            destino.setdefault(cnpj.decode(), nome.decode('utf-8', errors='replace').strip())


def devolver_memoria():
    """Depois de cada arquivo: recolhe o lixo e devolve ao sistema a memória livre
    (no Linux o Python costuma segurá-la, e o servidor gratuito tem só 512 MB)."""
    gc.collect()
    try:
        ctypes.CDLL('libc.so.6').malloc_trim(0)
    except (OSError, AttributeError):
        pass


def procurar(arquivo_zip, cnpjs, partes=None) -> dict:
    """Instrumentos (CCT, aditivo de CCT) em que algum dos CNPJs é parte, por registro.
    'partes', se dado, recebe as partes de todos os instrumentos do arquivo."""
    cnpjs = {so_digitos(c) for c in cnpjs if so_digitos(c)}
    partes = {} if partes is None else partes
    achados = {}
    csv.field_size_limit(64 * 1024 * 1024)
    with zipfile.ZipFile(arquivo_zip) as z:
        for nome in z.namelist():
            if not nome.lower().endswith('.csv'):
                continue
            with z.open(nome) as binario:
                # Um registro por vez, sem juntar tudo num texto só: poupa memória no servidor.
                linhas = (linha for n, pedaco in enumerate(_linhas_dos_cnpjs(binario, cnpjs, partes))
                          for linha in io.StringIO(pedaco.decode('utf-8-sig' if not n else 'utf-8',
                                                                 errors='replace'), newline=''))
                for r in csv.DictReader(linhas, delimiter=';'):
                    _acrescentar(achados, r)
    _decodificar_partes(partes)
    for registro, i in list(achados.items()):
        if 'ACORDO' in sem_acento(i['tipo']):
            del achados[registro]
            continue
        for cnpj, nome in partes.get(registro, {}).items():
            i['partes'].setdefault(cnpj, ' '.join(nome.split()))
    return achados


def _acrescentar(achados, r):
    registro = (r.get('NRRegistro') or '').strip()
    if not registro:
        return
    i = achados.get(registro)
    if i is None:
        i = achados[registro] = {
            'registro': registro, 'tipo': (r.get('TPInstrumentoColetivo') or '').strip(),
            'data_registro': _data(r.get('DTRegistro')), 'inicio': _data(r.get('DTInicioVigenciaInstrumentoColetivo')),
            'fim': _data(r.get('DTFimVigenciaInstrumentoColetivo')),
            'data_base': _data_base(r.get('NRDiaDatabase'), r.get('NRMesDataBase')),
            'categoria': ' '.join((r.get('DSCategoria') or '').split()).strip(' ,'),
            'partes': {}, 'clausulas': []}
    i['partes'].setdefault(so_digitos(r.get('NRCNPJ')), ' '.join((r.get('NORazaoSocial') or '').split()))
    clausula = {'titulo': ' '.join((r.get('NOTituloClausula') or '').split()), 'grupo': (r.get('NOGrupo') or '').strip(),
                'subgrupo': (r.get('NOSubGrupo') or '').strip(), 'z': _comprimir(r.get('DSClausula') or '')}
    if not any(c['titulo'] == clausula['titulo'] and c['z'] == clausula['z'] for c in i['clausulas']):
        i['clausulas'].append(clausula)


# O texto das cláusulas fica compactado enquanto a busca junta os meses: aberto, passava
# dos 512 MB do servidor gratuito e o sistema reiniciava.
def _comprimir(texto: str) -> str:
    return base64.b64encode(zlib.compress(texto.encode(), 6)).decode()


def html_da_clausula(c: dict) -> str:
    return zlib.decompress(base64.b64decode(c['z'])).decode() if 'z' in c else c['html']


def resumir(instrumento: dict, arquivo: str) -> dict:
    """O que a lista de resultados precisa. O texto das cláusulas fica só no arquivo já lido
    (guardado no banco): com muitos resultados, juntar tudo chegava perto dos 512 MB."""
    clausulas = [c if 'ABRANGENCIA' in sem_acento(c['titulo']) else {'titulo': c['titulo']}
                 for c in instrumento['clausulas']]
    return dict(instrumento, clausulas=clausulas, arquivo=arquivo)


def compactar(achados: dict) -> dict:
    """Compacta achados guardados por versões anteriores."""
    for i in achados.values():
        for c in i['clausulas']:
            if 'html' in c:
                c['z'] = _comprimir(c.pop('html'))
    return achados


def _data(texto):
    m = re.fullmatch(r'\s*(\d{4})[/-](\d{2})[/-](\d{2}).*', texto or '')
    return f'{m[3]}/{m[2]}/{m[1]}' if m else ''


def _data_base(dia, mes):
    try:
        return f'{int(dia):02d}/{int(mes):02d}' if dia and mes else ''
    except ValueError:
        return ''


def tipo_do_instrumento(i) -> str:
    """'aditivo' ou 'cct'. Há meses em que o arquivo vem sem a coluna do tipo."""
    t = sem_acento(i['tipo'])
    if 'ADITIVO' in t:
        return 'aditivo'
    if 'CONVENCAO' in t:
        return 'cct'
    titulos = {sem_acento(c['titulo']) for c in i['clausulas']}
    return 'cct' if any('ABRANGENCIA' in x for x in titulos) and len(titulos) > 6 else 'aditivo'


# ---------------------------------------------------------------- cláusulas
class _Texto(HTMLParser):
    """HTML da cláusula para linhas de texto e tabelas."""
    BLOCOS = {'p', 'div', 'br', 'li', 'tr', 'h1', 'h2', 'h3', 'h4', 'table'}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.linhas, self.tabelas, self._atual = [], [], []
        self._tabela = self._linha = self._celula = None

    def _quebrar(self):
        t = ' '.join(''.join(self._atual).split())
        if t:
            self.linhas.append(t)
        self._atual = []

    def handle_starttag(self, tag, attrs):
        if tag == 'table':
            self._quebrar()
            self._tabela = []
        elif tag == 'tr' and self._tabela is not None:
            self._linha = []
        elif tag in ('td', 'th') and self._linha is not None:
            self._celula = []
        elif tag in self.BLOCOS and self._celula is None:
            self._quebrar()

    def handle_endtag(self, tag):
        if tag in ('td', 'th') and self._celula is not None:
            self._linha.append(' '.join(''.join(self._celula).split()))
            self._celula = None
        elif tag == 'tr' and self._linha is not None:
            if any(self._linha):
                self._tabela.append(self._linha)
                self.linhas.append('  '.join(x for x in self._linha if x))
            self._linha = None
        elif tag == 'table' and self._tabela is not None:
            if self._tabela:
                self.tabelas.append(self._tabela)
            self._tabela = None
        elif tag in self.BLOCOS and self._celula is None:
            self._quebrar()

    def handle_data(self, dados):
        (self._celula if self._celula is not None else self._atual).append(dados)

    def close(self):
        super().close()
        self._quebrar()


def texto_da_clausula(codigo: str):
    p = _Texto()
    p.feed(html.unescape(codigo) if '&lt;' in codigo and '<' not in codigo else codigo)
    p.close()
    return p.linhas, p.tabelas


_UNIDADES = ('', 'PRIMEIRA', 'SEGUNDA', 'TERCEIRA', 'QUARTA', 'QUINTA', 'SEXTA', 'SÉTIMA', 'OITAVA', 'NONA')
_DEZENAS = ('', 'DÉCIMA', 'VIGÉSIMA', 'TRIGÉSIMA', 'QUADRAGÉSIMA', 'QUINQUAGÉSIMA', 'SEXAGÉSIMA',
            'SEPTUAGÉSIMA', 'OCTOGÉSIMA', 'NONAGÉSIMA')


def ordinal(n: int) -> str:
    centena, resto = divmod(n, 100)
    partes = (['CENTÉSIMA'] if centena == 1 else [f'{n}ª'] if centena else []) + \
             [x for x in (_DEZENAS[resto // 10], _UNIDADES[resto % 10]) if x]
    return ' '.join(partes) if centena <= 1 else f'{n}ª'


def _ordem(c):
    titulo = sem_acento(c['titulo'])
    if not c['grupo']:
        return (0 if 'VIGENCIA' in titulo else 1 if 'ABRANGENCIA' in titulo else 2, 0)
    grupo = chave(c['grupo'])
    posicao = next((i for i, g in enumerate(GRUPOS) if chave(g) == grupo), len(GRUPOS))
    return (3, posicao)


def montar_clausulas(instrumento):
    """Cláusulas no formato do leitor de PDF, na ordem do documento do Mediador."""
    clausulas, tabelas = [], []
    for n, c in enumerate(sorted(instrumento['clausulas'], key=_ordem), start=1):
        linhas, quadros = texto_da_clausula(html_da_clausula(c))
        clausulas.append({
            'numero': n, 'ordinal': ordinal(n), 'titulo': c['titulo'].upper(),
            'grupo': c['subgrupo'] or c['grupo'], 'inicio': (n, 0),
            'linhas': [{'pag': n, 'top': 20 * (k + 1), 'x0': 40, 'texto': t, 'centrada': False}
                       for k, t in enumerate(linhas)],
            'texto': '\n'.join(linhas)})
        tabelas += [{'pag': n, 'top': 1, 'linhas': q} for q in quadros]
    return clausulas, tabelas


def para_leitura(instrumento, cnpj_sindicato: str) -> dict:
    """O mesmo resultado de leitor.ler_cct, a partir do instrumento da base aberta."""
    clausulas, tabelas = montar_clausulas(instrumento)
    partes = [{'nome': nome, 'cnpj': formatar_cnpj(c)} for c, nome in instrumento['partes'].items()]
    resultado = {'nome_completo': instrumento['partes'].get(so_digitos(cnpj_sindicato), ''), 'partes': partes,
                 'registro_mte': instrumento['registro'], 'vigencia_inicio': instrumento['inicio'],
                 'vigencia_fim': instrumento['fim'], 'data_base': instrumento['data_base']}
    # A cláusula de vigência do texto vale mais que os campos do arquivo, quando existe.
    do_texto = leitor.identificacao([], clausulas, cnpj_sindicato)
    for campo in ('vigencia_inicio', 'vigencia_fim', 'data_base'):
        resultado[campo] = do_texto[campo] or resultado[campo]
    return leitor.analisar(resultado, clausulas, tabelas)


# ---------------------------------------------------------------- onde cada achado se encaixa
def _cnpjs_da_cct(dados):
    return {so_digitos(p.get('cnpj')) for p in dados.get('partes') or [] if so_digitos(p.get('cnpj'))}


def _parecidas(a, b) -> bool:
    a, b = {chave(x) for x in a}, {chave(x) for x in b}
    return bool(a and b) and len(a & b) / min(len(a), len(b)) >= 0.5


def _mesma_categoria(a, b) -> bool:
    a, b = chave(a), chave(b)
    return bool(a and b) and SequenceMatcher(None, a, b, autojunk=False).ratio() >= 0.75


def _mesmo_par(a, b, proprio) -> bool:
    """Mesmos sindicatos do outro lado (o patronal). Numa CCT com muitas partes, basta a
    maioria coincidir, porque de um ano para o outro uma parte pode entrar ou sair."""
    a, b = set(a) - {proprio}, set(b) - {proprio}
    return bool(a and b) and len(a & b) / len(a | b) >= 0.5


def partes_por_registro(partes) -> dict:
    """registro -> CNPJs das partes, para reconhecer as CCTs já cadastradas."""
    return {r: set(nomes) for r, nomes in partes.items()}


def classificar(instrumento, sindicato, ccts, conhecidos: set, hoje: date, partes_conhecidas=None):
    """Diz o que fazer com um instrumento achado para um sindicato cadastrado.

    ccts: CCTs atuais (não substituídas) do sindicato, com 'conteudo'. conhecidos: registros
    no MTE já cadastrados (CCTs e aditivos). partes_conhecidas: registro -> CNPJs das partes,
    tirado da própria base. Devolve None quando não há nada a fazer.

    Um sindicato costuma ter várias CCTs ao mesmo tempo (uma por sindicato patronal ou
    categoria), então a ligação é pelo par de sindicatos; sem ele, por municípios e categoria."""
    if instrumento['registro'] in conhecidos:
        return None
    tipo = tipo_do_instrumento(instrumento)
    partes = set(instrumento['partes'])
    lido = leitor.base_territorial(montar_clausulas({'clausulas': [
        c for c in instrumento['clausulas'] if 'ABRANGENCIA' in sem_acento(c['titulo'])]})[0])
    categoria = lido['categoria'] or instrumento.get('categoria', '')
    inicio, fim = data_iso(instrumento['inicio']), data_iso(instrumento['fim'])
    ligadas = []
    for v in ccts:
        par = _cnpjs_da_cct(v['conteudo']) or (partes_conhecidas or {}).get(v['registro_mte'], set())
        if par:
            if _mesmo_par(par, partes, so_digitos(sindicato['cnpj'])):
                ligadas.append(v)
        elif tipo == 'cct' and _parecidas(lido['municipios'], v['conteudo'].get('municipios', [])) \
                and _mesma_categoria(categoria, v['conteudo'].get('categoria', '')):
            ligadas.append(v)
    sugestao = {'tipo': tipo, 'cct_id': None, 'acao': '', 'ligada': bool(ligadas)}
    if tipo == 'aditivo':
        if not ligadas:
            return None             # aditivo de uma CCT que não está cadastrada
        dentro = [v for v in ligadas if inicio and data_iso(v['vigencia_inicio']) <= inicio <= data_iso(v['vigencia_fim'])]
        if not dentro and fim and fim < hoje.isoformat():
            return None             # aditivo antigo, de uma CCT já substituída
        return dict(sugestao, acao='aditivo', cct_id=(dentro or ligadas)[0]['id'])
    mais_novas = [v for v in ligadas if inicio and inicio > data_iso(v['vigencia_inicio'])]
    if mais_novas:
        return dict(sugestao, acao='atualizar',
                    cct_id=max(mais_novas, key=lambda v: data_iso(v['vigencia_inicio']))['id'])
    if ligadas or fim and fim < hoje.isoformat():
        return None                 # versão antiga de uma CCT já cadastrada, ou já vencida
    return dict(sugestao, acao='nova')
