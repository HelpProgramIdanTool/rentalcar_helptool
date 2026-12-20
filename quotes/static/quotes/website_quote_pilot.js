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
