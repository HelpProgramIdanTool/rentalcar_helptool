<?php
/**
 * Plugin Name: PRC Program Locations
 * Description: Shared program city and handover choices for both rental enquiry forms.
 * Version: 1.0.2
 */
defined('ABSPATH') || exit;

add_filter('script_loader_src', function ($src, $handle) {
    return $handle === 'trip-page' ? plugins_url('trip-controller.js', __FILE__) . '?ver=1.0.2' : $src;
}, 20, 2);

function prc_locations_valid_catalog($data) {
    if (!is_array($data) || ($data['version'] ?? 0) !== 1 || !is_array($data['cities'] ?? null)
        || !is_array($data['wording'] ?? null) || ($data['services'] ?? []) !== ['AIRPORT', 'ADDRESS', 'CITY_BRANCH']) return false;
    foreach ($data['cities'] as $city) {
        if (!is_string($city['value'] ?? null) || !$city['value'] || !is_string($city['label'] ?? null)
            || !is_bool($city['foreign'] ?? null)) return false;
    }
    foreach (['Hebrew', 'English'] as $language) {
        foreach (['choose', 'other', 'details', 'unavailable', 'invalid', 'AIRPORT', 'ADDRESS', 'CITY_BRANCH'] as $key) {
            if (!is_string($data['wording'][$language][$key] ?? null) || !$data['wording'][$language][$key]) return false;
        }
    }
    return true;
}

function prc_locations_catalog() {
    $cached = get_transient('prc_program_locations_v1');
    if (prc_locations_valid_catalog($cached)) return $cached;
    if (!get_transient('prc_program_locations_retry')) {
        // Fixed public endpoint. Never forward a visitor's cookies, IP or form contents.
        $response = wp_safe_remote_get('https://rentalcar-helptool.onrender.com/public/locations/',
            ['timeout' => 3, 'redirection' => 0, 'limit_response_size' => 65536]);
        $data = !is_wp_error($response) && wp_remote_retrieve_response_code($response) === 200
            ? json_decode(wp_remote_retrieve_body($response), true) : null;
        if (prc_locations_valid_catalog($data)) {
            set_transient('prc_program_locations_v1', $data, 300);
            update_option('prc_program_locations_last_good', ['at' => time(), 'data' => $data], false);
            return $data;
        }
        set_transient('prc_program_locations_retry', 1, 60);
    }
    $saved = get_option('prc_program_locations_last_good', []);
    return ($saved['at'] ?? 0) > time() - DAY_IN_SECONDS && prc_locations_valid_catalog($saved['data'] ?? null)
        ? $saved['data'] : null;
}

function prc_locations_public_labels($data) {
    if (!$data) return $data;
    $labels = get_option('prc_program_city_labels_he', null);
    if (!is_array($labels)) {
        $labels = json_decode(file_get_contents(__DIR__ . '/city-labels-he.json'), true) ?: [];
        update_option('prc_program_city_labels_he', $labels, false);
    }
    foreach ($data['cities'] as &$city) {
        // Operator labels can be Russian. Never use them in the customer form.
        $name = $city['value'];
        $label = $labels[$name] ?? $name;
        if (!is_string($label) || preg_match('/\p{Cyrillic}/u', $label)) $label = $name;
        $city['label'] = $label === $name ? $name : $label . ' · ' . $name;
    }
    unset($city);
    return $data;
}

register_activation_hook(__FILE__, function () {
    if (!is_readable(__DIR__ . '/trip-controller.js')) wp_die('Install the complete packaged plugin, including its Trip controller.');
    if (!prc_locations_catalog()) wp_die('Install the program update and its location wording before activating this plugin.');
});

add_action('wp_enqueue_scripts', function () {
    if (!is_singular() || is_preview() || isset($_GET['et_fb'])) return;
    $post = get_post();
    if (!$post) return;
    $native = has_shortcode($post->post_content, 'poland_car_request_form');
    $trip = has_shortcode($post->post_content, 'trip_car_request_form') || (is_page(85) && wp_script_is('trip-page', 'enqueued'));
    if (!$native && !$trip) return;
    $data = prc_locations_public_labels(prc_locations_catalog());
    // Load before the existing Trip controller, so its validation uses the same cities.
    $handle = $trip ? 'trip-page' : 'poland-car-request-form';
    wp_add_inline_script($handle, 'window.PRC_PROGRAM_LOCATIONS=' . wp_json_encode($data) . ';', 'before');
    wp_enqueue_script('prc-program-locations', plugins_url('locations.js', __FILE__), [$handle], '1.0.2', true);
}, 100);

function prc_locations_validate_submission($data, $catalog) {
    if (!is_array($data) || !prc_locations_valid_catalog($catalog)) return false;
    $names = array_column($catalog['cities'], 'value');
    if (isset($data['trip_ui']) && !is_string($data['trip_ui'])) return false;
    $trip = isset($data['trip_ui']) ? json_decode($data['trip_ui'], true) : null;
    if (isset($data['trip_ui']) && !is_array($trip)) return false;
    foreach (['pickup' => 'pickup', 'dropoff' => 'return'] as $prefix => $trip_side) {
        $selection = is_array($trip) ? ($trip[$trip_side . 'City'] ?? '') : ($data['prc_' . $prefix . '_selection'] ?? '');
        if (!is_string($data[$prefix . '_city'] ?? null)) return false;
        $city = trim($data[$prefix . '_city']);
        $service = is_array($trip) ? ($trip[$trip_side . 'Place'] ?? '') : ($data['prc_' . $prefix . '_service'] ?? '');
        if (!in_array($service, $catalog['services'], true)) return false;
        if ($selection === 'OTHER') {
            if (is_array($trip) && (!is_string($trip[$trip_side . 'OtherCity'] ?? null) || !is_string($trip[$trip_side . 'Country'] ?? null))) return false;
            if (!is_array($trip) && !is_string($data['prc_' . $prefix . '_other'] ?? null)) return false;
            $detail = is_array($trip) ? trim(($trip[$trip_side . 'OtherCity'] ?? '') . ', ' . ($trip[$trip_side . 'Country'] ?? ''))
                : trim((string)($data['prc_' . $prefix . '_other'] ?? ''));
            if (mb_strlen($detail) < 3 || mb_strlen($detail) > 200 || $city !== $detail) return false;
            if (is_array($trip) && (!trim($trip[$trip_side . 'OtherCity'] ?? '') || !trim($trip[$trip_side . 'Country'] ?? ''))) return false;
        } elseif (!in_array($selection, $names, true) || $city !== $selection) return false;
    }
    return true;
}

// Run before either existing form handler. Their nonce, date and duplicate
// checks remain in place. Unknown cities cannot bypass the visible choices.
foreach (['poland_car_request_submit', 'trip_car_request_submit'] as $action) {
    $check = function () {
        $catalog = prc_locations_catalog();
        $data = wp_unslash($_POST);
        if (prc_locations_validate_submission($data, $catalog)) return;
        $english = ($data['prc_client_language'] ?? '') === 'en';
        $words = $catalog['wording'][$english ? 'English' : 'Hebrew'] ?? [];
        wp_die(esc_html($words['invalid'] ?? 'Please reload the form and choose the locations again.'), '',
            ['response' => 422, 'back_link' => true]);
    };
    add_action('admin_post_' . $action, $check, 1);
    add_action('admin_post_nopriv_' . $action, $check, 1);
}
