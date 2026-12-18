<?php
/**
 * Plugin Name: Rental Form Categories
 * Description: Shared vehicle categories for the existing car rental request forms.
 * Version: 1.0.0
 */
defined('ABSPATH') || exit;

final class Rental_Form_Categories {
    public static function settings($language) {
        $catalogue_path = __DIR__ . '/categories.json';
        if (!is_readable($catalogue_path)) return ['options' => []];
        $catalogue = json_decode(file_get_contents($catalogue_path), true);
        if (!$catalogue) return ['options' => []];
        $english = $language === 'en';
        $options = [];
        foreach ($catalogue ?: [] as $category) {
            $code = $category['code'];
            $option = ['code' => $code, 'title' => $category[$english ? 'name_en' : 'name_he']];
            if ($code === 'nine-seat-minibus') {
                $option['detail'] = $english
                    ? 'A category B licence recognised in Poland is sufficient for a vehicle with a maximum authorised mass of up to 3.5 tonnes.'
                    : 'רישיון B המוכר בפולין מספיק לרכב שמשקלו הכולל המותר עד 3.5 טון.';
            }
            $options[] = $option;
        }
        $options[] = ['code' => 'hybrid-only', 'title' => $english ? 'Hybrid only' : 'היברידי בלבד'];
        return ['options' => $options, 'previous' => $english ? 'Previous selection' : 'בחירה קודמת'];
    }

    public static function render($output, $tag, $attributes) {
        if ($tag === 'trip_car_request_form' && strpos($output, 'id="rental"') !== false) {
            $language = (($attributes['language'] ?? '') === 'en' || (function_exists('pll_current_language') && pll_current_language('slug') === 'en'))
                ? 'en' : 'he';
            $settings = self::settings($language);
            if ($settings['options']) {
                wp_enqueue_script('rental-form-categories', plugin_dir_url(__FILE__) . 'trip-categories.js', ['trip-page'], '1.0.0', true);
                wp_add_inline_script('rental-form-categories', 'window.RentalFormCategories=' . wp_json_encode($settings, JSON_HEX_TAG) . ';', 'before');
            }
            return $output;
        }
        if ($tag !== 'poland_car_request_form' || !class_exists('DOMDocument') || strpos($output, 'prc-car-grid') === false) {
            return $output;
        }

        $document = new DOMDocument('1.0', 'UTF-8');
        $previous = libxml_use_internal_errors(true);
        $document->loadHTML('<?xml encoding="UTF-8"><div id="rental-categories-root">' . $output . '</div>', LIBXML_HTML_NOIMPLIED | LIBXML_HTML_NODEFDTD | LIBXML_NONET);
        libxml_clear_errors();
        libxml_use_internal_errors($previous);
        $xpath = new DOMXPath($document);
        $grid = $xpath->query('//form[@id="prcRequestForm"]//*[contains(concat(" ", normalize-space(@class), " "), " prc-car-grid ")][.//input[@name="car_group[]"]]')->item(0);
        if (!$grid) return $output;

        $english = $xpath->query('//form[@id="prcRequestForm"]//input[@name="prc_client_language" and @value="en"]')->length > 0;
        $options = self::settings($english ? 'en' : 'he')['options'];
        if (!$options) return $output;
        while ($grid->firstChild) $grid->removeChild($grid->firstChild);
        foreach ($options as $option) {
            $label = $document->createElement('label');
            $label->setAttribute('class', 'prc-car-card');
            $input = $document->createElement('input');
            $input->setAttribute('type', 'checkbox');
            $input->setAttribute('name', 'car_group[]');
            $input->setAttribute('value', $option['title'] . ' [car-category:' . $option['code'] . ']');
            $label->appendChild($input);
            $title = $document->createElement('strong');
            $title->appendChild($document->createTextNode($option['title']));
            $label->appendChild($title);
            if (isset($option['detail'])) {
                $detail = $document->createElement('span');
                $detail->appendChild($document->createTextNode($option['detail']));
                $label->appendChild($detail);
            }
            if ($option['code'] === 'hybrid-only') {
                $grid->parentNode->insertBefore($label, $grid->nextSibling);
            } else {
                $grid->appendChild($label);
            }
        }
        $marker = $document->createElement('input');
        $marker->setAttribute('name', 'car_group[]');
        $marker->setAttribute('type', 'hidden');
        $marker->setAttribute('value', '[car-category:website-v1]');
        $grid->parentNode->insertBefore($marker, $grid->nextSibling);

        $result = '';
        foreach ($document->getElementById('rental-categories-root')->childNodes as $node) {
            $result .= $document->saveHTML($node);
        }
        return $result;
    }

    public static function legacy_trip_form($output, $tag, $attributes) {
        if ($output !== false || strtolower($tag) !== 'cp_calculated_fields' || (int)($attributes['id'] ?? 0) !== 18) {
            return $output;
        }
        global $trip_rental_instance;
        if (!($trip_rental_instance instanceof Trip_Car_Request_Form) || !function_exists('prc_locations_catalog')) {
            return $output;
        }
        if (!wp_script_is('trip-page', 'enqueued')) $trip_rental_instance->page_assets();
        if (!wp_script_is('prc-program-locations', 'enqueued')) {
            $locations = prc_locations_public_labels(prc_locations_catalog());
            if (!$locations) {
                return '<p><a href="' . esc_url(home_url('/rent-a-car-in-poland/#rental')) . '">לטופס בקשת הצעת מחיר להשכרת רכב</a></p>';
            }
            wp_add_inline_script('trip-page', 'window.PRC_PROGRAM_LOCATIONS=' . wp_json_encode($locations, JSON_HEX_TAG) . ';', 'before');
            wp_enqueue_script('prc-program-locations', plugins_url('prc-program-locations/locations.js'), ['trip-page'], '1.0.2', true);
        }
        return do_shortcode('[trip_car_request_form]');
    }
}

add_filter('pre_do_shortcode_tag', ['Rental_Form_Categories', 'legacy_trip_form'], 10, 3);
add_filter('do_shortcode_tag', ['Rental_Form_Categories', 'render'], 30, 3);
