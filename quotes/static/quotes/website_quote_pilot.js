const rentalForm = document.querySelector('#rental-form');
const quoteSelection = document.querySelector('#quote-selection');
if (quoteSelection) {
  const tip = quoteSelection.querySelector('.selection-tip');
  const initial = tip.textContent;
  const booking = quoteSelection.querySelector('.booking-path');
  const syncPaths = () => {
    const count = quoteSelection.querySelectorAll('[name="selected_options"]:checked').length;
    booking.querySelector('button').disabled = count !== 1;
    booking.querySelector('[data-booking-next]').hidden = count > 1;
    booking.querySelector('[data-booking-locked]').hidden = count <= 1;
    tip.textContent = count > 1 ? tip.dataset.multiple : count === 1 ? tip.dataset.single : initial;
  };
  quoteSelection.addEventListener('change', syncPaths);
  window.addEventListener('pageshow', syncPaths);
  syncPaths();
}


if (rentalForm) {
  const pickupCity = rentalForm.elements.pickup_city;
  const pickupPayment = rentalForm.querySelector('[data-pickup-payment]');
  const prepaidCities = new Set(JSON.parse(document.getElementById('prepaid-pickup-cities').textContent));
  const syncPayment = () => { pickupPayment.hidden = !prepaidCities.has(pickupCity.value); };
  pickupCity.addEventListener('change', syncPayment);
  syncPayment();

  const dialog = document.querySelector('#rental-calendar');
  const pickup = rentalForm.elements.pickup_date;
  const dropoff = rentalForm.elements.return_date;
  const days = dialog.querySelector('.calendar-days');
  const [previous, next] = dialog.querySelectorAll('.calendar-month button');
  const locale = document.documentElement.lang === 'he' ? 'he-IL' : 'en-GB';
  const firstDay = locale === 'he-IL' ? 0 : 1;
  const monthLabel = new Intl.DateTimeFormat(locale, {month: 'long', year: 'numeric'});
  const dayLabel = new Intl.DateTimeFormat(locale, {dateStyle: 'full'});
  const weekday = new Intl.DateTimeFormat(locale, {weekday: 'short'});
  // Local calendar dates only. Avoid timezone shifts when comparing rental days.
  const pad = number => String(number).padStart(2, '0');
  const iso = date => [date.getFullYear(), pad(date.getMonth()+1), pad(date.getDate())].join('-');
  const selected = field => field.value.split('.').reverse().join('-');
  let active, minimum, month;
  for (let i = 0; i < 7; i++) {
    const label = document.createElement('span');
    label.textContent = weekday.format(new Date(2023, 0, 1 + firstDay + i));
    dialog.querySelector('.calendar-week').append(label);
  }

  function setDate(field, value) {
    field.value = value.split('-').reverse().join('.');
    for (const type of ['input', 'change']) field.dispatchEvent(new Event(type, {bubbles: true}));
  }

  function renderMonth() {
    days.replaceChildren();
    dialog.querySelector('.calendar-month strong').textContent = monthLabel.format(month);
    previous.disabled = iso(month) <= minimum;
    const offset = (month.getDay() - firstDay + 7) % 7;
    const date = new Date(month);
    while (date.getMonth() === month.getMonth()) {
      const button = document.createElement('button');
      button.type = 'button';
      button.textContent = date.getDate();
      button.dataset.date = iso(date);
      button.disabled = button.dataset.date < minimum;
      button.setAttribute('aria-label', dayLabel.format(date));
      button.setAttribute('aria-pressed', button.dataset.date === selected(active));
      if (button.dataset.date === dialog.dataset.today) button.setAttribute('aria-current', 'date');
      if (date.getDate() === 1) button.style.gridColumnStart = offset + 1;
      days.append(button);
      date.setDate(date.getDate() + 1);
    }
  }

  function openCalendar(field) {
    active = field;
    minimum = dialog.dataset.today;
    if (field === dropoff && selected(pickup) > minimum) minimum = selected(pickup);
    const start = selected(field) >= minimum ? selected(field) : minimum;
    month = new Date(start.slice(0, 7) + '-01T12:00');
    if (Number.isNaN(month.getTime())) month = new Date(dialog.dataset.today.slice(0, 7) + '-01T12:00');
    dialog.querySelector('#calendar-title').textContent = field.labels[0].textContent;
    renderMonth();
    dialog.showModal();
    (days.querySelector('[aria-pressed="true"]:enabled') || days.querySelector(':enabled')).focus();
  }

  for (const field of [pickup, dropoff]) {
    field.addEventListener('click', () => openCalendar(field));
    field.addEventListener('keydown', event => {
      if (event.key === 'Enter' || event.key === ' ') {
        event.preventDefault();
        openCalendar(field);
      }
    });
  }
  dialog.querySelector('header button').onclick = () => dialog.close();
  previous.onclick = () => { month.setMonth(month.getMonth() - 1); renderMonth(); };
  next.onclick = () => { month.setMonth(month.getMonth() + 1); renderMonth(); };
  days.addEventListener('click', event => {
    const value = event.target.dataset.date;
    if (!value || value < minimum) return;
    setDate(active, value);
    dialog.close();
    if (active === pickup && dropoff.value && selected(dropoff) < value) {
      setDate(dropoff, '');
      openCalendar(dropoff);
    }
  });
}
const editor = document.querySelector('#driver-editor');
if (editor) {
  const fields = editor.querySelector('[data-edit-fields]');
  const open = () => {
    fields.disabled = false;
    editor.showModal();
  };
  document.querySelector('[data-edit-drivers]').addEventListener('click', open);
  const cancelEdit = () => {
    fields.disabled = true;
    editor.close();
  };
  editor.querySelector('[data-close-editor]').addEventListener('click', cancelEdit);
  editor.addEventListener('cancel', cancelEdit);
  if (editor.hasAttribute('data-reopen')) open();
}
for (const container of document.querySelectorAll('#rental-form, #driver-editor')) {
  const driverProfile = container.querySelector('[name=driver_profile]');
  const driverCount = container.querySelector('[name=driver_count]');
  const driverSection = container.querySelector('[data-price-drivers]');
  const driverRows = [...driverSection.querySelectorAll('[data-price-driver]')];
  const syncDrivers = () => {
    const show = driverProfile.value === 'review';
    const count = Number(driverCount.value) || 1;
    driverSection.hidden = !show;
    driverSection.querySelector('[data-single-help]').hidden = count > 1;
    driverSection.querySelector('[data-multiple-help]').hidden = count === 1;
    for (const row of driverRows) {
      const active = show && Number(row.dataset.priceDriver) <= count;
      row.hidden = !active;
      row.querySelector('legend').hidden = count === 1;
      const inputs = [...row.querySelectorAll('input')];
      const started = inputs.some(input => input.value !== '');
      for (const input of inputs) {
        input.disabled = !active;
        input.required = active && (count === 1 || started);
      }
    }
  };
  driverProfile.addEventListener('change', syncDrivers);
  driverCount.addEventListener('input', syncDrivers);
  driverSection.addEventListener('input', syncDrivers);
  syncDrivers();
}

// Keep native validation and its focus behaviour, with a persistent message
// after the browser bubble disappears. Review and back buttons bypass it.
document.addEventListener('invalid', event => {
  const field = event.target;
  if (!field.id || !field.validationMessage) return;
  const id = field.id + '_error';
  let message = document.getElementById(id);
  if (!message) {
    message = document.createElement('p');
    message.id = id;
    message.className = 'errorlist';
    message.setAttribute('role', 'alert');
    const anchor = field.closest('.stepper, .date-control, .checkbox-row') || field;
    anchor.after(message);
  }
  const copy = field.closest('main').dataset;
  const emailError = field.type === 'email' && field.validity.typeMismatch;
  const text = field.validity.valueMissing ? copy.requiredMessage :
    emailError ? copy.emailMessage : field.validationMessage;
  const line = message.querySelector('li') || message;
  line.textContent = text;
  message.hidden = false;
  field.setAttribute('aria-invalid', 'true');
  const description = new Set((field.getAttribute('aria-describedby') || '').split(' ').filter(Boolean));
  description.add(id);
  field.setAttribute('aria-describedby', [...description].join(' '));
}, true);

document.addEventListener('input', event => {
  const field = event.target;
  if (!field.form || !field.name) return;
  const group = field.name === 'categories' || field.name === 'selected_options';
  const message = document.getElementById((group ? 'id_' + field.name : field.id) + '_error');
  if (!message || message.hidden) return;
  message.hidden = true;
  const fields = group ? field.form.querySelectorAll('[name="' + field.name + '"]') : [field];
  for (const control of fields) {
    control.removeAttribute('aria-invalid');
    const ids = (control.getAttribute('aria-describedby') || '').split(' ').filter(id => id && id !== message.id);
    if (ids.length) control.setAttribute('aria-describedby', ids.join(' '));
    else control.removeAttribute('aria-describedby');
  }
});

// Enter in the code box must never activate the first (back or resend) button.
document.querySelector('.email-check input')?.addEventListener('keydown', event => {
  if (event.key !== 'Enter') return;
  event.preventDefault();
  const action = event.target.closest('.email-check').dataset.action;
  const button = [...event.target.form.querySelectorAll('button[name=action]')].find(el => el.value === action);
  if (button) button.click();
});

// A response normally jumps to #results, often far from the invalid field.
window.addEventListener('pageshow', event => {
  if (event.persisted) return;
  const check = document.querySelector('.email-check');
  if (check) {
    (check.querySelector('input') || check).focus({preventScroll: true});
    check.scrollIntoView({block: 'center'});
    return;
  }
  const first = [...document.querySelectorAll('.errorlist, .notice')].find(item => item.getClientRects().length);
  if (!first) return;
  first.tabIndex = -1;
  first.focus({preventScroll: true});
  first.scrollIntoView({block: 'center'});
});
