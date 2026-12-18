const rentalForm = document.querySelector('#rental-form');
const pickupDate = rentalForm.querySelector('#id_pickup_date');
const returnDate = rentalForm.querySelector('#id_return_date');
const firstPickupDay = returnDate.min;

function restrictReturnDate() {
  returnDate.min = pickupDate.value || firstPickupDay;
}

restrictReturnDate();
pickupDate.addEventListener('change', restrictReturnDate);

for (const stepper of rentalForm.querySelectorAll('[data-stepper]')) {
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

const calculated = document.querySelector('#calculated-prices');
const recalculate = document.querySelector('#recalculate');
if (calculated && recalculate) {
  rentalForm.addEventListener('input', () => {
    calculated.hidden = true;
    recalculate.hidden = false;
  });
}
