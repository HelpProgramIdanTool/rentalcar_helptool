const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const {JSDOM} = require('../tmp/wordpress-qa/node_modules/jsdom');
test('mobile menu opens, closes and returns keyboard focus without JavaScript hiding fallback', () => {
  const dom = new JSDOM('<aside class="app-menu"><button class="app-menu-toggle" aria-expanded="false">Menu</button><div id="app-menu-content"><a href="/">Home</a></div></aside>', {runScripts:'outside-only'});
  const menu = dom.window.document.querySelector('aside');
  assert.equal(menu.classList.contains('has-navigation-js'), false);
  dom.window.eval(fs.readFileSync('quotes/static/quotes/workspace_navigation.js','utf8'));
  const button = dom.window.document.querySelector('button');
  button.click();
  assert.equal(button.getAttribute('aria-expanded'), 'true');
  assert.equal(menu.classList.contains('is-open'), true);
  menu.dispatchEvent(new dom.window.KeyboardEvent('keydown', {key:'Escape', bubbles:true}));
  assert.equal(button.getAttribute('aria-expanded'), 'false');
  assert.equal(dom.window.document.activeElement, button);
});
