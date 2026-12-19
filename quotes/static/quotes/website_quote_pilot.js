const rentalForm = document.querySelector('#rental-form');

function calendarDate(value) {
  const date = value.match(/^(\d{2})-(\d{2})-(\d{4})$/);
  return date ? `${date[3]}-${date[2]}-${date[1]}` : '';
}

if (rentalForm) {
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
    calendar.addEventListener('change', () => {
      text.value = calendar.value.split('-').reverse().join('-');
      syncCalendar();
    });
    syncCalendar();
  }
}

for (const stepper of document.querySelectorAll('#rental-form [data-stepper]')) {
  const input = stepper.querySelector('input');
  const buttons = [...stepper.querySelectorAll('button')];
  const update = () => {
    buttons[0].disabled = input.valueAsNumber <= Number(input.min);
    buttons[1].disabled = input.valueAsNumber >= Number(input.max);
  };
  for (const button of buttons) {
    button.hidden = false;
    button.addEventListener('click', () => {
      if (button.dataset.step === '1') input.stepUp();
      else input.stepDown();
      input.dispatchEvent(new Event('input', { bubbles: true }));
    });
  }
  input.addEventListener('input', update);
  update();
}
