'use strict';

(() => {
  const pickupDate = document.getElementById('id_pickup_date');
  const returnDate = document.getElementById('id_return_date');
  const pickupCalendar = document.getElementById('id_pickup_date_calendar');
  const returnCalendar = document.getElementById('id_return_date_calendar');
  if (pickupCalendar.type !== 'date' || returnCalendar.type !== 'date') return;

  function isoDate(value) {
    const text = value.trim();
    const parts = /^(\d{1,2})[.-](\d{1,2})[.-](\d{4})$/.exec(text);
    if (parts) {
      const [, day, month, year] = parts;
      return `${year}-${month.padStart(2, '0')}-${day.padStart(2, '0')}`;
    }
    return /^\d{4}-\d{2}-\d{2}$/.test(text) ? text : '';
  }

  function syncCalendars() {
    pickupCalendar.value = isoDate(pickupDate.value);
    returnCalendar.min = pickupCalendar.value;
    returnCalendar.value = isoDate(returnDate.value);
    const returnIsEarlier = returnCalendar.validity.rangeUnderflow;
    if (returnIsEarlier) returnCalendar.value = '';
    return returnIsEarlier;
  }

  for (const [field, calendar] of [[pickupDate, pickupCalendar], [returnDate, returnCalendar]]) {
    field.addEventListener('input', syncCalendars);
    calendar.addEventListener('change', () => {
      if (!calendar.validity.valid) {
        syncCalendars();
        return;
      }
      field.value = calendar.value.split('-').reverse().join('.');
      field.dispatchEvent(new Event('input', {bubbles: true}));
      field.dispatchEvent(new Event('change', {bubbles: true}));
    });
    calendar.addEventListener('click', () => {
      syncCalendars();
      if (typeof calendar.showPicker === 'function') {
        try { calendar.showPicker(); } catch (_) { /* Native input remains usable. */ }
      }
    });
    calendar.hidden = false;
  }

  pickupDate.addEventListener('change', () => {
    if (syncCalendars()) {
      returnDate.value = '';
      returnDate.dispatchEvent(new Event('input', {bubbles: true}));
    }
  });
  returnDate.addEventListener('change', syncCalendars);
  syncCalendars();
})();
