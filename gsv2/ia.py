"""Segunda leitura da CCT com IA (teste com o plano gratuito do Gemini).

Fica desligada enquanto não houver a chave GEMINI_API_KEY nas variáveis do serviço. Só é chamada
quando o usuário pede, na revisão. Vão para a IA apenas os textos das cláusulas que falam em
valores (sem preâmbulo, assinaturas nem o PDF), depois de apagar CPF, e-mail e telefone.
O resultado é só comparado com a leitura do sistema e mostrado; nada é preenchido nem gravado.
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
import urllib.error
import urllib.request

from gsv2.leitor import DINHEIRO, PERCENTUAL, sem_acento

ENDERECO = 'https://generativelanguage.googleapis.com/v1beta/models/{modelo}:generateContent'
MODELO_PADRAO = 'gemini-flash-latest'
# Se o modelo principal demorar, estiver sobrecarregado ou sem cota, tenta o reserva, menor e mais rápido.
MODELO_RESERVA = 'gemini-3.5-flash-lite'
TEMPO = 120
TEMPO_PRINCIPAL = 45          # depois disso passa para o reserva, sem deixar a pessoa esperando
LIMITE_DE_TEXTO = 120_000         # caracteres enviados por leitura (cerca de 35 mil tokens)


class ErroIA(Exception):
    """Falha com mensagem para mostrar ao usuário."""


def chave() -> str:
    return os.environ.get('GEMINI_API_KEY', '').strip().strip('"\'').strip()


def ativa() -> bool:
    return bool(chave())


def modelo() -> str:
    return os.environ.get('GEMINI_MODELO', '').strip() or MODELO_PADRAO


def modelo_reserva() -> str:
    return os.environ.get('GEMINI_MODELO_RESERVA', '').strip() or MODELO_RESERVA


# ---------------------------------------------------------------- o que é enviado
_TEMA = re.compile(r'BENEFIC|INSALUBR|PERICULOS|ADICIONA|NOTURNO|ACUMULO|QUEBRA DE CAIXA|AUXILIO|VALE|CESTA|ALIMENTAC|REFEICAO|SAUDE|ODONTO|SEGURO|PREMIO|ASSIDUIDADE|'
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
            continue                  # cláusula grande demais pula; as seguintes ainda entram
        escolhidas.append({'numero': c['numero'], 'titulo': c.get('titulo', ''), 'texto': texto})
        total += len(texto)
    return escolhidas


INSTRUCOES = """Você lê cláusulas de uma Convenção Coletiva de Trabalho (CCT) brasileira e preenche um cadastro.
Use somente o que está escrito no texto; não deduza nem invente valores. Campo sem informação fica vazio.

beneficios: cada benefício pago ou fornecido aos empregados (vale-alimentação, vale-refeição, cesta
básica, prêmio, plano de saúde, seguro de vida, auxílios, gratificações, participação nos lucros ou
resultados PLR/PPR etc.).
- nome: use um destes nomes quando servir: {padrao}. Senão, o nome do benefício como na cláusula.
  Quando a CCT numera benefícios do mesmo tipo (ex.: "Cesta Básica I" e "Cesta Básica II"), mantenha o
  número no nome ("Cesta básica I", "Cesta básica II").
- Não ponha em beneficios os adicionais (insalubridade, periculosidade, noturno, acúmulo de função, ajuda de
  custo, gratificação de função, quebra de caixa): eles vão em adicionais.
- valor: em reais no formato 1.234,56, sem "R$". percentual: só o número, sem "%".
- periodicidade: "dia" se o valor é por dia, "mes" se é por mês.
- pagamento: com que frequência é pago: "mensal", "semestral", "anual", "data" (uma data específica do
  ano, como o Dia do Trabalhador) ou "ocorrencia" (só quando acontece algo, como falecimento ou nascimento).
- forma_pagamento: como o benefício chega ao empregado, só se o texto disser: "folha" (pago na folha de
  pagamento ou junto com o salário), "dinheiro", "cartao_alimentacao" (cartão ou ticket alimentação/refeição)
  ou "cartao_gift" (cartão presente/gift/multibenefício). Vazio se não disser.
- meses: os meses de pagamento quando não é mensal (ex.: "janeiro e julho", "maio").
- data_limite: prazo de pagamento ou entrega (ex.: "5º dia útil", "dia 20").
- desconto_empregado: quanto pode ser descontado do empregado (ex.: "até 20%", "R$ 1,46").
- carga_horaria: condição de jornada para o valor (ex.: "jornada de 44 horas semanais").
- observacao: particularidades em uma frase curta: reduções por faltas ou atestados, quem tem direito,
  estados ou cidades onde vale, se é pago em dobro, se não integra o salário etc.
- Um item por benefício. Reduções e variações por faltas ou atestados vão na observação do mesmo item,
  não em itens separados. Itens separados só para valores diferentes por jornada, função ou categoria,
  ou para um pagamento extra em data específica (ex.: vale em dobro no Dia do Trabalhador).

adicionais: cada adicional ou verba paga a quem exerce certa função ou trabalha em certa condição
(insalubridade, periculosidade, adicional noturno, acúmulo ou desvio de função, quebra de caixa, ajuda de
custo, gratificação de função, trabalho em feiras ou eventos etc.). Um item por percentual ou valor diferente.
- nome: o nome do adicional. valor e percentual: como acima.
- base: sobre o que incide o percentual (salário mínimo, piso salarial, salário contratual, remuneração).
- quem_recebe: funções ou condição de trabalho de quem recebe, em uma frase curta.
- observacao: particularidades (ex.: laudo técnico pode mudar o grau; não cumulativo).

contribuicoes: cada contribuição sindical, assistencial, negocial, confederativa, mensalidade ou taxa.
- devido_por: "empregado" (descontada do salário) ou "empresa".
- valor, percentual: como acima. teto: valor máximo do desconto, se houver. Quando o desconto é um
  percentual "limitado a R$ X", R$ X vai em teto e valor fica vazio.
- mes_desconto: os meses do desconto como estão escritos. vencimento: prazo de recolhimento.

funcoes: cada função ou cargo com salário ou piso (funcao, salario no formato 1.234,56).

Em todos os itens: clausula é o número da cláusula de onde saiu; trecho é a frase exata do texto que
traz o valor principal (até 200 caracteres)."""

def _t(descricao):
    return {'type': 'STRING', 'description': descricao}


# Descrição e ordem dos campos: sem elas o modelo junta tudo no primeiro campo ("valor").
_BENEFICIO = {'type': 'OBJECT', 'required': ['nome', 'clausula', 'trecho'], 'properties': {
    'nome': _t('nome do benefício'),
    'clausula': {'type': 'INTEGER', 'description': 'número da cláusula'},
    'valor': _t('somente o número em reais, formato 1.234,56; vazio se não houver'),
    'percentual': _t('somente o número do percentual, sem %; vazio se não houver'),
    'periodicidade': _t('dia ou mes'),
    'pagamento': _t('mensal, semestral, anual, data ou ocorrencia'),
    'forma_pagamento': _t('folha, dinheiro, cartao_alimentacao ou cartao_gift; vazio se não disser'),
    'meses': _t('meses de pagamento quando não é mensal'),
    'data_limite': _t('prazo de pagamento ou entrega'),
    'desconto_empregado': _t('quanto pode ser descontado do empregado'),
    'carga_horaria': _t('condição de jornada para o valor'),
    'observacao': _t('particularidades em uma frase curta'),
    'trecho': _t('frase exata do texto com o valor principal (até 200 caracteres)')},
    'propertyOrdering': ['nome', 'clausula', 'valor', 'percentual', 'periodicidade', 'pagamento', 'forma_pagamento', 'meses',
                         'data_limite', 'desconto_empregado', 'carga_horaria', 'observacao', 'trecho']}
_CONTRIBUICAO = {'type': 'OBJECT', 'required': ['nome', 'clausula', 'devido_por', 'trecho'], 'properties': {
    'nome': _t('nome da contribuição'),
    'clausula': {'type': 'INTEGER', 'description': 'número da cláusula'},
    'devido_por': _t('empregado ou empresa'),
    'valor': _t('somente o número em reais, formato 1.234,56; vazio se não houver'),
    'percentual': _t('somente o número do percentual, sem %; vazio se não houver'),
    'teto': _t('valor máximo do desconto'),
    'mes_desconto': _t('meses do desconto como estão escritos'),
    'vencimento': _t('prazo de recolhimento'),
    'trecho': _t('frase exata do texto com o valor principal (até 200 caracteres)')},
    'propertyOrdering': ['nome', 'clausula', 'devido_por', 'valor', 'percentual', 'teto', 'mes_desconto',
                         'vencimento', 'trecho']}
_ADICIONAL = {'type': 'OBJECT', 'required': ['nome', 'clausula', 'trecho'], 'properties': {
    'nome': _t('nome do adicional'),
    'clausula': {'type': 'INTEGER', 'description': 'número da cláusula'},
    'valor': _t('somente o número em reais, formato 1.234,56; vazio se não houver'),
    'percentual': _t('somente o número do percentual, sem %; vazio se não houver'),
    'base': _t('sobre o que incide o percentual'),
    'quem_recebe': _t('funções ou condição de trabalho de quem recebe'),
    'observacao': _t('particularidades em uma frase curta'),
    'trecho': _t('frase exata do texto com o valor principal (até 200 caracteres)')},
    'propertyOrdering': ['nome', 'clausula', 'valor', 'percentual', 'base', 'quem_recebe', 'observacao', 'trecho']}
_FUNCAO = {'type': 'OBJECT', 'required': ['funcao', 'salario', 'clausula'], 'properties': {
    'funcao': _t('nome da função ou cargo'), 'salario': _t('salário no formato 1.234,56'),
    'clausula': {'type': 'INTEGER', 'description': 'número da cláusula'}},
    'propertyOrdering': ['funcao', 'salario', 'clausula']}
ESQUEMA = {'type': 'OBJECT', 'required': ['beneficios', 'adicionais', 'contribuicoes', 'funcoes'], 'properties': {
    'beneficios': {'type': 'ARRAY', 'items': _BENEFICIO},
    'adicionais': {'type': 'ARRAY', 'items': _ADICIONAL},
    'contribuicoes': {'type': 'ARRAY', 'items': _CONTRIBUICAO},
    'funcoes': {'type': 'ARRAY', 'items': _FUNCAO}},
    'propertyOrdering': ['beneficios', 'adicionais', 'contribuicoes', 'funcoes']}

# O modelo reserva é menor e tende a pular itens: recebe um roteiro de conferência.
REFORCO = """

Antes de responder, faça esta conferência:
1. Percorra as cláusulas uma a uma, na ordem, sem pular nenhuma. Toda cláusula que paga, fornece ou desconta
   algo tem de gerar pelo menos um item.
2. Numa cláusula com vários valores (por jornada, função, cidade ou data especial), verifique cada valor.
3. Confira se não faltou: vale em dobro ou extra em data específica, PLR ou PPR, cesta básica, seguro de
   vida, auxílio funeral ou creche, e todas as contribuições (de empregados e de empresas).
4. Releia valor, percentual, periodicidade e pagamento de cada item no texto da cláusula."""


def _pensamento(nome='', nivel='low') -> dict:
    """Pouco raciocínio: com o padrão o modelo gastava a cota pensando e devolvia só um item."""
    if (nome or modelo()).startswith('gemini-2'):
        return {'thinkingBudget': 1024}
    return {'thinkingLevel': nivel}


def montar_pedido(escolhidas, padrao=()) -> dict:
    texto = '\n\n'.join(f"CLÁUSULA {c['numero']} - {c['titulo']}\n{c['texto']}" for c in escolhidas)
    nomes = '; '.join(padrao) or 'Vale alimentação / refeição; Cesta básica; Plano de saúde; Seguro de vida'
    return {
        'systemInstruction': {'parts': [{'text': INSTRUCOES.replace('{padrao}', nomes)}]},
        'contents': [{'role': 'user', 'parts': [{'text': texto}]}],
        'generationConfig': {'temperature': 0, 'maxOutputTokens': 32768, 'thinkingConfig': _pensamento(),
                             'responseMimeType': 'application/json', 'responseSchema': ESQUEMA},
    }


# ---------------------------------------------------------------- chamada
def _enviar(corpo: dict) -> dict:
    """Envia o pedido ao modelo principal; se falhar por demora, sobrecarga ou cota, tenta o reserva."""
    try:
        return _enviar_uma_vez(corpo, modelo(), TEMPO_PRINCIPAL)
    except _Passageira:
        time.sleep(ESPERA)
        reserva = modelo_reserva()
        corpo = {**corpo,
                 'systemInstruction': {'parts': [{'text': corpo['systemInstruction']['parts'][0]['text'] + REFORCO}]},
                 'generationConfig': {**corpo['generationConfig'],
                                      'thinkingConfig': _pensamento(reserva, 'medium')}}
        try:
            return _enviar_uma_vez(corpo, reserva, TEMPO)
        except _Passageira as e:
            raise ErroIA(e.mensagem) from e


class _Passageira(Exception):
    """Falha que vale tentar de novo com outro modelo; a mensagem é a que o usuário vê se nada der certo."""

    def __init__(self, mensagem):
        super().__init__(mensagem)
        self.mensagem = mensagem


ESPERA = 5
REGISTRO = logging.getLogger('uvicorn.error')


def _enviar_uma_vez(corpo: dict, nome: str, tempo: int) -> dict:
    dados = json.dumps(corpo, ensure_ascii=False).encode()
    pedido = urllib.request.Request(
        ENDERECO.format(modelo=nome), data=dados,
        headers={'Content-Type': 'application/json', 'x-goog-api-key': chave()}, method='POST')
    inicio = time.monotonic()
    # No registro do servidor vai o motivo e o tempo (sem a chave, que só vai no cabeçalho).
    REGISTRO.info('Gemini: enviando %d bytes ao modelo %s', len(dados), nome)
    try:
        with urllib.request.urlopen(pedido, timeout=tempo) as r:
            resposta = json.loads(r.read().decode())
        REGISTRO.info('Gemini: modelo %s respondeu em %.0f s', nome, time.monotonic() - inicio)
        return resposta
    except urllib.error.HTTPError as e:
        motivo, mensagem = _erro_do_google(e)
        REGISTRO.warning('Gemini: modelo %s, erro %s após %.0f s: %s %s', nome, e.code,
                         time.monotonic() - inicio, motivo, mensagem)
        if motivo == 'API_KEY_INVALID':
            raise ErroIA('O Google não aceitou a chave GEMINI_API_KEY. Confira se ela foi colada inteira, '
                         'sem aspas nem espaços, e se foi criada no Google AI Studio.') from e
        if e.code == 429:
            raise _Passageira('O limite gratuito do Gemini foi atingido. Tente de novo em alguns minutos '
                              '(ou amanhã, se for o limite do dia).') from e
        if e.code in (400, 401, 403):
            raise ErroIA(f'O Gemini recusou o pedido (código {e.code}, modelo "{nome}"). '
                         f'Resposta do Google: {mensagem or "sem detalhes"}') from e
        if e.code in (500, 503, 504):
            raise _Passageira('O Gemini está sobrecarregado: o serviço do Google está indisponível no momento '
                              '(erro do lado deles), mesmo tentando o modelo reserva. Sua chave está certa. '
                              'Use "Ler com IA" de novo mais tarde.') from e
        if e.code == 404:
            raise ErroIA(f'O modelo "{nome}" não existe mais no Gemini. Ajuste GEMINI_MODELO.') from e
        raise ErroIA(f'O Gemini respondeu com erro {e.code}. Tente de novo mais tarde.') from e
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        REGISTRO.warning('Gemini: modelo %s, falha de rede após %.0f s (%s: %s)', nome, time.monotonic() - inicio,
                         type(e).__name__, getattr(e, 'reason', e))
        raise _Passageira('Não consegui falar com o Gemini (rede ou demora), mesmo tentando duas vezes. '
                          'Use "Ler com IA" de novo em alguns minutos.') from e


def _erro_do_google(e) -> tuple:
    """(motivo, mensagem) do corpo do erro do Google; a mensagem não traz a chave."""
    try:
        erro = json.loads(e.read().decode('utf-8', errors='replace')).get('error', {})
    except (ValueError, OSError, AttributeError):
        return '', ''
    motivo = next((d.get('reason', '') for d in erro.get('details') or [] if isinstance(d, dict) and d.get('reason')), '')
    return motivo, ' '.join(str(erro.get('message', '')).split())[:300]


def _ler_resposta(resposta: dict) -> dict:
    candidato = (resposta.get('candidates') or [{}])[0] if isinstance(resposta, dict) else {}
    uso = resposta.get('usageMetadata', {}) if isinstance(resposta, dict) else {}
    REGISTRO.info('Gemini: fim=%s entrada=%s saida=%s raciocinio=%s', candidato.get('finishReason'),
                  uso.get('promptTokenCount'), uso.get('candidatesTokenCount'), uso.get('thoughtsTokenCount'))
    if candidato.get('finishReason') == 'MAX_TOKENS':
        raise ErroIA('A resposta do Gemini ficou grande demais e veio cortada. Tente de novo.')
    try:
        partes = resposta['candidates'][0]['content']['parts']
        dados = json.loads(''.join(p.get('text', '') for p in partes))
    except (KeyError, IndexError, TypeError, ValueError) as e:
        raise ErroIA('A resposta do Gemini veio incompleta. Tente de novo.') from e
    if not isinstance(dados, dict):
        raise ErroIA('A resposta do Gemini veio num formato inesperado. Tente de novo.')
    return {k: [x for x in dados.get(k) or [] if isinstance(x, dict)] for k in ('beneficios', 'adicionais', 'contribuicoes', 'funcoes')}


def ler(clausulas, padrao=()) -> dict:
    """Pede a leitura ao Gemini. Devolve {'beneficios': [...], 'contribuicoes': [...], 'enviadas': n}."""
    if not ativa():
        raise ErroIA('A segunda leitura com IA não está ativada.')
    escolhidas = selecionar(clausulas)
    if not escolhidas:
        raise ErroIA('Nenhuma cláusula com valores para enviar.')
    lido = _ler_resposta(_enviar(montar_pedido(escolhidas, padrao)))
    lido['enviadas'] = len(escolhidas)
    REGISTRO.info('Gemini: %s cláusula(s) enviadas (%s caracteres); voltaram %s benefício(s) das cláusulas %s, '
                  '%s adicional(is), %s contribuição(ões) e %s função(ões)', len(escolhidas), sum(len(c['texto']) for c in escolhidas),
                  len(lido['beneficios']), sorted({str(b.get('clausula')) for b in lido['beneficios']}),
                  len(lido['adicionais']), len(lido['contribuicoes']), len(lido['funcoes']))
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


_FORMAS = ('folha', 'dinheiro', 'cartao_alimentacao', 'cartao_gift')
_PAGAMENTOS = ('mensal', 'semestral', 'anual', 'data', 'ocorrencia')


def _beneficio_da_ia(x, clausula) -> dict:
    pagamento = x.get('pagamento') if x.get('pagamento') in _PAGAMENTOS else ''
    return {'beneficio': _texto(x.get('nome')), 'valor': _texto(x.get('valor')),
            'percentual': _texto(x.get('percentual')).replace('%', '').strip(),
            'periodicidade': x.get('periodicidade') if x.get('periodicidade') in ('dia', 'mes') else '',
            'pagamento': pagamento,
            'forma_pagamento': x.get('forma_pagamento') if x.get('forma_pagamento') in _FORMAS else '',
            'meses_pagamento': _texto(x.get('meses')) if pagamento in ('semestral', 'anual', 'data') else '',
            'data_limite': _texto(x.get('data_limite')), 'pago_pela_empresa': '',
            'parcela_empregado': _texto(x.get('desconto_empregado')), 'carga_horaria': _texto(x.get('carga_horaria')),
            'observacao': _texto(x.get('observacao')), 'clausula': clausula, 'origem': 'ia'}


def _adicional_da_ia(x, clausula) -> dict:
    return {'adicional': _texto(x.get('nome')), 'valor': _texto(x.get('valor')),
            'percentual': _texto(x.get('percentual')).replace('%', '').strip(), 'base': _texto(x.get('base')),
            'quem_recebe': _texto(x.get('quem_recebe')), 'observacao': _texto(x.get('observacao')),
            'clausula': clausula, 'origem': 'ia'}


def _contribuicao_da_ia(x, clausula) -> dict:
    return {'tipo': _texto(x.get('nome')),
            'devido_por': x.get('devido_por') if x.get('devido_por') in ('empregado', 'empresa') else 'empregado',
            'valor': _texto(x.get('valor')), 'percentual': _texto(x.get('percentual')).replace('%', '').strip(),
            'teto': _texto(x.get('teto')), 'mes_desconto': _texto(x.get('mes_desconto')),
            'vencimento': _texto(x.get('vencimento')), 'clausula': clausula, 'origem': 'ia'}


def _mesmo_valor(a, b) -> bool:
    va, vb = _numeros(a.get('valor'), a.get('teto')), _numeros(b.get('valor'), b.get('teto'))
    pa, pb = _numeros(a.get('percentual')), _numeros(b.get('percentual'))
    return bool((va and va & vb) or (pa and pa & pb)) or (not (va or pa) and not (vb or pb))


def _resumo(x, nome) -> str:
    return ' '.join(filter(None, (x.get(nome, ''), f"R$ {x['valor']}" if x.get('valor') else '',
                                  f"{x['percentual']}%" if x.get('percentual') else '')))


def _juntar_secao(regras, da_ia, nome, rotulo, textos, divergencias):
    """Nas cláusulas que a IA leu, vale o item da IA, completado pelo da regra que tem o mesmo valor;
    item da regra que a IA não trouxe continua, marcado para conferir. Nas outras, fica a regra."""
    lidas = {x['clausula'] for x in da_ia}
    saida = [dict(x) for x in regras if str(x.get('clausula')) not in lidas]
    usados = set()
    for item in da_ia:
        mesma = [(i, r) for i, r in enumerate(regras) if str(r.get('clausula')) == item['clausula']]
        par = next(((i, r) for i, r in mesma if i not in usados and _mesmo_valor(item, r)), None)
        if par:
            usados.add(par[0])
            for campo, valor in par[1].items():
                if campo not in ('conferir', 'origem', 'observacao', nome) and valor and not item.get(campo):
                    item[campo] = valor
        if item.get('teto') and _numero(item.get('teto')) == _numero(item.get('valor')) and item.get('percentual'):
            item['valor'] = ''        # percentual com teto: o R$ é o limite, não um valor fixo
        sem_valor = not (_numero(item.get('valor')) or _numero(item.get('percentual')))
        item['conferir'] = bool(not item.pop('trecho_confere', True) or (mesma and not par)
                                or (sem_valor and nome == 'beneficio' and not item.get('observacao')))
        if mesma and not par:
            divergencias.append({'secao': rotulo, 'item': item[nome], 'clausula': item['clausula'],
                                 'situacao': 'Valor diferente', 'ia': _resumo(item, nome),
                                 'sistema': '; '.join(_resumo(r, nome) for _, r in mesma)})
        saida.append(item)
    for i, r in enumerate(regras):
        if str(r.get('clausula')) in lidas and i not in usados and (_numero(r.get('valor')) or _numero(r.get('percentual'))):
            if not any(_mesmo_valor(r, x) for x in da_ia if x['clausula'] == str(r.get('clausula'))):
                saida.append({**r, 'conferir': True})
                divergencias.append({'secao': rotulo, 'item': r.get(nome, ''), 'clausula': str(r.get('clausula')),
                                     'situacao': 'Só na leitura por regras', 'ia': '', 'sistema': _resumo(r, nome)})
    ordem = lambda x: int(x['clausula']) if str(x.get('clausula', '')).isdigit() else 10 ** 6   # noqa: E731
    return sorted(saida, key=ordem)


def juntar(dados: dict, lido: dict) -> dict:
    """Junta a leitura da IA à leitura por regras, em 'dados'. Devolve o resumo para a revisão."""
    textos = {str(c['numero']): c.get('texto', '') for c in dados.get('clausulas', [])}

    def validos(secao, conversor):
        saida = []
        for x in lido.get(secao, []):
            clausula = str(x.get('clausula') or '').strip()
            if clausula in textos and _texto(x.get('nome')):
                item = conversor(x, clausula)
                item['trecho_confere'] = _trecho_confere(_texto(x.get('trecho')), textos[clausula])
                saida.append(item)
        return saida

    divergencias = []
    beneficios = validos('beneficios', _beneficio_da_ia)
    contribuicoes = validos('contribuicoes', _contribuicao_da_ia)
    dados['beneficios'] = _juntar_secao(dados.get('beneficios', []), beneficios, 'beneficio', 'Benefício',
                                        textos, divergencias)
    dados['contribuicoes'] = _juntar_secao(dados.get('contribuicoes', []), contribuicoes, 'tipo', 'Contribuição',
                                           textos, divergencias)
    # Adicionais: nas cláusulas que a IA leu, vale a leitura dela (a das regras é só um esboço).
    adicionais = validos('adicionais', _adicional_da_ia)
    lidas = {a['clausula'] for a in adicionais}
    for a in adicionais:
        a['conferir'] = not a.pop('trecho_confere', True) or not (_numero(a['valor']) or _numero(a['percentual']))
    dados['adicionais'] = sorted([a for a in dados.get('adicionais', []) if str(a.get('clausula')) not in lidas]
                                 + adicionais, key=lambda x: int(x['clausula']) if str(x['clausula']).isdigit() else 10 ** 6)
    from gsv2.dados import distinguir_nomes, pagamento_unico_sem_por_dia, unificar_adicionais
    distinguir_nomes(dados)
    pagamento_unico_sem_por_dia(dados)
    unificar_adicionais(dados)
    funcoes = 0
    if not dados.get('funcoes'):
        dados['funcoes'] = [{'funcao': _texto(f.get('funcao')), 'cbo': '', 'salario': _texto(f.get('salario')),
                             'clausula': str(f.get('clausula'))}
                            for f in lido.get('funcoes', [])
                            if str(f.get('clausula')) in textos and _texto(f.get('funcao')) and _numero(f.get('salario'))]
        funcoes = len(dados['funcoes'])
    return {'modelo': modelo(), 'enviadas': lido.get('enviadas', 0), 'erro': '', 'divergencias': divergencias,
            'itens': len(beneficios) + len(adicionais) + len(contribuicoes) + funcoes}
