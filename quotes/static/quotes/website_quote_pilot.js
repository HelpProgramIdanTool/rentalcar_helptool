const rentalForm = document.querySelector('#rental-form');

function calendarDate(value) {
  const date = value.match(/^(\d{2})-(\d{2})-(\d{4})$/);
  return date ? `${date[3]}-${date[2]}-${date[1]}` : '';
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
    calendar.addEventListener('change', () => {
      text.value = calendar.value.split('-').reverse().join('-');
      syncCalendar();
    });
    syncCalendar();
  }
  const driverProfile = rentalForm.elements.driver_profile;
  const driverCount = rentalForm.elements.driver_count;
  const driverSection = rentalForm.querySelector('[data-price-drivers]');
  const driverRows = [...driverSection.querySelectorAll('[data-price-driver]')];
  const syncDrivers = () => {
    const show = driverProfile.value === 'review';
    const count = Number(driverCount.value) || 1;
    driverSection.hidden = !show;
    for (const row of driverRows) {
      const active = show && Number(row.dataset.priceDriver) <= count;
      const flag = row.querySelector('[data-price-driver-flag]');
      const details = row.querySelector('[data-price-driver-details]');
      row.hidden = !active;
      if (active && count === 1) flag.checked = true;
      flag.disabled = !active;
      row.querySelector('[data-price-driver-label]').hidden = count === 1;
      const needed = active && flag.checked;
      details.hidden = !needed;
      for (const input of details.querySelectorAll('input')) {
        input.disabled = !needed;
        input.required = needed;
      }
    }
  };
  driverProfile.addEventListener('change', syncDrivers);
  driverCount.addEventListener('input', syncDrivers);
  driverSection.addEventListener('change', syncDrivers);
  syncDrivers();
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
