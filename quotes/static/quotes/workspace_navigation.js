(() => {
  const menu = document.querySelector('.app-menu');
  const toggle = menu?.querySelector('.app-menu-toggle');
  if (!toggle) return;
  const setOpen = open => {
    menu.classList.toggle('is-open', open);
    toggle.setAttribute('aria-expanded', String(open));
  };
  toggle.addEventListener('click', () => setOpen(toggle.getAttribute('aria-expanded') !== 'true'));
  menu.addEventListener('keydown', event => {
    if (event.key === 'Escape' && menu.classList.contains('is-open')) {
      setOpen(false);
      toggle.focus();
    }
  });
  menu.classList.add('has-navigation-js');
})();
