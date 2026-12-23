const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const script = fs.readFileSync(path.join(__dirname, '../../quotes/static/quotes/booking_dates.js'), 'utf8');

class Field extends EventTarget {
  constructor(value = '', type = 'text') {
    super();
    this.value = value;
    this.type = type;
    this.min = '';
  }

  get validity() {
    const rangeUnderflow = Boolean(this.value && this.min && this.value < this.min);
    return {rangeUnderflow, valid: !rangeUnderflow};
  }

  change(value) {
    this.value = value;
    this.dispatchEvent(new Event('change'));
  }
}

function calendars(pickup, returned) {
  const pickupDate = new Field(pickup);
  const returnDate = new Field(returned);
  const pickupCalendar = new Field('', 'date');
  const returnCalendar = new Field('', 'date');
  const fields = {
    id_pickup_date: pickupDate, id_return_date: returnDate,
    id_pickup_date_calendar: pickupCalendar, id_return_date_calendar: returnCalendar,
  };
  vm.runInNewContext(script, {Event, document: {getElementById: id => fields[id]}});
  return {pickupDate, returnDate, pickupCalendar, returnCalendar};
}

test('a saved pickup sets the return minimum while keeping a valid return', () => {
  const {returnCalendar, returnDate} = calendars('31.12.2026', '02.01.2027');
  assert.equal(returnCalendar.min, '2026-12-31');
  assert.equal(returnCalendar.value, '2027-01-02');
  returnCalendar.change('2026-12-30');
  assert.equal(returnDate.value, '02.01.2027');
  assert.equal(returnCalendar.value, '2027-01-02');
});

test('a later pickup clears the earlier return and lets the operator choose the same day', () => {
  const {pickupCalendar, pickupDate, returnCalendar, returnDate} = calendars('30.12.2026', '31.12.2026');
  pickupCalendar.change('2027-01-02');
  assert.equal(pickupDate.value, '02.01.2027');
  assert.equal(returnCalendar.min, '2027-01-02');
  assert.equal(returnDate.value, '');
  returnCalendar.change('2027-01-02');
  assert.equal(returnDate.value, '02.01.2027');
});

test('typing and pasting a pickup update the minimum, including ISO and single-digit dates', () => {
  const {pickupDate, returnDate, returnCalendar} = calendars('', '');
  pickupDate.value = '3-2-2027';
  pickupDate.dispatchEvent(new Event('input'));
  assert.equal(returnCalendar.min, '2027-02-03');
  pickupDate.value = '2027-03-31';
  returnDate.value = '01.04.2027';
  pickupDate.dispatchEvent(new Event('input'));
  assert.equal(returnCalendar.min, '2027-03-31');
  assert.equal(returnCalendar.value, '2027-04-01');
  pickupDate.value = '31-03-';
  pickupDate.dispatchEvent(new Event('input'));
  assert.equal(returnCalendar.min, '');
});
