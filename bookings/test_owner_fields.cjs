const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const html = fs.readFileSync('bookings/templates/bookings/from_offer.html', 'utf8');
const code = html.match(/function showOwnerFields\(\)\{[^\n]+/)[0];
function form(only, disabled = false) {
  const responsible = {value: '', disabled, dataset: only ? {onlyEmployee: '7'} : {}};
  const subagent = {value: '', dataset: {}};
  const boxes = Object.fromEntries(Object.entries({responsible, sub_agent: subagent})
    .map(([name, select]) => [name, {hidden: false, querySelector: () => select}]));
  const context = {sourceSelect: {value: 'EMPLOYEE'}, document: {
    querySelector: selector => boxes[selector.match(/data-field="([^"]+)"/)[1]]}};
  vm.createContext(context);
  vm.runInContext(code, context);
  return {context, boxes, responsible, run: () => context.showOwnerFields()};
}
const single = form(true);
single.run();
assert.equal(single.responsible.value, '7');
assert.equal(single.boxes.responsible.hidden, true);
single.context.sourceSelect.value = 'SELF';
single.run();
assert.equal(single.responsible.value, '');
single.context.sourceSelect.value = 'EMPLOYEE';
single.run();
assert.equal(single.responsible.value, '7');
const multiple = form(false);
multiple.run();
assert.equal(multiple.responsible.value, '');
assert.equal(multiple.boxes.responsible.hidden, false);
const existing = form(true, true);
existing.responsible.value = '9';
existing.context.sourceSelect.value = 'SELF';
existing.run();
assert.equal(existing.responsible.value, '9');
console.log('Employee selection: sole employee, multiple employees and saved ownership passed.');
