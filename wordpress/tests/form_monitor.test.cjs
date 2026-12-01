const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const Engine = require('../../tmp/wordpress-qa/node_modules/php-parser');
const code = fs.readFileSync('wordpress/rental-form-monitor/rental-form-monitor.php', 'utf8');
test('monitor PHP parses and all probes block mail and restore submitted data', () => {
  new Engine({parser:{extractDoc:true},ast:{withPositions:true}}).parseCode(code);
  assert.match(code, /add_filter\('pre_wp_mail', \$block_mail/);
  assert.match(code, /finally\s*\{/);
  assert.match(code, /wp_delete_post\(\$id, true\)/);
  assert.match(code, /\$_POST = \$old_post/);
  assert.doesNotMatch(code, /invoke\(\$engine, 'send_request_email'/);
  assert.match(code, /hash_equals/);
});
