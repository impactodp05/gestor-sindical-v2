document.addEventListener('click', e => {
  const add = e.target.closest('[data-adicionar]');
  if (add) {
    const id = add.dataset.adicionar;
    document.querySelector(`#${id} tbody`).append(document.getElementById(`${id}-modelo`).content.cloneNode(true));
  }
  if (e.target.closest('[data-imprimir]')) window.print();
  const tirar = e.target.closest('[data-remover]');
  if (tirar) tirar.closest('tr').remove();
  const copiar = e.target.closest('[data-copiar]');
  if (copiar && navigator.clipboard) {
    navigator.clipboard.writeText(copiar.dataset.copiar).then(() => {
      const aviso = copiar.parentElement.querySelector('[data-copiado]');
      if (aviso) aviso.textContent = `CNPJ ${copiar.dataset.copiar} copiado. Cole no campo CNPJ da consulta do Mediador.`;
      else copiar.title = `CNPJ ${copiar.dataset.copiar} copiado`;
    }).catch(() => {});
  }
});
const sem = t => t.normalize('NFD').replace(/[̀-ͯ]/g, '').toLowerCase();
document.querySelectorAll('[data-filtra]').forEach(campo => campo.addEventListener('input', () => {
  const q = sem(campo.value);
  document.querySelectorAll(`#${campo.dataset.filtra} tbody tr`).forEach(tr => { tr.hidden = !sem(tr.textContent).includes(q); });
}));
// Página de benefícios do contrato: marcar ou desmarcar todos; Enter no filtro não salva.
document.querySelectorAll('[data-marcar]').forEach(b => b.addEventListener('click', () => {
  document.querySelectorAll('#itens-pagina tbody tr:not([hidden]) input[name=usa]').forEach(i => { i.checked = b.dataset.marcar === 'todos'; });
}));
document.querySelectorAll('[data-sem-enviar]').forEach(c => c.addEventListener('keydown', e => { if (e.key === 'Enter') e.preventDefault(); }));
// Enter num campo da revisão não deve salvar nem descartar sem querer.
document.querySelectorAll('form.revisao').forEach(f => f.addEventListener('keydown', e => {
  if (e.key === 'Enter' && e.target.tagName === 'INPUT') e.preventDefault();
}));
document.querySelectorAll('form[data-espera]').forEach(f => f.addEventListener('submit', () => {
  const b = f.querySelector('button[type=submit]');
  b.disabled = true; b.textContent = f.dataset.espera;
  if (f.dataset.fila !== undefined && !f.querySelector('.aviso-fila')) {
    const aviso = document.createElement('p');
    aviso.className = 'suave aviso-fila';
    aviso.textContent = 'Os PDFs são lidos um de cada vez. Se outra pessoa estiver importando, '
      + 'a leitura espera a vez dela: aguarde sem fechar a página.';
    b.after(aviso);
  }
}));

// Preenchimento automático: o servidor compara sem diferenciar maiúsculas e acentos.
document.querySelectorAll('input[data-sugerir]').forEach(campo => {
  const caixa = document.createElement('span');
  caixa.className = 'com-sugestoes';
  campo.before(caixa);
  const lista = document.createElement('ul');
  lista.className = 'sugestoes';
  lista.setAttribute('role', 'listbox');
  lista.hidden = true;
  caixa.append(campo, lista);
  campo.autocomplete = 'off';
  let espera, pedido = 0, atual = -1;
  const fechar = () => { lista.hidden = true; atual = -1; pedido++; clearTimeout(espera); };
  const escolher = texto => { campo.value = texto; fechar(); campo.form.requestSubmit(); };
  campo.addEventListener('input', () => {
    fechar();
    if (!campo.value.trim()) return;
    const meu = pedido;
    espera = setTimeout(async () => {
      const p = new URLSearchParams({ campo: campo.dataset.sugerir, q: campo.value, cid: campo.dataset.cid || '' });
      const r = await fetch(`/sugestoes?${p}`, { credentials: 'same-origin' });
      if (!r.ok || meu !== pedido) return;
      const itens = await r.json();
      lista.replaceChildren(...itens.map(texto => {
        const li = document.createElement('li');
        li.textContent = texto;
        li.setAttribute('role', 'option');
        li.addEventListener('mousedown', e => { e.preventDefault(); escolher(texto); });
        return li;
      }));
      lista.hidden = !itens.length;
    }, 150);
  });
  campo.addEventListener('keydown', e => {
    if (lista.hidden) return;
    const itens = [...lista.children];
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      atual = (atual + (e.key === 'ArrowDown' ? 1 : -1) + itens.length) % itens.length;
      itens.forEach((li, i) => li.classList.toggle('ativo', i === atual));
    } else if (e.key === 'Enter' && atual >= 0) {
      e.preventDefault();
      escolher(itens[atual].textContent);
    } else if (e.key === 'Escape') {
      fechar();
    }
  });
  campo.addEventListener('blur', fechar);
});

// Tabela que cabe na largura rola junto com a página, e o cabeçalho acompanha.
const ajustarTabelas = () => document.querySelectorAll('.rolagem').forEach(caixa => {
  const tabela = caixa.querySelector('table');
  if (!tabela || !caixa.clientWidth) return;
  caixa.classList.remove('cabe');
  const estilo = getComputedStyle(caixa);
  const livre = caixa.clientWidth - parseFloat(estilo.paddingLeft) - parseFloat(estilo.paddingRight);
  caixa.classList.toggle('cabe', tabela.offsetWidth <= livre + 1);
});
ajustarTabelas();
window.addEventListener('load', ajustarTabelas);
window.addEventListener('resize', ajustarTabelas);
document.addEventListener('toggle', ajustarTabelas, true);
// Trocar o relatório já mostra os filtros dele.
document.querySelectorAll('select[data-envia]').forEach(s => s.addEventListener('change', () => s.form.requestSubmit()));

// Abas: sem JavaScript, todas as seções continuam visíveis.
document.querySelectorAll('[data-abas]').forEach(area => {
  const secoes = [...area.querySelectorAll('[data-aba]')];
  const nomes = [...new Set(secoes.map(s => s.dataset.aba))];
  const barra = document.createElement('div');
  barra.className = 'abas';
  barra.setAttribute('role', 'tablist');
  const chave = nome => sem(nome).replace(/[^a-z]+/g, '-');
  const mostrar = nome => {
    secoes.forEach(s => { s.hidden = s.dataset.aba !== nome; });
    [...barra.children].forEach(b => b.setAttribute('aria-selected', b.textContent === nome));
    ajustarTabelas();
  };
  nomes.forEach(nome => {
    const botao = document.createElement('button');
    botao.type = 'button';
    botao.setAttribute('role', 'tab');
    botao.textContent = nome;
    botao.addEventListener('click', () => { history.replaceState(null, '', `#${chave(nome)}`); mostrar(nome); });
    barra.append(botao);
  });
  area.prepend(barra);
  mostrar(nomes.find(n => `#${chave(n)}` === location.hash) || nomes[0]);
});

// Marcar ou desmarcar de uma vez as caixas do mesmo formulário.
document.querySelectorAll('input[data-marca-todos]').forEach(todos => todos.addEventListener('change', () => {
  todos.form.querySelectorAll(`input[name="${todos.dataset.marcaTodos}"]`).forEach(c => { c.checked = todos.checked; });
}));

// Meses do desconto e 13º: a seleção da linha é gravada num campo escondido dela.
document.addEventListener('change', e => {
  const alvo = e.target.closest('.meses input[type=checkbox], .decimo select');
  if (!alvo) return;
  const linha = alvo.closest('tr');
  const meses = [...linha.querySelectorAll('input[data-mes]')];
  const todos = linha.querySelector('input[data-mes-todos]');
  if (alvo === todos) meses.forEach(c => { c.checked = todos.checked; });
  todos.checked = meses.every(c => c.checked);
  const doAno = todos.checked ? ['Todos os meses'] : meses.filter(c => c.checked).map(c => c.dataset.texto);
  const parcela = linha.querySelector('select[data-parcela]');
  parcela.hidden = linha.querySelector('select[data-decimo]').value !== 'sim';
  const nomes = [...parcela.options].filter(o => o.dataset.texto);
  const decimo = parcela.hidden ? [] : nomes.filter(o => parcela.value.split(',').includes(o.value)).map(o => o.dataset.texto);
  linha.querySelector('.meses input[type=hidden]').value = [...doAno, ...decimo].join(', ');
  linha.querySelector('.meses summary').textContent = doAno.join(', ') || 'Escolher';
});

// Voltar: usa o histórico do navegador, menos quando a tela anterior era um formulário já concluído.
// Nesses casos, e em aba nova, vai ao nível de cima mostrado no caminho.
document.querySelectorAll('a[data-voltar]').forEach(link => {
  const niveis = document.querySelectorAll('.trilha a');
  if (niveis.length) link.href = niveis[niveis.length - 1].href;
  link.addEventListener('click', e => {
    if (!document.referrer || history.length < 2) return;
    const antes = new URL(document.referrer);
    const formulario = /^\/(revisao|aditivos|entrar)|^\/postos\/|\/(editar|atualizar|importar|manual|excluir|novo|aditivo)$/;
    if (antes.origin !== location.origin || antes.href === location.href || formulario.test(antes.pathname)) return;
    e.preventDefault();
    history.back();
  });
});

// Configurações: a prévia do logotipo acompanha o tamanho escolhido.
document.querySelectorAll('input[data-tamanho-logo]').forEach(opcao => opcao.addEventListener('change', () => {
  const previa = document.getElementById('previa-logo');
  if (previa) previa.className = 'logo-empresa ' + opcao.value;
}));

// Menu recolhível no celular.
document.querySelectorAll('[data-menu]').forEach(b => b.addEventListener('click', () => {
  const nav = b.closest('.lateral');
  b.setAttribute('aria-expanded', nav.classList.toggle('aberto'));
}));
// Em telas estreitas as tabelas viram fichas: cada célula leva o nome da coluna.
document.querySelectorAll('main table').forEach(t => {
  const cab = t.tHead && t.tHead.rows[0];
  if (!cab) return;
  const nomes = [...cab.cells].flatMap(c => Array(c.colSpan).fill(c.textContent.trim()));
  const rotular = tr => { let i = 0; [...tr.cells].forEach(td => { const n = nomes[i]; if (n && !td.hasAttribute('colspan')) td.dataset.rotulo = n; i += td.colSpan; }); };
  [...t.tBodies].forEach(b => [...b.rows].forEach(rotular));
  t.classList.add('empilha');
  // Linhas acrescentadas depois (Adicionar benefício etc.) também recebem os rótulos.
  t.tBodies[0] && new MutationObserver(m => m.forEach(x => x.addedNodes.forEach(n => n.tagName === 'TR' && rotular(n)))).observe(t.tBodies[0], { childList: true });
});
// Abas que mantêm os filtros comuns (sindicato, UF, município), mesmo os ainda não pesquisados.
document.querySelectorAll('a[data-leva-filtros]').forEach(a => a.addEventListener('click', e => {
  const url = new URL(a.href);
  a.dataset.levaFiltros.split(' ').forEach(n => {
    const campo = a.closest('form') && a.closest('form').elements[n];
    if (!campo) return;
    if (campo.value) url.searchParams.set(n, campo.value); else url.searchParams.delete(n);
  });
  e.preventDefault();
  location.href = url.toString();
}));
// Revisão da CCT: "Ver" mostra a cláusula num painel ao lado, sem sair do item que está sendo conferido.
(() => {
  const painel = document.getElementById('painel-clausula');
  if (!painel) return;
  const titulo = painel.querySelector('[data-painel-titulo]'), texto = painel.querySelector('[data-painel-texto]');
  const lista = painel.querySelector('[data-painel-lista]');
  let origem = null;
  const fechar = () => { painel.hidden = true; if (origem) origem.focus(); };
  document.addEventListener('click', e => {
    const b = e.target.closest('[data-abrir-clausula]');
    if (b) {
      const campo = b.parentElement.querySelector('input');
      const n = campo ? campo.value.trim() : '';
      const alvo = n && document.getElementById('clausula-' + n);
      if (!alvo) { b.textContent = n ? 'Não achei' : 'Sem nº'; setTimeout(() => { b.textContent = 'Ver'; }, 1800); return; }
      titulo.textContent = alvo.dataset.titulo;
      texto.textContent = alvo.querySelector('p.texto').textContent;
      lista.href = '#clausula-' + n;
      origem = b;
      painel.hidden = false;
      painel.scrollTop = 0;
      painel.querySelector('[data-fechar-painel]').focus();
      return;
    }
    if (e.target.closest('[data-fechar-painel]')) fechar();
    const ir = e.target.closest('[data-painel-lista]');
    if (ir) { const d = document.querySelector(ir.getAttribute('href')); if (d) d.open = true; painel.hidden = true; }
  });
  document.addEventListener('keydown', e => { if (e.key === 'Escape' && !painel.hidden) fechar(); });
})();
// Campos de texto longo crescem enquanto são editados e voltam a uma linha depois.
document.addEventListener('focusin', e => {
  const t = e.target.closest('textarea[data-cresce]');
  if (t) { t.style.height = 'auto'; t.style.height = Math.max(t.scrollHeight + 2, 38) + 'px'; }
});
document.addEventListener('input', e => {
  const t = e.target.closest('textarea[data-cresce]');
  if (t) { t.style.height = 'auto'; t.style.height = (t.scrollHeight + 2) + 'px'; }
  const c = e.target.closest('.editor input');
  if (c) c.title = c.value;
});
document.addEventListener('focusout', e => { const t = e.target.closest('textarea[data-cresce]'); if (t) t.style.height = ''; });
// O texto inteiro aparece ao passar o mouse sobre um campo cortado.
document.querySelectorAll('.editor input:not([type]), .editor input[type=text], .editor textarea').forEach(c => { if (c.value) c.title = c.value; });
// Próximo item marcado "Conferir".
(() => {
  const botao = document.querySelector('[data-proximo-conferir]');
  if (!botao) return;
  const linhas = () => [...document.querySelectorAll('tr.a-conferir')];
  const total = botao.querySelector('[data-total-conferir]');
  let i = -1;
  const atualizar = () => { const n = String(linhas().length); if (total.textContent !== n) total.textContent = n; botao.hidden = n === '0'; };
  atualizar();
  // Só as tabelas da revisão: linhas removidas ou acrescentadas mudam a contagem.
  document.querySelectorAll('.editor tbody').forEach(t => new MutationObserver(atualizar).observe(t, { childList: true }));
  botao.addEventListener('click', () => {
    const l = linhas();
    if (!l.length) return;
    i = (i + 1) % l.length;
    const tr = l[i];
    const caixa = tr.closest('details');
    if (caixa) caixa.open = true;
    tr.scrollIntoView({ behavior: 'smooth', block: 'center' });
    tr.classList.add('realcada');
    setTimeout(() => tr.classList.remove('realcada'), 1800);
    const campo = tr.querySelector('input,select,textarea');
    if (campo) campo.focus({ preventScroll: true });
  });
})();
// Procurar nas cláusulas lidas.
document.querySelectorAll('[data-filtrar-clausulas]').forEach(campo => {
  const secao = campo.closest('section');
  const itens = [...secao.querySelectorAll(':scope > details')];
  const total = secao.querySelector('[data-filtro-total]');
  const tirar = t => t.normalize('NFD').replace(/[̀-ͯ]/g, '').toLowerCase();
  campo.addEventListener('input', () => {
    const q = tirar(campo.value.trim());
    let n = 0;
    itens.forEach(d => { const ok = !q || tirar(d.textContent).includes(q); d.hidden = !ok; if (ok) n++; d.open = !!q && ok && n <= 3; });
    total.textContent = q ? `${n} de ${itens.length}` : '';
  });
});
// Benefício: o campo dos meses só aparece quando o pagamento não é todo mês.
document.addEventListener('change', e => {
  const pago = e.target.closest('[data-pago]');
  if (!pago) return;
  const meses = pago.parentElement.querySelector('[data-meses]');
  if (meses) meses.hidden = !['semestral', 'anual', 'data'].includes(pago.value);
});
