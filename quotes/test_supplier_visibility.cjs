const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const {JSDOM} = require('../tmp/wordpress-qa/node_modules/jsdom');

const script = fs.readFileSync(path.join(__dirname, 'static/quotes/price_preview.js'), 'utf8');
const priced = total => ({available: true, total, currency: 'PLN'});

test('opening a new form preserves the saved gearbox and restores all checked groups and extras', t => {
  const template = fs.readFileSync(path.join(__dirname, 'templates/quotes/new_inquiry.html'), 'utf8');
  const {window} = new JSDOM(`<form>
    <input type="radio" name="transmission_filter" value="AUTOMATIC" checked>
    <input type="radio" name="transmission_filter" value="MANUAL">
    <input type="checkbox" name="vehicle_groups" value="11">
    <input type="checkbox" name="vehicle_groups" value="22">
    <input type="checkbox" name="extra_choices" value="CHILD_SEAT">
    <input type="checkbox" name="extra_choices" value="GPS">
    <input type="hidden" name="driver_requirements">
  </form>`, {url:'https://example.invalid/',runScripts:'outside-only'});
  t.after(() => window.close());
  const form = window.document.querySelector('form');
  const key = 'test-draft';
  const draft = {transmission_filter:'MANUAL', vehicle_groups:['11','22'], extra_choices:['CHILD_SEAT']};
  window.localStorage.setItem(key, JSON.stringify(draft));
  const functions = template.slice(template.indexOf('  const draftLists'), template.indexOf('  {% if', template.indexOf('  function restoreDraft')));
  const setup = template.match(/document\.addEventListener\('DOMContentLoaded',[\s\S]*?\n  \}\);/)[0];
  window.eval(`
    const form=document.querySelector('form'), draftKey='test-draft';
    const pickupCalendar={},returnCalendar={},pickupText={},returnText={},pickupService={},returnService={};
    const noop=()=>{},isoDate=noop,restoreGroupFilter=noop,toggleInvoice=noop,toggleAddresses=noop,
          updatePhones=noop,toggleChildSeats=noop,syncCrossBorder=noop,lookupCustomer=noop;
    ${functions}
    ${setup}
    window.restore=restoreDraft;
  `);
  const change = el => el.dispatchEvent(new window.Event('change',{bubbles:true}));
  change(form.elements.driver_requirements);
  assert.deepEqual(JSON.parse(window.localStorage.getItem(key)),draft);
  window.document.dispatchEvent(new window.Event('DOMContentLoaded'));
  window.restore();
  assert.equal(form.elements.transmission_filter.value,'MANUAL');
  assert.deepEqual(new window.FormData(form).getAll('vehicle_groups'),draft.vehicle_groups);
  assert.deepEqual(new window.FormData(form).getAll('extra_choices'),draft.extra_choices);
  form.elements.transmission_filter.value='AUTOMATIC';
  change(form.elements.transmission_filter[0]);
  assert.equal(JSON.parse(window.localStorage.getItem(key)).transmission_filter,'AUTOMATIC');
});

function pricePreview() {
  const {window} = new JSDOM(`
    <form>
      <input name="suppliers" value="1" type="checkbox" checked>
      <input name="suppliers" value="2" type="checkbox" checked>
      <input name="return_date" value="01-02-2027">
      <p id="price-preview-status" data-url="/preview/" data-no-prices="TEST EMPTY"></p>
      <div class="vehicle-picker">
        <section class="vehicle-section">
          <div class="vehicle-supplier">
            <label><input name="vehicle_groups" type="checkbox" value="11" data-supplier-id="1" checked>TEST A1</label>
            <label><input name="vehicle_groups" type="checkbox" value="12" data-supplier-id="1" checked>TEST A2</label>
          </div>
          <div class="vehicle-supplier">
            <label><input name="vehicle_groups" type="checkbox" value="22" data-supplier-id="2" checked>TEST B</label>
          </div>
        </section>
        <section class="vehicle-section">
          <div class="vehicle-supplier">
            <label><input name="vehicle_groups" type="checkbox" value="31" data-supplier-id="1" checked>TEST C</label>
          </div>
        </section>
      </div>
    </form>`, {runScripts: 'outside-only'});
  const form = window.document.querySelector('form');
  let scheduled, resolveResponse, payload;
  window.setTimeout = callback => { scheduled = callback; return 1; };
  window.clearTimeout = () => { scheduled = undefined; };
  window.fetch = (_, request) => new Promise(resolve => {
    payload = request.body;
    resolveResponse = resolve;
  });
  window.eval(script);

  function startPreview() {
    const finished = scheduled();
    const resolve = resolveResponse;
    return (prices, ok = true) => {
      resolve({ok, json: async () => ({prices, days: 2})});
      return finished;
    };
  }
  const group = id => form.querySelector(`input[name="vehicle_groups"][value="${id}"]`);
  const supplier = id => form.querySelector(`input[name="suppliers"][value="${id}"]`);
  const change = input => input.dispatchEvent(new window.Event('change', {bubbles: true}));
  const selected = () => new window.FormData(form).getAll('vehicle_groups');
  return {window, form, group, supplier, change, startPreview, selected, sent: () => payload};
}

test('switching gearbox drops hidden selections, keeps the imported category and ignores stale totals', async t => {
  const {window, form, group, change, startPreview, selected, sent} = pricePreview();
  t.after(() => window.close());
  form.insertAdjacentHTML('afterbegin', ['AUTOMATIC', 'MANUAL', 'ANY'].map(value =>
    '<input type="radio" name="transmission_filter" value="'+value+'">').join(''));
  group(11).dataset.transmission = 'AUTOMATIC';
  group(12).dataset.transmission = 'MANUAL';
  for (const id of [22,31]) group(id).closest('label').dataset.classHidden = '1';
  function choose(mode) {
    form.elements.transmission_filter.value = mode;
    change(form.querySelector('input[name="transmission_filter"]:checked'));
    const reply = startPreview();
    assert.equal(sent().get('transmission_filter'), mode);
    assert.equal(sent().get('preview_groups'), '11,12');
    return reply;
  }
  const older = choose('AUTOMATIC');
  await choose('MANUAL')({12: priced('210.00')});
  await older({11: priced('320.00')});
  assert(group(11).disabled);
  assert(!group(11).checked);
  assert(!group(12).disabled);
  group(12).checked = true;
  await choose('ANY')({11: priced('320.00'), 12: priced('210.00'), 22: priced('40.00')});
  assert(!group(11).disabled);
  assert.deepEqual(selected(), ['12']);
  await choose('AUTOMATIC')({11: priced('320.00')});
  assert.deepEqual(selected(), []);
  assert(!group(12).checked);
});

test('only priced groups are shown and submitted, including a zero price', async t => {
  const {window, form, group, startPreview, selected} = pricePreview();
  t.after(() => window.close());
  assert(form.querySelector('.vehicle-section').hidden);
  assert.deepEqual(selected(), []);

  await startPreview()({11: priced('0.00'), 12: {available: false}, 22: {available: false, not_offered: true}});
  assert(!group(11).closest('label').hidden);
  assert.match(group(11).closest('label').textContent, /0\.00 PLN/);
  assert(group(12).closest('label').hidden);
  assert(group(12).disabled);
  assert(!group(11).closest('.vehicle-supplier').hidden);
  assert(group(22).closest('.vehicle-supplier').hidden);
  assert(!group(22).checked);
  assert(group(31).closest('.vehicle-section').hidden);
  assert.deepEqual(selected(), ['11']);
});

test('new prices restore groups and an older reply cannot show stale prices', async t => {
  const {window, form, group, change, startPreview, selected} = pricePreview();
  t.after(() => window.close());
  const oldPreview = startPreview();
  change(form.elements.return_date);
  const updatedPreview = startPreview();
  await updatedPreview({12: priced('400.00')});
  await oldPreview({11: priced('500.00')});
  assert(group(11).closest('label').hidden);
  assert(!group(12).closest('label').hidden);
  assert.deepEqual(selected(), ['12']);

  change(form.elements.return_date);
  await startPreview()({}, false);
  assert.deepEqual(selected(), []);
  assert(group(12).closest('.vehicle-section').hidden);

  change(form.elements.return_date);
  await startPreview()({});
  assert.equal(form.querySelector('#price-preview-status').textContent, 'TEST EMPTY');
});

test('supplier and class filters still apply to priced results', async t => {
  const {window, form, group, supplier, change, startPreview} = pricePreview();
  t.after(() => window.close());
  const prices = {11: priced('300.00'), 22: priced('500.00')};
  await startPreview()(prices);
  supplier(1).checked = false;
  change(supplier(1));
  assert(!group(11).checked);
  await startPreview()(prices);
  assert(group(11).disabled);
  assert(group(11).closest('.vehicle-supplier').hidden);
  assert(!group(22).disabled);

  supplier(1).checked = true;
  change(supplier(1));
  await startPreview()(prices);
  assert(!group(11).disabled);
  assert(!group(11).closest('label').hidden);
  assert(!group(11).checked);

  group(11).closest('label').dataset.classHidden = '1';
  form.dispatchEvent(new window.Event('pricingchange'));
  await startPreview()(prices);
  assert(group(11).closest('.vehicle-supplier').hidden);
  assert(!group(22).closest('.vehicle-supplier').hidden);
});
