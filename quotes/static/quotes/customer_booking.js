/* UI only. The server independently validates the selected driver declaration. */
(() => {
  const count = document.querySelector('[data-driver-count]');
  document.querySelectorAll('[data-customer-driver]').forEach(group => {
    const flag = group.querySelector('[data-driver-exception]');
    const details = group.querySelector('[data-driver-details]');
    if (!flag || !details) return;
    const sync = () => {
      const active = !count || Number(group.dataset.customerDriver) <= Number(count.value);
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
    count?.addEventListener('change', sync);
    sync();
  });
})();
