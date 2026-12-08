document.addEventListener('click', e => {
  const add = e.target.closest('[data-adicionar]');
  if (add) {
    const id = add.dataset.adicionar;
    document.querySelector(`#${id} tbody`).append(document.getElementById(`${id}-modelo`).content.cloneNode(true));
  }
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
