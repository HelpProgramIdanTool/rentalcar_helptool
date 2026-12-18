const rentalForm = document.querySelector('#rental-form');
const pickupDate = rentalForm.querySelector('#id_pickup_date');
const returnDate = rentalForm.querySelector('#id_return_date');
const firstPickupDay = returnDate.min;

function restrictReturnDate() {
  returnDate.min = pickupDate.value || firstPickupDay;
}

restrictReturnDate();
pickupDate.addEventListener('change', restrictReturnDate);

const calculated = document.querySelector('#calculated-prices');
const recalculate = document.querySelector('#recalculate');
if (calculated && recalculate) {
  rentalForm.addEventListener('input', () => {
    calculated.hidden = true;
    recalculate.hidden = false;
  });
}
