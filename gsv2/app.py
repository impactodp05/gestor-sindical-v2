"""Gestor Sindical V2: aplicação web."""
import json
import os
import secrets
from datetime import date, datetime, timedelta, timezone
from functools import wraps
from pathlib import Path

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.formparsers import MultiPartParser
from starlette.middleware import Middleware
from starlette.middleware.sessions import SessionMiddleware
from starlette.responses import PlainTextResponse, RedirectResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles
from starlette.templating import Jinja2Templates

from gsv2 import dados as d
from gsv2.db import Banco
from gsv2.leitor import ler_cct, sem_acento, so_digitos
from gsv2.seguranca import Tentativas, conferir, gerar_hash

PASTA = Path(__file__).parent
LIMITE_PDF = 15 * 1024 * 1024
# O PDF fica só na memória: nada de arquivo temporário em disco.
MultiPartParser.spool_max_size = LIMITE_PDF + 1024 * 1024
modelos = Jinja2Templates(directory=PASTA / 'templates')


def agora() -> str:
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def pagina(request, modelo, status=200, **contexto):
    if 'csrf' not in request.session:
        request.session['csrf'] = secrets.token_urlsafe(24)
    contexto.update(csrf=request.session['csrf'], usuario=getattr(request.state, 'usuario', None),
                    aviso_ok=request.session.pop('ok', ''))
    return modelos.TemplateResponse(request, modelo, contexto, status_code=status)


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


def protegido(funcao):
    @wraps(funcao)
    async def interna(request):
        uid = request.session.get('uid')
        if uid:
            with request.app.state.banco.conectar() as c:
                request.state.usuario = c.um('SELECT id, usuario FROM usuarios WHERE id = ?', (uid,))
        if not getattr(request.state, 'usuario', None):
            return ir('/entrar')
        return await funcao(request)
    return interna


# ---------------------------------------------------------------- acesso
async def entrar(request):
    if request.method == 'GET':
        return pagina(request, 'entrar.html')
    form = await formulario(request)
    nome, senha = d.limpar(form.get('usuario'), 80).lower(), str(form.get('senha', ''))[:200]
    tentativas = request.app.state.tentativas
    origem = (nome, request.client.host if request.client else '')
    if tentativas.bloqueado(origem):
        return pagina(request, 'entrar.html', 429, erro='Muitas tentativas. Aguarde 15 minutos.')
    with request.app.state.banco.conectar() as c:
        u = c.um('SELECT * FROM usuarios WHERE usuario = ?', (nome,))
    if not u or not conferir(senha, u['senha']):
        tentativas.falhou(origem)
        return pagina(request, 'entrar.html', 401, erro='Usuário ou senha incorretos.')
    tentativas.limpar(origem)
    request.session.clear()
    request.session['uid'] = u['id']
    return ir('/')


@protegido
async def sair(request):
    await formulario(request)
    request.session.clear()
    return ir('/entrar')


# ---------------------------------------------------------------- sindicatos
def _convencao(c, cid):
    linha = c.um('SELECT * FROM convencoes WHERE id = ?', (cid,))
    if not linha:
        raise HTTPException(404, 'Convenção não encontrada.')
    return linha, json.loads(linha['dados'])


def _sindicato(c, sid):
    linha = c.um('SELECT * FROM sindicatos WHERE id = ?', (sid,))
    if not linha:
        raise HTTPException(404, 'Sindicato não encontrado.')
    return linha


@protegido
async def inicio(request):
    q = d.limpar(request.query_params.get('q'), 100)
    termo = f'%{d.chave(q)}%'
    with request.app.state.banco.conectar() as c:
        sindicatos = c.todos(
            'SELECT * FROM sindicatos s WHERE s.busca LIKE ? OR EXISTS '
            '(SELECT 1 FROM convencoes v WHERE v.sindicato_id = s.id AND v.busca LIKE ?) '
            'ORDER BY s.apelido', (termo, termo))
        recentes = {}
        for v in c.todos('SELECT id, sindicato_id, nome_completo, vigencia_inicio, vigencia_fim, '
                         'data_base FROM convencoes ORDER BY ordem, id'):
            recentes[v['sindicato_id']] = v
    for s in sindicatos:
        s['cct'] = recentes.get(s['id'])
        s['situacao'] = s['cct'] and d.situacao(s['cct']['vigencia_inicio'], s['cct']['vigencia_fim'], date.today())
    return pagina(request, 'inicio.html', sindicatos=sindicatos, q=q, menu='sindicatos')


@protegido
async def novo(request):
    """Cadastro novo (/sindicatos/novo) ou nova CCT de um sindicato existente."""
    banco = request.app.state.banco
    sid = request.path_params.get('sid')
    existente = None
    if sid:
        with banco.conectar() as c:
            existente = _sindicato(c, sid)
    if request.method == 'GET':
        return pagina(request, 'novo.html', existente=existente, valores={}, menu='novo')
    form = await formulario(request)
    valores = existente or {k: d.limpar(form.get(k), 80) for k in ('codigo_dominio', 'apelido', 'cnpj')}

    def recusar(mensagem, link=None):
        return pagina(request, 'novo.html', 400, existente=existente, valores=valores,
                      erro=mensagem, link=link, menu='novo')

    if not existente:
        if not (valores['codigo_dominio'] and valores['apelido']):
            return recusar('Preencha o código Domínio e o apelido.')
        if not d.cnpj_valido(valores['cnpj']):
            return recusar('CNPJ inválido. Confira os números.')
        valores['cnpj'] = d.formatar_cnpj(valores['cnpj'])
        with banco.conectar() as c:
            repetido = c.um('SELECT id, apelido FROM sindicatos WHERE cnpj = ? OR codigo_dominio = ?',
                            (valores['cnpj'], valores['codigo_dominio']))
        if repetido:
            return recusar(f"Já existe cadastro com este CNPJ ou código: {repetido['apelido']}.",
                           f"/sindicatos/{repetido['id']}")
    arquivo = form.get('pdf')
    if not getattr(arquivo, 'filename', ''):
        return recusar('Escolha o PDF da CCT.')
    conteudo = await arquivo.read(LIMITE_PDF + 1)
    await arquivo.close()
    if len(conteudo) > LIMITE_PDF:
        return recusar('O PDF passa de 15 MB.')
    if not conteudo.startswith(b'%PDF'):
        return recusar('O arquivo enviado não é um PDF.')
    try:
        # Uma leitura por vez: cada uma usa bastante memória.
        async with request.app.state.fila:
            lido = await run_in_threadpool(ler_cct, conteudo, valores['cnpj'])
    except ValueError as e:
        return recusar(str(e))
    except Exception:
        return recusar('Não consegui ler este PDF. Confira se é a CCT emitida pelo Mediador.')
    del conteudo
    rascunho = d.da_leitura(lido)
    rascunho['sindicato'] = {k: valores[k] for k in ('codigo_dominio', 'apelido', 'cnpj')}
    rascunho['sindicato_id'] = existente['id'] if existente else None
    token = secrets.token_urlsafe(24)
    ontem = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat(timespec='seconds')
    with banco.conectar() as c:
        c.executar('DELETE FROM rascunhos WHERE criado_em < ?', (ontem,))
        c.executar('INSERT INTO rascunhos (token, usuario_id, dados, criado_em) VALUES (?, ?, ?, ?)',
                   (token, request.state.usuario['id'], json.dumps(rascunho, ensure_ascii=False), agora()))
    return ir(f'/revisao/{token}')


def _tela_revisao(request, dados, acao, editando=False, erros=(), status=200):
    return pagina(request, 'revisao.html', status, dados=dados, acao=acao, editando=editando,
                  erros=erros, padrao=d.BENEFICIOS_PADRAO, menu='novo')


def _gravar_convencao(c, sid, dados, cid=None):
    registro = dados['registro_mte']
    if registro and c.um('SELECT id FROM convencoes WHERE sindicato_id = ? AND registro_mte = ? AND id <> ?',
                         (sid, registro, cid or 0)):
        raise ValueError(f'A CCT de registro {registro} já está cadastrada para este sindicato.')
    guardar = {k: v for k, v in dados.items() if k not in ('sindicato', 'sindicato_id')}
    valores = (dados['nome_completo'], registro, dados['vigencia_inicio'], dados['vigencia_fim'],
               dados['data_base'], d.data_iso(dados['vigencia_inicio']),
               json.dumps(guardar, ensure_ascii=False), d.busca_da_convencao(dados))
    if cid:
        c.executar('UPDATE convencoes SET nome_completo = ?, registro_mte = ?, vigencia_inicio = ?, '
                   'vigencia_fim = ?, data_base = ?, ordem = ?, dados = ?, busca = ? WHERE id = ?',
                   (*valores, cid))
    else:
        c.inserir('INSERT INTO convencoes (sindicato_id, nome_completo, registro_mte, vigencia_inicio, '
                  'vigencia_fim, data_base, ordem, dados, busca, criado_em) '
                  'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)', (sid, *valores, agora()))


def _busca_sindicato(s):
    return '|'.join(d.chave(x) for x in (s['apelido'], s['codigo_dominio'], s['cnpj']))


@protegido
async def revisao(request):
    banco, token = request.app.state.banco, request.path_params['token']
    with banco.conectar() as c:
        linha = c.um('SELECT dados FROM rascunhos WHERE token = ? AND usuario_id = ?',
                     (token, request.state.usuario['id']))
    if not linha:
        raise HTTPException(404, 'Esta revisão já foi salva, descartada ou expirou.')
    rascunho = json.loads(linha['dados'])
    if request.method == 'GET':
        return _tela_revisao(request, rascunho, f'/revisao/{token}')
    form = await formulario(request)
    if form.get('acao') == 'descartar':
        with banco.conectar() as c:
            c.executar('DELETE FROM rascunhos WHERE token = ?', (token,))
        request.session['ok'] = 'Leitura descartada. Nada foi gravado.'
        return ir('/')
    dados = d.do_formulario(form, rascunho)
    erros = d.erros_da_convencao(dados)
    if not erros:
        try:
            with banco.conectar() as c:
                sid = rascunho['sindicato_id']
                if not sid:
                    s = rascunho['sindicato']
                    if c.um('SELECT id FROM sindicatos WHERE cnpj = ? OR codigo_dominio = ?',
                            (s['cnpj'], s['codigo_dominio'])):
                        raise ValueError('Este CNPJ ou código Domínio acabou de ser cadastrado.')
                    sid = c.inserir('INSERT INTO sindicatos (codigo_dominio, apelido, cnpj, busca) '
                                    'VALUES (?, ?, ?, ?)',
                                    (s['codigo_dominio'], s['apelido'], s['cnpj'], _busca_sindicato(s)))
                _gravar_convencao(c, sid, dados)
                c.executar('DELETE FROM rascunhos WHERE token = ?', (token,))
            request.session['ok'] = 'Cadastro salvo. O PDF não foi armazenado.'
            return ir(f'/sindicatos/{sid}')
        except ValueError as e:
            erros = [str(e)]
    return _tela_revisao(request, dados, f'/revisao/{token}', erros=erros, status=400)


@protegido
async def editar(request):
    banco, cid = request.app.state.banco, request.path_params['cid']
    with banco.conectar() as c:
        linha, dados = _convencao(c, cid)
        s = _sindicato(c, linha['sindicato_id'])
    dados['sindicato'] = {k: s[k] for k in ('codigo_dominio', 'apelido', 'cnpj')}
    acao = f'/convencoes/{cid}/editar'
    if request.method == 'GET':
        return _tela_revisao(request, dados, acao, editando=True)
    form = await formulario(request)
    novos = d.do_formulario(form, dados)
    s.update({k: d.limpar(form.get(k), 80) for k in ('codigo_dominio', 'apelido')})
    novos['sindicato'] = {k: s[k] for k in ('codigo_dominio', 'apelido', 'cnpj')}
    erros = d.erros_da_convencao(novos)
    if not (s['codigo_dominio'] and s['apelido']):
        erros.append('Preencha o código Domínio e o apelido.')
    if not erros:
        try:
            with banco.conectar() as c:
                if c.um('SELECT id FROM sindicatos WHERE codigo_dominio = ? AND id <> ?',
                        (s['codigo_dominio'], s['id'])):
                    raise ValueError('Outro sindicato já usa este código Domínio.')
                c.executar('UPDATE sindicatos SET codigo_dominio = ?, apelido = ?, busca = ? WHERE id = ?',
                           (s['codigo_dominio'], s['apelido'], _busca_sindicato(s), s['id']))
                _gravar_convencao(c, s['id'], novos, cid)
            request.session['ok'] = 'Alterações salvas.'
            return ir(f"/sindicatos/{s['id']}?cct={cid}")
        except ValueError as e:
            erros = [str(e)]
    return _tela_revisao(request, novos, acao, editando=True, erros=erros, status=400)


@protegido
async def painel(request):
    sid = request.path_params['sid']
    escolhida = request.query_params.get('cct', '')
    with request.app.state.banco.conectar() as c:
        s = _sindicato(c, sid)
        todas = c.todos('SELECT id, registro_mte, vigencia_inicio, vigencia_fim FROM convencoes '
                        'WHERE sindicato_id = ? ORDER BY ordem DESC, id DESC', (sid,))
        ids = [v['id'] for v in todas]
        cid = int(escolhida) if escolhida.isdigit() and int(escolhida) in ids else (ids[0] if ids else None)
        linha, dados = _convencao(c, cid) if cid else (None, None)
        contratos = c.todos('SELECT c.id, c.nome FROM contratos c JOIN contrato_sindicato x '
                            'ON x.contrato_id = c.id WHERE x.sindicato_id = ? ORDER BY c.nome', (sid,))
    ausentes = []
    if dados:
        presentes = ' '.join(d.chave(b['beneficio']) for b in dados['beneficios'])
        for nome in d.BENEFICIOS_PADRAO:
            coberto = d.chave(nome) in presentes
            if nome in ('Plano de saúde', 'Plano odontológico'):
                coberto = coberto or d.chave('Plano de saúde e odontológico') in presentes
            if not coberto:
                ausentes.append(nome)
    return pagina(request, 'painel.html', s=s, cct=linha, dados=dados, todas=todas, contratos=contratos,
                  ausentes=ausentes, menu='sindicatos',
                  situacao=linha and d.situacao(linha['vigencia_inicio'], linha['vigencia_fim'], date.today()))


@protegido
async def clausulas(request):
    q = d.limpar(request.query_params.get('q'), 100)
    numero = request.query_params.get('n', '')
    with request.app.state.banco.conectar() as c:
        linha, dados = _convencao(c, request.path_params['cid'])
        s = _sindicato(c, linha['sindicato_id'])
    achadas = dados['clausulas']
    if numero.isdigit():
        achadas = [x for x in achadas if x['numero'] == int(numero)]
    elif q:
        alvo = ' '.join(sem_acento(q).split())
        achadas = [x for x in achadas
                   if alvo in ' '.join(sem_acento(x['titulo'] + ' ' + x['texto']).split())]
    return pagina(request, 'clausulas.html', s=s, cct=linha, clausulas=achadas, q=q,
                  uma=numero.isdigit(), total=len(dados['clausulas']))


# ---------------------------------------------------------------- contratos
@protegido
async def contratos(request):
    q = d.limpar(request.query_params.get('q'), 100)
    alvo = d.chave(q)
    with request.app.state.banco.conectar() as c:
        lista = c.todos('SELECT * FROM contratos ORDER BY nome')
        vinculos = c.todos('SELECT x.contrato_id, s.id, s.apelido, s.codigo_dominio, s.busca '
                           'FROM contrato_sindicato x JOIN sindicatos s ON s.id = x.sindicato_id '
                           'ORDER BY s.apelido')
    for item in lista:
        item['sindicatos'] = [v for v in vinculos if v['contrato_id'] == item['id']]
    if alvo:
        lista = [i for i in lista if alvo in i['chave']
                 or any(alvo in parte for v in i['sindicatos'] for parte in v['busca'].split('|'))]
    return pagina(request, 'contratos.html', contratos=lista, q=q, menu='contratos')


@protegido
async def contrato(request):
    banco = request.app.state.banco
    cid = request.path_params.get('cid')
    with banco.conectar() as c:
        atual = c.um('SELECT * FROM contratos WHERE id = ?', (cid,)) if cid else None
        if cid and not atual:
            raise HTTPException(404, 'Contrato não encontrado.')
        sindicatos = c.todos('SELECT id, apelido, codigo_dominio FROM sindicatos ORDER BY apelido')
        marcados = {x['sindicato_id'] for x in c.todos(
            'SELECT sindicato_id FROM contrato_sindicato WHERE contrato_id = ?', (cid or 0,))}
    nome, erro, status = atual['nome'] if atual else '', '', 200
    if request.method == 'POST':
        form = await formulario(request)
        nome = d.limpar(form.get('nome'), 200)
        existentes = {s['id'] for s in sindicatos}
        marcados = {int(v) for v in form.getlist('sindicato') if str(v).isdigit()} & existentes
        if not d.chave(nome):
            erro = 'Dê um nome ao contrato.'
        elif not marcados:
            erro = 'Vincule pelo menos um sindicato.'
        else:
            with banco.conectar() as c:
                if c.um('SELECT id FROM contratos WHERE chave = ? AND id <> ?', (d.chave(nome), cid or 0)):
                    erro = 'Já existe um contrato com este nome.'
                else:
                    if cid:
                        c.executar('UPDATE contratos SET nome = ?, chave = ? WHERE id = ?',
                                   (nome, d.chave(nome), cid))
                        novo_id = cid
                    else:
                        novo_id = c.inserir('INSERT INTO contratos (nome, chave) VALUES (?, ?)',
                                            (nome, d.chave(nome)))
                    c.executar('DELETE FROM contrato_sindicato WHERE contrato_id = ?', (novo_id,))
                    for s in sorted(marcados):
                        c.executar('INSERT INTO contrato_sindicato (contrato_id, sindicato_id) VALUES (?, ?)',
                                   (novo_id, s))
            if not erro:
                request.session['ok'] = 'Contrato salvo.'
                return ir('/contratos')
        status = 400
    return pagina(request, 'contrato.html', status, atual=atual, nome=nome, sindicatos=sindicatos,
                  marcados=marcados, erro=erro, menu='contratos')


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
                if not scope.get('path', '').startswith('/static'):
                    extras.append((b'cache-control', b'no-store'))
                mensagem['headers'] = list(mensagem.get('headers', [])) + extras
            await send(mensagem)
        await self.app(scope, receive, enviar if scope['type'] == 'http' else send)


def criar_app(url=None, chave=None, admin=None, desenvolvimento=None):
    import asyncio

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
    banco = Banco(url)
    banco.criar_tabelas()
    usuario, senha = admin or (os.environ.get('ADMIN_USUARIO', ''), os.environ.get('ADMIN_SENHA', ''))
    with banco.conectar() as c:
        if not c.um('SELECT id FROM usuarios'):
            if not usuario or len(senha) < 10:
                raise RuntimeError('Primeiro acesso: defina ADMIN_USUARIO e ADMIN_SENHA (10+ caracteres).')
            c.executar('INSERT INTO usuarios (usuario, senha) VALUES (?, ?)',
                       (usuario.strip().lower(), gerar_hash(senha)))

    rotas = [
        Route('/', inicio), Route('/entrar', entrar, methods=['GET', 'POST']),
        Route('/sair', sair, methods=['POST']), Route('/saude', saude),
        Route('/sindicatos/novo', novo, methods=['GET', 'POST']),
        Route('/sindicatos/{sid:int}', painel),
        Route('/sindicatos/{sid:int}/importar', novo, methods=['GET', 'POST']),
        Route('/revisao/{token}', revisao, methods=['GET', 'POST']),
        Route('/convencoes/{cid:int}/editar', editar, methods=['GET', 'POST']),
        Route('/convencoes/{cid:int}/clausulas', clausulas),
        Route('/contratos', contratos),
        Route('/contratos/novo', contrato, methods=['GET', 'POST']),
        Route('/contratos/{cid:int}', contrato, methods=['GET', 'POST']),
        Mount('/static', StaticFiles(directory=PASTA / 'static'), name='static'),
    ]
    app = Starlette(
        routes=rotas, exception_handlers={HTTPException: erro_http},
        middleware=[Middleware(CabecalhosSeguros),
                    Middleware(SessionMiddleware, secret_key=chave, max_age=8 * 3600,
                               same_site='lax', https_only=not desenvolvimento)])
    app.state.banco = banco
    app.state.tentativas = Tentativas()
    app.state.fila = asyncio.Semaphore(1)
    return app
