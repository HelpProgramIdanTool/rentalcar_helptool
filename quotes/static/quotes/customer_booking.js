/* UI only. The server independently validates the selected driver declaration. */
(() => {
  for (const stepper of document.querySelectorAll('[data-stepper]')) {
    const input = stepper.querySelector('input');
    const [minus, plus] = stepper.querySelectorAll('button');
    const update = () => {
      minus.disabled = input.valueAsNumber <= Number(input.min);
      plus.disabled = input.valueAsNumber >= Number(input.max);
    };
    for (const button of [minus, plus]) {
      button.hidden = false;
      button.addEventListener('click', () => {
        if (button === plus) input.stepUp();
        else input.stepDown();
        input.dispatchEvent(new Event('input', { bubbles: true }));
      });
    }
    input.addEventListener('input', update);
    update();
  }
  const count = document.querySelector('[data-driver-count]');
  document.querySelectorAll('[data-customer-driver]').forEach(group => {
    const flag = group.querySelector('[data-driver-exception]');
    const details = group.querySelector('[data-driver-details]');
    if (!flag || !details) return;
    const sync = () => {
      const active = !count || Number(group.dataset.customerDriver) <= (Number(count.value) || 1);
      group.hidden = !active;
      const name = group.querySelector('[data-driver-name]');
      name.disabled = !active; name.required = active; flag.disabled = !active;
      details.hidden = !active || !flag.checked;
      details.querySelectorAll('input').forEach(input => {
        input.disabled = !active || !flag.checked;
        input.required = active && flag.checked;
      });
    };
    flag.addEventListener('change', sync);
    count?.addEventListener('input', sync);
    count?.addEventListener('change', sync);
    sync();
  });
  document.querySelectorAll('[data-customer-seat]').forEach(group => {
    const fields = [...group.querySelectorAll('[data-seat-detail]')];
    if (!fields.length) return;
    const sync = () => fields[0].setCustomValidity(fields.some(field => field.value.trim() !== '') ? '' : group.dataset.seatRequired);
    fields.forEach(field => field.addEventListener('input', sync));
    sync();
  });
  document.querySelectorAll('[data-booking-flight]').forEach(group => {
    const toggle = group.querySelector('[data-no-flight]');
    const entry = group.querySelector('[data-flight-entry]');
    const input = group.querySelector('[data-flight-number]');
    const sync = () => {
      entry.hidden = toggle.checked;
      input.disabled = toggle.checked;
      input.required = !toggle.checked;
    };
    toggle.addEventListener('change', sync);
    sync();
  });
})();
