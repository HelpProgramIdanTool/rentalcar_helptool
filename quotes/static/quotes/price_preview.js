(() => {
  const status = document.getElementById('price-preview-status');
  if (!status) return;
  const form = status.closest('form');
  const fields = new Set(['suppliers','sub_agent','driver_count','driver_requirements','extra_choices','child_seat_quantity','young_driver_quantity','cross_border_requested','rental_country','local_rental_branch']);
  const relevant = name => name === 'transmission_filter' || name.startsWith('pickup_') || name.startsWith('return_') || fields.has(name);
  const groups = Array.from(form.querySelectorAll('input[name="vehicle_groups"]'), input => {
    const label = input.closest('label');
    const span = document.createElement('span');
    span.className = 'vehicle-price';
    label.append(span);
    return {input, label, span};
  });
  let timer, controller, version = 0;

  function syncSuppliers() {
    const gearbox = form.elements.transmission_filter?.value || 'ANY';
    const suppliers = new Map(Array.from(
      form.querySelectorAll('input[name="suppliers"]'), input => [input.value, input.checked && !input.disabled]
    ));
    let hasVisibleGroups = false;
    for (const {input, label} of groups) {
      const excluded = !suppliers.get(input.dataset.supplierId) ||
        (gearbox !== 'ANY' && input.dataset.transmission !== gearbox);
      const unavailable = label.dataset.availabilityHidden === '1';
      input.disabled = excluded || unavailable || label.dataset.classHidden === '1';
      label.hidden = input.disabled;
      if (excluded) input.checked = false;
      if (!label.hidden) hasVisibleGroups = true;
    }
    form.querySelectorAll('.vehicle-supplier, .vehicle-section').forEach(box => {
      box.hidden = !Array.from(box.querySelectorAll('input[name="vehicle_groups"]'))
        .some(input => !input.closest('label').hidden);
    });
    return hasVisibleGroups;
  }

  function renderPrices(prices) {
    for (const {input, label, span} of groups) {
      const price = prices[input.value];
      const hasPrice = price?.available === true && price.total != null;
      label.dataset.availabilityHidden = hasPrice ? '0' : '1';
      span.textContent = hasPrice ? ` (${price.total} ${price.currency})` : '';
      span.title = hasPrice ? 'Итого за весь срок с выбранными добавками, до ручной доплаты.' : '';
      if (price?.not_offered) input.checked = false;
    }
  }

  function schedule() {
    clearTimeout(timer);
    controller?.abort();
    const current = ++version;
    renderPrices({});
    syncSuppliers();
    status.textContent = 'Обновляю цены…';
    timer = setTimeout(() => update(current), 450);
  }
  async function update(current) {
    controller = new AbortController();
    const payload = new FormData();
    for (const [name, value] of new FormData(form)) {
      if (relevant(name) || name === 'csrfmiddlewaretoken') payload.append(name, value);
    }
    if (groups.some(({label}) => label.dataset.classHidden === '1')) {
      const visible = groups.filter(({label}) => label.dataset.classHidden !== '1');
      payload.set('preview_groups', visible.map(({input}) => input.value).join(','));
    }
    try {
      const response = await fetch(status.dataset.url, {method:'POST',body:payload,signal:controller.signal});
      const result = await response.json();
      if (current !== version) return;
      if (!response.ok) {
        const errors = Object.values(result.errors || {}).flat().map(error => error.message);
        status.textContent = errors.length ? 'Для расчёта: ' + [...new Set(errors)].join(' ') : 'Не удалось рассчитать цены.';
        return;
      }
      renderPrices(result.prices);
      form.dispatchEvent(new Event('pricingrendered'));
      if (syncSuppliers()) {
        status.textContent = `Цены за весь срок (${result.days} дн.), с выбранными добавками. Ручные доплаты — на следующем шаге.`;
      } else {
        const reasons = new Set(Object.values(result.prices)
          .filter(item => item.not_offered && item.reason).map(item => item.reason));
        status.textContent = [status.dataset.noPrices, ...reasons].join(' ');
      }
    } catch (error) {
      if (current !== version || error.name === 'AbortError') return;
      status.textContent = 'Не удалось обновить цены. Измените поле, чтобы повторить расчёт.';
    }
  }
  ['input','change'].forEach(event => form.addEventListener(event, e => {
    if (relevant(e.target.name || '')) schedule();
  }));
  form.addEventListener('pricingchange', schedule);
  schedule();
})();
