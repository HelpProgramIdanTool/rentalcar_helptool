(function () {
  'use strict';
  function mount() {
    if (document.getElementById('prc-mobile-header')) return;
    var english = document.querySelector('.prc-english-header');
    var original = english || document.querySelector('.et-l--header');
    if (!original) return;
    var source = original.querySelector(english ? '.prc-nav-list' : '.et_pb_menu_0_tb_header .et-menu');
    var languages = original.querySelector('.prc-language-switcher');
    if (!source || !languages) return;
    var quote = Array.from(source.querySelectorAll('a')).find(function (a) {
      return /\/(?:request-form|english\/request-quote)\/?$/.test(new URL(a.href, location.href).pathname);
    });
    var locale = english ? 'en' : 'he';
    var labels = (window.prcHeaderLabels || {})[locale];
    if (!quote || !labels) return;
    var header = document.createElement('header');
    header.id = 'prc-mobile-header';
    header.dir = english ? 'ltr' : 'rtl';
    var top = document.createElement('div'); top.className = 'prc-mobile-top';
    var brand = document.createElement('a'); brand.className = 'prc-mobile-brand';
    var existingBrand = original.querySelector('.prc-english-brand');
    brand.href = existingBrand ? existingBrand.href : new URL('/', location.href).href;
    brand.setAttribute('aria-label', labels.home);
    var image = original.querySelector('.et_pb_image img');
    if (image) { var logo = image.cloneNode(true); logo.removeAttribute('srcset'); logo.alt = ''; brand.appendChild(logo); }
    else brand.textContent = existingBrand ? existingBrand.textContent : document.title.split('|').pop().trim();
    top.appendChild(brand);
    var switcher = languages.cloneNode(true);
    switcher.classList.remove('prc-mobile-language-switcher');
    top.appendChild(switcher); header.appendChild(top);
    var actions = document.createElement('div'); actions.className = 'prc-mobile-actions';
    var cta = quote.cloneNode(true); cta.removeAttribute('id'); cta.className = 'prc-header-quote';
    actions.appendChild(cta);
    var toggle = document.createElement('button'); toggle.type = 'button';
    toggle.className = 'prc-menu-toggle'; toggle.textContent = '☰ ' + labels.menu;
    toggle.setAttribute('aria-expanded', 'false'); toggle.setAttribute('aria-controls', 'prc-mobile-nav');
    actions.appendChild(toggle); header.appendChild(actions);
    var panel = document.createElement('nav'); panel.id = 'prc-mobile-nav';
    panel.setAttribute('aria-label', labels.navigation); panel.hidden = true;
    var list = source.cloneNode(true);
    list.removeAttribute('id'); list.className = 'prc-mobile-links';
    list.querySelectorAll('[id]').forEach(function (node) { node.removeAttribute('id'); });
    list.querySelectorAll('.prc-language-menu').forEach(function (node) { node.remove(); });
    list.querySelectorAll('li').forEach(function (item) {
      var children = Array.from(item.children);
      var link = children.find(function (node) { return node.tagName === 'A'; });
      var sub = children.find(function (node) { return node.tagName === 'UL'; });
      if (!link || !sub) return;
      var details = document.createElement('details'); var summary = document.createElement('summary');
      summary.textContent = link.textContent;
      // Keep the parent destination available as well as its child links.
      var overview = document.createElement('li'); overview.appendChild(link.cloneNode(true));
      sub.insertBefore(overview, sub.firstChild); details.appendChild(summary); details.appendChild(sub);
      item.replaceChildren(details);
    });
    panel.appendChild(list); header.appendChild(panel);
    original.parentNode.insertBefore(header, original);
    document.body.classList.add('prc-responsive-header-ready');
    function close(focus) {
      panel.hidden = true; toggle.setAttribute('aria-expanded', 'false');
      panel.querySelectorAll('details[open]').forEach(function (node) { node.open = false; });
      if (focus) toggle.focus();
    }
    toggle.addEventListener('click', function () {
      panel.hidden = !panel.hidden; toggle.setAttribute('aria-expanded', String(!panel.hidden));
    });
    document.addEventListener('keydown', function (event) { if (event.key === 'Escape' && !panel.hidden) close(true); });
    document.addEventListener('click', function (event) { if (!header.contains(event.target)) close(false); });
    panel.addEventListener('click', function (event) { if (event.target.closest('a')) close(false); });
    window.addEventListener('resize', function () { if (window.innerWidth > 1100) close(false); });
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', mount);
  else mount();
  window.addEventListener('load', mount);
}());
