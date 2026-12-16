const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const script = fs.readFileSync(path.join(__dirname, '../../quotes/static/quotes/statistics.js'), 'utf8');

function dashboard() {
  const year = {selectedOptions: [{defaultSelected: true}]};
  const basis = {selectedOptions: [{defaultSelected: true}]};
  const page = {
    openedReport: null,
    contains: element => Boolean(element?.insidePage),
    querySelector(selector) {
      assert.equal(selector, 'details[open]');
      return this.openedReport;
    },
  };
  const form = {
    closest: () => page,
    querySelectorAll: () => [year, basis],
  };
  const document = {
    getElementById: () => form,
    visibilityState: 'visible',
    activeElement: null,
  };
  const state = {year, basis, page, document, reloads: 0};
  const window = {
    setInterval(callback, delay) {
      assert.equal(delay, 60_000);
      state.tick = callback;
    },
    location: {reload: () => state.reloads++},
  };
  vm.runInNewContext(script, {document, window});
  return state;
}

test('the idle statistics page refreshes after a minute', () => {
  const state = dashboard();
  state.tick();
  assert.equal(state.reloads, 1);
});

test('refresh waits while a report is open, a control is focused, or the tab is hidden', () => {
  const state = dashboard();
  state.page.openedReport = {};
  state.tick();
  state.page.openedReport = null;
  state.document.activeElement = {insidePage: true};
  state.tick();
  state.document.activeElement = null;
  state.document.visibilityState = 'hidden';
  state.tick();
  assert.equal(state.reloads, 0);

  state.document.visibilityState = 'visible';
  state.tick();
  assert.equal(state.reloads, 1);
});

test('refresh preserves changed year and date basis until the filter is applied', () => {
  const state = dashboard();
  state.year.selectedOptions = [{defaultSelected: false}];
  state.tick();
  state.year.selectedOptions = [{defaultSelected: true}];
  state.basis.selectedOptions = [{defaultSelected: false}];
  state.tick();
  assert.equal(state.reloads, 0);
});
