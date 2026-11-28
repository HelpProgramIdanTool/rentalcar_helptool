const {JSDOM}=require('../tmp/wordpress-qa/node_modules/jsdom');
const fs=require('fs'),assert=require('node:assert/strict');
for(const action of ['send','mark_manual']){
 const dom=new JSDOM(`<form id="supplier-message-form"><input name="subject" value="TEST"><button type="submit" name="action" value="${action}">TEST-SEND</button><button type="submit" name="action" value="save">TEST-SAVE</button></form>`,{runScripts:'outside-only'});
 const w=dom.window,form=w.document.querySelector('form'),button=form.querySelector('button');
 w.eval(fs.readFileSync('quotes/static/quotes/supplier_send_guard.js','utf8'));
 const first=new w.SubmitEvent('submit',{bubbles:true,cancelable:true,submitter:button});form.dispatchEvent(first);
 assert.equal(first.defaultPrevented,false);assert.equal(button.disabled,true);
 assert.equal(new w.FormData(form).get('action'),action,'chosen action survives disabling submitter');
 const second=new w.SubmitEvent('submit',{bubbles:true,cancelable:true,submitter:button});form.dispatchEvent(second);
 assert.equal(second.defaultPrevented,true,'second click blocked');
 assert.equal(new w.FormData(form).getAll('action').length,1);dom.window.close();
}
console.log('Supplier send guard: double submit blocked and send/manual action retained.');
