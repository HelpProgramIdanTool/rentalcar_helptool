(() => {
  const form = document.getElementById('amendment-estimate-form');
  if (!form) return;

  const result = document.getElementById('amendment-estimate-result');
  const submit = form.querySelector('button[type="submit"]');
  let timer, controller, revision = 0;
  submit.closest('p').hidden = true;

  function enableCopy() {
    const copy = result.querySelector('[data-copy-amendment]');
    if (copy) copy.hidden = false;
  }

  async function recalculate(current) {
    controller = new AbortController();
    try {
      const response = await fetch(form.action, {
        method: 'POST',
        body: new FormData(form),
        headers: {'X-Amendment-Estimate': '1'},
        signal: controller.signal,
      });
      if (!response.ok || response.redirected) throw new Error('Estimate request failed');
      const markup = await response.text();
      if (current !== revision) return;
      result.innerHTML = markup;
      enableCopy();
    } catch (error) {
      if (current !== revision || error.name === 'AbortError') return;
      result.textContent = form.dataset.error;
      submit.closest('p').hidden = false;
    }
  }

  function schedule(delay) {
    clearTimeout(timer);
    controller?.abort();
    const current = ++revision;
    result.textContent = '';
    if (!form.matches(':valid')) return;
    result.textContent = form.dataset.loading;
    timer = setTimeout(() => recalculate(current), delay);
  }

  form.addEventListener('input', () => schedule(350));
  form.addEventListener('submit', event => {
    event.preventDefault();
    schedule(0);
  });
  result.addEventListener('click', async event => {
    if (!event.target.closest('[data-copy-amendment]')) return;
    const reply = result.querySelector('#amendment-reply');
    const status = result.querySelector('[data-copy-status]');
    try {
      await navigator.clipboard.writeText(reply.value);
      status.textContent = form.dataset.copied;
    } catch {
      reply.focus();
      reply.select();
      status.textContent = form.dataset.copyFallback;
    }
  });
  enableCopy();
})();
