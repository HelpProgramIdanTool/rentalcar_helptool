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

function calendarDate(value) {
  const date = value.trim().match(/^(\d{1,2})([./-])(\d{1,2})\2(\d{2}|\d{4})$/);
  if (!date) return '';
  const [, day, , month, year] = date;
  return [year.length === 2 ? '20' + year : year, month.padStart(2, '0'), day.padStart(2, '0')].join('-');
}

if (rentalForm) {
  const pickupCity = rentalForm.elements.pickup_city;
  const pickupPayment = rentalForm.querySelector('[data-pickup-payment]');
  const prepaidCities = new Set(JSON.parse(document.getElementById('prepaid-pickup-cities').textContent));
  const syncPayment = () => { pickupPayment.hidden = !prepaidCities.has(pickupCity.value); };
  pickupCity.addEventListener('change', syncPayment);
  syncPayment();

  const returnCalendar = rentalForm.querySelector('[data-rental-calendar="return_date"]');
  const today = returnCalendar.min;
  for (const calendar of rentalForm.querySelectorAll('[data-rental-calendar]')) {
    const text = rentalForm.elements[calendar.dataset.rentalCalendar];
    const syncCalendar = () => {
      calendar.value = calendarDate(text.value);
      if (text.name === 'pickup_date') returnCalendar.min = calendar.value || today;
    };
    calendar.hidden = false;
    text.addEventListener('input', syncCalendar);
    text.addEventListener('blur', () => {
      syncCalendar();
      if (calendar.value) text.value = calendar.value.split('-').reverse().join('.');
    });
    calendar.addEventListener('change', () => {
      text.value = calendar.value.split('-').reverse().join('.');
      text.dispatchEvent(new Event('input', { bubbles: true }));
    });
    syncCalendar();
  }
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
