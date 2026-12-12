"""Segunda leitura da CCT com IA (teste com o plano gratuito do Gemini).

Fica desligada enquanto não houver a chave GEMINI_API_KEY nas variáveis do serviço. Só é chamada
quando o usuário pede, na revisão. Vão para a IA apenas os textos das cláusulas que falam em
valores (sem preâmbulo, assinaturas nem o PDF), depois de apagar CPF, e-mail e telefone.
O resultado é só comparado com a leitura do sistema e mostrado; nada é preenchido nem gravado.
"""
from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request

from gsv2.leitor import DINHEIRO, PERCENTUAL, sem_acento

ENDERECO = 'https://generativelanguage.googleapis.com/v1beta/models/{modelo}:generateContent'
MODELO_PADRAO = 'gemini-flash-latest'
TEMPO = 120
LIMITE_DE_TEXTO = 120_000         # caracteres enviados por leitura (cerca de 35 mil tokens)


class ErroIA(Exception):
    """Falha com mensagem para mostrar ao usuário."""


def chave() -> str:
    return os.environ.get('GEMINI_API_KEY', '').strip().strip('"\'').strip()


def ativa() -> bool:
    return bool(chave())


def modelo() -> str:
    return os.environ.get('GEMINI_MODELO', '').strip() or MODELO_PADRAO


# ---------------------------------------------------------------- o que é enviado
_TEMA = re.compile(r'BENEFIC|AUXILIO|VALE|CESTA|ALIMENTAC|REFEICAO|SAUDE|ODONTO|SEGURO|PREMIO|ASSIDUIDADE|'
                   r'CONTRIBUIC|MENSALIDADE|TAXA|CUSTEIO|PAF|PQM|GRATIFICAC|AJUDA DE CUSTO|CRECHE|FUNERAL|PLR|ABONO')
_CPF = re.compile(r'\b\d{3}\.?\d{3}\.?\d{3}-?\d{2}\b')
_EMAIL = re.compile(r'\b[\w.+-]+@[\w-]+\.[\w.-]+\b')
_TELEFONE = re.compile(r'\(?\b\d{2}\)?\s?9?\d{4}-?\d{4}\b')


def _sem_dados_pessoais(texto: str) -> str:
    texto = _CPF.sub('[CPF]', texto)
    texto = _EMAIL.sub('[e-mail]', texto)
    return _TELEFONE.sub('[telefone]', texto)


def selecionar(clausulas) -> list:
    """Cláusulas que falam em benefício ou contribuição, ou que trazem R$ ou %."""
    escolhidas, total = [], 0
    for c in clausulas:
        texto = ' '.join(str(c.get('texto') or '').split())
        if not (_TEMA.search(sem_acento(c.get('titulo', ''))) or DINHEIRO.search(texto)
                or PERCENTUAL.search(texto) or 'por cento' in texto.lower()):
            continue
        texto = _sem_dados_pessoais(texto)
        if total + len(texto) > LIMITE_DE_TEXTO:
            break
        escolhidas.append({'numero': c['numero'], 'titulo': c.get('titulo', ''), 'texto': texto})
        total += len(texto)
    return escolhidas


INSTRUCOES = """Você lê cláusulas de uma Convenção Coletiva de Trabalho (CCT) brasileira.
Liste somente o que está escrito no texto; não deduza nem invente valores.

beneficios: cada benefício pago ou fornecido aos empregados (vale-alimentação, cesta básica, prêmio,
plano de saúde, seguro de vida, auxílios, gratificações, participação nos lucros ou resultados
(PLR/PPR) etc.) que tenha valor em R$ ou percentual.
contribuicoes: cada contribuição sindical, assistencial, negocial, confederativa, mensalidade ou
taxa, a cargo do empregado (descontada em folha) ou da empresa.

Regras dos campos:
- clausula: o número da cláusula de onde saiu o item.
- valor: em reais no formato 1.234,56, sem "R$"; vazio se não houver.
- percentual: só o número, sem "%" (ex.: 1,5); vazio se não houver.
- periodicidade: "dia", "mes" ou vazio.
- devido_por: "empregado" ou "empresa".
- mes_desconto: os meses do desconto como estão escritos; vazio se não houver.
- trecho: copie a frase exata do texto que traz o valor (até 200 caracteres).
Um item por valor: se a cláusula traz valores diferentes por jornada ou faixa, um item para cada."""

_ITEM = {'type': 'OBJECT', 'required': ['nome', 'clausula', 'valor', 'percentual', 'trecho']}
ESQUEMA = {
    'type': 'OBJECT',
    'required': ['beneficios', 'contribuicoes'],
    'properties': {
        'beneficios': {'type': 'ARRAY', 'items': {**_ITEM, 'properties': {
            'nome': {'type': 'STRING'}, 'clausula': {'type': 'INTEGER'}, 'valor': {'type': 'STRING'},
            'percentual': {'type': 'STRING'}, 'periodicidade': {'type': 'STRING'}, 'trecho': {'type': 'STRING'}}}},
        'contribuicoes': {'type': 'ARRAY', 'items': {**_ITEM, 'required': [*_ITEM['required'], 'devido_por'],
                                                     'properties': {
            'nome': {'type': 'STRING'}, 'clausula': {'type': 'INTEGER'}, 'valor': {'type': 'STRING'},
            'percentual': {'type': 'STRING'}, 'devido_por': {'type': 'STRING'},
            'mes_desconto': {'type': 'STRING'}, 'trecho': {'type': 'STRING'}}}},
    },
}


def montar_pedido(escolhidas) -> dict:
    texto = '\n\n'.join(f"CLÁUSULA {c['numero']} - {c['titulo']}\n{c['texto']}" for c in escolhidas)
    return {
        'systemInstruction': {'parts': [{'text': INSTRUCOES}]},
        'contents': [{'role': 'user', 'parts': [{'text': texto}]}],
        'generationConfig': {'temperature': 0, 'responseMimeType': 'application/json', 'responseSchema': ESQUEMA},
    }


# ---------------------------------------------------------------- chamada
def _enviar(corpo: dict) -> dict:
    pedido = urllib.request.Request(
        ENDERECO.format(modelo=modelo()), data=json.dumps(corpo, ensure_ascii=False).encode(),
        headers={'Content-Type': 'application/json', 'x-goog-api-key': chave()}, method='POST')
    try:
        with urllib.request.urlopen(pedido, timeout=TEMPO) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        motivo, mensagem = _erro_do_google(e)
        if motivo == 'API_KEY_INVALID':
            raise ErroIA('O Google não aceitou a chave GEMINI_API_KEY. Confira se ela foi colada inteira, '
                         'sem aspas nem espaços, e se foi criada no Google AI Studio.') from e
        if e.code == 429:
            raise ErroIA('O limite gratuito do Gemini foi atingido. Tente de novo em alguns minutos '
                         '(ou amanhã, se for o limite do dia).') from e
        if e.code in (400, 401, 403):
            raise ErroIA(f'O Gemini recusou o pedido (código {e.code}, modelo "{modelo()}"). '
                         f'Resposta do Google: {mensagem or "sem detalhes"}') from e
        if e.code == 404:
            raise ErroIA(f'O modelo "{modelo()}" não existe mais no Gemini. Ajuste GEMINI_MODELO.') from e
        raise ErroIA(f'O Gemini respondeu com erro {e.code}. Tente de novo mais tarde.') from e
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise ErroIA('Não consegui falar com o Gemini (rede ou demora). Tente de novo mais tarde.') from e


def _erro_do_google(e) -> tuple:
    """(motivo, mensagem) do corpo do erro do Google; a mensagem não traz a chave."""
    try:
        erro = json.loads(e.read().decode('utf-8', errors='replace')).get('error', {})
    except (ValueError, OSError, AttributeError):
        return '', ''
    motivo = next((d.get('reason', '') for d in erro.get('details') or [] if isinstance(d, dict) and d.get('reason')), '')
    return motivo, ' '.join(str(erro.get('message', '')).split())[:300]


def _ler_resposta(resposta: dict) -> dict:
    try:
        partes = resposta['candidates'][0]['content']['parts']
        dados = json.loads(''.join(p.get('text', '') for p in partes))
    except (KeyError, IndexError, TypeError, ValueError) as e:
        raise ErroIA('A resposta do Gemini veio incompleta. Tente de novo.') from e
    if not isinstance(dados, dict):
        raise ErroIA('A resposta do Gemini veio num formato inesperado. Tente de novo.')
    return {k: [x for x in dados.get(k) or [] if isinstance(x, dict)] for k in ('beneficios', 'contribuicoes')}


def ler(clausulas) -> dict:
    """Pede a leitura ao Gemini. Devolve {'beneficios': [...], 'contribuicoes': [...], 'enviadas': n}."""
    if not ativa():
        raise ErroIA('A segunda leitura com IA não está ativada.')
    escolhidas = selecionar(clausulas)
    if not escolhidas:
        raise ErroIA('Nenhuma cláusula com valores para enviar.')
    lido = _ler_resposta(_enviar(montar_pedido(escolhidas)))
    lido['enviadas'] = len(escolhidas)
    return lido


# ---------------------------------------------------------------- comparação
def _texto(x) -> str:
    return ' '.join(str(x or '').split())[:300]


def _numero(texto) -> str:
    """'1.234,5' e 'R$ 1234,50' viram '1234.50' para comparar."""
    m = re.search(r'\d[\d.]*(?:,\d+)?', str(texto or ''))
    if not m:
        return ''
    inteiro, _, decimais = m.group(0).partition(',')
    return f"{int(inteiro.replace('.', '') or 0)}.{(decimais + '00')[:2]}"


def _numeros(*textos) -> set:
    return {n for t in textos for parte in re.split(r'\s*/\s*', str(t or '')) for n in [_numero(parte)] if n}


def _trecho_confere(trecho, clausula_texto) -> bool:
    limpo = lambda t: re.sub(r'[^A-Z0-9]', '', sem_acento(t))      # noqa: E731
    return bool(trecho) and limpo(trecho)[:120] in limpo(clausula_texto)


def comparar(dados: dict, lido: dict) -> dict:
    """Itens que a IA achou e que faltam na leitura ou têm outro valor. O que concorda só é contado."""
    textos = {str(c['numero']): c.get('texto', '') for c in dados.get('clausulas', [])}
    titulos = {str(c['numero']): c.get('titulo', '') for c in dados.get('clausulas', [])}
    divergencias, concordam = [], 0
    for secao, rotulo, nome_no_sistema in (('beneficios', 'Benefício', 'beneficio'),
                                           ('contribuicoes', 'Contribuição', 'tipo')):
        for item in lido.get(secao, []):
            clausula = str(item.get('clausula') or '').strip()
            valor, pct = _texto(item.get('valor')), _texto(item.get('percentual')).replace('%', '').strip()
            if clausula not in textos or not (_numero(valor) or _numero(pct)):
                continue
            no_sistema = [x for x in dados.get(secao, []) if str(x.get('clausula')) == clausula
                          and not x.get('aguardando_exclusao')]
            achados = _numeros(*(x.get('valor') for x in no_sistema), *(x.get('teto') for x in no_sistema))
            achados_pct = _numeros(*(x.get('percentual') for x in no_sistema))
            ok_valor = not _numero(valor) or _numero(valor) in achados
            ok_pct = not _numero(pct) or _numero(pct) in achados_pct
            if no_sistema and ok_valor and ok_pct:
                concordam += 1
                continue
            sistema = '; '.join(filter(None, (
                ' '.join(filter(None, (_texto(x.get(nome_no_sistema)),
                                       f"R$ {x['valor']}" if x.get('valor') else '',
                                       f"{x['percentual']}%" if x.get('percentual') else '')))
                for x in no_sistema)))
            divergencias.append({
                'secao': rotulo, 'item': _texto(item.get('nome')), 'clausula': clausula,
                'titulo': titulos.get(clausula, ''),
                'situacao': 'Valor diferente' if no_sistema else 'Não está na lista',
                'sistema': sistema, 'ia': ' / '.join(filter(None, (f'R$ {valor}' if valor else '',
                                                                   f'{pct}%' if pct else ''))),
                'devido_por': _texto(item.get('devido_por')) if secao == 'contribuicoes' else '',
                'trecho': _texto(item.get('trecho'))[:200],
                'trecho_confere': _trecho_confere(_texto(item.get('trecho')), textos[clausula]),
            })
    return {'divergencias': divergencias, 'concordam': concordam, 'enviadas': lido.get('enviadas', 0)}
