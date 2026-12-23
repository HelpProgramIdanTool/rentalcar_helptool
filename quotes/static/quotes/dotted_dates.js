'use strict';
for (const field of document.querySelectorAll('input[data-dotted-date]')) {
  const picker = document.createElement('input');
  picker.type = 'date';
  if (picker.type !== 'date' || field.disabled || field.readOnly) continue;
  const wrap = document.createElement('span');
  wrap.className = 'dotted-date';
  const trigger = document.createElement('span');
  trigger.className = 'date-trigger';
  picker.setAttribute('aria-label', field.labels?.[0]?.textContent.trim() || field.placeholder);
  field.before(wrap);
  wrap.append(field, trigger);
  trigger.append(picker);
  const sync = () => {
    const parts = /^(\d{2})[.-](\d{2})[.-](\d{4})$/.exec(field.value.trim());
    picker.value = parts ? [parts[3], parts[2], parts[1]].join('-') : '';
  };
  sync();
  field.addEventListener('input', sync);
  field.form?.addEventListener('reset', () => setTimeout(sync));
  picker.addEventListener('click', () => {
    sync();
    try { picker.showPicker?.(); } catch (_) { /* Native picker remains available. */ }
  });
  picker.addEventListener('change', () => {
    field.value = picker.value.split('-').reverse().join('.');
    for (const type of ['input', 'change']) field.dispatchEvent(new Event(type, {bubbles:true}));
  });
}
