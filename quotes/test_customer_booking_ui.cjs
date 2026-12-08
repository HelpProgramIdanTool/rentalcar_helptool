const assert = require('node:assert/strict');
const fs = require('node:fs');
const {JSDOM} = require('../tmp/wordpress-qa/node_modules/jsdom');
const html = '<form><select name="driver_count" data-driver-count><option>1</option><option>2</option><option>3</option></select>' +
  [1,2,3].map(i => `<fieldset data-customer-driver="${i}"><input name="driver_${i}_name" data-driver-name><input type="checkbox" data-driver-exception><div data-driver-details><input name="driver_${i}_age"><input name="driver_${i}_license_months"></div></fieldset>`).join('') + '</form>';
const dom = new JSDOM(html, {runScripts:'outside-only'});
dom.window.eval(fs.readFileSync('quotes/static/quotes/customer_booking.js','utf8'));
const d=dom.window.document, count=d.querySelector('select'), group=i=>d.querySelector(`[data-customer-driver="${i}"]`);
assert.equal(group(1).hidden,false);assert.equal(group(2).hidden,true);
count.value='3';count.dispatchEvent(new dom.window.Event('change'));
assert.equal(group(3).hidden,false);assert.equal(group(3).querySelector('[data-driver-name]').required,true);
assert.equal(group(3).querySelector('[data-driver-name]').disabled,false);
const flag=group(3).querySelector('[data-driver-exception]');flag.checked=true;flag.dispatchEvent(new dom.window.Event('change'));
assert.equal(group(3).querySelector('[data-driver-details]').hidden,false);
assert.equal(group(3).querySelector('[name=driver_3_age]').required,true);
count.value='1';count.dispatchEvent(new dom.window.Event('change'));
assert.equal(group(3).hidden,true);assert.equal(group(3).querySelector('[name=driver_3_age]').disabled,true);
assert.equal(new dom.window.FormData(d.querySelector('form')).has('driver_3_name'),false);
dom.window.close();
console.log('Additional driver UI: second/third driver names, conditional age and removal from submitted data passed.');

const seats=new JSDOM('<form>'+[1,2].map(i=>`<fieldset data-customer-seat="${i}" data-seat-required="TEST GROUP REQUIRED">`+
 ['age_years','height','weight','type_number'].map(s=>`<input data-seat-detail name="child_seat_${i}_${s}">`).join('')+'</fieldset>').join('')+'</form>',{runScripts:'outside-only'});
seats.window.eval(fs.readFileSync('quotes/static/quotes/customer_booking.js','utf8'));
const inputs=[...seats.window.document.querySelectorAll('input')];
assert.equal(inputs[0].validationMessage,'TEST GROUP REQUIRED');
for(let i=0;i<4;i++){
 inputs[i].value=i===0?'0':'TEST';inputs[i].dispatchEvent(new seats.window.Event('input'));
 assert.equal(inputs[0].validationMessage,'');
 assert.equal(inputs[4].validationMessage,'TEST GROUP REQUIRED','The second seat still needs its own detail');
 inputs[i].value='';inputs[i].dispatchEvent(new seats.window.Event('input'));
 assert.equal(inputs[0].validationMessage,'TEST GROUP REQUIRED');
}
seats.window.close();
console.log('Child-seat UI: any one of four fields, zero age and separate seat requirements passed.');
