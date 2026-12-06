/* UI only. The server independently validates the selected driver declaration. */
(() => {
  document.querySelectorAll('[data-customer-driver]').forEach(group => {
    const flag = group.querySelector('[data-driver-exception]');
    const details = group.querySelector('[data-driver-details]');
    if (!flag || !details) return;
    const sync = () => {
      details.hidden = !flag.checked;
      details.querySelectorAll('input').forEach(input => {
        input.disabled = !flag.checked;
        input.required = flag.checked;
      });
    };
    flag.addEventListener('change', sync);
    sync();
  });
})();
