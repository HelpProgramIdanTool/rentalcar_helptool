<?php
define('ABSPATH', __DIR__);
putenv('RENTAL_HANDOFF_KEY');
function add_filter(...$arguments) {}
function add_action(...$arguments) {}
function wp_enqueue_style(...$arguments) {}
function wp_enqueue_script(...$arguments) {}
function plugin_dir_url($file) { return 'https://example.test/plugin/'; }
require $argv[1] . '/rental-form-categories.php';

function check($condition, $message) {
    if (!$condition) throw new RuntimeException($message);
}

foreach (['he' => 'SUV בינוני', 'en' => 'Midsize SUV'] as $language => $label) {
    $english = $language === 'en' ? '<input name="prc_client_language" value="en" type="hidden">' : '';
    $form = '<form id="prcRequestForm">' . $english . '<input name="passengers" value="5">' .
        '<div class="prc-car-grid"><label class="prc-car-card"><input name="car_group[]" value="Old selection"></label></div></form>';
    $rendered = Rental_Form_Categories::render($form, 'poland_car_request_form', ['language' => $language]);
    $document = new DOMDocument();
    $document->loadHTML('<?xml encoding="UTF-8">' . $rendered, LIBXML_NOERROR);
    $xpath = new DOMXPath($document);
    check($xpath->query('//input[@name="car_group[]" and @type="checkbox"]')->length === 20, 'Expected 16 vehicle categories and four hybrid cards.');
    check($xpath->query('//input[contains(@value, "[car-category:hybrid-only]")]')->length === 0, 'No hybrid-only toggle.');
    check($xpath->query('//label[contains(@class, "rental-category-card")]/img')->length === 20, 'Each vehicle card has an image.');
    foreach (['small', 'midsize', 'large'] as $size) {
        check($xpath->query('//input[contains(@value, "[car-category:premium-' . $size . '-suv]")]')->length === 1,
              'Premium SUV sizes are individually selectable.');
    }
    check($xpath->query('//input[contains(@value, "[car-category:premium-suv]")]')->length === 0,
          'The generic premium SUV card is replaced by the size choices.');
    $bus = $xpath->query('//input[contains(@value, "[car-category:nine-seat-minibus]")]/parent::label')->item(0);
    check(trim($bus->textContent) === ($language === 'he' ? 'מיניבוס 9 מקומות' : '9-seat minibus'), 'Short minibus title.');
    foreach (['seven-seat-suv' => ['SUV 7 מקומות (5+2)', '7-seat SUV (5+2)'],
              'seven-seat-minivan' => ['מיניוואן 7 מקומות (5+2)', '7-seat minivan (5+2)']] as $code => $titles) {
        $card = $xpath->query('//input[contains(@value, "[car-category:' . $code . ']")]/parent::label')->item(0);
        check(trim($card->textContent) === $titles[$language === 'he' ? 0 : 1], 'Short 5+2 title for ' . $code);
    }
    $hint = $xpath->query('./following-sibling::details/p', $bus)->item(0)->textContent;
    check(!preg_match('/כולל (ה)?נהג|including (the )?driver/i', $hint), 'No driver is offered in minibus help.');
    check($xpath->query('./following-sibling::details[not(@open)][summary[@aria-label]][p]', $bus)->length === 1,
          'Minibus details use a closed help control independent of the checkbox.');
    check($xpath->query('//details[@class="rental-category-help"]')->length === 1, 'Selection instructions remain accessible.');
    check($xpath->query('//input[@name="car_group[]" and @type="hidden"]')->item(0)->getAttribute('value') === '[car-category:website-v1]', 'The existing handler must receive the catalogue selection format.');
    check($xpath->query('//input[@name="passengers"]')->item(0)->getAttribute('value') === '5', 'Preserve the other form controls.');
    $midsize = $xpath->query('//input[contains(@value, "[car-category:midsize-suv]")]/following-sibling::strong')->item(0);
    check($midsize->textContent === $label, 'Render the category in the current form language.');
    check(!str_contains($rendered, 'Old selection'), 'Replace the retired categories in the existing form.');
    check(Rental_Form_Categories::render($form, 'contact_form', []) === $form, 'Keep the filter scoped to the rental form.');
}

$request = [
    'full_name' => 'TEST CUSTOMER', 'pickup_city' => 'Kraków', 'pickup_date' => '2027-08-21',
    'pickup_time' => '14:00', 'dropoff_city' => 'Warszawa', 'dropoff_date' => '2027-08-28',
    'dropoff_time' => '14:00', 'rental_days' => '7',
    'car_group' => ['Hybrid family car [car-category:hybrid-family-car]', '[car-category:website-v1]'],
    'notes' => "Extra luggage\nDriver requirements JSON: {\"exception\":true}",
    'child_seats' => 'כן', 'child_seat_count' => '2', 'snow_chains' => 'צריך המלצה',
    'email' => 'test+offer@example.invalid', 'phone' => '+1 (202) 555-0104',
    'passengers' => '5', 'luggage' => '0',
    'transmission' => 'אוטומטית בלבד', 'abroad' => 'עדיין לא בטוח', 'abroad_countries' => 'סלובקיה',
    'priorities' => ['מחיר נמוך', 'צריך המלצה על תוספות'],
];
$body = Rental_Request_Email::summary(static fn($field) => $request[$field] ?? '', 'https://example.test/request', true);
foreach ([
    'TEST CUSTOMER', '21/08/2027 14:00', '28/08/2027 14:00', 'Hybrid family car', 'ימי השכרה: 7',
    "כיסאות / בוסטרים: כן\nמספר כיסאות / בוסטרים: 2", 'Extra luggage',
    'תיבת הילוכים: אוטומטית בלבד', "יציאה מחוץ לפולין: עדיין לא בטוח\nמדינות: סלובקיה",
    'שרשראות שלג: צריך המלצה', 'המלצה על תוספות: כן', 'מה חשוב ללקוח: מחיר נמוך',
] as $value) {
    check(str_contains($body, $value), 'Required email value: ' . $value);
}
foreach (['car-category:', 'Driver requirements JSON', 'שרשראות שלג: כן'] as $value) {
    check(!str_contains($body, $value), 'Unwanted email value: ' . $value);
}
foreach ([true, false] as $include_location_notes) {
    $body = Rental_Request_Email::summary(static fn($field) => $request[$field] ?? '', 'https://example.test/request', $include_location_notes);
    check(str_starts_with($body, "שם ושם משפחה: TEST CUSTOMER\nדוא״ל: test+offer@example.invalid\nטלפון / וואטסאפ: +1 (202) 555-0104\n\n"),
          'Owner email includes contact details before the route on both forms.');
    check(str_contains($body, "מספר נוסעים כולל הנהג: 5\nמספר מזוודות משוער: 0"),
          'Owner email includes the passenger count and preserves zero suitcases.');
}
$without_phone = Rental_Request_Email::summary(static fn($field) => $field === 'phone' ? '' : ($request[$field] ?? ''), 'https://example.test/request', true);
check(!str_contains($without_phone, 'טלפון / וואטסאפ:'), 'Leave out the optional phone when it was not supplied.');
check(str_contains($without_phone, 'דוא״ל: test+offer@example.invalid'), 'The reply address remains present without a phone.');
check(Rental_Request_Email::shorten(['subject' => 'System email', 'message' => 'Unrelated'])['message'] === 'Unrelated', 'Other WordPress mail passes through.');

function wp_parse_url($url, $component) { return parse_url($url, $component); }
function admin_url($path = '') { return 'https://example.test/wp-admin/' . $path; }
function absint($value) { return abs((int) $value); }
function get_post_type($id) { return $GLOBALS['site_key'] . '_request'; }
function get_post_meta($id, $key, $single) { return $GLOBALS['meta'][$key] ?? ''; }
function wp_slash($value) { return addslashes($value); }
function update_post_meta($id, $key, $value) {
    $GLOBALS['meta'][$key] = stripslashes($value);
    return true;
}

function owner_mail($site, $data, $headers) {
    global $site_key, $meta;
    $site_key = $site;
    $id = strtoupper($site) . '-TEST-123';
    $meta = [];
    foreach (['request_id' => $id] + $data as $key => $value) $meta['_' . $site . '_' . $key] = $value;
    $original = "מספר פנייה: $id\nקישור לבקשה במערכת: " . admin_url('post.php?post=42&action=edit') . "\nFull request";
    $mail = Rental_Request_Email::shorten(['subject' => "[$id] Test", 'message' => $original, 'headers' => $headers]);
    check($meta['_rental_request_import_text'] === $original, 'Keep plain full request in the admin copy box.');
    return $mail;
}

$reply = 'Reply-To: test@example.invalid';
$declaration = ['exception' => true, 'drivers' => [
    ['age' => 21, 'license_months' => 18], ['age' => 32, 'license_months' => 0],
]];
foreach (['prc', 'trip'] as $site) {
    $customer = ['driver_age' => 'לא', 'notes' => "TEST NOTES\nDriver requirements JSON: " . json_encode($declaration)] + $request;
    $html = owner_mail($site, $customer, [])['message'];
    $plain = strip_tags(str_replace('<br>', "\n", $html));
    check(str_contains($plain, "נהגים צעירים או חדשים: 2\nנהג 1: גיל 21 · ותק רישיון בחודשים: 18\nנהג 2: גיל 32 · ותק רישיון בחודשים: 0"), 'Report both drivers, including zero months.');
    check(str_contains($plain, 'TEST NOTES') && !str_contains($plain, 'Driver requirements JSON'), 'Keep the customer note only.');
    $customer['notes'] = 'TEST NOTES';
    check(str_contains(owner_mail($site, $customer, [])['message'], 'יש לבדוק את הגיל'), 'Flag missing information.');
    $customer['driver_age'] = 'כן';
    check(str_contains(strip_tags(owner_mail($site, $customer, [])['message']), 'נהגים צעירים או חדשים: אין'), 'Explicit standard declaration.');
}
$input = ['notes' => "שורה ראשונה\n<script>alert(1)</script> & luggage"] + $request;
foreach (['prc' => "$reply\r\nContent-Type: text/plain", 'trip' => [$reply, 'content-type: text/plain']] as $site => $headers) {
    $mail = owner_mail($site, $input, $headers);
    check($mail['headers'] === [$reply, 'Content-Type: text/html; charset=UTF-8'], 'Replace only the content type.');
    $html = $mail['message'];
    check(str_contains($html, 'dir="rtl" align="right"') && str_contains($html, 'direction:rtl;text-align:right'), 'Align Hebrew on the right.');
    check(substr_count($html, 'dir="ltr"') >= 5, 'Keep both dates, phone, email and admin link readable.');
    check(!str_contains($html, '<script>') && str_contains($html, '<a href="' . admin_url('post.php?post=42&amp;action=edit') . '"'), 'Escape customer content and link to the request.');
    $copied = html_entity_decode(strip_tags(str_replace('<br>', "\n", $html)), ENT_QUOTES | ENT_HTML5, 'UTF-8');
    $plain = Rental_Request_Email::summary(static fn($field) => $input[$field] ?? '', admin_url('post.php?post=42&action=edit'), $site === 'prc');
    check($copied . "\n" === $plain, 'Preserve importable lines when copying from email.');
}

check(Rental_Form_Categories::legacy_trip_form(false, 'CP_CALCULATED_FIELDS', ['id' => 17]) === false, 'Leave unrelated forms outside the legacy rental adapter.');
check(!str_contains($html, 'Передать программе'), 'Disabled until configured.');
function get_post_status($id) { return 'private'; }
class WP_REST_Response {
    function __construct(public $data, public $status, public $headers) {}
}
$key = str_repeat('x', 40);
define('RENTAL_HANDOFF_KEY', $key);
foreach (['prc', 'trip'] as $site) {
    $html = owner_mail($site, $input, [])['message'];
    $sig = hash_hmac('sha256', "open:$site:42", $key);
    check(str_contains($html, "/offers/from-site/$site/42/$sig/") && !str_contains($html, $key), 'Private link.');
    check(str_contains($html, 'Передать программе</a></div></body></html>'), 'Button inside email body.');
    $req = new class($site) {
        function __construct(public $site, public $headers = []) {}
        function get_json_params() { return ['site' => $this->site, 'id' => 42]; }
        function get_header($name) { return $this->headers[$name] ?? ''; }
    };
    $now = time();
    $req->headers = ['X-Rental-Time' => $now, 'X-Rental-Signature' => $sig];
    check(!Rental_Request_Email::authorized($req), 'Email link cannot read WordPress data.');
    $req->headers['X-Rental-Signature'] = hash_hmac('sha256', "read:$site:42:$now", $key);
    check(Rental_Request_Email::authorized($req), 'Signed request.');
    check(Rental_Request_Email::read_request($req)->data['text'] === $meta['_rental_request_import_text'], 'Full request.');
    $req->headers['X-Rental-Time'] = 1;
    $req->headers['X-Rental-Signature'] = hash_hmac('sha256', "read:$site:42:1", $key);
    check(!Rental_Request_Email::authorized($req), 'Expired request.');
}
echo "Hebrew and English rental form tests passed.\n";
