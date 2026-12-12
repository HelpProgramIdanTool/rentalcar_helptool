const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

test('only the latest price becomes copyable after the operator changes the form', async () => {
  const formEvents = {};
  const resultEvents = {};
  const requests = [];
  let scheduled, copied;
  const copy = {hidden: true};
  const status = {};
  const reply = {value: 'TEST REPLY'};
  const submitRow = {hidden: false};
  const form = {
    action: '/bookings/1/estimate/',
    dataset: {loading: 'LOADING', copied: 'COPIED'},
    matches: () => true,
    querySelector: () => ({closest: () => submitRow}),
    addEventListener: (name, handler) => { formEvents[name] = handler; },
  };
  const result = {
    innerHTML: '',
    textContent: '',
    querySelector: selector => ({
      '[data-copy-amendment]': copy,
      '[data-copy-status]': status,
      '#amendment-reply': reply,
    })[selector],
    addEventListener: (name, handler) => { resultEvents[name] = handler; },
  };
  const source = fs.readFileSync(path.join(__dirname, 'static/quotes/amendment_estimate.js'), 'utf8');
  vm.runInNewContext(source, {
    document: {getElementById: id => id === 'amendment-estimate-form' ? form : result},
    navigator: {clipboard: {writeText: async text => { copied = text; }}},
    setTimeout: fn => { scheduled = fn; },
    clearTimeout: () => {},
    AbortController,
    FormData: class {},
    fetch: (url, options) => new Promise(resolve => requests.push({url, options, resolve})),
  });

  formEvents.input();
  const first = scheduled();
  formEvents.input();
  const second = scheduled();
  assert.equal(requests[0].options.signal.aborted, true);
  assert.equal(requests[1].options.method, 'POST');
  assert.equal(result.textContent, 'LOADING');

  requests[1].resolve({ok: true, text: async () => 'LATEST PRICE'});
  await second;
  requests[0].resolve({ok: true, text: async () => 'OLD PRICE'});
  await first;
  assert.equal(result.innerHTML, 'LATEST PRICE');
  assert.equal(copy.hidden, false);
  await resultEvents.click({target: {closest: () => copy}});
  assert.equal(copied, 'TEST REPLY');
  assert.equal(status.textContent, 'COPIED');
});
