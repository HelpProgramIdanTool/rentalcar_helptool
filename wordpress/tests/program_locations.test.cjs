const assert = require('node:assert/strict');
const fs = require('node:fs');
const {JSDOM} = require('../../tmp/wordpress-qa/node_modules/jsdom');
const Parser = require('../../tmp/wordpress-qa/node_modules/php-parser');
const source = fs.readFileSync('wordpress/prc-program-locations/locations.js', 'utf8');
const publicLabels = JSON.parse(fs.readFileSync('wordpress/prc-program-locations/city-labels-he.json', 'utf8'));
for (const label of Object.values(publicLabels)) {
  assert.match(label, /\p{Script=Hebrew}/u);
  assert.doesNotMatch(label, /\p{Script=Cyrillic}/u);
}
new Parser({parser: {php7: true}, ast: {withPositions: true}}).parseCode(fs.readFileSync('wordpress/prc-program-locations/prc-program-locations.php', 'utf8'));
const words = {choose:'TEST CHOOSE', other:'TEST OTHER', details:'TEST DETAILS', AIRPORT:'TEST AIRPORT', ADDRESS:'TEST ADDRESS', CITY_BRANCH:'TEST BRANCH'};
const catalog = {version:1, cities:[{value:'TEST-CITY',label:'TEST CITY LABEL',foreign:false}], services:['AIRPORT','ADDRESS','CITY_BRANCH'], wording:{Hebrew:words, English:words}};
function run(html, data=catalog) {
  const dom=new JSDOM(html,{runScripts:'outside-only'});
  dom.window.PRC_PROGRAM_LOCATIONS=data;
  dom.window.eval(source);
  dom.window.document.dispatchEvent(new dom.window.Event('DOMContentLoaded'));
  return dom;
}
for (const language of ['he','en']) {
  const dom=run(`<section lang="${language}"><form id="prcRequestForm">${['pickup','dropoff'].map(side=>`<label for="prc_${side}_city">CITY</label><input id="prc_${side}_city" name="${side}_city" required><select name="${side}_place"><option value="">CHOOSE</option><option value="NATIVE AIRPORT">AIRPORT</option><option value="NATIVE BRANCH">BRANCH</option><option value="NATIVE ADDRESS">ADDRESS</option><option>OLD OTHER</option></select>`).join('')}<button type="submit">SEND</button></form></section>`);
  const {document,Event}=dom.window;
  for (const side of ['pickup','dropoff']) {
    const original=document.querySelector(`[name=${side}_city]`);
    const select=document.querySelector(`[name=prc_${side}_selection]`);
    assert.equal(original.type,'hidden'); assert.equal(select.options.length,3);
    assert.equal(document.querySelector(`label[for="${select.id}"]`).textContent,'CITY');
    select.value='TEST-CITY'; select.dispatchEvent(new Event('change'));
    assert.equal(original.value,'TEST-CITY');
    const detail=document.querySelector(`[name=prc_${side}_other]`);
    assert.equal(detail.required,false); assert.equal(detail.parentElement.hidden,true);
    assert.equal(dom.window.getComputedStyle(detail.parentElement).display,'none');
    select.value='OTHER'; select.dispatchEvent(new Event('change'));
    assert.equal(detail.required,true); assert.equal(detail.parentElement.hidden,false);
    assert.equal(dom.window.getComputedStyle(detail.parentElement).display,'block');
    detail.value='CUSTOM CITY, COUNTRY'; detail.dispatchEvent(new Event('input'));
    assert.equal(original.value,'CUSTOM CITY, COUNTRY');
    const service=document.querySelector(`[name=${side}_place]`);
    assert.equal(service.options.length,4);
    service.value='NATIVE ADDRESS';service.dispatchEvent(new Event('change'));
    assert.equal(document.querySelector(`[name=prc_${side}_service]`).value,'ADDRESS');
    assert.equal(service.selectedOptions[0].textContent,'TEST ADDRESS');
  }
  dom.window.close();
}
const trip=run('<form id="rental"><select name="pickupCity"><option value="OLD">OLD</option></select><select name="returnCity"></select><select name="pickupPlace"><option value="AIRPORT">OLD AIRPORT</option></select><select name="returnPlace"><option value="AIRPORT">OLD AIRPORT</option></select></form>');
assert.equal(trip.window.document.querySelector('[name=pickupCity]').options.length,3);
assert.equal(trip.window.document.querySelector('[name=pickupCity]').value,'');
trip.window.close();
const missing=run('<form id="prcRequestForm"><button type="submit">SEND</button></form>',null);
assert.equal(missing.window.document.querySelector('button').disabled,true);
assert.ok(missing.window.document.querySelector('[role=alert]'));
missing.window.close();
console.log('Program city lists: HE/EN, native service values, Other details, Trip choices, outage protection and PHP syntax passed.');
