<?php
define('ABSPATH', __DIR__);
function add_filter(...$arguments) {}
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
    $document->loadHTML('<?xml encoding="UTF-8">' . $rendered);
    $xpath = new DOMXPath($document);
    check($xpath->query('//input[@name="car_group[]" and @type="checkbox"]')->length === 15, 'Expected 14 categories and a separate hybrid preference.');
    check($xpath->query('//input[@name="car_group[]" and @type="hidden"]')->item(0)->getAttribute('value') === '[car-category:website-v1]', 'The existing handler must receive the catalogue selection format.');
    check($xpath->query('//input[@name="passengers"]')->item(0)->getAttribute('value') === '5', 'Preserve the other form controls.');
    $midsize = $xpath->query('//input[contains(@value, "[car-category:midsize-suv]")]/following-sibling::strong')->item(0);
    check($midsize->textContent === $label, 'Render the category in the current form language.');
    check(!str_contains($rendered, 'Old selection'), 'Replace the retired categories in the existing form.');
    check(Rental_Form_Categories::render($form, 'contact_form', []) === $form, 'Keep the filter scoped to the rental form.');
}

check(Rental_Form_Categories::legacy_trip_form(false, 'CP_CALCULATED_FIELDS', ['id' => 17]) === false, 'Leave unrelated forms outside the legacy rental adapter.');
echo "Hebrew and English rental form tests passed.\n";
