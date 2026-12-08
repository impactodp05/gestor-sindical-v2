document.addEventListener('click', e => {
  const add = e.target.closest('[data-adicionar]');
  if (add) {
    const id = add.dataset.adicionar;
    document.querySelector(`#${id} tbody`).append(document.getElementById(`${id}-modelo`).content.cloneNode(true));
  }
  if (e.target.closest('[data-imprimir]')) window.print();
  const tirar = e.target.closest('[data-remover]');
  if (tirar) tirar.closest('tr').remove();
});
const sem = t => t.normalize('NFD').replace(/[̀-ͯ]/g, '').toLowerCase();
document.querySelectorAll('[data-filtra]').forEach(campo => campo.addEventListener('input', () => {
  const q = sem(campo.value);
  document.querySelectorAll(`#${campo.dataset.filtra} tbody tr`).forEach(tr => { tr.hidden = !sem(tr.textContent).includes(q); });
}));
// Enter num campo da revisão não deve salvar nem descartar sem querer.
document.querySelectorAll('form.revisao').forEach(f => f.addEventListener('keydown', e => {
  if (e.key === 'Enter' && e.target.tagName === 'INPUT') e.preventDefault();
}));
document.querySelectorAll('form[data-espera]').forEach(f => f.addEventListener('submit', () => {
  const b = f.querySelector('button[type=submit]');
  b.disabled = true; b.textContent = f.dataset.espera;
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
    secoes.forEach(s => s.classList.remove('sob-aba'));
    secoes.find(s => !s.hidden)?.classList.add('sob-aba');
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
  linha.querySelector('.meses summary').textContent = doAno.join(', ') || 'Selecionar meses';
});

// Indicadores do início: um painel de detalhe por vez, abaixo dos quatro cartões.
document.querySelectorAll('button[data-painel]').forEach(botao => botao.addEventListener('click', () => {
  const abrir = botao.getAttribute('aria-expanded') !== 'true';
  document.querySelectorAll('button[data-painel]').forEach(b => {
    const este = b === botao && abrir;
    b.setAttribute('aria-expanded', este);
    document.getElementById(b.dataset.painel).hidden = !este;
  });
  ajustarTabelas();
}));

// Campo de arquivo com botão e nome do arquivo; sem JavaScript, fica o campo comum.
document.querySelectorAll('input[type=file]').forEach(campo => {
  const caixa = document.createElement('span');
  caixa.className = 'arquivo';
  const botao = document.createElement('span');
  botao.className = 'escolher';
  botao.setAttribute('aria-hidden', 'true');
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  const traco = document.createElementNS('http://www.w3.org/2000/svg', 'path');
  traco.setAttribute('d', 'M12 16V4m0 0L7 9m5-5 5 5M4 16v3a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-3');
  svg.append(traco);
  botao.append(svg, 'Escolher arquivo');
  const nome = document.createElement('span');
  nome.className = 'nome';
  nome.setAttribute('aria-live', 'polite');
  const mostrar = () => {
    nome.textContent = campo.files[0]?.name || 'Nenhum arquivo selecionado';
    caixa.classList.toggle('cheio', campo.files.length > 0);
  };
  campo.before(caixa);
  caixa.append(botao, nome, campo);
  campo.addEventListener('change', mostrar);
  mostrar();
});
