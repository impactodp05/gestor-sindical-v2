"""Termo aditivo: atualiza cláusulas de uma convenção sem perder o texto anterior."""
import copy
import re
from difflib import SequenceMatcher

from gsv2.dados import chave, data_iso

IGNORAR = re.compile(r'^(?:VIGENCIAEDATABASE|ABRANGENCIA)')


def fora_da_vigencia(base, lido) -> bool:
    """O aditivo começa antes ou depois do período da CCT: provavelmente é de outra."""
    inicio = data_iso(lido.get('vigencia_inicio', ''))
    de, ate = data_iso(base.get('vigencia_inicio', '')), data_iso(base.get('vigencia_fim', ''))
    return bool(inicio and de and ate and not de <= inicio <= ate)


def sugerir_destinos(atuais, novas):
    """Para cada cláusula do aditivo: número substituído, 'nova' ou 'ignorar'."""
    usados, destinos = set(), []
    for n in novas:
        titulo = chave(n['titulo'])
        if IGNORAR.match(titulo):
            destinos.append('ignorar')
            continue
        melhor, nota = None, 0.0
        for c in atuais:
            if c['numero'] in usados:
                continue
            parecido = SequenceMatcher(None, titulo, chave(c['titulo']), autojunk=False).ratio()
            if parecido > nota:
                melhor, nota = c['numero'], parecido
        if nota >= 0.85:
            usados.add(melhor)
            destinos.append(str(melhor))
        else:
            destinos.append('nova')
    return destinos


def _mesclar(linhas, novas, identidade):
    """Atualiza as linhas correspondentes e acrescenta as demais; nada é apagado."""
    for nova in novas:
        alvo = next((x for x in linhas if identidade(x) == identidade(nova)), None)
        if alvo is None:
            linhas.append({**nova, 'conferir': True})
        else:
            alvo.update({k: v for k, v in nova.items() if v not in ('', None)})
            alvo['conferir'] = True


NOMES = {'funcoes': 'salários', 'beneficios': 'benefícios', 'contribuicoes': 'contribuições'}


def aplicar(base: dict, lido: dict, destinos, registro: str):
    """Devolve (dados atualizados, avisos). `lido` está no formato revisado."""
    dados, avisos = copy.deepcopy(base), []
    rotulo = registro or 'sem registro'
    por_numero = {c['numero']: c for c in dados['clausulas']}
    proximo = max(por_numero, default=0)
    mapa = {}                       # número no aditivo -> número na convenção
    for nova, destino in zip(lido['clausulas'], destinos):
        if destino == 'ignorar':
            continue
        if destino.isdigit() and int(destino) in por_numero:
            alvo = por_numero[int(destino)]
            if alvo['numero'] in mapa.values():
                raise ValueError(f'A cláusula {destino} foi escolhida mais de uma vez.')
            alvo.setdefault('anteriores', []).append(
                {'titulo': alvo['titulo'], 'texto': alvo['texto'], 'alterada_por': rotulo})
            alvo.update(titulo=nova['titulo'], texto=nova['texto'], aditivo=rotulo)
        else:
            proximo += 1
            alvo = {**nova, 'numero': proximo, 'aditivo': rotulo, 'incluida': True}
            dados['clausulas'].append(alvo)
            por_numero[proximo] = alvo
        mapa[str(nova['numero'])] = alvo['numero']
    if not mapa:
        raise ValueError('Nenhuma cláusula do aditivo foi selecionada.')

    regras = (('funcoes', lambda x: chave(x['funcao'])),
              ('beneficios', lambda x: (chave(x['beneficio']), x['clausula'])),
              ('contribuicoes', lambda x: x['clausula']))
    for grupo, identidade in regras:
        novas = [{**x, 'clausula': str(mapa[x['clausula']])} for x in lido[grupo] if x['clausula'] in mapa]
        _mesclar(dados[grupo], novas, identidade)
        atualizadas = {x['clausula'] for x in novas}
        antigas = {x['clausula'] for x in base[grupo]}
        for numero in sorted(set(map(str, mapa.values())) & antigas - atualizadas, key=int):
            avisos.append(f'A cláusula {numero} mudou, mas não reconheci novos valores em {NOMES[grupo]}. Confira.')
    dados['aditivos'] = [*dados.get('aditivos', []), {'registro': registro, 'clausulas': sorted(mapa.values())}]
    dados['avisos'], dados['partes'] = avisos, []
    return dados, avisos
