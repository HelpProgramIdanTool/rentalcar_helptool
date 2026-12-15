const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const {JSDOM} = require('../tmp/wordpress-qa/node_modules/jsdom');

const script = fs.readFileSync(path.join(__dirname, 'static/quotes/price_preview.js'), 'utf8');
const priced = total => ({available: true, total, currency: 'PLN'});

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
  let scheduled, resolveResponse;
  window.setTimeout = callback => { scheduled = callback; return 1; };
  window.clearTimeout = () => { scheduled = undefined; };
  window.fetch = () => new Promise(resolve => { resolveResponse = resolve; });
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
  return {window, form, group, supplier, change, startPreview, selected};
}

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
