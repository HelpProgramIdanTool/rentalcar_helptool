(function () {
  const shell = document.getElementById('gip-site-shell');
  const footer = document.getElementById('gip-footer');
  const page = document.getElementById('page-container');
  if (!shell || !footer || !page) return;
  page.before(shell);
  page.after(footer);
  shell.hidden = false;
  footer.hidden = false;
  document.body.classList.add('gip-design-ready');
  const toggle = shell.querySelector('.gip-menu-toggle');
  const navigation = shell.querySelector('.gip-navigation');
  function close() { toggle.setAttribute('aria-expanded', 'false'); navigation.classList.remove('is-open'); }
  toggle.addEventListener('click', () => {
    const open = toggle.getAttribute('aria-expanded') !== 'true';
    toggle.setAttribute('aria-expanded', String(open));
    navigation.classList.toggle('is-open', open);
  });
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape' && toggle.getAttribute('aria-expanded') === 'true') { close(); toggle.focus(); }
  });
  document.addEventListener('click', event => { if (!shell.contains(event.target)) close(); });
  navigation.addEventListener('click', event => { if (event.target.closest('a')) close(); });
  window.addEventListener('resize', () => { if (window.innerWidth > 1080) close(); });
  shell.querySelectorAll('.gip-navigation a').forEach(link => {
    if (new URL(link.href, location.href).pathname.replace(/\/$/, '') === location.pathname.replace(/\/$/, '')) {
      link.setAttribute('aria-current', 'page');
    }
  });
}());
