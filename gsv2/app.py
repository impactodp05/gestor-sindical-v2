"""Gestor Sindical V2: aplicação web."""
import base64
import hashlib
import asyncio
import json
import os
import secrets
import tempfile
import threading
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from functools import wraps
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from urllib.parse import urlencode

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.formparsers import MultiPartParser
from starlette.middleware import Middleware
from starlette.middleware.gzip import GZipMiddleware
from starlette.middleware.sessions import SessionMiddleware
from starlette.responses import JSONResponse, PlainTextResponse, RedirectResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles
from starlette.templating import Jinja2Templates

from gsv2 import aditivo as adt
from gsv2 import aparencia as apa
from gsv2 import base_aberta as ba
from gsv2 import backup as bkp
from gsv2 import busca
from gsv2 import comparar as cmp
from gsv2 import config
from gsv2 import ia
from gsv2 import itens_contrato as itc
from gsv2 import leves
from gsv2 import contratos as vinc
from gsv2 import relatorios as rel
from gsv2 import transferencia as trf
from gsv2 import dados as d
from gsv2 import municipios as mun
from gsv2 import postos as pst
from gsv2 import usuarios as usr
from gsv2.empresas import Central
from gsv2.leitor import ler_cct, sem_acento, so_digitos
from gsv2.seguranca import Tentativas, conferir, gerar_hash

PASTA = Path(__file__).parent
LIMITE_PDF = 15 * 1024 * 1024
# O PDF fica só na memória: nada de arquivo temporário em disco.
MultiPartParser.spool_max_size = LIMITE_PDF + 1024 * 1024
modelos = Jinja2Templates(directory=PASTA / 'templates')
modelos.env.filters['resumo_jornada'] = d.resumir_jornada
modelos.env.filters['valor_do_beneficio'] = d.valor_do_beneficio
modelos.env.filters['pagamento_do_beneficio'] = d.pagamento_do_beneficio
modelos.env.filters['valor_para_editar'] = d.valor_para_editar
modelos.env.filters['grupos_de_beneficios'] = d.grupos_de_beneficios
modelos.env.filters['valor_da_contribuicao'] = d.valor_da_contribuicao
modelos.env.filters['valor_e_teto'] = d.valor_e_teto
modelos.env.filters['pct'] = d.com_pct
modelos.env.filters['reais'] = d.com_reais
modelos.env.filters['texto_dos_meses'] = d.texto_dos_meses
modelos.env.filters['meses_do_texto'] = d.meses_do_texto
modelos.env.globals['TEXTO_DO_MES'] = d.TEXTO_DO_MES
modelos.env.globals['FILIADOS'] = d.FILIADOS
modelos.env.globals['PAGAMENTOS'] = d.PAGAMENTOS
modelos.env.globals['FORMAS_PAGAMENTO'] = d.FORMAS_PAGAMENTO
# Consulta pública do Mediador (MTE). Fica atrás de proteção anti-robô, então o sistema só abre
# a página no navegador de quem usa, com o CNPJ do sindicato já copiado.
modelos.env.globals['MEDIADOR_URL'] = 'https://mediador.trabalho.gov.br/sistemas/mediador/ConsultarInstColetivo'
modelos.env.filters['meses_do_ano'] = d.meses_do_ano
modelos.env.filters['data_br'] = lambda iso: '/'.join(reversed(str(iso)[:10].split('-')))
modelos.env.filters['decimo_terceiro'] = d.decimo_terceiro


def agora() -> str:
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def data_hora(quando: str) -> str:
    """Horário de Brasília; o servidor na internet trabalha em horário universal."""
    try:
        momento = datetime.fromisoformat(quando).astimezone(ZoneInfo('America/Sao_Paulo'))
    except (ValueError, ZoneInfoNotFoundError):
        return quando
    return momento.strftime('%d/%m/%Y %H:%M')


modelos.env.filters['data_hora'] = data_hora


def registrar(c, request, acao, alvo=''):
    """Histórico de quem alterou o quê, na mesma transação da alteração."""
    c.executar('INSERT INTO historico (quando, usuario, acao, alvo) VALUES (?, ?, ?, ?)',
               (agora(), request.state.usuario['usuario'], acao, alvo[:300]))


SECOES = (('identificacao', 'apelido da CCT'), ('nome_completo', 'nome'), ('registro_mte', 'registro'),
          ('vigencia_inicio', 'início da vigência'), ('vigencia_fim', 'fim da vigência'),
          ('data_base', 'data-base'), ('municipios', 'base territorial'), ('funcoes', 'funções e salários'),
          ('beneficios', 'benefícios'), ('adicionais', 'adicionais'), ('contribuicoes', 'contribuições'))


def mudancas(antes, depois):
    nomes = [rotulo for campo, rotulo in SECOES if (antes.get(campo) or '') != (depois.get(campo) or '')]
    return ', '.join(nomes) or 'nada'


def nome_da_cct(c, sid, dados):
    s = c.um('SELECT apelido FROM sindicatos WHERE id = ?', (sid,))
    return f"{s['apelido'] if s else '?'}, {dados.get('identificacao') or 'sem apelido'} " \
           f"({dados.get('vigencia_inicio', '')} a {dados.get('vigencia_fim', '')})"


def pagina(request, modelo, status=200, **contexto):
    if 'csrf' not in request.session:
        request.session['csrf'] = secrets.token_urlsafe(24)
    logado = getattr(request.state, 'usuario', None)
    tem_logo, tamanho_logo, logo_marca = False, 'medio', ''
    if logado and getattr(request.state, 'banco', None):
        with request.state.banco.conectar() as c:
            cfg = config.carregar(c)
        tem_logo, tamanho_logo, logo_marca = bool(cfg['logo_marca']), cfg['logo_tamanho'], cfg['logo_marca']
    contexto.setdefault('tem_logo', tem_logo)
    contexto.update(tamanho_logo=tamanho_logo, logo_marca=logo_marca, csrf=request.session['csrf'], usuario=logado,
                    empresa_atual=getattr(request.state, 'empresa', None),
                    geral=getattr(request.state, 'geral', None),
                    pode_editar=bool(logado) and usr.pode_editar(logado),
                    aviso_ok=request.session.pop('ok', ''))
    return modelos.TemplateResponse(request, modelo, contexto, status_code=status)


def versao_de(*partes) -> str:
    """Marca do que estava gravado quando a tela foi aberta, para notar se outra pessoa salvou depois."""
    return hashlib.sha256(json.dumps(partes, default=str, sort_keys=True).encode()).hexdigest()[:20]


def conflito(form, versao) -> bool:
    enviada = str(form.get('versao') or '')
    return bool(enviada) and enviada != versao


def aviso_de_conflito(o_que):
    return (f'Outra pessoa salvou alterações {o_que} enquanto você editava. Suas mudanças não foram gravadas. '
            'Abra a tela de novo para ver o que está gravado agora e refaça a alteração.')


def ir(url):
    return RedirectResponse(url, status_code=303)


async def formulario(request):
    """Lê o formulário somente depois de limitar o tamanho e conferir o CSRF."""
    tamanho = request.headers.get('content-length')
    if not tamanho or not tamanho.isdigit() or int(tamanho) > LIMITE_PDF + 512 * 1024:
        raise HTTPException(413, 'Envio grande demais. O limite do PDF é 15 MB.')
    form = await request.form(max_files=1, max_fields=8000)
    esperado = request.session.get('csrf', '')
    if not esperado or not secrets.compare_digest(str(form.get('csrf', '')).encode(), esperado.encode()):
        raise HTTPException(403, 'A página expirou. Volte, atualize e tente de novo.')
    return form


def _banco_da_empresa(central, empresa):
    try:
        return central.banco_de(empresa)
    except FileNotFoundError:
        raise HTTPException(503, 'O banco desta empresa não foi encontrado. Fale com o administrador geral.')


def protegido(funcao):
    """Exige login, escolhe o banco da empresa da sessão e confere a permissão em toda requisição."""
    async def atender(request):
        central = request.app.state.central
        eid, uid = request.session.get('eid'), request.session.get('uid')
        empresa = central.empresa(eid) if eid and uid else None
        u = None
        if empresa and empresa['ativa']:
            banco = _banco_da_empresa(central, empresa)
            with banco.conectar() as c:
                u = c.um('SELECT * FROM usuarios WHERE id = ? AND ativo = 1', (uid,))
        if not u or request.session.get('marca') != usr.marca_da_sessao(u):
            if uid:         # uma sessão da administração geral não é encerrada aqui
                request.session.clear()
            return ir('/entrar')
        request.state.banco = banco
        request.state.empresa = {'id': eid, 'nome': empresa['nome'], 'cnpj': d.formatar_cnpj(empresa['cnpj']),
                                 'arquivo': empresa['banco'], 'prefixo': central.prefixo_da_copia(empresa)}
        request.state.usuario = {k: u[k] for k in ('id', 'usuario', 'admin', 'permissao', 'tema',
                                                   'cor_principal', 'cor_destaque', 'letra')}
        if not usr.pode_acessar(u, funcao.__name__, request.method):
            raise HTTPException(403, 'Seu usuário não tem autorização para esta ação. Fale com o administrador.')
        passar_contratos_agendados(banco)
        return await funcao(request)

    @wraps(funcao)
    async def interna(request):
        if request.method != 'GET':
            return await atender(request)
        # Telas de consulta rodam fora do laço principal: a espera pelo banco de um usuário não
        # trava os outros. O limite evita que muitas telas juntas estourem a memória.
        async with request.app.state.paginas:
            return await run_in_threadpool(lambda: asyncio.run(atender(request)))
    return interna


def somente_admin(funcao):
    @wraps(funcao)
    async def interna(request):
        if not request.state.usuario['admin']:
            raise HTTPException(403, 'Somente o administrador tem acesso a esta tela.')
        return await funcao(request)
    return protegido(interna)


# ---------------------------------------------------------------- acesso
# Um hash qualquer: a conferência demora o mesmo quando o CNPJ ou o usuário não existem.
_HASH_VAZIO = gerar_hash(secrets.token_urlsafe(16))
ACESSO_NEGADO = 'CNPJ, usuário ou senha incorretos.'


def _origem(request):
    return request.client.host if request.client else ''


async def entrar(request):
    """Primeira etapa: só o CNPJ. Não informa se ele está cadastrado."""
    if request.method == 'GET':
        return pagina(request, 'entrar.html', cnpj=request.session.get('cnpj') and d.formatar_cnpj(request.session['cnpj']) or '')
    form = await formulario(request)
    digitado = d.limpar(form.get('cnpj'), 30)
    if not d.cnpj_valido(so_digitos(digitado)):
        return pagina(request, 'entrar.html', 400, cnpj=digitado, erro='CNPJ inválido. Confira os 14 números.')
    request.session.clear()
    request.session['cnpj'] = so_digitos(digitado)
    return ir('/entrar/usuario')


async def entrar_usuario(request):
    """Segunda etapa: usuário e senha da empresa escolhida."""
    cnpj = request.session.get('cnpj')
    if not cnpj:
        return ir('/entrar')
    mostrar = {'cnpj': d.formatar_cnpj(cnpj)}
    if request.method == 'GET':
        return pagina(request, 'entrar_usuario.html', **mostrar)
    form = await formulario(request)
    nome, senha = d.limpar(form.get('usuario'), 80).lower(), str(form.get('senha', ''))[:200]
    tentativas = request.app.state.tentativas
    chave = (cnpj, nome, _origem(request))
    if tentativas.bloqueado(chave):
        return pagina(request, 'entrar_usuario.html', 429, erro='Muitas tentativas. Aguarde 15 minutos.', **mostrar)
    central = request.app.state.central
    empresa = central.por_cnpj(cnpj)
    u = None
    if empresa and empresa['ativa']:
        with _banco_da_empresa(central, empresa).conectar() as c:
            u = c.um('SELECT * FROM usuarios WHERE usuario = ?', (nome,))
    certa = conferir(senha, u['senha'] if u else _HASH_VAZIO)
    if not u or not certa or not u['ativo']:
        tentativas.falhou(chave)
        return pagina(request, 'entrar_usuario.html', 401, erro=ACESSO_NEGADO, **mostrar)
    tentativas.limpar(chave)
    request.session.clear()
    request.session.update(eid=empresa['id'], uid=u['id'], marca=usr.marca_da_sessao(u), cnpj=cnpj)
    return ir('/')


@protegido
async def sair(request):
    await formulario(request)
    cnpj = request.session.get('cnpj')
    request.session.clear()
    if cnpj:
        request.session['cnpj'] = cnpj      # fica preenchido para o próximo acesso neste navegador
    return ir('/entrar')


# ---------------------------------------------------------------- sindicatos
def _convencao(c, cid):
    linha = c.um('SELECT * FROM convencoes WHERE id = ?', (cid,))
    if not linha:
        raise HTTPException(404, 'Convenção não encontrada.')
    return linha, d.ler_conteudo(linha['dados'])


def _sindicato(c, sid):
    linha = c.um('SELECT * FROM sindicatos WHERE id = ?', (sid,))
    if not linha:
        raise HTTPException(404, 'Sindicato não encontrado.')
    return linha


def _convencoes(c, sid=None):
    """CCTs com a identificação dada pelo usuário e a indicação de substituída."""
    # Sem o texto das cláusulas e sem baixar de novo o que não mudou (ver leves.py).
    linhas = leves.convencoes(c, 'WHERE sindicato_id = ?', (sid,)) if sid else leves.convencoes(c)
    for v in linhas:
        v['identificacao'] = v['conteudo'].get('identificacao', '')
    prazo = config.carregar(c)['alerta_dias']
    antigas = d.substituidas(linhas, date.today())
    for v in linhas:
        v['substituida'] = v['id'] in antigas
        v['situacao'] = d.situacao(v['vigencia_inicio'], v['vigencia_fim'], date.today(), prazo)
    nomes = d.nomes_das_ccts(linhas, {x['id']: x['apelido'] for x in c.todos('SELECT id, apelido FROM sindicatos')})
    for v in linhas:
        v['nome_curto'] = nomes[v['id']]
    linhas.sort(key=lambda v: (v['substituida'], d.chave(v['identificacao'])))
    return linhas


@protegido
async def inicio(request):
    q = d.limpar(request.query_params.get('q'), 100)
    termo = f'%{d.chave(q)}%'
    with request.state.banco.conectar() as c:
        sindicatos = c.todos(
            'SELECT * FROM sindicatos s WHERE s.busca LIKE ? OR EXISTS '
            '(SELECT 1 FROM convencoes v WHERE v.sindicato_id = s.id AND v.busca LIKE ?) '
            'ORDER BY s.apelido', (termo, termo))
        ordem = request.query_params.get('ordem')
        ordem = ordem if ordem in ('codigo', 'codigo_desc') else 'nome'
        if ordem != 'nome':
            # Código só com números segue a ordem numérica (2 antes de 10); os demais vêm depois.
            sindicatos.sort(key=lambda s: (not s['codigo_dominio'].isdigit(),
                                           int(s['codigo_dominio']) if s['codigo_dominio'].isdigit() else 0,
                                           d.chave(s['codigo_dominio']), d.chave(s['apelido'])),
                            reverse=ordem == 'codigo_desc')
        else:
            sindicatos.sort(key=lambda s: (d.chave(s['apelido']), s['id']))
        todas = _convencoes(c)
        cfg = config.carregar(c)
        contratos_todos = vinc.montar(c, todas, cfg['alerta_dias'])
        ativos = [k for k in contratos_todos if k['ativo']]
        postos_todos, cobre, indicados = pst.carregar(c), pst.cobertura(c), pst.manuais(c)
        convencoes = [v for v in todas if not v['substituida']]
        apelidos = {x['id']: x['apelido'] for x in c.todos('SELECT id, apelido FROM sindicatos')}
        cnpjs = {x['id']: x['cnpj'] for x in c.todos('SELECT id, cnpj FROM sindicatos')}
    alertas = {'vencida': [], 'proxima': []}
    ja_atualizadas = {d.anterior_de(v) for v in todas} - {None}       # a nova já está cadastrada
    for v in convencoes:
        if v['id'] in ja_atualizadas:
            continue
        if v['situacao'] and v['situacao']['estado'] in alertas:
            alertas[v['situacao']['estado']].append({
                'id': v['id'], 'apelido': apelidos[v['sindicato_id']], 'identificacao': v['identificacao'],
                'registro': v['registro_mte'], 'cnpj': cnpjs[v['sindicato_id']],
                'fim': v['vigencia_fim'], 'texto': v['situacao']['texto']})
    for lista in alertas.values():
        lista.sort(key=lambda x: (d.data_iso(x['fim']), x['apelido']))
    for s in sindicatos:
        s['ccts'] = [v for v in convencoes if v['sindicato_id'] == s['id']]
    descobertos = []
    for k in ativos:
        ids = [v['id'] for x in k['vinculos'] for v in x['ccts']]
        fora = {p['municipio_id'] for p in postos_todos if p['contrato_id'] == k['id']
                and not any(pst.cobre_o_posto(p, i, cobre, indicados) for i in ids)}
        if fora:
            descobertos.append({'id': k['id'], 'nome': k['nome'], 'n': len(fora)})
    painel = {'prazo': cfg['alerta_dias'], 'descobertos': descobertos, 'sem_cct': sum(x['n'] for x in descobertos),
              'tem_postos': bool(postos_todos)}
    return pagina(request, 'inicio.html', sindicatos=sindicatos, q=q, ordem=ordem, alertas=alertas, painel=painel,
                  menu='sindicatos')


@protegido
async def cadastro_sindicato(request):
    """Cadastro e edição do sindicato, separados das CCTs."""
    banco = request.state.banco
    sid = request.path_params.get('sid')
    atual = None
    if sid:
        with banco.conectar() as c:
            atual = _sindicato(c, sid)
    campos = ('codigo_dominio', 'apelido', 'cnpj')
    menu = 'sindicatos' if sid else 'novo'
    versao = versao_de(atual) if atual else ''
    if request.method == 'GET':
        return pagina(request, 'sindicato_form.html', atual=atual, valores=atual or {}, menu=menu, versao=versao)
    form = await formulario(request)
    valores = {k: d.maiusculas(form.get(k), 80) for k in campos}
    erro, link = '', None
    if atual and conflito(form, versao):
        erro, versao = aviso_de_conflito('neste sindicato'), str(form.get('versao'))
    elif not (valores['codigo_dominio'] and valores['apelido']):
        erro = 'Preencha o código Domínio e o apelido.'
    elif not d.cnpj_valido(valores['cnpj']):
        erro = 'CNPJ inválido. Confira os números.'
    else:
        valores['cnpj'] = d.formatar_cnpj(valores['cnpj'])
        with banco.conectar() as c:
            repetidos = trf.duplicidades(c, valores, sid)
            if repetidos:
                erro = 'Não foi salvo: ' + ' '.join(x['texto'] for x in repetidos)
                link = [{'id': i, 'apelido': a} for i, a in dict.fromkeys((x['id'], x['apelido']) for x in repetidos)]
            else:
                linha = (*(valores[k] for k in campos), _busca_sindicato(valores))
                if sid:
                    c.executar('UPDATE sindicatos SET codigo_dominio = ?, apelido = ?, cnpj = ?, busca = ? '
                               'WHERE id = ?', (*linha, sid))
                else:
                    sid = c.inserir('INSERT INTO sindicatos (codigo_dominio, apelido, cnpj, busca) '
                                    'VALUES (?, ?, ?, ?)', linha)
                registrar(c, request, 'Editou sindicato' if atual else 'Cadastrou sindicato', valores['apelido'])
    if erro:
        return pagina(request, 'sindicato_form.html', 400, atual=atual, valores=valores, erro=erro,
                      link=link, menu=menu, versao=versao)
    request.session['ok'] = 'Sindicato salvo.' if atual else 'Sindicato cadastrado. Agora adicione as CCTs dele.'
    return ir(f'/sindicatos/{sid}')


@protegido
async def importar_cct(request):
    """Nova CCT de um sindicato já cadastrado."""
    with request.state.banco.conectar() as c:
        s = _sindicato(c, request.path_params['sid'])
        usados = sorted({v['identificacao'] for v in _convencoes(c, s['id']) if v['identificacao']}, key=d.chave)
    if request.method == 'GET':
        return pagina(request, 'cct_nova.html', s=s, usados=usados, menu='sindicatos')
    form = await formulario(request)
    apelido = d.limpar(form.get('identificacao'), 80)
    try:
        if not apelido:
            raise ValueError('Dê um apelido à CCT.')
        lido = await _ler_envio(request, form, s['cnpj'])
    except ValueError as e:
        return pagina(request, 'cct_nova.html', 400, s=s, usados=usados, apelido=apelido, erro=str(e),
                      menu='sindicatos')
    rascunho = d.da_leitura(lido)
    rascunho['identificacao'] = apelido
    rascunho['sindicato'] = {k: s[k] for k in ('codigo_dominio', 'apelido', 'cnpj')}
    rascunho['sindicato_id'] = s['id']
    rascunho = await _ler_com_ia(request, rascunho)
    return ir(f'/revisao/{_guardar_rascunho(request, rascunho)}')


def _tela_revisao(request, dados, acao, editando=False, erros=(), status=200, sugestao=False, manual=False,
                  versao=''):
    atualizacao = None
    with request.state.banco.conectar() as c:
        if dados.get('estados_inteiros'):        # abrangência escrita só com o estado: lista todas as cidades
            dados['municipios'], sem_base = mun.expandir_estados(c, dados['municipios'], dados['estados_inteiros'])
            dados['avisos'] = [a for a in dados.get('avisos', []) if not a.startswith('A abrangência é o estado')] + [
                (f"A base do IBGE ainda não foi importada ({', '.join(sem_base)}): os municípios não puderam ser "
                 'listados. Importe a base em Municípios e leia a CCT de novo.') if sem_base else
                f"A abrangência é o estado inteiro ({', '.join(dados['estados_inteiros'])}): os municípios foram "
                'listados a partir da base do IBGE. Confira.']
        dados['municipios'], ajustes_ibge = mun.oficializar(c, dados['municipios'])
        fora_do_ibge = mun.sem_codigo(c, dados['municipios'])
        padrao = config.carregar(c)['beneficios']
        if dados.get('substitui') and not editando:
            linha, antiga = _convencao(c, dados['substitui'])
            inicio = d.data_iso(dados['vigencia_inicio'])
            mover = dados.get('mover_contratos')
            if mover is None:       # já começou: passa agora; ainda não: passa quando começar
                mover = 'sim' if '' < inicio <= date.today().isoformat() else 'ao_iniciar'
            mover = 'sim' if mover is True else mover or ''
            atualizacao_futura = not ('' < inicio <= date.today().isoformat())
            atualizacao = {'id': linha['id'], 'antiga': antiga, 'dif': cmp.comparar(antiga, dados),
                           'contratos': _contratos_da_cct(c, linha['id']), 'mover': mover,
                           'futura': atualizacao_futura}
    return pagina(request, 'revisao.html', status, dados=dados, acao=acao, editando=editando, ia_ativa=ia.ativa(),
                  erros=erros, padrao=padrao, menu='sindicatos', fora_do_ibge=fora_do_ibge, ajustes_ibge=ajustes_ibge,
                  sugestao=sugestao, manual=manual, atualizacao=atualizacao, versao=versao)


# ---------------------------------------------------------------- atualização de CCT
def _contratos_da_cct(c, cid):
    return c.todos('SELECT k.id, k.nome, k.ativo FROM contratos k JOIN contrato_convencao x '
                   'ON x.contrato_id = k.id WHERE x.convencao_id = ? ORDER BY k.nome', (cid,))


def _atualizada_por(c, cid, sid):
    return next((v for v in _convencoes(c, sid) if d.anterior_de(v) == cid), None)


def _pode_atualizar(c, cid):
    """CCT que será atualizada; recusa se já houver uma mais nova no lugar dela."""
    linha, dados = _convencao(c, cid)
    atual = next(v for v in _convencoes(c, linha['sindicato_id']) if v['id'] == linha['id'])
    if atual['substituida'] or _atualizada_por(c, linha['id'], linha['sindicato_id']):
        raise HTTPException(400, 'Esta CCT já tem uma mais nova. Abra a mais nova para atualizar.')
    return linha, dados


def _conferir_atualizacao(c, dados):
    """Regras antes de gravar a CCT que atualiza outra."""
    linha, antiga = _pode_atualizar(c, dados['substitui'])
    if d.data_iso(dados['vigencia_inicio']) <= d.data_iso(linha['vigencia_inicio']):
        raise ValueError(f"A nova CCT precisa começar depois de {linha['vigencia_inicio']}, início da anterior. "
                         'Para corrigir a atual, use “Editar dados”.')
    return linha, antiga


def _salvar_atualizacao(c, request, sid, dados):
    linha, antiga = _conferir_atualizacao(c, dados)
    diferencas = cmp.comparar(antiga, dados)
    mover = dados.get('mover_contratos')
    if mover == 'ao_iniciar' and d.data_iso(dados['vigencia_inicio']) <= date.today().isoformat():
        mover = 'sim'                   # a nova já começou: não há o que esperar
    contratos = _contratos_da_cct(c, linha['id']) if mover in ('sim', True) else []
    dados['atualizacao'] = {'anterior_id': linha['id'], 'quando': agora(),
                            'usuario': request.state.usuario['usuario'],
                            'contratos': [k['nome'] for k in contratos],
                            'mover_ao_iniciar': mover == 'ao_iniciar',
                            'resumo': cmp.para_historico(diferencas)}
    escolhas, excluidos, mantidos = dados.pop('validacao', None) or {}, 0, 0
    for nome in d.SECOES_VALIDAVEIS:
        # O que sumiu só sai se a pessoa escolheu excluir; sem escolha, fica aguardando validação.
        sobras = cmp.sobras(antiga, dados, nome)
        dados[nome] = list(dados[nome])
        for x in sobras:
            escolha = escolhas.get(f'{nome}:{cmp.marca_do_item(x)}')
            if escolha == 'excluir':
                excluidos += 1
            elif escolha == 'manter':
                mantidos += 1
                dados[nome].append({k: v for k, v in x.items() if k != 'aguardando_exclusao'})
            else:
                dados[nome].append({**x, 'aguardando_exclusao': True})
    nova = _gravar_convencao(c, sid, dados)
    _passar_contratos(c, contratos, linha['id'], nova)
    registrar(c, request, 'Atualizou CCT', f'{nome_da_cct(c, sid, dados)}: {cmp.contagem(diferencas)}'
              + (f'; validados na revisão: {excluidos} excluído(s), {mantidos} mantido(s)' if excluidos or mantidos else ''))
    for k in contratos:
        registrar(c, request, 'Passou contrato para a CCT nova', k['nome'])
    return nova


def _passar_contratos(c, contratos, de, para):
    for k in contratos:
        for tabela in ('contrato_convencao', 'contrato_municipio_cct'):
            c.executar(f'UPDATE {tabela} SET convencao_id = ? WHERE contrato_id = ? AND convencao_id = ?',
                       (para, k['id'], de))


_AGENDADOS_CONFERIDOS = {}         # banco -> (dia, momento) da última conferência
AGENDADOS_INTERVALO = 30 * 60      # segundos
_AGENDADOS_TRAVA = threading.Lock()


def passar_contratos_agendados(banco):
    """Passa para a CCT nova os contratos que esperavam a vigência dela começar.

    Conferido na primeira tela do dia e depois a cada 30 minutos, não a cada requisição: a
    conferência percorre o conteúdo de todas as CCTs no banco."""
    hoje = date.today().isoformat()
    with _AGENDADOS_TRAVA:           # duas telas ao mesmo tempo não conferem duas vezes
        dia, quando = _AGENDADOS_CONFERIDOS.get(banco.url, ('', 0.0))
        if dia == hoje and time.monotonic() - quando < AGENDADOS_INTERVALO:
            return
        _AGENDADOS_CONFERIDOS[banco.url] = (hoje, time.monotonic())
    with banco.conectar() as c:
        for v in c.todos("SELECT id, dados FROM convencoes WHERE ordem <> '' AND ordem <= ? AND dados LIKE ?",
                         (hoje, '%"mover_ao_iniciar": true%')):
            dados = d.ler_conteudo(v['dados'])
            passo = dados.get('atualizacao') or {}
            if not passo.get('mover_ao_iniciar'):
                continue
            contratos = _contratos_da_cct(c, passo['anterior_id']) if passo.get('anterior_id') else []
            _passar_contratos(c, contratos, passo.get('anterior_id'), v['id'])
            passo['mover_ao_iniciar'] = False
            passo['contratos'] = [*passo.get('contratos', []), *(k['nome'] for k in contratos)]
            c.executar('UPDATE convencoes SET dados = ? WHERE id = ?', (json.dumps(dados, ensure_ascii=False), v['id']))
            for k in contratos:
                c.executar('INSERT INTO historico (quando, usuario, acao, alvo) VALUES (?, ?, ?, ?)',
                           (agora(), 'sistema', 'Passou contrato para a CCT nova no início da vigência',
                            k['nome'][:300]))


def _base_da_atualizacao(s, linha, antiga):
    return {'substitui': linha['id'], 'sindicato_id': s['id'], 'identificacao': antiga.get('identificacao', ''),
            'sindicato': {k: s[k] for k in ('codigo_dominio', 'apelido', 'cnpj')}}


@protegido
async def atualizar_cct(request):
    """Lê o PDF da nova CCT para atualizar uma já cadastrada."""
    with request.state.banco.conectar() as c:
        linha, antiga = _pode_atualizar(c, request.path_params['cid'])
        s = _sindicato(c, linha['sindicato_id'])

    def tela(status=200, erro='', apelido=''):
        return pagina(request, 'cct_atualizar.html', status, s=s, cct=linha, antiga=antiga, erro=erro,
                      apelido=apelido, menu='sindicatos')

    if request.method == 'GET':
        return tela()
    form = await formulario(request)
    apelido = antiga.get('identificacao') or d.limpar(form.get('identificacao'), 80)
    try:
        if not apelido:
            raise ValueError('Dê um apelido à CCT.')
        lido = await _ler_envio(request, form, s['cnpj'])
        if lido['registro_mte'] and lido['registro_mte'] == linha['registro_mte']:
            raise ValueError('Este PDF é da própria CCT atual (mesmo registro no MTE). Envie o da nova.')
    except ValueError as e:
        return tela(400, str(e), apelido)
    rascunho = {**d.da_leitura(lido), **_base_da_atualizacao(s, linha, antiga), 'identificacao': apelido}
    rascunho = await _ler_com_ia(request, rascunho)
    return ir(f'/revisao/{_guardar_rascunho(request, rascunho)}')


@protegido
async def atualizar_cct_manual(request):
    """Atualização sem PDF: parte dos dados da CCT anterior para a pessoa alterar."""
    banco = request.state.banco
    with banco.conectar() as c:
        linha, antiga = _pode_atualizar(c, request.path_params['cid'])
        s = _sindicato(c, linha['sindicato_id'])
    base = {'nome_completo': antiga['nome_completo'], 'data_base': antiga['data_base'],
            'categoria': antiga.get('categoria', ''), 'registro_mte': '', 'vigencia_inicio': '',
            'vigencia_fim': '', 'clausulas': [], 'partes': [], 'avisos': [],
            **{k: antiga.get(k, []) for k in ('municipios', 'funcoes')},
            **{k: d.sem_aguardando(antiga.get(k, [])) for k in d.SECOES_VALIDAVEIS},
            **_base_da_atualizacao(s, linha, antiga)}
    acao = f"/convencoes/{linha['id']}/atualizar/manual"
    if request.method == 'GET':
        return _tela_revisao(request, base, acao, manual=True)
    form = await formulario(request)
    dados = d.do_formulario(form, base)
    dados['identificacao'] = antiga.get('identificacao') or dados['identificacao']
    escolha = str(form.get('mover_contratos', ''))
    dados['mover_contratos'] = escolha if escolha in ('sim', 'ao_iniciar') else ''
    erros = d.erros_da_convencao(dados)
    if not erros:
        try:
            with banco.conectar() as c:
                cid = _salvar_atualizacao(c, request, s['id'], dados)
            request.session['ok'] = 'CCT atualizada. A anterior continua guardada.'
            return ir(f'/convencoes/{cid}')
        except ValueError as e:
            erros = [str(e)]
    return _tela_revisao(request, dados, acao, erros=erros, status=400, manual=True)


@protegido
async def validar_exclusao(request):
    """Confirma a exclusão (ou mantém) de benefícios e contribuições que não vieram na CCT nova."""
    banco, cid = request.state.banco, request.path_params['cid']
    form = await formulario(request)
    acao = form.get('acao')
    volta = f'/convencoes/{cid}'
    with banco.conectar() as c:
        linha, dados = _convencao(c, cid)
        _somente_consulta(c, request, linha)
        if conflito(form, versao_de(linha)):
            raise HTTPException(409, aviso_de_conflito('nesta CCT'))
        marcados = {}
        for v in form.getlist('item'):
            nome, _, i = str(v).partition(':')
            if nome in d.SECOES_VALIDAVEIS and i.isdigit() and int(i) < len(dados.get(nome, [])) \
                    and dados[nome][int(i)].get('aguardando_exclusao'):
                marcados.setdefault(nome, set()).add(int(i))
        total = sum(len(x) for x in marcados.values())
        if not total or acao not in ('excluir', 'manter'):
            request.session['ok'] = 'Nada foi alterado: marque os itens e escolha excluir ou manter.'
            return ir(volta)
        if acao == 'excluir' and form.get('confirmar') != '1':
            nomes = ', '.join(dados[n][i].get('beneficio') or dados[n][i].get('tipo') or '?'
                              for n, idx in marcados.items() for i in sorted(idx))
            ocultos = [('item', f'{n}:{i}') for n, idx in marcados.items() for i in sorted(idx)]
            return pagina(request, 'excluir.html', alvo=f'{total} item(ns) da CCT',
                          efeito=f'{nomes}. Eles deixam de valer nesta CCT e nos relatórios.',
                          volta=volta, ocultos=ocultos + [('acao', 'excluir'), ('confirmar', '1')],
                          menu='sindicatos')
        for nome, idx in marcados.items():
            if acao == 'excluir':
                dados[nome] = [x for i, x in enumerate(dados[nome]) if i not in idx]
            else:
                for i in idx:
                    dados[nome][i].pop('aguardando_exclusao', None)
        _gravar_convencao(c, linha['sindicato_id'], dados, cid)
        registrar(c, request, 'Excluiu itens da CCT após validação' if acao == 'excluir'
                  else 'Manteve itens da CCT após validação', f'{nome_da_cct(c, linha["sindicato_id"], dados)}: {total} item(ns)')
    request.session['ok'] = f'{total} item(ns) {"excluído(s)" if acao == "excluir" else "mantido(s)"}.'
    return ir(volta)


@protegido
async def comparar_cct(request):
    """A CCT atual ao lado da imediatamente anterior: a que ela atualizou ou, sem registro, a de mesmo apelido."""
    with request.state.banco.conectar() as c:
        linha, dados = _convencao(c, request.path_params['cid'])
        s = _sindicato(c, linha['sindicato_id'])
        if _sucessora(c, linha):
            raise HTTPException(400, 'A comparação é feita só entre a CCT atual e a imediatamente anterior. '
                                     'Abra a CCT atual e use “Com a anterior”.')
        anterior = _anterior(c, linha, dados)
        if not anterior:
            raise HTTPException(404, 'Não há CCT anterior para comparar.')
        antes_linha, antes = _convencao(c, anterior)
    ativos = {**dados, **{k: d.sem_aguardando(dados.get(k, [])) for k in d.SECOES_VALIDAVEIS}}
    return pagina(request, 'comparar.html', s=s, cct=linha, dados=dados, antes=antes, antes_linha=antes_linha,
                  dif=cmp.comparar(antes, ativos), menu='sindicatos')


def _sucessora(c, linha, irmas=None):
    """A CCT que tomou o lugar desta, ou None quando esta é a atual. Versões anteriores ficam só para consulta."""
    irmas = irmas if irmas is not None else _convencoes(c, linha['sindicato_id'])
    nova = next((v for v in irmas if d.anterior_de(v) == linha['id']), None)
    esta = next((v for v in irmas if v['id'] == linha['id']), None)
    if nova or not esta or not esta['substituida']:
        return nova
    inicio, apelido = d.data_iso(esta['vigencia_inicio']), d.chave(esta['identificacao'])
    depois = [v for v in irmas if v['id'] != esta['id'] and d.chave(v['identificacao']) == apelido
              and d.data_iso(v['vigencia_inicio']) > inicio]
    return min(depois, key=lambda v: (d.data_iso(v['vigencia_inicio']), v['id'])) if depois else None


def _somente_consulta(c, request, linha):
    """Versão anterior: só o administrador ainda altera, para corrigir algum erro."""
    if not request.state.usuario['admin'] and _sucessora(c, linha):
        raise HTTPException(400, 'Esta é uma versão anterior da CCT e fica somente para consulta. '
                                 'Abra a CCT atual para alterar. Só o administrador corrige versões anteriores.')


def _versoes_anteriores(c, linha, dados):
    """As versões anteriores desta CCT, da mais recente à mais antiga, seguindo a cadeia de atualizações."""
    versoes, vistas = [], {linha['id']}
    while True:
        cid = _anterior(c, linha, dados)
        if not cid or cid in vistas:
            return versoes
        vistas.add(cid)
        linha, dados = _convencao(c, cid)
        versoes.append({'id': cid, 'identificacao': dados.get('identificacao', ''),
                        'registro_mte': linha['registro_mte'], 'vigencia_inicio': linha['vigencia_inicio'],
                        'vigencia_fim': linha['vigencia_fim'], 'clausulas': len(dados.get('clausulas', [])),
                        'beneficios': len(d.sem_aguardando(dados.get('beneficios', []))),
                        'contribuicoes': len(d.sem_aguardando(dados.get('contribuicoes', [])))})


def _anterior(c, linha, dados):
    irmas = _convencoes(c, linha['sindicato_id'])
    registrada = (dados.get('atualizacao') or {}).get('anterior_id')
    if any(v['id'] == registrada for v in irmas):
        return registrada
    inicio, apelido = d.data_iso(linha['vigencia_inicio']), d.chave(dados.get('identificacao', ''))
    antes = [v for v in irmas if v['id'] != linha['id'] and d.chave(v['identificacao']) == apelido
             and d.data_iso(v['vigencia_inicio']) < inicio]
    return max(antes, key=lambda v: (d.data_iso(v['vigencia_inicio']), v['id']))['id'] if antes else None


def _anotar_aditivo(c, request, cid, dados):
    """Grava no próprio aditivo o que ele mudou; devolve o resumo para o histórico do sistema."""
    _, antes = _convencao(c, cid)
    aditivo = dados['aditivos'][-1]
    diferencas = cmp.comparar(antes, dados)
    # As cláusulas vêm da escolha feita ao aplicar, e não de uma nova comparação de textos.
    ja_existiam = {x['numero'] for x in antes.get('clausulas', [])}
    mexidas = [x for x in dados['clausulas'] if x['numero'] in aditivo['clausulas']]
    diferencas['clausulas'] = {'novos': [x for x in mexidas if x['numero'] not in ja_existiam],
                               'alterados': [x for x in mexidas if x['numero'] in ja_existiam], 'removidos': []}
    dados['aditivos'] = [*dados['aditivos'][:-1],
                         {**aditivo, 'quando': agora(), 'usuario': request.state.usuario['usuario'],
                          'resumo': cmp.para_historico(diferencas)}]
    return cmp.contagem(diferencas)


def _historico_da_cct(c, cid, dados):
    """Atualizações e termos aditivos desta CCT e das anteriores, dos mais recentes aos mais antigos."""
    passos, vistas = [], {cid}
    while True:
        vigencia = f"{dados['vigencia_inicio']} a {dados['vigencia_fim']}"
        for a in reversed(dados.get('aditivos', [])):
            passos.append({**a, 'tipo': 'aditivo', 'cct_id': cid, 'vigencia': vigencia})
        passo = dados.get('atualizacao')
        if not passo:
            return passos
        linha = c.um('SELECT * FROM convencoes WHERE id = ?', (passo.get('anterior_id') or 0,))
        passos.append({**passo, 'tipo': 'atualizacao', 'cct_id': cid, 'vigencia': vigencia, 'anterior': linha})
        if not linha or linha['id'] in vistas:
            return passos
        cid, dados = linha['id'], d.ler_conteudo(linha['dados'])
        vistas.add(cid)


@protegido
async def cct_manual(request):
    """Nova CCT digitada, sem PDF. Fica sem o texto das cláusulas."""
    banco = request.state.banco
    with banco.conectar() as c:
        s = _sindicato(c, request.path_params['sid'])
        outras = _convencoes(c, s['id'])
    base = {'identificacao': '', 'nome_completo': outras[0]['conteudo']['nome_completo'] if outras else '',
            'registro_mte': '', 'vigencia_inicio': '', 'vigencia_fim': '', 'data_base': '', 'categoria': '',
            'municipios': [], 'funcoes': [], 'beneficios': [], 'contribuicoes': [], 'clausulas': [],
            'partes': [], 'avisos': [], 'sindicato': {k: s[k] for k in ('codigo_dominio', 'apelido', 'cnpj')}}
    acao = f"/sindicatos/{s['id']}/manual"
    if request.method == 'GET':
        return _tela_revisao(request, base, acao, manual=True)
    form = await formulario(request)
    dados = d.do_formulario(form, base)
    erros = d.erros_da_convencao(dados)
    if not erros:
        try:
            with banco.conectar() as c:
                _sindicato(c, s['id'])
                cid = _gravar_convencao(c, s['id'], dados)
                registrar(c, request, 'Cadastrou CCT sem PDF', nome_da_cct(c, s['id'], dados))
            request.session['ok'] = 'CCT cadastrada.'
            return ir(f'/convencoes/{cid}')
        except ValueError as e:
            erros = [str(e)]
    return _tela_revisao(request, dados, acao, erros=erros, status=400, manual=True)


def _gravar_convencao(c, sid, dados, cid=None):
    registro = dados['registro_mte']
    if registro and c.um('SELECT id FROM convencoes WHERE sindicato_id = ? AND registro_mte = ? AND id <> ?',
                         (sid, registro, cid or 0)):
        raise ValueError(f'A CCT de registro {registro} já está cadastrada para este sindicato.')
    anterior = (dados.get('atualizacao') or {}).get('anterior_id')
    for outra in _convencoes(c, sid):
        # A atualizada e a que a atualizou podem ter períodos que se cruzam.
        if outra['id'] == anterior or (cid and d.anterior_de(outra) == cid):
            continue
        if (outra['id'] != cid and d.chave(outra['identificacao']) == d.chave(dados.get('identificacao', ''))
                and d.periodos_cruzam(outra, dados)):
            nome = f"“{outra['identificacao']}”" if outra['identificacao'] else 'sem apelido'
            raise ValueError(f"Este sindicato já tem uma CCT {nome} de {outra['vigencia_inicio']} a "
                             f"{outra['vigencia_fim']}. Use em Apelido da CCT um nome diferente para esta.")
    dados['municipios'] = mun.oficializar(c, dados['municipios'], aproximar=False)[0]   # grafia do IBGE
    guardar = {k: v for k, v in dados.items()
               if k not in ('sindicato', 'sindicato_id', 'convencao_id', 'substitui', 'mover_contratos', 'validacao',
                            'segunda_leitura')}
    valores = (dados['nome_completo'], registro, dados['vigencia_inicio'], dados['vigencia_fim'],
               dados['data_base'], d.data_iso(dados['vigencia_inicio']),
               json.dumps(guardar, ensure_ascii=False), d.busca_da_convencao(dados))
    if cid:
        c.executar('UPDATE convencoes SET nome_completo = ?, registro_mte = ?, vigencia_inicio = ?, '
                   'vigencia_fim = ?, data_base = ?, ordem = ?, dados = ?, busca = ? WHERE id = ?',
                   (*valores, cid))
    else:
        cid = c.inserir('INSERT INTO convencoes (sindicato_id, nome_completo, registro_mte, vigencia_inicio, '
                  'vigencia_fim, data_base, ordem, dados, busca, criado_em) '
                  'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)', (sid, *valores, agora()))
    mun.vincular(c, cid, dados['municipios'])
    return cid


def _busca_sindicato(s):
    return '|'.join(d.chave(x) for x in (s['apelido'], s['codigo_dominio'], s['cnpj']))


async def _ler_com_ia(request, dados):
    """Completa a leitura por regras com a do Gemini, quando a chave existe. Falha da IA não
    impede a revisão: fica a leitura por regras e o aviso do motivo."""
    if not ia.ativa() or not dados.get('clausulas'):
        return dados
    with request.state.banco.conectar() as c:
        padrao = config.carregar(c)['beneficios']
    try:
        lido = await run_in_threadpool(ia.ler, dados['clausulas'], padrao)
        resumo = ia.juntar(dados, lido)
    except ia.ErroIA as e:
        dados['segunda_leitura'] = {'erro': str(e)}
        return dados
    dados = d.padronizar_conteudo(dados)
    dados['segunda_leitura'] = resumo
    with request.state.banco.conectar() as c:
        registrar(c, request, 'Leu a CCT com IA',
                  f"{dados.get('sindicato', {}).get('apelido', '')}: {resumo['enviadas']} cláusula(s) enviadas")
    return dados


async def _segunda_leitura(request, token, form, rascunho, dados):
    """Guarda o que já foi revisado, pede de novo a leitura da IA e volta para a revisão."""
    if rascunho.get('substitui'):        # mantém as escolhas da atualização feitas até aqui
        escolha = str(form.get('mover_contratos', ''))
        dados['mover_contratos'] = escolha if escolha in ('sim', 'ao_iniciar') else ''
        dados['validacao'] = {str(k)[8:]: str(v) for k, v in form.multi_items()
                              if str(k).startswith('validar_') and v in ('excluir', 'manter')}
    dados = await _ler_com_ia(request, dados)
    with request.state.banco.conectar() as c:
        c.executar('UPDATE rascunhos SET dados = ? WHERE token = ? AND usuario_id = ?',
                   (json.dumps(dados, ensure_ascii=False), token, request.state.usuario['id']))
    return ir(f'/revisao/{token}#sec-ia')


@protegido
async def revisao(request):
    banco, token = request.state.banco, request.path_params['token']
    with banco.conectar() as c:
        linha = c.um('SELECT dados FROM rascunhos WHERE token = ? AND usuario_id = ?',
                     (token, request.state.usuario['id']))
    rascunho = json.loads(linha['dados']) if linha else {}
    if not rascunho or rascunho.get('tipo') in ('aditivo', 'postos', 'busca_mediador', 'transferencia'):
        raise HTTPException(404, 'Esta revisão já foi salva, descartada ou expirou.')
    if request.method == 'GET':
        return _tela_revisao(request, rascunho, f'/revisao/{token}')
    form = await formulario(request)
    if form.get('acao') == 'descartar':
        with banco.conectar() as c:
            c.executar('DELETE FROM rascunhos WHERE token = ?', (token,))
        request.session['ok'] = 'Leitura descartada. Nada foi gravado.'
        return ir('/')
    dados = d.do_formulario(form, rascunho)
    if form.get('acao') == 'ia':
        return await _segunda_leitura(request, token, form, rascunho, dados)
    dados.pop('segunda_leitura', None)
    if rascunho.get('substitui'):
        dados['identificacao'] = rascunho['identificacao'] or dados['identificacao']
        escolha = str(form.get('mover_contratos', ''))
        dados['mover_contratos'] = escolha if escolha in ('sim', 'ao_iniciar') else ''
        dados['validacao'] = {str(k)[8:]: str(v) for k, v in form.multi_items()
                              if str(k).startswith('validar_') and v in ('excluir', 'manter')}
    erros = d.erros_da_convencao(dados)
    if not erros:
        try:
            with banco.conectar() as c:
                sid = rascunho['sindicato_id']
                cid = rascunho.get('convencao_id')
                if not c.um('SELECT id FROM sindicatos WHERE id = ?', (sid,)) or \
                        (cid and not c.um('SELECT id FROM convencoes WHERE id = ?', (cid,))):
                    raise ValueError('O cadastro foi excluído enquanto você revisava. Descarte esta leitura.')
                if rascunho.get('substitui'):
                    if not c.um('SELECT id FROM convencoes WHERE id = ?', (rascunho['substitui'],)):
                        raise ValueError('A CCT anterior foi excluída enquanto você revisava. Descarte esta leitura.')
                    cid = _salvar_atualizacao(c, request, sid, dados)
                else:
                    acao, detalhe = 'Cadastrou CCT', ''
                    if cid:
                        acao = 'Aplicou termo aditivo'
                        detalhe = ': ' + _anotar_aditivo(c, request, cid, dados)
                    cid = _gravar_convencao(c, sid, dados, cid)
                    registrar(c, request, acao, nome_da_cct(c, sid, dados) + detalhe)
                c.executar('DELETE FROM rascunhos WHERE token = ?', (token,))
            request.session['ok'] = 'CCT salva. O PDF não foi armazenado.'
            return ir(f'/convencoes/{cid}')
        except ValueError as e:
            erros = [str(e)]
    return _tela_revisao(request, dados, f'/revisao/{token}', erros=erros, status=400)


@protegido
async def editar(request):
    banco, cid = request.state.banco, request.path_params['cid']
    with banco.conectar() as c:
        linha, dados = _convencao(c, cid)
        s = _sindicato(c, linha['sindicato_id'])
        _somente_consulta(c, request, linha)
    dados['sindicato'] = {k: s[k] for k in ('codigo_dominio', 'apelido', 'cnpj')}
    dados.setdefault('identificacao', '')
    acao = f'/convencoes/{cid}/editar'
    versao = versao_de(linha)
    if request.method == 'GET':
        return _tela_revisao(request, dados, acao, editando=True, sugestao=d.sugerir_vale(dados), versao=versao)
    form = await formulario(request)
    novos = d.do_formulario(form, dados)
    erros = d.erros_da_convencao(novos)
    if conflito(form, versao):
        erros, versao = [aviso_de_conflito('nesta CCT')], str(form.get('versao'))
    if not erros:
        try:
            with banco.conectar() as c:
                alterado = mudancas(dados, novos)
                _gravar_convencao(c, s['id'], novos, cid)
                registrar(c, request, 'Editou CCT', f"{nome_da_cct(c, s['id'], novos)}: {alterado}")
            request.session['ok'] = 'Alterações salvas.'
            return ir(f'/convencoes/{cid}')
        except ValueError as e:
            erros = [str(e)]
    return _tela_revisao(request, novos, acao, editando=True, erros=erros, status=400, versao=versao)


@protegido
async def painel_sindicato(request):
    sid = request.path_params['sid']
    antiga = request.query_params.get('cct', '')
    with request.state.banco.conectar() as c:
        s = _sindicato(c, sid)
        ccts = _convencoes(c, sid)
        contratos = c.todos('SELECT c.id, c.nome, c.ativo FROM contratos c JOIN contrato_sindicato x '
                            'ON x.contrato_id = c.id WHERE x.sindicato_id = ? ORDER BY c.nome', (sid,))
    if antiga.isdigit() and int(antiga) in [v['id'] for v in ccts]:
        return ir(f'/convencoes/{antiga}')
    com_nova = {d.anterior_de(v) for v in ccts} - {None}      # já atualizadas: só consulta
    return pagina(request, 'sindicato.html', s=s, ccts=ccts, contratos=contratos, com_nova=com_nova,
                  menu='sindicatos')


@protegido
async def painel_convencao(request):
    with request.state.banco.conectar() as c:
        linha, dados = _convencao(c, request.path_params['cid'])
        s = _sindicato(c, linha['sindicato_id'])
    presentes = ' '.join(d.chave(b['beneficio']) for b in dados['beneficios'])
    ausentes = []
    with request.state.banco.conectar() as c:
        cfg = config.carregar(c)
    for nome in cfg['beneficios']:
        coberto = d.chave(nome) in presentes
        if nome in ('Plano de saúde', 'Plano odontológico'):
            coberto = coberto or d.chave('Plano de saúde e odontológico') in presentes
        if not coberto:
            ausentes.append(nome)
    with request.state.banco.conectar() as c:
        irmas = _convencoes(c, s['id'])
        usam = c.todos('SELECT k.id, k.nome, k.ativo FROM contratos k JOIN contrato_convencao x ON x.contrato_id = k.id '
                       'WHERE x.convencao_id = ? ORDER BY k.nome', (linha['id'],))
        historico = _historico_da_cct(c, linha['id'], dados)
        anterior = _anterior(c, linha, dados)
        versoes = _versoes_anteriores(c, linha, dados)
        nova = atual = _sucessora(c, linha, irmas)
        vistas = {linha['id']}
        while atual and atual['id'] not in vistas:       # a versão em uso, no fim da cadeia
            vistas.add(atual['id'])
            atual = _sucessora(c, atual, irmas) or atual
    substituida = next(v['substituida'] for v in irmas if v['id'] == linha['id'])
    return pagina(request, 'convencao.html', s=s, cct=linha, dados=dados, ausentes=ausentes, menu='sindicatos',
                  irmas=irmas, usam=usam, historico_cct=historico, versao=versao_de(linha), anterior=anterior, nova=nova, atual=atual, versoes=versoes,
                  aguardando=d.aguardando_exclusao(dados),
                  substituida=substituida,
                  situacao=d.situacao(linha['vigencia_inicio'], linha['vigencia_fim'], date.today(),
                                      cfg['alerta_dias']))


@protegido
async def clausulas(request):
    q = d.limpar(request.query_params.get('q'), 100)
    numero = request.query_params.get('n', '')
    with request.state.banco.conectar() as c:
        linha, dados = _convencao(c, request.path_params['cid'])
        s = _sindicato(c, linha['sindicato_id'])
        nova = _sucessora(c, linha)
    achadas = dados['clausulas']
    if numero.isdigit():
        achadas = [x for x in achadas if x['numero'] == int(numero)]
    elif q:
        alvo = ' '.join(sem_acento(q).split())
        achadas = [x for x in achadas
                   if alvo in ' '.join(sem_acento(x['titulo'] + ' ' + x['texto']).split())]
    return pagina(request, 'clausulas.html', s=s, cct=linha, identificacao=dados.get('identificacao', ''), clausulas=achadas, q=q,
                  uma=numero.isdigit(), total=len(dados['clausulas']), nova=nova)


# ---------------------------------------------------------------- contratos
@protegido
async def contratos(request):
    q = d.limpar(request.query_params.get('q'), 100)
    alvo = d.chave(q)
    ver = request.query_params.get('ver', 'ativos')
    ver = ver if ver in ('ativos', 'inativos', 'todos') else 'ativos'
    with request.state.banco.conectar() as c:
        lista = vinc.montar(c, _convencoes(c), config.carregar(c)['alerta_dias'])
        quantos = {}
        for p in pst.carregar(c):
            quantos[p['contrato_id']] = quantos.get(p['contrato_id'], 0) + 1
    for k in lista:
        k['postos'] = quantos.get(k['id'], 0)
    if ver != 'todos':
        lista = [i for i in lista if bool(i['ativo']) == (ver == 'ativos')]
    if alvo:
        def termos(k):
            yield k['chave']
            yield d.chave(k['numero'])
            yield d.chave(k['cliente'])
            for x in k['vinculos']:
                yield from x['sindicato']['busca'].split('|')
                for v in x['ccts']:
                    yield d.chave(v['identificacao'])
                    yield d.chave(v['registro_mte'])
        lista = [k for k in lista if any(alvo in t for t in termos(k))]
    return pagina(request, 'contratos.html', contratos=lista, q=q, ver=ver, menu='contratos')


def _gravar_vinculos(c, contrato_id, convencoes, escolhidas, manter=()):
    """Grava as CCTs escolhidas; o vínculo com o sindicato acompanha a escolha."""
    sindicatos = {v['sindicato_id'] for v in convencoes if v['id'] in escolhidas} | set(manter)
    c.executar('DELETE FROM contrato_convencao WHERE contrato_id = ?', (contrato_id,))
    c.executar('DELETE FROM contrato_sindicato WHERE contrato_id = ?', (contrato_id,))
    for sid in sorted(sindicatos):
        c.executar('INSERT INTO contrato_sindicato (contrato_id, sindicato_id) VALUES (?, ?)', (contrato_id, sid))
    for cct in sorted(escolhidas):
        c.executar('INSERT INTO contrato_convencao (contrato_id, convencao_id) VALUES (?, ?)', (contrato_id, cct))
    # Indicação manual só vale enquanto a CCT estiver no contrato.
    c.executar('DELETE FROM contrato_municipio_cct WHERE contrato_id = ? AND convencao_id NOT IN '
               '(SELECT convencao_id FROM contrato_convencao WHERE contrato_id = ?)', (contrato_id, contrato_id))


def _criar_ou_atualizar_contrato(c, cid, nome, extras):
    if cid:
        c.executar('UPDATE contratos SET nome = ?, chave = ? WHERE id = ?', (nome, d.chave(nome), cid))
    else:
        cid = c.inserir('INSERT INTO contratos (nome, chave) VALUES (?, ?)', (nome, d.chave(nome)))
    c.executar('UPDATE contratos SET numero = ?, cliente = ?, inicio = ?, fim = ? WHERE id = ?',
               (*(extras[k] for k in ('numero', 'cliente', 'inicio', 'fim')), cid))
    return cid


@protegido
async def contrato(request):
    banco = request.state.banco
    cid = request.path_params.get('cid')
    with banco.conectar() as c:
        atual = c.um('SELECT * FROM contratos WHERE id = ?', (cid,)) if cid else None
        if cid and not atual:
            raise HTTPException(404, 'Contrato não encontrado.')
        sindicatos = {s['id']: s for s in c.todos('SELECT * FROM sindicatos')}
        convencoes = _convencoes(c)
        marcadas = {x['convencao_id'] for x in c.todos(
            'SELECT convencao_id FROM contrato_convencao WHERE contrato_id = ?', (cid or 0,))}
        unidos = {x['sindicato_id'] for x in c.todos(
            'SELECT sindicato_id FROM contrato_sindicato WHERE contrato_id = ?', (cid or 0,))}
    versao = versao_de(atual, sorted(marcadas), sorted(unidos)) if atual else ''
    com_cct = {v['sindicato_id'] for v in convencoes}
    # Vínculo antigo com sindicato que ainda não tem CCT não pode se perder ao salvar.
    manter = unidos - com_cct
    sem_cct = sorted(sindicatos[sid]['apelido'] for sid in unidos & com_cct
                     if not any(v['id'] in marcadas and v['sindicato_id'] == sid for v in convencoes))
    nome, erro, status = atual['nome'] if atual else '', '', 200
    extras = {k: atual[k] if atual else '' for k in ('numero', 'cliente', 'inicio', 'fim')}
    if request.method == 'POST':
        form = await formulario(request)
        nome = d.maiusculas(form.get('nome'), 200)
        # Campo ausente no envio mantém o que já está gravado.
        extras = {k: d.maiusculas(form.get(k, v), 120) for k, v in extras.items()}
        datas = [d.data_iso(extras['inicio']), d.data_iso(extras['fim'])]
        marcadas = {int(v) for v in form.getlist('cct') if str(v).isdigit()} & {v['id'] for v in convencoes}
        if atual and conflito(form, versao):
            erro, versao = aviso_de_conflito('neste contrato'), str(form.get('versao'))
        elif not d.chave(nome):
            erro = 'Dê um nome ao contrato.'
        elif not (marcadas or manter or (not cid and getattr(form.get('planilha'), 'filename', ''))):
            erro = 'Marque pelo menos uma CCT.'
        elif any(extras[k] and not iso for k, iso in zip(('inicio', 'fim'), datas)):
            erro = 'Use datas no formato dd/mm/aaaa.'
        elif all(datas) and datas[1] < datas[0]:
            erro = 'O fim do contrato é anterior ao início.'
        else:
            with banco.conectar() as c:
                if c.um('SELECT id FROM contratos WHERE chave = ? AND id <> ?', (d.chave(nome), cid or 0)):
                    erro = 'Já existe um contrato com este nome.'
        arquivo = form.get('planilha')
        com_planilha = not cid and bool(getattr(arquivo, 'filename', ''))
        if not erro and com_planilha:
            # Nada é gravado agora: o contrato nasce na confirmação, junto com os postos.
            try:
                lido = await _ler_planilha_enviada(request, arquivo)
            except ValueError as e:
                erro = str(e)
            else:
                token = _guardar_rascunho(request, {
                    'tipo': 'postos', 'novo': {'nome': nome, 'extras': extras, 'ccts': sorted(marcadas)}, **lido})
                return ir(f'/postos/{token}')
        elif not erro and not cid:
            # Contrato novo: antes de salvar, a pessoa vê os benefícios e adicionais das CCTs escolhidas.
            token = _guardar_rascunho(request, {'tipo': 'contrato_itens', 'nome': nome, 'extras': extras,
                                                'ccts': sorted(marcadas)})
            return ir(f'/contratos/novo/itens/{token}')
        elif not erro:
            with banco.conectar() as c:
                novo_id = _criar_ou_atualizar_contrato(c, cid, nome, extras)
                _gravar_vinculos(c, novo_id, convencoes, marcadas, manter)
                registrar(c, request, 'Editou contrato' if cid else 'Cadastrou contrato', nome)
            request.session['ok'] = 'Contrato salvo.'
            return ir('/contratos')
        if com_planilha:
            erro += ' Escolha a planilha novamente.'
        status = 400
    opcoes = sorted(((sindicatos[v['sindicato_id']], v) for v in convencoes
                     if not v['substituida'] or v['id'] in marcadas),
                    key=lambda p: (d.chave(p[0]['apelido']), d.chave(p[1]['identificacao'])))
    return pagina(request, 'contrato.html', status, atual=atual, nome=nome, extras=extras, opcoes=opcoes,
                  marcadas=marcadas, sem_cct=sem_cct, erro=erro, menu='contratos', versao=versao)


@protegido
async def atualizar_ccts(request):
    """Troca CCTs substituídas pelas sucessoras, a pedido do usuário."""
    await formulario(request)
    kid = request.path_params['cid']
    with request.state.banco.conectar() as c:
        convencoes = _convencoes(c)
        por_id = {v['id']: v for v in convencoes}
        atuais = [x['convencao_id'] for x in c.todos(
            'SELECT convencao_id FROM contrato_convencao WHERE contrato_id = ?', (kid,))]
        manter = [x['sindicato_id'] for x in c.todos(
            'SELECT sindicato_id FROM contrato_sindicato WHERE contrato_id = ?', (kid,))]
        if atuais:
            troca = {i: (vinc.sucessora(por_id[i], convencoes) or por_id[i])['id'] for i in atuais}
            novas = set(troca.values())
            for antiga, nova in troca.items():          # a indicação manual passa para a CCT nova
                c.executar('UPDATE contrato_municipio_cct SET convencao_id = ? '
                           'WHERE contrato_id = ? AND convencao_id = ?', (nova, kid, antiga))
            _gravar_vinculos(c, kid, convencoes, novas, manter)
            k = c.um('SELECT nome FROM contratos WHERE id = ?', (kid,))
            registrar(c, request, 'Passou contrato para a CCT nova', k['nome'])
    request.session['ok'] = 'Contrato atualizado para a CCT nova.'
    return ir('/contratos')


# ---------------------------------------------------------------- relatórios
@protegido
async def relatorios(request):
    p = request.query_params
    tipo = p.get('tipo') if p.get('tipo') in rel.TIPOS else 'beneficios'
    ver = p.get('ver') if p.get('ver') in ('ativos', 'inativos', 'todos') else 'ativos'
    vinculo = p.get('vinculo', '') if tipo in rel.COM_VINCULO else ''

    def numero(nome):
        valor = p.get(nome, '')
        return int(valor) if valor.isdigit() and len(valor) < 10 else 0

    sindicato, contrato_id, mes = numero('sindicato'), numero('contrato'), numero('mes')
    with request.state.banco.conectar() as c:
        cfg = config.carregar(c)
        sindicatos = c.todos('SELECT * FROM sindicatos ORDER BY apelido')
        convencoes = _convencoes(c)
        todos = vinc.montar(c, convencoes, cfg['alerta_dias'])
        postos_todos, cobre, indicados = pst.carregar(c), pst.cobertura(c), pst.manuais(c)
    vinculo = vinculo if vinc.filtro_valido(todos, vinculo) else ''
    vinculado = vinc.contrato_do_filtro(todos, vinculo)
    filtrados = [k for k in todos if ver == 'todos' or bool(k['ativo']) == (ver == 'ativos')]
    if vinculo:         # só as CCTs escolhidas em contratos; as substituídas ficam para comparação
        ligadas = vinc.ccts_com_contrato(todos, convencoes, vinculo)
        convencoes = [v for v in convencoes if v['substituida'] or v['id'] in ligadas]
    _, usa_contrato, usa_mes = rel.TIPOS[tipo]
    contrato_id = contrato_id if usa_contrato else 0
    mes = mes if usa_mes and mes <= len(d.MESES_FILTRO) else 0
    if tipo == 'folha' and not mes:
        mes = date.today().month
    usa_quem = tipo.startswith('contribuicoes')
    quem = p.get('quem') if usa_quem and p.get('quem') in ('empregado', 'empresa') else ''
    itens = p.get('itens') if p.get('itens') in dict(rel.ITENS) else 'cotados'
    colunas, linhas = rel.gerar(tipo, sindicatos, convencoes, filtrados, sindicato, contrato_id, mes,
                                postos_todos, cobre, indicados, quem, itens, vinculado)
    if p.get('formato') == 'csv':
        return Response(rel.planilha(colunas, linhas), media_type='text/csv; charset=utf-8', headers={
            'content-disposition': f'attachment; filename="{tipo}_{date.today().isoformat()}.csv"'})
    consulta = urlencode({'tipo': tipo, 'sindicato': sindicato or '', 'contrato': contrato_id or '',
                          'ver': ver, 'mes': mes or '', 'quem': quem, 'vinculo': vinculo, 'itens': itens})
    escolhido = next((k['nome'] for k in todos if k['id'] == contrato_id), '')
    cabecalho, corpo = rel.para_tela(colunas, linhas, bool(escolhido))
    return pagina(request, 'relatorios.html', cabecalho=cabecalho, corpo=corpo, escolhido=escolhido,
                  usa_contrato=usa_contrato, usa_ver=usa_contrato or tipo in ('vencimentos', 'pendencias'),
                  usa_mes=usa_mes, usa_quem=usa_quem, quem=quem, tipo=tipo, grupos=rel.GRUPOS, empresa=cfg['empresa'],
                  tem_logo=bool(cfg['logo_marca']), tipos=rel.TIPOS, colunas=colunas, linhas=linhas,
                  sindicatos=sindicatos, lista_contratos=todos, sindicato=sindicato, contrato=contrato_id,
                  ver=ver, mes=mes, meses=d.MESES_FILTRO, vinculo=vinculo, vinculos=vinc.VINCULOS,
                  usa_vinculo=tipo in rel.COM_VINCULO, itens=itens,
                  usa_itens=tipo in rel.COM_ITENS or (bool(vinculado) and tipo in ('beneficios', 'adicionais')),
                  contratos_filtro=todos, lista_itens=rel.ITENS,
                  consulta=consulta, nota=rel.NOTAS.get(tipo),
                  hoje=date.today().strftime('%d/%m/%Y'), menu='relatorios')


# ---------------------------------------------------------------- municípios
@protegido
async def municipios(request):
    banco = request.state.banco
    erro, status = '', 200
    if request.method == 'POST':
        form = await formulario(request)
        partes = d.separar_municipio(f"{d.limpar(form.get('nome'), 100)}/{form.get('uf', '')}")
        if partes and d.chave(partes[0]):
            with banco.conectar() as c:
                mid = mun.obter(c, *partes)
                registrar(c, request, 'Incluiu município', f'{partes[0]}/{partes[1]}')
            request.session['ok'] = f'{partes[0]}/{partes[1]} está no cadastro.'
            return ir(f'/municipios/{mid}')
        erro, status = 'Informe o nome do município e a UF.', 400
    q = d.limpar(request.query_params.get('q'), 100)
    uf = request.query_params.get('uf', '')
    uf = uf if uf in d.UFS else ''
    alvo = d.chave(q)
    com_uf = d.separar_municipio(q)       # 'LONDRINA/PR' (como vem da sugestão): nome e UF
    if com_uf:
        alvo, uf = d.chave(com_uf[0]), uf or com_uf[1]
    sql = ('SELECT m.id, m.nome, m.uf, m.codigo_ibge, m.chave, COUNT(x.convencao_id) AS ccts '
           'FROM municipios m LEFT JOIN convencao_municipio x ON x.municipio_id = m.id '
           'WHERE (? = \'\' OR m.uf = ?) AND (? = \'\' OR m.chave LIKE ?) '
           'GROUP BY m.id, m.nome, m.uf, m.codigo_ibge, m.chave ')
    if not (alvo or uf):
        sql += 'HAVING COUNT(x.convencao_id) > 0 '
    with banco.conectar() as c:
        lista = c.todos(sql + 'ORDER BY m.uf, m.nome LIMIT 301', (uf, uf, alvo, f'%{alvo}%/%'))
        total = c.um('SELECT COUNT(*) AS n FROM municipios')['n']
        oficiais = c.um("SELECT COUNT(*) AS n FROM municipios WHERE codigo_ibge <> ''")['n']
        convencoes = {v['id']: v for v in _convencoes(c)}
        apelidos = {s['id']: s['apelido'] for s in c.todos('SELECT id, apelido FROM sindicatos')}
        cobre = pst.cobertura(c)
    for m in lista[:300]:
        # As CCTs substituídas só aparecem quando não há outra para o município.
        todas = [v for cid, v in convencoes.items() if m['id'] in cobre.get(cid, ())]
        vinculadas = [v for v in todas if not v['substituida']] or todas
        m['vinculadas'] = sorted(vinculadas, key=lambda v: (d.chave(apelidos[v['sindicato_id']]),
                                                            d.chave(v['identificacao'])))
    return pagina(request, 'municipios.html', status, lista=lista[:300], cortada=len(lista) > 300,
                  q=q, uf=uf, ufs=d.UFS, total=total, oficiais=oficiais, erro=erro, apelidos=apelidos,
                  menu='municipios')


@protegido
async def importar_municipios(request):
    form = await formulario(request)
    try:
        arquivo = form.get('arquivo')
        if getattr(arquivo, 'filename', ''):
            conteudo = await arquivo.read(mun.LIMITE)
        else:
            try:
                conteudo = await run_in_threadpool(mun.baixar_ibge)
            except OSError as e:
                raise ValueError('Não consegui acessar o IBGE agora. Tente mais tarde ou envie o arquivo.') from e
        lista = mun.interpretar(conteudo)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    with request.state.banco.conectar() as c:
        novos, atualizados = mun.importar(c, lista)
        registrar(c, request, 'Importou a base do IBGE', f'{novos} novos e {atualizados} atualizados')
    request.session['ok'] = f'Base do IBGE importada: {novos} novos e {atualizados} atualizados.'
    return ir('/municipios')


@protegido
async def municipio(request):
    banco, mid = request.state.banco, request.path_params['mid']
    with banco.conectar() as c:
        m = c.um('SELECT * FROM municipios WHERE id = ?', (mid,))
        if not m:
            raise HTTPException(404, 'Município não encontrado.')
        convencoes = c.todos(
            'SELECT s.id AS sid, s.apelido, s.codigo_dominio, v.id AS cid, v.nome_completo, '
            'v.vigencia_inicio, v.vigencia_fim, v.registro_mte, v.dados FROM convencao_municipio x '
            'JOIN convencoes v ON v.id = x.convencao_id JOIN sindicatos s ON s.id = v.sindicato_id '
            'WHERE x.municipio_id = ? ORDER BY s.apelido, v.ordem DESC', (mid,))
    with banco.conectar() as c:
        nomes = {v['id']: v for v in _convencoes(c)}
    for v in convencoes:
        v['cct'] = nomes[v['cid']]
    with banco.conectar() as c:
        com_postos = c.todos('SELECT DISTINCT k.id, k.nome FROM contratos k JOIN contrato_posto p '
                             'ON p.contrato_id = k.id WHERE p.municipio_id = ? ORDER BY k.nome', (mid,))
    removivel = not convencoes and not com_postos and not m['codigo_ibge']
    if request.method == 'POST':
        await formulario(request)
        if not removivel:
            raise HTTPException(400, 'Este município está em uso ou pertence à base do IBGE.')
        with banco.conectar() as c:
            c.executar('DELETE FROM contrato_municipio_cct WHERE municipio_id = ?', (mid,))
            c.executar('DELETE FROM municipios WHERE id = ?', (mid,))
            registrar(c, request, 'Removeu município', f"{m['nome']}/{m['uf']}")
        request.session['ok'] = 'Município removido.'
        return ir('/municipios')
    return pagina(request, 'municipio.html', m=m, convencoes=convencoes, removivel=removivel,
                  com_postos=com_postos,
                  menu='municipios')


# ---------------------------------------------------------------- consultas
def _unir_beneficios_iguais(linhas):
    """Benefícios iguais (mesmo nome, valor e detalhes) de CCTs diferentes ficam numa linha só, com as CCTs e as
    cláusulas de cada uma."""
    grupos = {}
    for x in linhas:
        igual = {k: v for k, v in x['r'].items() if k not in ('clausula', 'aguardando_exclusao')}
        igual['beneficio'] = d.chave(igual.get('beneficio'))
        grupos.setdefault(json.dumps(igual, sort_keys=True, ensure_ascii=False), []).append(x)
    saida = []
    for lista in grupos.values():
        ccts = list({x['v']['id']: x['v'] for x in lista}.values())
        saida.append({**lista[0], 'ccts': ccts, 'clausulas': [(x['v'], x['r'].get('clausula', '')) for x in lista]})
    return sorted(saida, key=lambda x: (x['s']['apelido'], d.chave(x['r']['beneficio'])))


@protegido
async def consultas(request):
    p = request.query_params
    tipo = 'contribuicoes' if p.get('tipo') == 'contribuicoes' else 'beneficios'
    filtros = {k: d.limpar(p.get(k), 100) for k in ('item', 'sindicato', 'municipio', 'quem', 'mes')}
    uf = p.get('uf', '')
    uf = uf if uf in d.UFS else ''
    vinculo = p.get('vinculo', '')
    vinculado, contratos_filtro = None, []
    with request.state.banco.conectar() as c:
        sindicatos = {s['id']: s for s in c.todos('SELECT * FROM sindicatos')}
        convencoes = _convencoes(c)
        atuais = [v for v in convencoes if not v['substituida']]
        cfg = config.carregar(c)
        padrao = cfg['beneficios']
        contratos_filtro = vinc.montar(c, convencoes, cfg['alerta_dias'])
        vinculo = vinculo if vinc.filtro_valido(contratos_filtro, vinculo) else ''
        vinculado = vinc.contrato_do_filtro(contratos_filtro, vinculo)
        if vinculo:
            ligadas = vinc.ccts_com_contrato(contratos_filtro, convencoes, vinculo)
            atuais = [v for v in atuais if v['id'] in ligadas]
    linhas, opcoes = [], set(padrao) if tipo == 'beneficios' else set()
    for v in atuais:
        for r in v['conteudo'][tipo]:
            opcoes.add(r['beneficio'] if tipo == 'beneficios' else r['tipo'])
    item, nome, cidade = (d.chave(filtros[k]) for k in ('item', 'sindicato', 'municipio'))
    for v in atuais:
        s, dados = sindicatos[v['sindicato_id']], v['conteudo']
        alvo = [d.chave(x) for x in (s['apelido'], s['codigo_dominio'], s['cnpj'], v['nome_completo'], v['identificacao'], v['registro_mte'])]
        if nome and not any(nome in x for x in alvo):
            continue
        # UF e município olham a base territorial; juntos, o município precisa ser daquela UF.
        base = [x for x in dados['municipios'] if not uf or x.upper().endswith('/' + uf)]
        if (uf and not base) or (cidade and not any(cidade in d.chave(x) for x in base)):
            continue
        for r in dados[tipo]:
            texto = r['beneficio'] if tipo == 'beneficios' else r['tipo']
            if vinculado and tipo == 'beneficios' and not itc.usado(vinculado, s['id'], 'beneficio', r):
                continue            # o contrato escolhido não cota este benefício
            if item and item not in d.chave(texto) and not (
                    item == d.chave('Plano odontológico') and 'ODONTOLOGIC' in d.chave(texto)):
                continue
            if tipo == 'contribuicoes' and filtros['quem'] and r['devido_por'] != filtros['quem']:
                continue
            if tipo == 'contribuicoes' and filtros['mes']:
                meses = d.meses_da_contribuicao(r)
                if filtros['mes'] == 'sem':
                    if meses:
                        continue
                elif not any(str(m) == filtros['mes'] for m in meses):
                    continue
            linhas.append({'s': s, 'v': v, 'r': r})
    linhas.sort(key=lambda x: (x['s']['apelido'], x['r'].get('beneficio') or x['r'].get('tipo')))
    if tipo == 'beneficios':
        linhas = _unir_beneficios_iguais(linhas)
    return pagina(request, 'consultas.html', uf=uf, ufs=d.UFS, tipo=tipo, linhas=linhas, opcoes=sorted(opcoes, key=d.chave),
                  menu='consultas', meses=d.MESES_FILTRO, vinculo=vinculo, vinculos=vinc.VINCULOS,
                  contratos_filtro=contratos_filtro, **filtros)


# ---------------------------------------------------------------- preenchimento automático
@protegido
async def sugestoes(request):
    campo = request.query_params.get('campo', '')
    q = d.chave(d.limpar(request.query_params.get('q'), 80))
    cid = request.query_params.get('cid', '')
    if not q:
        return JSONResponse([])
    valores = []
    with request.state.banco.conectar() as c:
        def coluna(sql, parametros=()):
            valores.extend(x['v'] for x in c.todos(sql, parametros))

        if campo in ('busca', 'sindicato', 'contrato'):
            coluna('SELECT apelido AS v FROM sindicatos')
        todas = _convencoes(c) if campo in ('busca', 'sindicato') else []
        if campo in ('busca', 'sindicato'):
            coluna('SELECT nome_completo AS v FROM convencoes')
            valores.extend(v['identificacao'] for v in todas if v['identificacao'])
        if campo == 'contrato':
            coluna('SELECT nome AS v FROM contratos')
        # Município sempre com a UF (LONDRINA/PR), para não confundir cidades de mesmo nome.
        if campo == 'municipio':
            coluna("SELECT nome || '/' || uf AS v FROM municipios")
        if campo in ('busca', 'cidade'):
            coluna("SELECT DISTINCT m.nome || '/' || m.uf AS v FROM municipios m "
                   'JOIN convencao_municipio x ON x.municipio_id = m.id')
        if campo == 'busca':
            for v in todas:
                valores.extend(f['funcao'] for f in v['conteudo'].get('funcoes', []))
        if campo == 'clausula' and cid.isdigit():
            _, dados = _convencao(c, int(cid))
            valores.extend(x['titulo'] for x in dados['clausulas'])
    achados = {}
    for v in valores:
        k = d.chave(v)
        if q in k:
            achados.setdefault(k, v)
    ordem = sorted(achados, key=lambda k: (not k.startswith(q), k))
    return JSONResponse([achados[k] for k in ordem[:8]])


# ---------------------------------------------------------------- exclusão e inativação
def _excluir_convencao(c, cid):
    c.executar('DELETE FROM contrato_municipio_cct WHERE convencao_id = ?', (cid,))
    c.executar('DELETE FROM contrato_convencao WHERE convencao_id = ?', (cid,))
    c.executar('DELETE FROM convencao_municipio WHERE convencao_id = ?', (cid,))
    c.executar('DELETE FROM convencoes WHERE id = ?', (cid,))
    # Quem atualizou a CCT excluída guarda o histórico, mas deixa de apontar para ela.
    for v in c.todos('SELECT id, dados FROM convencoes'):
        dados = d.ler_conteudo(v['dados'])
        if (dados.get('atualizacao') or {}).get('anterior_id') == cid:
            dados['atualizacao']['anterior_id'] = None
            c.executar('UPDATE convencoes SET dados = ? WHERE id = ?',
                       (json.dumps(dados, ensure_ascii=False), v['id']))


@protegido
async def excluir(request):
    banco, tipo, ident = request.state.banco, request.path_params['tipo'], request.path_params['ident']
    with banco.conectar() as c:
        if tipo == 'sindicatos':
            s = _sindicato(c, ident)
            n = c.um('SELECT COUNT(*) AS n FROM convencoes WHERE sindicato_id = ?', (ident,))['n']
            alvo = f"o sindicato {s['apelido']}"
            efeito = f'Serão apagadas {n} convenção(ões), com cláusulas e salários. Os contratos permanecem, sem o vínculo.'
            volta, depois = f'/sindicatos/{ident}', '/'
        elif tipo == 'convencoes':
            linha, _ = _convencao(c, ident)
            nome = d.ler_conteudo(linha['dados']).get('identificacao', '')
            alvo = f"a CCT {nome + ' ' if nome else ''}de {linha['vigencia_inicio']} a {linha['vigencia_fim']}"
            usam = c.um('SELECT COUNT(*) AS n FROM contrato_convencao WHERE convencao_id = ?', (ident,))['n']
            efeito = 'Serão apagados os dados e as cláusulas desta convenção. O sindicato permanece.'
            if usam:
                efeito += f' {usam} contrato(s) que usam esta CCT ficarão sem CCT escolhida.'
            volta = f'/convencoes/{ident}'
            depois = f"/sindicatos/{linha['sindicato_id']}"
        elif tipo == 'contratos':
            k = c.um('SELECT * FROM contratos WHERE id = ?', (ident,))
            if not k:
                raise HTTPException(404, 'Contrato não encontrado.')
            alvo = f"o contrato {k['nome']}"
            efeito = ('Os sindicatos permanecem; os postos importados deste contrato são apagados. '
                      'Se quiser apenas tirá-lo da lista, use Inativar.')
            volta, depois = f'/contratos/{ident}', '/contratos'
        else:
            raise HTTPException(404, 'Página não encontrada.')
    if request.method == 'GET':
        return pagina(request, 'excluir.html', alvo=alvo, efeito=efeito, volta=volta, menu=tipo)
    await formulario(request)
    with banco.conectar() as c:
        if tipo == 'sindicatos':
            for v in c.todos('SELECT id FROM convencoes WHERE sindicato_id = ?', (ident,)):
                _excluir_convencao(c, v['id'])
            c.executar('DELETE FROM contrato_sindicato WHERE sindicato_id = ?', (ident,))
            c.executar('DELETE FROM contrato_item_fora WHERE sindicato_id = ?', (ident,))
            c.executar('DELETE FROM sindicatos WHERE id = ?', (ident,))
        elif tipo == 'convencoes':
            _excluir_convencao(c, ident)
        else:
            c.executar('DELETE FROM folha_conferida WHERE contrato_id = ?', (ident,))
            c.executar('DELETE FROM contrato_item_fora WHERE contrato_id = ?', (ident,))
            c.executar('DELETE FROM contrato_municipio_cct WHERE contrato_id = ?', (ident,))
            c.executar('DELETE FROM contrato_posto WHERE contrato_id = ?', (ident,))
            c.executar('DELETE FROM contrato_convencao WHERE contrato_id = ?', (ident,))
            c.executar('DELETE FROM contrato_sindicato WHERE contrato_id = ?', (ident,))
            c.executar('DELETE FROM contratos WHERE id = ?', (ident,))
        registrar(c, request, 'Excluiu', alvo)
    request.session['ok'] = 'Cadastro excluído.'
    return ir(depois)


@protegido
async def situacao_contrato(request):
    form = await formulario(request)
    ativo = 1 if form.get('ativo') == '1' else 0
    with request.state.banco.conectar() as c:
        c.executar('UPDATE contratos SET ativo = ? WHERE id = ?', (ativo, request.path_params['cid']))
        k = c.um('SELECT nome FROM contratos WHERE id = ?', (request.path_params['cid'],))
        if k:
            registrar(c, request, 'Reativou contrato' if ativo else 'Inativou contrato', k['nome'])
    request.session['ok'] = 'Contrato reativado.' if ativo else 'Contrato inativado.'
    return ir('/contratos')


# ---------------------------------------------------------------- termo aditivo
async def _ler_envio(request, form, cnpj):
    """Lê o PDF enviado, sem gravá-lo."""
    arquivo = form.get('pdf')
    if not getattr(arquivo, 'filename', ''):
        raise ValueError('Escolha o PDF.')
    conteudo = await arquivo.read(LIMITE_PDF + 1)
    await arquivo.close()
    if len(conteudo) > LIMITE_PDF:
        raise ValueError('O PDF passa de 15 MB.')
    if not conteudo.startswith(b'%PDF'):
        raise ValueError('O arquivo enviado não é um PDF.')
    try:
        # Uma leitura por vez (as demais esperam na fila); ao terminar, a memória volta ao sistema,
        # para que leituras seguidas não somem até passar dos 512 MB do servidor gratuito.
        async with request.app.state.fila:
            try:
                return await run_in_threadpool(ler_cct, conteudo, cnpj)
            finally:
                del conteudo
                await run_in_threadpool(ba.devolver_memoria)
    except ValueError:
        raise
    except Exception as e:
        raise ValueError('Não consegui ler este PDF. Confira se é o documento emitido pelo Mediador.') from e


def _guardar_rascunho(request, rascunho):
    token = secrets.token_urlsafe(24)
    ontem = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat(timespec='seconds')
    with request.state.banco.conectar() as c:
        c.executar('DELETE FROM rascunhos WHERE criado_em < ?', (ontem,))
        c.executar('INSERT INTO rascunhos (token, usuario_id, dados, criado_em) VALUES (?, ?, ?, ?)',
                   (token, request.state.usuario['id'], json.dumps(rascunho, ensure_ascii=False), agora()))
    return token


@protegido
async def novo_aditivo(request):
    cid = request.path_params['cid']
    with request.state.banco.conectar() as c:
        linha, dados = _convencao(c, cid)
        s = _sindicato(c, linha['sindicato_id'])
        _somente_consulta(c, request, linha)
    if not dados['clausulas']:
        raise HTTPException(400, 'Esta CCT foi cadastrada sem PDF, então não há cláusulas para o aditivo alterar. '
                                 'Use “Editar dados” para atualizar os valores.')
    if request.method == 'GET':
        return pagina(request, 'aditivo_novo.html', s=s, cct=linha, cct_nome=dados.get('identificacao'), menu='sindicatos')
    form = await formulario(request)
    try:
        lido = await _ler_envio(request, form, s['cnpj'])
        if lido['partes'] and not any(so_digitos(p['cnpj']) == so_digitos(s['cnpj']) for p in lido['partes']):
            raise ValueError('Este documento não tem o CNPJ deste sindicato entre as partes.')
        registro = lido['registro_mte']
        if registro and (registro == dados['registro_mte']
                         or any(a['registro'] == registro for a in dados.get('aditivos', []))):
            raise ValueError(f'O documento de registro {registro} já foi importado.')
    except ValueError as e:
        return pagina(request, 'aditivo_novo.html', 400, s=s, cct=linha, cct_nome=dados.get('identificacao'), erro=str(e), menu='sindicatos')
    token = _guardar_rascunho(request, {'tipo': 'aditivo', 'convencao_id': cid, 'lido': d.da_leitura(lido)})
    return ir(f'/aditivos/{token}')


@protegido
async def conferir_aditivo(request):
    banco, token = request.state.banco, request.path_params['token']
    with banco.conectar() as c:
        linha = c.um('SELECT dados FROM rascunhos WHERE token = ? AND usuario_id = ?',
                     (token, request.state.usuario['id']))
        rascunho = json.loads(linha['dados']) if linha else {}
        if rascunho.get('tipo') != 'aditivo':
            raise HTTPException(404, 'Este aditivo já foi aplicado, descartado ou expirou.')
        cct, dados = _convencao(c, rascunho['convencao_id'])
        s = _sindicato(c, cct['sindicato_id'])
    lido = rascunho['lido']
    destinos, erro, status = adt.sugerir_destinos(dados['clausulas'], lido['clausulas']), '', 200
    fora = adt.fora_da_vigencia(dados, lido)
    if request.method == 'POST':
        form = await formulario(request)
        if form.get('acao') == 'descartar':
            with banco.conectar() as c:
                c.executar('DELETE FROM rascunhos WHERE token = ?', (token,))
            request.session['ok'] = 'Aditivo descartado. Nada foi alterado.'
            return ir(f"/convencoes/{cct['id']}")
        destinos = [str(v) for v in form.getlist('destino')]
        try:
            if len(destinos) != len(lido['clausulas']):
                raise ValueError('Formulário incompleto. Atualize a página.')
            if fora and form.get('confirmo') != 'sim':
                raise ValueError('Marque a confirmação de que este aditivo pertence a esta CCT, ou descarte.')
            novos, _ = adt.aplicar(dados, lido, destinos, lido['registro_mte'])
            novos['sindicato'] = {k: s[k] for k in ('codigo_dominio', 'apelido', 'cnpj')}
            novos['sindicato_id'], novos['convencao_id'] = s['id'], cct['id']
            outro = _guardar_rascunho(request, novos)
            with banco.conectar() as c:
                c.executar('DELETE FROM rascunhos WHERE token = ?', (token,))
            return ir(f'/revisao/{outro}')
        except ValueError as e:
            erro, status = str(e), 400
    return pagina(request, 'aditivo.html', status, s=s, cct=cct, lido=lido, atuais=dados['clausulas'],
                  destinos=destinos, erro=erro, fora=fora, cct_dados=dados, menu='sindicatos')


# ---------------------------------------------------------------- base aberta do Mediador
BUSCA_MEDIADOR = 'busca-mediador'          # um resultado por empresa, guardado em rascunhos
BUSCA_PARADA = timedelta(minutes=30)       # 'rodando' há mais tempo que isso: o processo caiu
MESES_DE_BUSCA = (1, 2, 3, 6, 12)
PROCESSO = uuid.uuid4().hex                # muda a cada reinício do sistema


def _ler_busca(c):
    linha = c.um('SELECT dados, criado_em FROM rascunhos WHERE token = ?', (BUSCA_MEDIADOR,))
    busca = json.loads(linha['dados']) if linha else None
    # A busca roda dentro do sistema: se ele reiniciou (falta de memória, atualização), ela morreu junto.
    if busca and busca.get('estado') == 'rodando' and (
            busca.get('processo') != PROCESSO or
            datetime.fromisoformat(busca['atualizado']) < datetime.now(timezone.utc) - BUSCA_PARADA):
        busca.update(estado='erro', erro='A busca foi interrompida (o sistema reiniciou). Busque de novo.')
    return busca


def _gravar_busca(banco, busca, usuario_id=None):
    busca['atualizado'] = agora()
    with banco.conectar() as c:
        if usuario_id is not None:
            c.executar('DELETE FROM rascunhos WHERE token = ?', (BUSCA_MEDIADOR,))
            c.executar('INSERT INTO rascunhos (token, usuario_id, dados, criado_em) VALUES (?, ?, ?, ?)',
                       (BUSCA_MEDIADOR, usuario_id, json.dumps(busca, ensure_ascii=False), agora()))
        else:
            c.executar('UPDATE rascunhos SET dados = ?, criado_em = ? WHERE token = ?',
                       (json.dumps(busca, ensure_ascii=False), agora(), BUSCA_MEDIADOR))


def _arquivo_ja_lido(banco, arquivo, cnpjs):
    """O que já foi lido deste arquivo, se ele não mudou e cobre todos os CNPJs de agora."""
    with banco.conectar() as c:
        guardado = c.um('SELECT * FROM base_aberta_arquivos WHERE nome = ?', (arquivo['nome'],))
    if not guardado or guardado['alterado'] != arquivo['alterado'] or \
            not set(cnpjs) <= set(json.loads(guardado['cnpjs'])):
        return None
    partes = {r: dict.fromkeys(lista, '') for r, lista in json.loads(guardado['partes']).items()}
    return ba.compactar(json.loads(guardado['achados'])), partes


def _guardar_arquivo_lido(banco, arquivo, cnpjs, achados, partes):
    valores = (arquivo['nome'], arquivo['alterado'], json.dumps(sorted(cnpjs)),
               json.dumps(achados, ensure_ascii=False), json.dumps({r: sorted(p) for r, p in partes.items()}), agora())
    with banco.conectar() as c:
        c.executar('DELETE FROM base_aberta_arquivos WHERE nome = ?', (arquivo['nome'],))
        c.executar('INSERT INTO base_aberta_arquivos (nome, alterado, cnpjs, achados, partes, lido_em) '
                   'VALUES (?, ?, ?, ?, ?, ?)', valores)


def _rodar_busca(banco, busca, cnpjs, registros):
    """Lê um mês por vez e guarda só o que é dos sindicatos cadastrados. Arquivo que o
    Ministério não atualizou desde a última busca não é baixado de novo."""
    try:
        cnpjs = sorted({d.so_digitos(x) for x in cnpjs if d.so_digitos(x)})
        abridor = ba._abridor()
        arquivos = ba.listar_arquivos(abridor, ba.meses_para_buscar(date.today(), busca['meses']))
        if not arquivos:
            raise ValueError('Nenhum arquivo da base aberta encontrado para esses meses.')
        achados, partes = {}, {}
        for n, arquivo in enumerate(arquivos, start=1):
            ja_lido = _arquivo_ja_lido(banco, arquivo, cnpjs)
            if ja_lido:
                do_arquivo, partes_do_arquivo = ja_lido
            else:
                busca['progresso'] = f'Lendo {arquivo["nome"]} ({n} de {len(arquivos)})...'
                _gravar_busca(banco, busca)
                partes_do_arquivo = {}
                with tempfile.TemporaryFile() as temporario:
                    ba.baixar(abridor, arquivo, temporario)
                    temporario.seek(0)
                    do_arquivo = ba.procurar(temporario, cnpjs, partes_do_arquivo)
                _guardar_arquivo_lido(banco, arquivo, cnpjs, do_arquivo, partes_do_arquivo)
                ba.devolver_memoria()
            for registro, i in do_arquivo.items():
                if set(i['partes']) & set(cnpjs):
                    if registro not in achados:            # o mais recente primeiro
                        achados[registro] = ba.resumir(i, arquivo['nome'])
            for registro, p in partes_do_arquivo.items():
                if registro in registros or registro in do_arquivo:
                    partes.setdefault(registro, set()).update(p)
            busca['arquivos'].append({'nome': arquivo['nome'], 'alterado': arquivo['alterado'][:10],
                                      'guardado': bool(ja_lido)})
        busca.update(estado='pronto', progresso='', achados=achados,
                     partes={r: sorted(p) for r, p in partes.items()})
    except Exception as e:      # o erro aparece na tela; nada foi gravado nas CCTs
        busca.update(estado='erro', erro=f'Não consegui ler a base aberta: {e}'[:400])
    _gravar_busca(banco, busca)


def _instrumento_completo(c, resumo):
    """O resultado da busca com o texto das cláusulas, lido do arquivo guardado."""
    if not resumo or 'arquivo' not in resumo:       # busca feita antes: já veio completa
        return resumo
    guardado = c.um('SELECT achados FROM base_aberta_arquivos WHERE nome = ?', (resumo['arquivo'],))
    instrumento = json.loads(guardado['achados']).get(resumo['registro']) if guardado else None
    return ba.compactar({resumo['registro']: instrumento})[resumo['registro']] if instrumento else None


def _registros_conhecidos(convencoes):
    conhecidos = set()
    for v in convencoes:
        conhecidos.add(v['registro_mte'])
        conhecidos |= {a.get('registro') for a in v['conteudo'].get('aditivos', [])}
    return conhecidos - {'', None}


def _resultado_da_busca(c, busca):
    """Cada achado com o que fazer, a partir do que está cadastrado agora."""
    sindicatos = {d.so_digitos(s['cnpj']): s for s in c.todos('SELECT * FROM sindicatos ORDER BY apelido')}
    convencoes = _convencoes(c)
    conhecidos = _registros_conhecidos(convencoes)
    ja_atualizadas = {d.anterior_de(v) for v in convencoes} - {None}
    atuais = [v for v in convencoes if not v['substituida'] and v['id'] not in ja_atualizadas]
    partes = ba.partes_por_registro(busca.get('partes', {}))
    hoje, principais, outras = date.today(), [], []
    for i in busca.get('achados', {}).values():
        for cnpj in i['partes']:
            s = sindicatos.get(cnpj)
            if not s:
                continue
            ccts = [v for v in atuais if v['sindicato_id'] == s['id']]
            sugestao = ba.classificar(i, s, ccts, conhecidos, hoje, partes)
            if not sugestao:
                continue
            outros = [nome for k, nome in i['partes'].items() if k != cnpj]
            item = {'registro': i['registro'], 'sindicato': s, 'tipo': sugestao['tipo'], 'acao': sugestao['acao'],
                    'cct_id': sugestao['cct_id'], 'inicio': i['inicio'], 'fim': i['fim'],
                    'data_registro': i['data_registro'], 'outros': outros, 'ccts': ccts}
            (principais if sugestao['ligada'] else outras).append(item)
    ordem = lambda x: (x['sindicato']['apelido'], d.data_iso(x['data_registro']))
    return sorted(principais, key=ordem), sorted(outras, key=ordem)


@protegido
async def mediador(request):
    banco = request.state.banco
    with banco.conectar() as c:
        busca = _ler_busca(c)
        principais, outras = _resultado_da_busca(c, busca) if busca and busca['estado'] == 'pronto' else ([], [])
        tem_sindicatos = bool(c.um('SELECT id FROM sindicatos'))
    return pagina(request, 'mediador.html', busca=busca, principais=principais, outras=outras,
                  meses_de_busca=MESES_DE_BUSCA, tem_sindicatos=tem_sindicatos, pagina_base=ba.PAGINA,
                  menu='sindicatos')


@protegido
async def mediador_buscar(request):
    form = await formulario(request)
    meses = int(form.get('meses')) if str(form.get('meses', '')).isdigit() else 2
    meses = meses if meses in MESES_DE_BUSCA else 2
    banco = request.state.banco
    with banco.conectar() as c:
        atual = _ler_busca(c)
        if atual and atual['estado'] == 'rodando':
            request.session['ok'] = 'Já há uma busca em andamento.'
            return ir('/mediador')
        cnpjs = [s['cnpj'] for s in c.todos('SELECT cnpj FROM sindicatos')]
        registros = {v['registro_mte'] for v in c.todos('SELECT registro_mte FROM convencoes')}
        registrar(c, request, 'Buscou CCTs na base aberta do Mediador', f'{meses} mês(es)')
    if not cnpjs:
        request.session['ok'] = 'Cadastre os sindicatos antes de buscar.'
        return ir('/mediador')
    busca = {'tipo': 'busca_mediador', 'estado': 'rodando', 'meses': meses, 'inicio': agora(),
             'usuario': request.state.usuario['usuario'], 'progresso': 'Procurando os arquivos...',
             'arquivos': [], 'achados': {}, 'partes': {}, 'erro': '', 'processo': PROCESSO}
    _gravar_busca(banco, busca, request.state.usuario['id'])
    INICIAR_BUSCA(banco, busca, cnpjs, registros)
    return ir('/mediador')


def _iniciar_em_segundo_plano(banco, busca, cnpjs, registros):
    threading.Thread(target=_rodar_busca, args=(banco, busca, cnpjs, registros), daemon=True).start()


INICIAR_BUSCA = _iniciar_em_segundo_plano      # os testes trocam por uma chamada direta


@protegido
async def mediador_revisar(request):
    """Leva um achado da base aberta para a revisão de sempre (nada é gravado antes dela)."""
    form = await formulario(request)
    registro, destino = d.limpar(form.get('registro'), 20), str(form.get('destino', ''))
    banco = request.state.banco
    with banco.conectar() as c:
        busca = _ler_busca(c)
        instrumento = _instrumento_completo(c, (busca or {}).get('achados', {}).get(registro))
        s = c.um('SELECT * FROM sindicatos WHERE id = ?', (form.get('sindicato'),)) \
            if str(form.get('sindicato', '')).isdigit() else None
        if not instrumento or not s or d.so_digitos(s['cnpj']) not in instrumento['partes']:
            raise HTTPException(404, 'Este resultado não está mais disponível. Busque de novo.')
        if registro in _registros_conhecidos(_convencoes(c)):
            raise HTTPException(400, f'O registro {registro} já está cadastrado.')
        lido = ba.para_leitura(instrumento, s['cnpj'])
        acao, _, cid = destino.partition(':')
        if acao in ('atualizar', 'aditivo'):
            linha, antiga = _pode_atualizar(c, cid) if acao == 'atualizar' else _convencao(c, cid)
            if linha['sindicato_id'] != s['id']:
                raise HTTPException(400, 'Escolha uma CCT deste sindicato.')
    if acao == 'aditivo':
        if not antiga['clausulas']:
            raise HTTPException(400, 'Esta CCT foi cadastrada sem cláusulas, então o aditivo não tem onde '
                                     'ser aplicado. Use “Editar dados” na CCT.')
        token = _guardar_rascunho(request, {'tipo': 'aditivo', 'convencao_id': linha['id'],
                                            'lido': d.da_leitura(lido)})
        return ir(f'/aditivos/{token}')
    if acao == 'atualizar':
        rascunho = {**d.da_leitura(lido), **_base_da_atualizacao(s, linha, antiga),
                    'identificacao': antiga.get('identificacao', '')}
    else:
        rascunho = {**d.da_leitura(lido), 'identificacao': '', 'sindicato_id': s['id'],
                    'sindicato': {k: s[k] for k in ('codigo_dominio', 'apelido', 'cnpj')}}
    rascunho = await _ler_com_ia(request, rascunho)
    return ir(f'/revisao/{_guardar_rascunho(request, rascunho)}')


# ---------------------------------------------------------------- usuários
@somente_admin
async def usuarios(request):
    banco = request.state.banco
    nome, permissao, erro = '', 'leitura', ''
    if request.method == 'POST':
        form = await formulario(request)
        nome = d.limpar(form.get('nome'), 60).lower()
        permissao = 'edicao' if form.get('permissao') == 'edicao' else 'leitura'
        senha = str(form.get('senha', ''))
        erro = usr.erro_de_nome(nome) or usr.erro_de_senha(senha, str(form.get('repetida', '')))
        if not erro:
            with banco.conectar() as c:
                if c.um('SELECT id FROM usuarios WHERE usuario = ?', (nome,)):
                    erro = 'Já existe um usuário com este nome.'
                else:
                    c.executar('INSERT INTO usuarios (usuario, senha, permissao) VALUES (?, ?, ?)',
                               (nome, gerar_hash(senha), permissao))
                    registrar(c, request, 'Incluiu usuário', f'{nome} ({usr.PERMISSOES[permissao]})')
            if not erro:
                request.session['ok'] = f'Usuário {nome} incluído.'
                return ir('/usuarios')
    with banco.conectar() as c:
        lista = c.todos('SELECT id, usuario, admin, permissao, ativo FROM usuarios ORDER BY admin DESC, usuario')
    return pagina(request, 'usuarios.html', 400 if erro else 200, lista=lista, nome=nome, permissao=permissao,
                  erro=erro, permissoes=usr.PERMISSOES, menu='usuarios')


def _usuario_comum(c, uid):
    """O administrador não pode ser alterado nem excluído por aqui."""
    alvo = c.um('SELECT id, usuario, permissao, ativo FROM usuarios WHERE id = ? AND admin = 0', (uid,))
    if not alvo:
        raise HTTPException(404, 'Usuário não encontrado.')
    return alvo


@somente_admin
async def usuario_editar(request):
    banco, uid = request.state.banco, request.path_params['uid']
    with banco.conectar() as c:
        alvo = _usuario_comum(c, uid)
    erro = ''
    if request.method == 'POST':
        form = await formulario(request)
        alvo['permissao'] = 'edicao' if form.get('permissao') == 'edicao' else 'leitura'
        alvo['ativo'] = 0 if form.get('ativo') == '0' else 1
        senha = str(form.get('senha', ''))
        if senha:
            erro = usr.erro_de_senha(senha, str(form.get('repetida', '')))
        if not erro:
            with banco.conectar() as c:
                c.executar('UPDATE usuarios SET permissao = ?, ativo = ? WHERE id = ?',
                           (alvo['permissao'], alvo['ativo'], uid))
                if senha:
                    c.executar('UPDATE usuarios SET senha = ? WHERE id = ?', (gerar_hash(senha), uid))
                registrar(c, request, 'Alterou usuário',
                          f"{alvo['usuario']}: {usr.PERMISSOES[alvo['permissao']]}, "
                          f"{'ativo' if alvo['ativo'] else 'inativo'}{', senha nova' if senha else ''}")
            request.session['ok'] = f"Usuário {alvo['usuario']} atualizado."
            return ir('/usuarios')
    return pagina(request, 'usuario.html', 400 if erro else 200, alvo=alvo, erro=erro,
                  permissoes=usr.PERMISSOES, menu='usuarios')


@somente_admin
async def usuario_excluir(request):
    banco, uid = request.state.banco, request.path_params['uid']
    with banco.conectar() as c:
        alvo = _usuario_comum(c, uid)
    if request.method == 'GET':
        return pagina(request, 'excluir.html', alvo=f"o usuário {alvo['usuario']}", volta='/usuarios',
                      efeito='Os cadastros permanecem. Para apenas bloquear o acesso, use Editar e marque Inativo.',
                      menu='usuarios')
    await formulario(request)
    with banco.conectar() as c:
        c.executar('DELETE FROM rascunhos WHERE usuario_id = ?', (uid,))
        c.executar('DELETE FROM usuarios WHERE id = ? AND admin = 0', (uid,))
        registrar(c, request, 'Excluiu usuário', alvo['usuario'])
    request.session['ok'] = 'Usuário excluído.'
    return ir('/usuarios')


@protegido
async def minha_senha(request):
    banco, uid = request.state.banco, request.state.usuario['id']
    erro = ''
    if request.method == 'POST':
        form = await formulario(request)
        tentativas = request.app.state.tentativas
        origem = ('senha', request.state.empresa['id'], uid)
        with banco.conectar() as c:
            u = c.um('SELECT * FROM usuarios WHERE id = ?', (uid,))
        senha = str(form.get('senha', ''))
        if tentativas.bloqueado(origem):
            erro = 'Muitas tentativas. Aguarde 15 minutos.'
        elif not conferir(str(form.get('atual', ''))[:200], u['senha']):
            tentativas.falhou(origem)
            erro = 'A senha atual não confere.'
        else:
            erro = usr.erro_de_senha(senha, str(form.get('repetida', '')))
        if not erro:
            u['senha'] = gerar_hash(senha)
            with banco.conectar() as c:
                c.executar('UPDATE usuarios SET senha = ? WHERE id = ?', (u['senha'], uid))
                registrar(c, request, 'Trocou a própria senha')
            request.session['marca'] = usr.marca_da_sessao(u)
            request.session['ok'] = 'Senha alterada.'
            return ir('/')
    return pagina(request, 'minha_senha.html', 400 if erro else 200, erro=erro, menu='senha')


# ---------------------------------------------------------------- aparência
@protegido
async def aparencia(request):
    u = request.state.usuario
    if request.method == 'POST':
        form = await formulario(request)
        tema = 'escuro' if form.get('tema') == 'escuro' else 'claro'
        cores = {}
        for campo, original in (('cor_principal', apa.PRINCIPAL), ('cor_destaque', apa.DESTAQUE)):
            cor = str(form.get(campo, '')).lower()
            # Vazio significa "cor original".
            cores[campo] = cor if form.get('acao') != 'padrao' and apa.cor_valida(cor) and cor != original else ''
        letra = 'grande' if form.get('letra') == 'grande' else 'normal'
        with request.state.banco.conectar() as c:
            c.executar('UPDATE usuarios SET tema = ?, cor_principal = ?, cor_destaque = ?, letra = ? WHERE id = ?',
                       (tema, cores['cor_principal'], cores['cor_destaque'], letra, u['id']))
        request.session['ok'] = 'Aparência salva.'
        return ir('/aparencia')
    return pagina(request, 'aparencia.html', temas=apa.TEMAS, principal=apa.PRINCIPAL, destaque=apa.DESTAQUE,
                  menu='aparencia')


@protegido
async def tema_css(request):
    u = request.state.usuario
    return Response(apa.css(u['cor_principal'], u['cor_destaque']), media_type='text/css')


# ---------------------------------------------------------------- postos do contrato
def _contrato(c, kid):
    k = c.um('SELECT * FROM contratos WHERE id = ?', (kid,))
    if not k:
        raise HTTPException(404, 'Contrato não encontrado.')
    return k


def _postos_do_contrato(c, kid):
    """Postos do contrato com a CCT que cobre cada um, resumo e sugestões."""
    lista = pst.carregar(c, kid)
    cobre = pst.cobertura(c)
    convencoes = _convencoes(c)
    apelidos = {s['id']: s['apelido'] for s in c.todos('SELECT id, apelido FROM sindicatos')}
    marcadas = {x['convencao_id'] for x in c.todos(
        'SELECT convencao_id FROM contrato_convencao WHERE contrato_id = ?', (kid,))}
    indicados = pst.manuais(c)
    sugeridas = {}
    for p in lista:
        cobrem = [v for v in convencoes if p['municipio_id'] in cobre.get(v['id'], ())
                  and (v['id'] in marcadas or not v['substituida'])]
        na_base = [v for v in cobrem if v['id'] in marcadas]
        escolhida = indicados.get((kid, p['municipio_id']))
        p['manual'] = [] if na_base else [v for v in convencoes if v['id'] == escolhida and v['id'] in marcadas]
        p['na_base'] = bool(na_base)
        p['do_contrato'] = na_base or p['manual']
        p['outras'] = [] if p['do_contrato'] else [v for v in cobrem if v['id'] not in marcadas]
        for v in p['outras']:
            item = sugeridas.setdefault(v['id'], {'v': v, 'municipios': set()})
            item['municipios'].add(p['municipio'])
    resumo = {
        'municipios': len({p['municipio_id'] for p in lista}),
        'sem': sorted({f"{p['municipio']}/{p['uf']}" for p in lista if not p['do_contrato']}, key=d.chave),
    }
    return lista, resumo, list(sugeridas.values()), apelidos


def _por_municipio(postos):
    """Um por município, na ordem da lista."""
    return list({p['municipio_id']: p for p in postos}.values())


@protegido
async def vincular_municipios(request):
    """Indica (ou desfaz) a CCT de municípios que não estão na base territorial dela."""
    banco, kid = request.state.banco, request.path_params['cid']
    form = await formulario(request)
    ids = {int(v) for v in form.getlist('municipio') if str(v).isdigit()}
    volta = f'/contratos/{kid}/postos'
    with banco.conectar() as c:
        k = _contrato(c, kid)
        lista, _, _, apelidos = _postos_do_contrato(c, kid)
        if form.get('acao') == 'desfazer':
            for p in _por_municipio(p for p in lista if p['municipio_id'] in ids and p['manual']):
                c.executar('DELETE FROM contrato_municipio_cct WHERE contrato_id = ? AND municipio_id = ?',
                           (kid, p['municipio_id']))
                registrar(c, request, 'Desfez vínculo manual de município',
                          f"{k['nome']}: {p['municipio']}/{p['uf']}")
            request.session['ok'] = 'Vínculo manual desfeito.'
            return ir(volta)
        convencoes = _convencoes(c)
        marcadas = {x['convencao_id'] for x in c.todos(
            'SELECT convencao_id FROM contrato_convencao WHERE contrato_id = ?', (kid,))}
        cct = next((v for v in convencoes if str(v['id']) == form.get('cct')
                    and (v['id'] in marcadas or not v['substituida'])), None)
        alvos = _por_municipio(p for p in lista if p['municipio_id'] in ids and not p['na_base'])
        if not cct or not alvos:
            request.session['ok'] = 'Nada foi alterado: marque os municípios e escolha a CCT.'
            return ir(volta)
        if cct['id'] not in marcadas:
            manter = [x['sindicato_id'] for x in c.todos(
                'SELECT sindicato_id FROM contrato_sindicato WHERE contrato_id = ?', (kid,))]
            _gravar_vinculos(c, kid, convencoes, marcadas | {cct['id']}, manter)
        for p in alvos:
            c.executar('DELETE FROM contrato_municipio_cct WHERE contrato_id = ? AND municipio_id = ?',
                       (kid, p['municipio_id']))
            c.executar('INSERT INTO contrato_municipio_cct (contrato_id, municipio_id, convencao_id) '
                       'VALUES (?, ?, ?)', (kid, p['municipio_id'], cct['id']))
        nome = f"{apelidos[cct['sindicato_id']]}, {cct['identificacao'] or 'sem apelido'}"
        registrar(c, request, 'Vinculou município à CCT manualmente',
                  f"{k['nome']}: {', '.join(p['municipio'] + '/' + p['uf'] for p in alvos)} em {nome}")
    request.session['ok'] = f'{len(alvos)} município(s) vinculado(s) a {cct["nome_curto"]}.'
    return ir(volta)


@protegido
async def modelo_postos(request):
    """Baixa a planilha modelo para importar postos."""
    conteudo = await run_in_threadpool(pst.modelo_planilha)
    return Response(conteudo, media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                    headers={'content-disposition': 'attachment; filename="modelo_planilha_postos.xlsx"'})


async def _ler_planilha_enviada(request, arquivo):
    conteudo = await arquivo.read(pst.LIMITE + 1)
    await arquivo.close()
    async with request.app.state.fila:
        return await run_in_threadpool(pst.ler_planilha, conteudo)


def _gravar_postos(c, kid, itens):
    c.executar('DELETE FROM contrato_posto WHERE contrato_id = ?', (kid,))
    for p in itens:
        mid = mun.obter(c, p['municipio'], p['uf'])
        c.executar('INSERT INTO contrato_posto (contrato_id, municipio_id, prefixo, dependencia, '
                   'tipo, servico, quadro) VALUES (?, ?, ?, ?, ?, ?, ?)',
                   # A coluna antiga continua no banco, agora sem quantidades.
                   (kid, mid, *(d.maiusculas(p[x]) for x in ('prefixo', 'dependencia', 'tipo', 'servico')), '{}'))


@protegido
async def postos(request):
    """Postos do contrato por município, com a CCT que cobre cada local."""
    banco, kid = request.state.banco, request.path_params['cid']
    with banco.conectar() as c:
        k = _contrato(c, kid)
    erro, status = '', 200
    if request.method == 'POST':
        form = await formulario(request)
        try:
            arquivo = form.get('planilha')
            if not getattr(arquivo, 'filename', ''):
                raise ValueError('Escolha a planilha.')
            lido = await _ler_planilha_enviada(request, arquivo)
            token = _guardar_rascunho(request, {'tipo': 'postos', 'contrato_id': kid, **lido})
            return ir(f'/postos/{token}')
        except ValueError as e:
            erro, status = str(e), 400
    with banco.conectar() as c:
        lista, resumo, sugeridas, apelidos = _postos_do_contrato(c, kid)
    sem_vinculo = _por_municipio(p for p in lista if not p['do_contrato'])
    indicados = _por_municipio(p for p in lista if p['manual'])
    with banco.conectar() as c:
        marcadas = {x['convencao_id'] for x in c.todos(
            'SELECT convencao_id FROM contrato_convencao WHERE contrato_id = ?', (kid,))}
        opcoes = sorted(({'v': v, 'no_contrato': v['id'] in marcadas} for v in _convencoes(c)
                         if v['id'] in marcadas or not v['substituida']),
                        key=lambda o: (not o['no_contrato'], d.chave(apelidos[o['v']['sindicato_id']]),
                                       d.chave(o['v']['identificacao'])))
    # Já vem marcada a CCT que for a única para algum município; havendo mais de uma, o usuário escolhe.
    unicas = {p['outras'][0]['id'] for p in lista if len(p['outras']) == 1}
    a_escolher = sorted({f"{p['municipio']}/{p['uf']}" for p in lista if len(p['outras']) > 1
                         and not unicas & {v['id'] for v in p['outras']}}, key=d.chave)
    so_fora = request.query_params.get('ver') == 'fora'
    visiveis = [p for p in lista if not so_fora or not p['do_contrato']]
    return pagina(request, 'postos.html', status, k=k, lista=lista, resumo=resumo, erro=erro,
                  visiveis=visiveis, so_fora=so_fora,
                  apelidos=apelidos, sugeridas=sugeridas, sem_vinculo=sem_vinculo, indicados=indicados,
                  opcoes=opcoes, unicas=unicas, a_escolher=a_escolher, menu='contratos')


@protegido
async def vincular_ccts(request):
    """Inclui no contrato CCTs cadastradas depois dele que cobrem municípios com posto."""
    banco, kid = request.state.banco, request.path_params['cid']
    form = await formulario(request)
    pedidas = {int(v) for v in form.getlist('cct') if str(v).isdigit()}
    volta = f'/contratos/{kid}/postos'
    with banco.conectar() as c:
        k = _contrato(c, kid)
        _, _, sugeridas, _ = _postos_do_contrato(c, kid)
        novas = {x['v']['id']: x['v'] for x in sugeridas if x['v']['id'] in pedidas}
        if not novas:
            request.session['ok'] = 'Nada foi alterado: marque pelo menos uma CCT.'
            return ir(volta)
        marcadas = {x['convencao_id'] for x in c.todos(
            'SELECT convencao_id FROM contrato_convencao WHERE contrato_id = ?', (kid,))}
        manter = [x['sindicato_id'] for x in c.todos(
            'SELECT sindicato_id FROM contrato_sindicato WHERE contrato_id = ?', (kid,))]
        _gravar_vinculos(c, kid, _convencoes(c), marcadas | set(novas), manter)
        nomes = ', '.join(v['nome_curto'] for v in novas.values())
        registrar(c, request, 'Vinculou CCT pelos municípios dos postos', f"{k['nome']}: {nomes}")
    request.session['ok'] = f'CCT vinculada ao contrato: {nomes}.'
    return ir(volta)


def _posto_do_formulario(form):
    return {'municipio': pst.nome_do_municipio(form.get('municipio')), 'uf': d.limpar(form.get('uf'), 2).upper(),
            'dependencia': d.maiusculas(form.get('dependencia'), 200), 'prefixo': d.maiusculas(form.get('prefixo'), 40),
            'tipo': d.maiusculas(form.get('tipo'), 100), 'servico': d.maiusculas(form.get('servico'), 200)}


@protegido
async def posto_novo(request):
    """Cadastra um posto de trabalho à mão, sem planilha."""
    banco, kid = request.state.banco, request.path_params['cid']
    with banco.conectar() as c:
        k = _contrato(c, kid)
    posto, erro, status = {x: '' for x in ('municipio', 'uf', 'dependencia', 'prefixo', 'tipo', 'servico')}, '', 200
    if request.method == 'POST':
        posto = _posto_do_formulario(await formulario(request))
        if not (d.chave(posto['municipio']) and pst.uf_valida(posto['uf'])):
            erro = 'Informe a cidade e a UF (sigla com 2 letras).'
        else:
            with banco.conectar() as c:
                if mun.sem_codigo(c, [f"{posto['municipio']}/{posto['uf']}"]):
                    erro = 'Esta cidade não consta na base do IBGE. Confira o nome e a UF.'
                else:
                    mid = mun.obter(c, posto['municipio'], posto['uf'])
                    if c.um('SELECT id FROM contrato_posto WHERE contrato_id = ? AND municipio_id = ? AND '
                            'prefixo = ? AND dependencia = ? AND tipo = ? AND servico = ?',
                            (kid, mid, posto['prefixo'], posto['dependencia'], posto['tipo'], posto['servico'])):
                        erro = 'Este posto já está cadastrado neste contrato.'
                    else:
                        c.executar('INSERT INTO contrato_posto (contrato_id, municipio_id, prefixo, dependencia, '
                                   'tipo, servico, quadro) VALUES (?, ?, ?, ?, ?, ?, ?)',
                                   (kid, mid, posto['prefixo'], posto['dependencia'], posto['tipo'],
                                    posto['servico'], '{}'))
                        registrar(c, request, 'Cadastrou posto do contrato',
                                  f"{k['nome']}: {posto['dependencia'] or 'sem dependência'}, "
                                  f"{posto['municipio']}/{posto['uf']}")
        if not erro:
            request.session['ok'] = 'Posto cadastrado.'
            return ir(f'/contratos/{kid}/postos')
        status = 400
    return pagina(request, 'posto_novo.html', status, k=k, posto=posto, erro=erro, menu='contratos')


@protegido
async def excluir_postos(request):
    """Exclui postos marcados do contrato, depois de uma confirmação."""
    banco, kid = request.state.banco, request.path_params['cid']
    form = await formulario(request)
    ids = {int(v) for v in form.getlist('posto') if str(v).isdigit()}
    volta = f'/contratos/{kid}/postos'
    with banco.conectar() as c:
        k = _contrato(c, kid)
        alvos = [p for p in pst.carregar(c, kid) if p['id'] in ids]
        if not alvos:
            request.session['ok'] = 'Nada foi alterado: marque os postos a excluir.'
            return ir(volta)
        if form.get('confirmar') != '1':
            lista = ', '.join(f"{p['dependencia'] or 'sem dependência'} ({p['municipio']}/{p['uf']})"
                              for p in alvos[:8]) + (f' e mais {len(alvos) - 8}' if len(alvos) > 8 else '')
            return pagina(request, 'excluir.html', alvo=f'{len(alvos)} posto(s) do contrato {k["nome"]}',
                          efeito=lista + '. Os municípios, as CCTs e o restante do contrato não mudam.',
                          volta=volta, ocultos=[('posto', p['id']) for p in alvos] + [('confirmar', '1')],
                          menu='contratos')
        for p in alvos:
            c.executar('DELETE FROM contrato_posto WHERE id = ? AND contrato_id = ?', (p['id'], kid))
        # Indicação manual de município sem nenhum posto restante não tem mais o que cobrir.
        c.executar('DELETE FROM contrato_municipio_cct WHERE contrato_id = ? AND municipio_id NOT IN '
                   '(SELECT municipio_id FROM contrato_posto WHERE contrato_id = ?)', (kid, kid))
        registrar(c, request, 'Excluiu postos do contrato', f"{k['nome']}: {len(alvos)} posto(s)")
    request.session['ok'] = f'{len(alvos)} posto(s) excluído(s).'
    return ir(volta)


def _ccts_pelas_cidades(c, itens, marcadas, escolhidas=None):
    """CCTs cuja base territorial alcança as cidades da planilha.

    Já vem marcada a que for a única para alguma cidade ainda descoberta. Quando mais de uma
    alcança a mesma cidade, a escolha é do usuário: podem ser de categorias diferentes.
    """
    cidades = {f"{d.chave(p['municipio'])}/{p['uf']}": f"{p['municipio']}/{p['uf']}" for p in itens}
    codigos = {m['id']: m['chave'] for m in c.todos('SELECT id, chave FROM municipios')}
    cobre = pst.cobertura(c)
    unioes = {s['id']: s['apelido'] for s in c.todos('SELECT id, apelido FROM sindicatos')}
    todas = {v['id']: v for v in _convencoes(c) if not v['substituida'] or v['id'] in marcadas}
    alcance = {i: {codigos[m] for m in cobre.get(i, ()) if codigos.get(m) in cidades} for i in todas}
    ja = {x for i in marcadas for x in alcance.get(i, ())}
    donas = {x: [i for i in todas if x in alcance[i]] for x in cidades}
    sugeridas = {lista[0] for x, lista in donas.items() if x not in ja and len(lista) == 1}
    ativas = (marcadas | sugeridas) if escolhidas is None else escolhidas
    cobertas = {x for i in ativas for x in alcance.get(i, ())}
    opcoes = [{'id': i, 'sindicato': unioes[v['sindicato_id']], 'cct': v['identificacao'] or 'Sem apelido',
               'cidades': sorted(cidades[x] for x in alcance[i]), 'marcada': i in ativas,
               'sugerida': i in sugeridas}
              for i, v in todas.items() if alcance[i] or i in marcadas]
    opcoes.sort(key=lambda o: (not o['marcada'], -len(o['cidades']), d.chave(o['sindicato']), d.chave(o['cct'])))
    return {'opcoes': opcoes, 'total': len(cidades), 'fora': len(set(cidades) - cobertas),
            'sem_nenhuma': sorted(cidades[x] for x, lista in donas.items() if not lista),
            'a_escolher': sorted(cidades[x] for x, lista in donas.items() if x not in cobertas and len(lista) > 1)}


@protegido
async def conferir_postos(request):
    """Mostra o que foi lido; grava somente depois da confirmação."""
    banco, token = request.state.banco, request.path_params['token']
    with banco.conectar() as c:
        linha = c.um('SELECT dados FROM rascunhos WHERE token = ? AND usuario_id = ?',
                     (token, request.state.usuario['id']))
        rascunho = json.loads(linha['dados']) if linha else {}
        if rascunho.get('tipo') != 'postos':
            raise HTTPException(404, 'Esta importação já foi salva, descartada ou expirou.')
        novo = rascunho.get('novo')
        if novo:        # o contrato ainda não existe: nasce junto com os postos
            k, atuais = {'id': None, 'nome': novo['nome'], 'ativo': 1}, 0
        else:
            k = _contrato(c, rascunho['contrato_id'])
            atuais = c.um('SELECT COUNT(*) AS n FROM contrato_posto WHERE contrato_id = ?', (k['id'],))['n']
    itens = rascunho['postos']
    erro, status, escolhidas = '', 200, None
    if request.method == 'POST':
        form = await formulario(request)
        if form.get('acao') == 'descartar':
            with banco.conectar() as c:
                c.executar('DELETE FROM rascunhos WHERE token = ?', (token,))
            if novo:
                request.session['ok'] = 'Cadastro descartado. Nenhum contrato foi criado.'
                return ir('/contratos/novo')
            request.session['ok'] = 'Importação descartada. Nada foi alterado.'
            return ir(f"/contratos/{k['id']}/postos")
        if novo and form.get('escolhe_cct'):
            escolhidas = {int(v) for v in form.getlist('cct') if str(v).isdigit()}
        nomes, ufs = form.getlist('municipio'), form.getlist('uf')
        if len(nomes) != len(itens) or len(ufs) != len(itens):
            raise HTTPException(400, 'Formulário incompleto. Atualize a página.')
        for p, nome, uf in zip(itens, nomes, ufs):
            p['municipio'], p['uf'] = pst.nome_do_municipio(nome), d.limpar(uf, 2).upper()
        ruins = [str(p['linha']) for p in itens if not (d.chave(p['municipio']) and pst.uf_valida(p['uf']))]
        if ruins:
            erro, status = f"Informe cidade e UF nas linhas da planilha: {', '.join(ruins)}.", 400
        else:
            with banco.conectar() as c:
                if novo:
                    if c.um('SELECT id FROM contratos WHERE chave = ?', (d.chave(novo['nome']),)):
                        erro, status = 'Já existe um contrato com este nome. Descarte e cadastre com outro.', 400
                    else:
                        convencoes = _convencoes(c)
                        pedidas = set(novo['ccts']) if escolhidas is None else escolhidas
                        marcadas = pedidas & {v['id'] for v in convencoes}
                        if not marcadas:
                            erro, status = 'Marque pelo menos uma CCT para o contrato.', 400
                        else:
                            k['id'] = _criar_ou_atualizar_contrato(c, None, novo['nome'], novo['extras'])
                            _gravar_vinculos(c, k['id'], convencoes, marcadas)
                            registrar(c, request, 'Cadastrou contrato', k['nome'])
                if not erro:
                    _gravar_postos(c, k['id'], itens)
                    c.executar('DELETE FROM rascunhos WHERE token = ?', (token,))
                    registrar(c, request, 'Importou postos do contrato',
                              f"{k['nome']}: {len(itens)} postos (antes: {atuais} postos)")
            if not erro:
                request.session['ok'] = 'Contrato e postos salvos.' if novo else 'Postos gravados.'
                return ir(f"/contratos/{k['id']}/postos")
    with banco.conectar() as c:
        fora = set(mun.sem_codigo(c, [f"{p['municipio']}/{p['uf']}" for p in itens]))
        sem_ibge = not c.um("SELECT id FROM municipios WHERE codigo_ibge <> '' LIMIT 1")
        fora_das_ccts, sugestao_ccts = None, None
        if novo:        # CCTs sugeridas pelas cidades da planilha e prévia da cobertura
            sugestao_ccts = _ccts_pelas_cidades(c, itens, set(novo['ccts']), escolhidas)
            fora_das_ccts = sugestao_ccts['fora']
    for p in itens:
        p['conferir'] = f"{p['municipio']}/{p['uf']}" in fora or not pst.uf_valida(p['uf'])
    return pagina(request, 'postos_conferir.html', status, k=k, lido=rascunho, itens=itens, atuais=atuais,
                  municipios=len({(d.chave(p['municipio']), p['uf']) for p in itens}),
                  a_conferir=sum(p['conferir'] for p in itens), sem_ibge=sem_ibge, erro=erro,
                  novo=bool(novo), fora_das_ccts=fora_das_ccts, sugestao_ccts=sugestao_ccts, menu='contratos')


# ---------------------------------------------------------------- exportar e importar sindicatos
def _sindicatos_para_exportar(c):
    lista = c.todos('SELECT s.id, s.codigo_dominio, s.apelido, s.cnpj, COUNT(v.id) AS ccts FROM sindicatos s '
                    'LEFT JOIN convencoes v ON v.sindicato_id = s.id '
                    'GROUP BY s.id, s.codigo_dominio, s.apelido, s.cnpj ORDER BY s.apelido')
    return lista


@protegido
async def transferir_sindicatos(request):
    """Tela única: marca os sindicatos a exportar ou envia um arquivo exportado por outra empresa."""
    with request.state.banco.conectar() as c:
        lista = _sindicatos_para_exportar(c)
    if request.method == 'GET':
        return pagina(request, 'transferir.html', lista=lista, menu='sindicatos')
    form = await formulario(request)
    if form.get('acao') == 'exportar':
        ids = {int(x) for x in form.getlist('sindicato') if str(x).isdigit()}
        if not ids:
            return pagina(request, 'transferir.html', 400, lista=lista, menu='sindicatos',
                          erro_exportar='Marque pelo menos um sindicato para exportar.')
        with request.state.banco.conectar() as c:
            pacote = trf.exportar(c, ids, request.state.empresa['nome'])
            registrar(c, request, 'Exportou sindicatos',
                      ', '.join(s['apelido'] for s in pacote['sindicatos']))
        conteudo = json.dumps(pacote, ensure_ascii=False, indent=1).encode()
        return Response(conteudo, media_type='application/json', headers={
            'content-disposition': f'attachment; filename="{trf.nome_do_arquivo(pacote)}"'})
    arquivo = form.get('arquivo')
    try:
        if not getattr(arquivo, 'filename', ''):
            raise ValueError('Escolha o arquivo exportado (.json).')
        conteudo = await arquivo.read(trf.LIMITE + 1)
        await arquivo.close()
        pacote = await run_in_threadpool(trf.ler, conteudo)
    except ValueError as e:
        return pagina(request, 'transferir.html', 400, lista=lista, menu='sindicatos', erro_importar=str(e))
    token = _guardar_rascunho(request, {'tipo': 'transferencia', **pacote})
    return ir(f'/sindicatos/transferir/{token}')


def _gravar_sindicato_importado(c, cad):
    return c.inserir('INSERT INTO sindicatos (codigo_dominio, apelido, cnpj, busca) VALUES (?, ?, ?, ?)',
                     (cad['codigo_dominio'], cad['apelido'], cad['cnpj'], _busca_sindicato(cad)))


@protegido
async def conferir_transferencia(request):
    """Revisão do arquivo: o que entra como novo, o que completa um sindicato já cadastrado e o que não pode entrar."""
    banco, token = request.state.banco, request.path_params['token']
    with banco.conectar() as c:
        linha = c.um('SELECT dados FROM rascunhos WHERE token = ? AND usuario_id = ?',
                     (token, request.state.usuario['id']))
    pacote = json.loads(linha['dados']) if linha else {}
    if pacote.get('tipo') != 'transferencia':
        raise HTTPException(404, 'Esta importação já foi concluída, descartada ou expirou.')
    if request.method == 'GET':
        with banco.conectar() as c:
            plano = trf.planejar(c, pacote)
        return pagina(request, 'transferir_conferir.html', plano=plano, origem=pacote.get('origem', ''),
                      menu='sindicatos')
    form = await formulario(request)
    if form.get('acao') == 'descartar':
        with banco.conectar() as c:
            c.executar('DELETE FROM rascunhos WHERE token = ?', (token,))
        request.session['ok'] = 'Importação descartada. Nada foi gravado.'
        return ir('/sindicatos/transferir')
    indices = [int(x) for x in form.getlist('sindicato') if str(x).isdigit()]
    if not indices:
        with banco.conectar() as c:
            plano = trf.planejar(c, pacote)
        return pagina(request, 'transferir_conferir.html', 400, plano=plano, origem=pacote.get('origem', ''),
                      menu='sindicatos', erro='Marque pelo menos um sindicato para importar.')
    with banco.conectar() as c:
        resumo = trf.importar(c, pacote, indices, _gravar_sindicato_importado, _gravar_convencao)
        origem = f" (arquivo de {pacote['origem']})" if pacote.get('origem') else ''
        for r in resumo:
            acao = 'Importou sindicato' if r['novo'] else 'Importou CCTs para sindicato já cadastrado'
            texto = f"{r['apelido']}{origem}: {len(r['incluidas'])} CCT(s) incluída(s)"
            if r['puladas']:
                texto += f", {len(r['puladas'])} não incluída(s)"
            registrar(c, request, acao, texto)
        c.executar('DELETE FROM rascunhos WHERE token = ?', (token,))
    novos = sum(r['novo'] for r in resumo)
    ccts = sum(len(r['incluidas']) for r in resumo)
    puladas = [p for r in resumo for p in r['puladas']]
    aviso = f'Importação concluída: {novos} sindicato(s) novo(s) e {ccts} CCT(s) incluída(s).'
    if puladas:
        aviso += ' Não incluídas: ' + '; '.join(puladas[:5]) + (' e outras.' if len(puladas) > 5 else '.')
    request.session['ok'] = aviso
    return ir('/')


# ---------------------------------------------------------------- histórico e cópia de segurança
@somente_admin
async def historico(request):
    q = d.limpar(request.query_params.get('q'), 100)
    alvo = d.chave(q)
    with request.state.banco.conectar() as c:
        lista = c.todos('SELECT * FROM historico ORDER BY id DESC' + ('' if alvo else ' LIMIT 500'))
    if alvo:
        lista = [x for x in lista if any(alvo in d.chave(x[k]) for k in ('usuario', 'acao', 'alvo'))][:500]
    for x in lista:
        x['quando'] = data_hora(x['quando'])
    return pagina(request, 'historico.html', lista=lista, q=q, menu='historico')


@somente_admin
async def copia_seguranca(request):
    banco = request.state.banco
    if request.method == 'POST':
        await formulario(request)
        with banco.conectar() as c:
            registrar(c, request, 'Baixou cópia de segurança')
        nome, conteudo, tipo = await run_in_threadpool(bkp.exportar, banco, request.state.empresa['prefixo'])
        return Response(conteudo, media_type=tipo,
                        headers={'content-disposition': f'attachment; filename="{nome}"'})
    return pagina(request, 'copia.html', postgres=banco.postgres, arquivo=request.state.empresa['arquivo'], menu='copia')


# ---------------------------------------------------------------- ficha do contrato
def _folha_do_mes(c, kid, ano, mes):
    convencoes = _convencoes(c)
    contrato_ = next((k for k in vinc.montar(c, convencoes, config.carregar(c)['alerta_dias'])
                      if k['id'] == kid), None)
    if not contrato_:
        raise HTTPException(404, 'Contrato não encontrado.')
    unioes = c.todos('SELECT * FROM sindicatos')
    colunas, linhas = rel.gerar('folha', unioes, convencoes, [contrato_], mes=mes,
                                postos=pst.carregar(c, kid), cobre=pst.cobertura(c),
                                indicados=pst.manuais(c))
    return contrato_, colunas, linhas


def _periodo(origem):
    hoje = date.today()
    ano, mes = str(origem.get('ano', '')), str(origem.get('mes', ''))
    ano = int(ano) if ano.isdigit() and hoje.year - 5 <= int(ano) <= hoje.year + 1 else hoje.year
    mes = int(mes) if mes.isdigit() and 1 <= int(mes) <= len(d.MESES_FILTRO) else hoje.month
    return ano, mes


@protegido
async def ficha_contrato(request):
    """Tudo sobre um contrato numa página: dados, CCTs, postos, folha e pendências."""
    kid = request.path_params['cid']
    ano, mes = _periodo(request.query_params)
    with request.state.banco.conectar() as c:
        k, colunas, linhas = _folha_do_mes(c, kid, ano, mes)
        lista, resumo, sugeridas, apelidos = _postos_do_contrato(c, kid)
    cabecalho, corpo = rel.para_tela(colunas, linhas, um_contrato=True)
    hoje = date.today()
    return pagina(request, 'ficha.html', k=k, ano=ano, mes=mes, meses=d.MESES_FILTRO,
                  anos=range(hoje.year - 2, hoje.year + 2), cabecalho=cabecalho, corpo=corpo,
                  lista=lista, resumo=resumo, sugeridas=sugeridas, apelidos=apelidos, visiveis=lista,
                  itens=itc.itens_do_contrato(k), menu='contratos')


def _contrato_das_ccts(c, ccts, fora=()):
    """Contrato ainda não gravado, só com o que a página de benefícios precisa."""
    sindicatos = {s['id']: s for s in c.todos('SELECT * FROM sindicatos')}
    vinculos = {}
    for v in _convencoes(c):
        if v['id'] in ccts:
            vinculos.setdefault(v['sindicato_id'], {'sindicato': sindicatos[v['sindicato_id']], 'ccts': []})['ccts'].append(v)
    return {'id': None, 'vinculos': sorted(vinculos.values(), key=lambda x: d.chave(x['sindicato']['apelido'])),
            'fora': set(fora)}


@protegido
async def itens_contrato(request):
    """Página própria: quais benefícios e adicionais das CCTs o contrato cota."""
    kid = request.path_params['cid']
    banco = request.state.banco
    with banco.conectar() as c:
        k = next((k for k in vinc.montar(c, _convencoes(c), config.carregar(c)['alerta_dias']) if k['id'] == kid), None)
    if not k:
        raise HTTPException(404, 'Contrato não encontrado.')
    itens = itc.itens_do_contrato(k)
    if request.method == 'POST':
        form = await formulario(request)
        with banco.conectar() as c:
            fora = itc.gravar(c, kid, itens, set(form.getlist('usa')))
            registrar(c, request, 'Definiu benefícios e adicionais do contrato', k['nome'])
        request.session['ok'] = ('Todos os benefícios e adicionais estão valendo neste contrato.' if not fora
                                 else f'Salvo: {fora} item(ns) fora da cotação neste contrato.')
        return ir(f'/contratos/{kid}/ficha#beneficios')
    return pagina(request, 'contrato_itens.html', k=k, itens=itens, novo=False, menu='contratos')


@protegido
async def itens_contrato_novo(request):
    """Segundo passo do contrato novo: escolhe os benefícios e adicionais antes de salvar."""
    banco, token = request.state.banco, request.path_params['token']
    with banco.conectar() as c:
        linha = c.um('SELECT dados FROM rascunhos WHERE token = ? AND usuario_id = ?',
                     (token, request.state.usuario['id']))
        rascunho = json.loads(linha['dados']) if linha else {}
        if rascunho.get('tipo') != 'contrato_itens':
            raise HTTPException(404, 'Este cadastro já foi salvo, descartado ou expirou.')
        k = _contrato_das_ccts(c, set(rascunho['ccts']))
    itens = itc.itens_do_contrato(k)
    erro, status = '', 200
    if request.method == 'POST':
        form = await formulario(request)
        if form.get('acao') == 'descartar':
            with banco.conectar() as c:
                c.executar('DELETE FROM rascunhos WHERE token = ?', (token,))
            request.session['ok'] = 'Cadastro descartado. Nenhum contrato foi criado.'
            return ir('/contratos/novo')
        nome = rascunho['nome']
        with banco.conectar() as c:
            convencoes = _convencoes(c)
            marcadas = set(rascunho['ccts']) & {v['id'] for v in convencoes}
            if c.um('SELECT id FROM contratos WHERE chave = ?', (d.chave(nome),)):
                erro, status = 'Já existe um contrato com este nome. Descarte e cadastre com outro.', 400
            elif not marcadas:
                erro, status = 'As CCTs escolhidas não existem mais. Descarte e cadastre de novo.', 400
            else:
                novo_id = _criar_ou_atualizar_contrato(c, None, nome, rascunho['extras'])
                _gravar_vinculos(c, novo_id, convencoes, marcadas)
                fora = itc.gravar(c, novo_id, itens, set(form.getlist('usa')))
                c.executar('DELETE FROM rascunhos WHERE token = ?', (token,))
                registrar(c, request, 'Cadastrou contrato', nome)
        if not erro:
            request.session['ok'] = 'Contrato salvo.' + (f' {fora} item(ns) ficaram fora da cotação.' if fora else '')
            return ir('/contratos')
    return pagina(request, 'contrato_itens.html', status, k={**k, 'nome': rascunho['nome']}, itens=itens, novo=True,
                  erro=erro, menu='contratos')


# ---------------------------------------------------------------- busca geral
@protegido
async def busca_geral(request):
    q = d.limpar(request.query_params.get('q'), 100)
    with request.state.banco.conectar() as c:
        grupos = busca.procurar(c, q)
    return pagina(request, 'busca.html', q=q, grupos=grupos, curto=len(d.chave(q)) < 2, menu='busca')


@somente_admin
async def padronizar_existentes(request):
    """Aplica o padrão de escrita aos cadastros gravados antes dele. Pode ser repetido: o que já está
    no padrão não muda. Só administrador, com confirmação de que a cópia de segurança foi baixada."""
    banco = request.state.banco
    form = await formulario(request)
    if form.get('confirmar') != 'sim':
        request.session['ok'] = 'Nada foi alterado: marque a confirmação da cópia de segurança.'
        return ir('/configuracoes#padronizar')
    mudou = 0
    with banco.conectar() as c:
        for s in c.todos('SELECT id, apelido FROM sindicatos'):
            if d.maiusculas(s['apelido'], 80) != s['apelido']:
                c.executar('UPDATE sindicatos SET apelido = ? WHERE id = ?', (d.maiusculas(s['apelido'], 80), s['id']))
                mudou += 1
        for v in c.todos('SELECT id, dados, nome_completo FROM convencoes'):
            novo = json.dumps(d.ler_conteudo(v['dados']), ensure_ascii=False)
            nome = d.maiusculas(v['nome_completo'], 400)
            if novo != json.dumps(json.loads(v['dados']), ensure_ascii=False) or nome != v['nome_completo']:
                c.executar('UPDATE convencoes SET dados = ?, nome_completo = ? WHERE id = ?', (novo, nome, v['id']))
                mudou += 1
        for k in c.todos('SELECT id, nome, numero, cliente FROM contratos'):
            campos = [d.maiusculas(k[x], 200) for x in ('nome', 'numero', 'cliente')]
            if campos != [k['nome'], k['numero'], k['cliente']]:
                c.executar('UPDATE contratos SET nome = ?, numero = ?, cliente = ? WHERE id = ?', (*campos, k['id']))
                mudou += 1
        for p in c.todos('SELECT id, prefixo, dependencia, tipo, servico FROM contrato_posto'):
            campos = [d.maiusculas(p[x]) for x in ('prefixo', 'dependencia', 'tipo', 'servico')]
            if campos != [p['prefixo'], p['dependencia'], p['tipo'], p['servico']]:
                c.executar('UPDATE contrato_posto SET prefixo = ?, dependencia = ?, tipo = ?, servico = ? WHERE id = ?',
                           (*campos, p['id']))
                mudou += 1
        registrar(c, request, 'Padronizou a escrita dos cadastros', f'{mudou} registro(s) ajustado(s)')
    request.session['ok'] = f'Padronização concluída: {mudou} registro(s) ajustado(s).'
    return ir('/configuracoes')


# ---------------------------------------------------------------- configurações
@somente_admin
async def configuracoes(request):
    banco = request.state.banco
    erro, status = '', 200
    with banco.conectar() as c:
        cfg = config.carregar(c, com_logo=True)
    if request.method == 'POST':
        form = await formulario(request)
        novos = {}
        try:
            texto = d.limpar(form.get('alerta_dias'), 5)
            if not (texto.isdigit() and 1 <= int(texto) <= 365):
                raise ValueError('Prazo do alerta: informe um número de 1 a 365.')
            novos['alerta_dias'] = int(texto)
            novos['empresa'] = d.limpar(form.get('empresa'), 120)
            beneficios = config.lista_de_beneficios(form.get('beneficios'))
            if not beneficios:
                raise ValueError('Mantenha pelo menos um tipo de benefício.')
            novos['beneficios'] = '\n'.join(beneficios)
            if not banco.postgres:
                pasta = str(form.get('pasta_copias', '')).strip().strip('"')[:400]
                if config.erro_de_pasta(pasta):
                    raise ValueError(config.erro_de_pasta(pasta))
                novos['pasta_copias'] = pasta
            arquivo = form.get('logo')
            tamanho = str(form.get('logo_tamanho', ''))
            novos['logo_tamanho'] = tamanho if tamanho in config.TAMANHOS_LOGO else cfg['logo_tamanho']
            if form.get('tirar_logo') == 'sim':
                novos['logo'] = novos['logo_tipo'] = ''
            elif getattr(arquivo, 'filename', ''):
                novos['logo_tipo'], novos['logo'] = config.ler_logo(
                    await arquivo.read(config.LIMITE_ENVIO_LOGO + 1), cortar=form.get('cortar_margens') == 'sim')
            elif form.get('cortar_atual') == 'sim' and cfg['logo']:
                novos['logo_tipo'], novos['logo'] = config.ler_logo(base64.b64decode(cfg['logo']))
        except ValueError as e:
            erro, status = str(e), 400
        if not erro:
            with banco.conectar() as c:
                for nome, valor in novos.items():
                    config.gravar(c, nome, valor)
                registrar(c, request, 'Alterou as configurações',
                          f"alerta {novos['alerta_dias']} dias")
            request.session['ok'] = 'Configurações salvas.'
            return ir('/configuracoes')
    return pagina(request, 'configuracoes.html', status, cfg=cfg, erro=erro, postgres=banco.postgres, tamanhos=config.TAMANHOS_LOGO,
                  menu='configuracoes')


@protegido
async def logo(request):
    with request.state.banco.conectar() as c:
        cfg = config.carregar(c, com_logo=True)
    if not cfg['logo']:
        raise HTTPException(404, 'Sem logotipo.')
    # As telas pedem /logo?v=<marca>; a marca muda quando o logotipo muda, então o navegador pode
    # guardar a imagem e não pedir de novo a cada tela.
    guardar = request.query_params.get('v') == cfg['logo_marca']
    cabecalhos = {'Cache-Control': 'private, max-age=31536000, immutable' if guardar else 'private, no-cache',
                  'ETag': f'"{cfg["logo_marca"]}"'}
    if request.headers.get('if-none-match') == cabecalhos['ETag']:
        return Response(status_code=304, headers=cabecalhos)
    return Response(base64.b64decode(cfg['logo']), media_type=cfg['logo_tipo'], headers=cabecalhos)


# ---------------------------------------------------------------- administração geral
# Cadastra as empresas. Não abre os dados de nenhuma delas.
def so_geral(funcao):
    @wraps(funcao)
    async def interna(request):
        gid = request.session.get('gid')
        g = None
        if gid:
            with request.app.state.central.banco.conectar() as c:
                g = c.um('SELECT * FROM gerais WHERE id = ?', (gid,))
        if not g or request.session.get('marca') != usr.marca_da_sessao(g):
            if gid:         # uma sessão de empresa não é encerrada aqui
                request.session.clear()
            return ir('/geral/entrar')
        request.state.geral = {'id': g['id'], 'usuario': g['usuario']}
        return await funcao(request)
    return interna


async def geral_entrar(request):
    if request.method == 'GET':
        return pagina(request, 'geral_entrar.html')
    form = await formulario(request)
    nome, senha = d.limpar(form.get('usuario'), 80).lower(), str(form.get('senha', ''))[:200]
    tentativas = request.app.state.tentativas
    chave = ('geral', nome, _origem(request))
    if tentativas.bloqueado(chave):
        return pagina(request, 'geral_entrar.html', 429, erro='Muitas tentativas. Aguarde 15 minutos.')
    with request.app.state.central.banco.conectar() as c:
        g = c.um('SELECT * FROM gerais WHERE usuario = ?', (nome,))
    certa = conferir(senha, g['senha'] if g else _HASH_VAZIO)
    if not g or not certa:
        tentativas.falhou(chave)
        return pagina(request, 'geral_entrar.html', 401, erro='Usuário ou senha incorretos.')
    tentativas.limpar(chave)
    request.session.clear()
    request.session.update(gid=g['id'], marca=usr.marca_da_sessao(g))
    return ir('/geral')


@so_geral
async def geral_sair(request):
    await formulario(request)
    request.session.clear()
    return ir('/geral/entrar')


@so_geral
async def geral_empresas(request):
    central = request.app.state.central
    valores, erro = {'nome': '', 'cnpj': '', 'usuario': ''}, ''
    if request.method == 'POST':
        form = await formulario(request)
        valores = {k: d.limpar(form.get(k), 120) for k in valores}
        senha = str(form.get('senha', ''))
        erro = (usr.erro_de_nome(valores['usuario'].lower())
                or usr.erro_de_senha(senha, str(form.get('repetida', ''))))
        if not erro:
            try:
                await run_in_threadpool(central.cadastrar, valores['nome'], valores['cnpj'], valores['usuario'],
                                        senha, request.state.geral['usuario'])
            except ValueError as e:
                erro = str(e)
            except Exception:
                erro = ('Não foi possível criar o banco da empresa. Nada foi cadastrado. '
                        'Verifique se o servidor permite criar bancos e tente de novo.')
            else:
                request.session['ok'] = f"Empresa {valores['nome']} cadastrada com banco próprio."
                return ir('/geral')
    empresas = central.lista()
    for e in empresas:
        e['cnpj_formatado'] = d.formatar_cnpj(e['cnpj'])
    return pagina(request, 'geral.html', 400 if erro else 200, empresas=empresas, valores=valores, erro=erro,
                  historico=central.historico(), menu='empresas')


@so_geral
async def geral_empresa(request):
    central, eid = request.app.state.central, request.path_params['eid']
    empresa = central.empresa(eid)
    if not empresa:
        raise HTTPException(404, 'Empresa não encontrada.')
    banco = _banco_da_empresa(central, empresa)
    with banco.conectar() as c:
        admins = c.todos('SELECT id, usuario FROM usuarios WHERE admin = 1 ORDER BY usuario')
    erro = ''
    quem = request.state.geral['usuario']
    if request.method == 'POST':
        form = await formulario(request)
        if form.get('acao') == 'senha':
            alvo = next((a for a in admins if str(a['id']) == form.get('admin')), None)
            senha = str(form.get('senha', ''))
            erro = ('Escolha o administrador.' if not alvo
                    else usr.erro_de_senha(senha, str(form.get('repetida', ''))))
            if not erro:
                with banco.conectar() as c:
                    c.executar('UPDATE usuarios SET senha = ?, ativo = 1 WHERE id = ? AND admin = 1',
                               (gerar_hash(senha), alvo['id']))
                    c.executar('INSERT INTO historico (quando, usuario, acao, alvo) VALUES (?, ?, ?, ?)',
                               (agora(), f'{quem} (geral)', 'Definiu senha nova do administrador', alvo['usuario']))
                with central.banco.conectar() as c:
                    central.registrar(c, quem, 'Definiu senha de administrador',
                                      f"{alvo['usuario']} em {empresa['nome']}")
                request.session['ok'] = f"Senha nova definida para {alvo['usuario']}."
                return ir('/geral')
        else:
            empresa.update(nome=d.limpar(form.get('nome'), 120), cnpj=d.limpar(form.get('cnpj'), 30),
                           ativa=0 if form.get('ativa') == '0' else 1)
            try:
                central.alterar(eid, empresa['nome'], empresa['cnpj'], empresa['ativa'], quem)
            except ValueError as e:
                erro = str(e)
            else:
                request.session['ok'] = 'Empresa atualizada.'
                return ir('/geral')
    if len(so_digitos(empresa['cnpj'])) == 14:
        empresa['cnpj'] = d.formatar_cnpj(empresa['cnpj'])
    return pagina(request, 'geral_empresa.html', 400 if erro else 200, empresa=empresa, admins=admins,
                  erro=erro, menu='empresas')


@so_geral
async def geral_senha(request):
    central, gid = request.app.state.central, request.state.geral['id']
    erro = ''
    if request.method == 'POST':
        form = await formulario(request)
        tentativas = request.app.state.tentativas
        chave = ('senha-geral', gid)
        with central.banco.conectar() as c:
            g = c.um('SELECT * FROM gerais WHERE id = ?', (gid,))
        senha = str(form.get('senha', ''))
        if tentativas.bloqueado(chave):
            erro = 'Muitas tentativas. Aguarde 15 minutos.'
        elif not conferir(str(form.get('atual', ''))[:200], g['senha']):
            tentativas.falhou(chave)
            erro = 'A senha atual não confere.'
        else:
            erro = usr.erro_de_senha(senha, str(form.get('repetida', '')))
        if not erro:
            g['senha'] = gerar_hash(senha)
            with central.banco.conectar() as c:
                c.executar('UPDATE gerais SET senha = ? WHERE id = ?', (g['senha'], gid))
                central.registrar(c, g['usuario'], 'Trocou a própria senha')
            request.session['marca'] = usr.marca_da_sessao(g)
            request.session['ok'] = 'Senha alterada.'
            return ir('/geral')
    return pagina(request, 'geral_senha.html', 400 if erro else 200, erro=erro, menu='senha')


@so_geral
async def geral_copia(request):
    await formulario(request)
    nome, conteudo, tipo = request.app.state.central.exportar()
    return Response(conteudo, media_type=tipo, headers={'Content-Disposition': f'attachment; filename="{nome}"'})


# ---------------------------------------------------------------- montagem
async def saude(request):
    return PlainTextResponse('ok')


async def erro_http(request, exc):
    return modelos.TemplateResponse(request, 'erro.html', {'mensagem': exc.detail, 'usuario': None},
                                    status_code=exc.status_code)


class CabecalhosSeguros:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        async def enviar(mensagem):
            if mensagem['type'] == 'http.response.start':
                extras = [
                    (b'x-frame-options', b'DENY'), (b'x-content-type-options', b'nosniff'),
                    (b'referrer-policy', b'same-origin'),
                    (b'content-security-policy',
                     b"default-src 'self'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'")]
                # Arquivos de estilo são revalidados a cada uso, para uma atualização aparecer na hora.
                # Os pedidos com versão no endereço (?v=N) ficam guardados no navegador: quando o
                # arquivo muda, a versão no endereço muda junto.
                estatico = scope.get('path', '').startswith('/static')
                versionado = estatico and b'v=' in scope.get('query_string', b'')
                if not any(k.lower() == b'cache-control' for k, _ in mensagem.get('headers', [])):
                    extras.append((b'cache-control', b'public, max-age=31536000, immutable' if versionado
                                   else b'no-cache' if estatico else b'no-store'))
                mensagem['headers'] = list(mensagem.get('headers', [])) + extras
            await send(mensagem)
        await self.app(scope, receive, enviar if scope['type'] == 'http' else send)


def criar_app(url=None, chave=None, admin=None, desenvolvimento=None, primeira=None):
    """admin: (usuário, senha) do administrador geral, usado só enquanto não houver nenhum.

    primeira: dados da primeira empresa (nome, cnpj e, se o banco principal estiver vazio, usuario e
    senha do administrador dela), usados só enquanto não houver empresa cadastrada.
    """
    if desenvolvimento is None:
        desenvolvimento = os.environ.get('GSV2_DEV') == '1'
    url = url or os.environ.get('DATABASE_URL') or ('sqlite:///gsv2.db' if desenvolvimento else '')
    if not url:
        raise RuntimeError('Defina DATABASE_URL.')
    if not desenvolvimento and url.startswith('sqlite'):
        raise RuntimeError('Em produção use PostgreSQL: o disco do servidor pode ser apagado.')
    chave = chave or os.environ.get('SECRET_KEY') or (secrets.token_hex(32) if desenvolvimento else '')
    if len(chave) < 32:
        raise RuntimeError('Defina SECRET_KEY com pelo menos 32 caracteres.')
    central = Central(url)
    with central.abertura_exclusiva():
        central.preparar()
        usuario, senha = admin or (os.environ.get('ADMIN_USUARIO', ''), os.environ.get('ADMIN_SENHA', ''))
        with central.banco.conectar() as c:
            if not c.um('SELECT id FROM gerais'):
                if not usuario or len(senha) < 10:
                    raise RuntimeError('Primeiro acesso: defina ADMIN_USUARIO e ADMIN_SENHA (10+ caracteres) '
                                       'do administrador geral.')
                c.executar('INSERT INTO gerais (usuario, senha) VALUES (?, ?)',
                           (usuario.strip().lower(), gerar_hash(senha)))
        if not central.lista():
            if primeira:
                central.cadastrar(primeira['nome'], primeira['cnpj'], primeira.get('usuario', ''),
                                  primeira.get('senha', ''), 'instalação', principal=True)
            elif central.principal_tem_usuarios():
                raise RuntimeError('Há dados sem empresa cadastrada. Abra com "python -m scripts.rodar_local" '
                                   'e informe o nome e o CNPJ da empresa deles.')
        for nome, motivo in central.atualizar_bancos():
            print(f'ATENÇÃO: o banco da empresa {nome} não pôde ser aberto ({motivo}).')

    rotas = [
        Route('/', inicio), Route('/entrar', entrar, methods=['GET', 'POST']),
        Route('/entrar/usuario', entrar_usuario, methods=['GET', 'POST']),
        Route('/geral/entrar', geral_entrar, methods=['GET', 'POST']),
        Route('/geral/sair', geral_sair, methods=['POST']),
        Route('/geral', geral_empresas, methods=['GET', 'POST']),
        Route('/geral/empresas/{eid:int}', geral_empresa, methods=['GET', 'POST']),
        Route('/geral/senha', geral_senha, methods=['GET', 'POST']),
        Route('/geral/copia', geral_copia, methods=['POST']),
        Route('/sair', sair, methods=['POST']), Route('/saude', saude),
        Route('/sindicatos/novo', cadastro_sindicato, methods=['GET', 'POST']),
        Route('/sindicatos/transferir', transferir_sindicatos, methods=['GET', 'POST']),
        Route('/sindicatos/transferir/{token}', conferir_transferencia, methods=['GET', 'POST']),
        Route('/sindicatos/{sid:int}', painel_sindicato),
        Route('/sindicatos/{sid:int}/editar', cadastro_sindicato, methods=['GET', 'POST']),
        Route('/sindicatos/{sid:int}/importar', importar_cct, methods=['GET', 'POST']),
        Route('/sindicatos/{sid:int}/manual', cct_manual, methods=['GET', 'POST']),
        Route('/convencoes/{cid:int}', painel_convencao),
        Route('/revisao/{token}', revisao, methods=['GET', 'POST']),
        Route('/convencoes/{cid:int}/editar', editar, methods=['GET', 'POST']),
        Route('/convencoes/{cid:int}/atualizar', atualizar_cct, methods=['GET', 'POST']),
        Route('/convencoes/{cid:int}/atualizar/manual', atualizar_cct_manual, methods=['GET', 'POST']),
        Route('/convencoes/{cid:int}/comparar', comparar_cct),
        Route('/convencoes/{cid:int}/validar-exclusao', validar_exclusao, methods=['POST']),
        Route('/convencoes/{cid:int}/clausulas', clausulas),
        Route('/contratos', contratos),
        Route('/contratos/novo', contrato, methods=['GET', 'POST']),
        Route('/contratos/{cid:int}', contrato, methods=['GET', 'POST']),
        Route('/municipios', municipios, methods=['GET', 'POST']),
        Route('/municipios/importar', importar_municipios, methods=['POST']),
        Route('/municipios/{mid:int}', municipio, methods=['GET', 'POST']),
        Route('/consultas', consultas),
        Route('/usuarios', usuarios, methods=['GET', 'POST']),
        Route('/usuarios/{uid:int}', usuario_editar, methods=['GET', 'POST']),
        Route('/usuarios/{uid:int}/excluir', usuario_excluir, methods=['GET', 'POST']),
        Route('/minha-senha', minha_senha, methods=['GET', 'POST']),
        Route('/aparencia', aparencia, methods=['GET', 'POST']),
        Route('/tema.css', tema_css),
        Route('/sugestoes', sugestoes),
        Route('/{tipo}/{ident:int}/excluir', excluir, methods=['GET', 'POST']),
        Route('/contratos/{cid:int}/situacao', situacao_contrato, methods=['POST']),
        Route('/contratos/{cid:int}/atualizar', atualizar_ccts, methods=['POST']),
        Route('/relatorios', relatorios),
        Route('/contratos/modelo-planilha', modelo_postos),
        Route('/contratos/{cid:int}/postos', postos, methods=['GET', 'POST']),
        Route('/contratos/{cid:int}/postos/novo', posto_novo, methods=['GET', 'POST']),
        Route('/contratos/{cid:int}/postos/excluir', excluir_postos, methods=['POST']),
        Route('/contratos/{cid:int}/vincular-ccts', vincular_ccts, methods=['POST']),
        Route('/contratos/{cid:int}/municipios-cct', vincular_municipios, methods=['POST']),
        Route('/postos/{token}', conferir_postos, methods=['GET', 'POST']),
        Route('/historico', historico),
        Route('/contratos/{cid:int}/ficha', ficha_contrato),
        Route('/contratos/{cid:int}/itens', itens_contrato, methods=['GET', 'POST']),
        Route('/contratos/novo/itens/{token}', itens_contrato_novo, methods=['GET', 'POST']),
        Route('/busca', busca_geral),
        Route('/configuracoes', configuracoes, methods=['GET', 'POST']),
        Route('/configuracoes/padronizar', padronizar_existentes, methods=['POST']),
        Route('/logo', logo),
        Route('/copia', copia_seguranca, methods=['GET', 'POST']),
        Route('/convencoes/{cid:int}/aditivo', novo_aditivo, methods=['GET', 'POST']),
        Route('/aditivos/{token}', conferir_aditivo, methods=['GET', 'POST']),
        Route('/mediador', mediador),
        Route('/mediador/buscar', mediador_buscar, methods=['POST']),
        Route('/mediador/revisar', mediador_revisar, methods=['POST']),
        Mount('/static', StaticFiles(directory=PASTA / 'static'), name='static'),
    ]
    app = Starlette(
        routes=rotas, exception_handlers={HTTPException: erro_http},
        # Compacta as páginas (HTML, CSS, JS): menos dados trafegados, telas mais rápidas.
        middleware=[Middleware(GZipMiddleware, minimum_size=1024, compresslevel=6), Middleware(CabecalhosSeguros),
                    Middleware(SessionMiddleware, secret_key=chave, max_age=8 * 3600,
                               same_site='lax', https_only=not desenvolvimento)])
    app.state.central = central
    app.state.tentativas = Tentativas()
    app.state.fila = asyncio.Semaphore(1)
    app.state.paginas = asyncio.Semaphore(8)
    return app
