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
  // The existing homepage signature has a fixed 760px inset. Preserve its words,
  // but give its three lines independent typography and a responsive position.
  const signature = document.querySelector('body.home #main-content p[data-start="1869"][style*="760px"]');
  if (signature) {
    const lines = Array.from(signature.childNodes).map(node => node.textContent.trim()).filter(Boolean);
    if (lines.length === 3) {
      const spans = lines.map((line, index) => {
        const span = document.createElement('span');
        span.className = ['gip-signature-message', 'gip-signature-greeting', 'gip-signature-team'][index];
        span.textContent = line;
        return span;
      });
      signature.replaceChildren(...spans);
      signature.classList.add('gip-association-signature');
    }
  }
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
