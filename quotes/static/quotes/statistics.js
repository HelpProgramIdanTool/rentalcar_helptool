(() => {
  const filters = document.getElementById('statistics-filters');
  if (!filters) return;

  const page = filters.closest('.statistics-page');
  const selects = Array.from(filters.querySelectorAll('select'));

  window.setInterval(() => {
    if (document.visibilityState !== 'visible' ||
        page.contains(document.activeElement) ||
        page.querySelector('details[open]') ||
        selects.some(select => !select.selectedOptions[0]?.defaultSelected)) {
      return;
    }

    window.location.reload();
  }, 60_000);
})();
