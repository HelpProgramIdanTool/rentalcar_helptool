(function () {
  'use strict';
  function setup() {
    const form = document.getElementById('prcRequestForm') || document.getElementById('rental');
    if (!form) return;
    const catalog = window.PRC_PROGRAM_LOCATIONS;
    const english = !!form.closest('[lang="en"]') || document.documentElement.lang.startsWith('en');
    const words = catalog?.wording?.[english ? 'English' : 'Hebrew'];
    if (!catalog || !words || !Array.isArray(catalog.cities)) {
      // Do not silently fall back to an old, separately maintained city list.
      const notice = document.createElement('p'); notice.setAttribute('role', 'alert');
      notice.textContent = english ? 'Location choices are temporarily unavailable. Please reload this page.' : 'רשימת המקומות אינה זמינה כרגע. יש לטעון מחדש את הדף.';
      form.prepend(notice);
      form.querySelectorAll('button[type="submit"],#next').forEach(button => { button.disabled = true; });
      form.addEventListener('submit', event => { event.preventDefault(); event.stopImmediatePropagation(); }, true);
      return;
    }
    const option = (label, value) => new Option(label, value);
    const fill = (select, current) => {
      select.replaceChildren(option(words.choose, ''), option(words.other, 'OTHER'),
        ...catalog.cities.map(city => option(english ? city.value : city.label, city.value)));
      select.value = [...select.options].some(o => o.value === current) ? current : '';
    };
    if (form.id === 'rental') {
      for (const side of ['pickup', 'return']) {
        const city = form.elements[side + 'City']; fill(city, city.value);
        const service = form.elements[side + 'Place'];
        for (const entry of [...service.options]) if (words[entry.value]) entry.textContent = words[entry.value];
        city.dispatchEvent(new Event('change', {bubbles: true}));
      }
      return;
    }
    for (const side of ['pickup', 'dropoff']) {
      const original = form.elements[side + '_city'];
      const place = form.elements[side + '_place'];
      if (!original || !place) continue;
      // Preserve the original element: the existing form controller holds references to it.
      const select = document.createElement('select'); select.id = original.id + '_choices';
      select.name = 'prc_' + side + '_selection'; select.required = true;
      const detail = document.createElement('input'); detail.name = 'prc_' + side + '_other';
      detail.id = original.id + '_other'; detail.minLength = 3; detail.maxLength = 200;
      const detailLabel = document.createElement('label'); detailLabel.htmlFor = detail.id;
      detailLabel.append(document.createTextNode(words.details), detail);
      const previous = original.value;
      fill(select, previous);
      if (previous && !catalog.cities.some(city => city.value === previous)) { select.value = 'OTHER'; detail.value = previous; }
      original.type = 'hidden'; original.required = false;
      original.after(select, detailLabel);
      const label = form.querySelector('label[for="' + original.id + '"]'); if (label) label.htmlFor = select.id;
      const sync = () => {
        detailLabel.hidden = select.value !== 'OTHER'; detail.required = select.value === 'OTHER'; detail.disabled = select.value !== 'OTHER';
        detailLabel.style.display = select.value === 'OTHER' ? 'block' : 'none';
        original.value = select.value === 'OTHER' ? detail.value.trim() : select.value;
        original.dispatchEvent(new Event('input', {bubbles: true}));
        original.dispatchEvent(new Event('change', {bubbles: true}));
      };
      select.addEventListener('change', sync); detail.addEventListener('input', sync); sync();
      const service = document.createElement('input'); service.type = 'hidden'; service.name = 'prc_' + side + '_service';
      place.after(service);
      // The native handler expects its original Hebrew values; display labels can be English.
      const originalOptions = [...place.options].filter(entry => entry.value);
      const mapping = {AIRPORT: originalOptions[0]?.value, CITY_BRANCH: originalOptions[1]?.value, ADDRESS: originalOptions[2]?.value};
      const old = place.value;
      place.replaceChildren(option(words.choose, ''), ...catalog.services.map(code => option(words[code], mapping[code])));
      place.value = old;
      const syncService = () => { service.value = Object.keys(mapping).find(code => mapping[code] === place.value) || ''; };
      place.addEventListener('change', syncService); syncService();
      for (const field of [select, detail, place]) field.style.cssText += ';width:100%;min-height:48px;font:inherit;color:#163247;background:#fff;';
    }
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', setup); else setup();
})();
