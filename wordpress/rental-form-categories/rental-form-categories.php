<?php
/**
 * Plugin Name: Rental Form Categories
 * Description: Shared vehicle categories for the existing car rental request forms.
 * Version: 1.3.1
 */
defined('ABSPATH') || exit;
require_once __DIR__ . '/request-email.php';

final class Rental_Form_Categories {
    const VERSION = '1.3.1';

    public static function settings($language) {
        $catalogue_path = __DIR__ . '/categories.json';
        if (!is_readable($catalogue_path)) return ['options' => []];
        $catalogue = json_decode(file_get_contents($catalogue_path), true);
        if (!$catalogue) return ['options' => []];
        $english = $language === 'en';
        $options = [];
        foreach ($catalogue ?: [] as $category) {
            $code = $category['code'];
            $option = [
                'code' => $code,
                'title' => $category[$english ? 'name_en' : 'name_he'],
                'photo' => plugin_dir_url(__FILE__) . 'cars/' . $category['photo'] . '.webp',
            ];
            if ($code === 'nine-seat-minibus') {
                $option['detail'] = $english
                    ? 'Minibus with 9 seats including the driver. A category B licence recognised in Poland is sufficient for a vehicle with a maximum authorised mass of up to 3.5 tonnes.'
                    : 'מיניבוס עם 9 מקומות כולל הנהג. רישיון B המוכר בפולין מספיק לרכב שמשקלו הכולל המותר עד 3.5 טון.';
                $option['detail_label'] = $english ? 'About 9-seat vehicles' : 'מידע על רכב 9 מקומות';
            }
            $options[] = $option;
        }
        return [
            'options' => $options,
            'previous' => $english ? 'Previous selection' : 'בחירה קודמת',
            'hybrids' => $english ? 'Hybrid cars' : 'רכבים היברידיים',
            'help' => $english ? 'How to choose a car' : 'איך בוחרים רכב?',
            'caption' => $english
                ? 'Select one or more groups. The pictures are illustrative and models vary by rental company.'
                : 'אפשר לסמן כמה קבוצות. התמונות להמחשה בלבד, והדגמים משתנים בין החברות.',
            'instructions' => $english
                ? 'Your booking is for a vehicle group. I check availability for your dates when preparing your quote.'
                : 'ההזמנה היא לקבוצת רכב, ללא התחייבות לדגם מסוים. אבדוק את הזמינות לתאריכים שלכם בזמן הכנת ההצעה.',
        ];
    }

    public static function render($output, $tag, $attributes) {
        if ($tag === 'trip_car_request_form' && strpos($output, 'id="rental"') !== false) {
            $language = (($attributes['language'] ?? '') === 'en' || (function_exists('pll_current_language') && pll_current_language('slug') === 'en'))
                ? 'en' : 'he';
            $settings = self::settings($language);
            if ($settings['options']) {
                wp_enqueue_style('rental-form-categories', plugin_dir_url(__FILE__) . 'cards.css', [], self::VERSION);
                wp_enqueue_script('rental-form-categories', plugin_dir_url(__FILE__) . 'trip-categories.js', ['trip-page'], self::VERSION, true);
                wp_enqueue_script('rental-form-quantities', plugin_dir_url(__FILE__) . 'quantity-controls.js', ['trip-page'], self::VERSION, true);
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
        $settings = self::settings($english ? 'en' : 'he');
        $options = $settings['options'];
        if (!$options) return $output;
        wp_enqueue_style('rental-form-categories', plugin_dir_url(__FILE__) . 'cards.css', [], self::VERSION);
        wp_enqueue_script('rental-form-quantities', plugin_dir_url(__FILE__) . 'quantity-controls.js', [], self::VERSION, true);
        $grid->setAttribute('class', $grid->getAttribute('class') . ' rental-category-grid');
        $help = $document->createElement('details');
        $help->setAttribute('class', 'rental-category-help');
        foreach (['summary' => $settings['help'], 'p' => $settings['instructions']] as $element => $value) {
            $node = $document->createElement($element);
            $node->appendChild($document->createTextNode($value));
            $help->appendChild($node);
        }
        $previous_hint = $xpath->query('preceding-sibling::*[1][contains(concat(" ", normalize-space(@class), " "), " prc-hint ")]', $grid)->item(0);
        if ($previous_hint) $grid->parentNode->removeChild($previous_hint);
        $caption = $document->createElement('p');
        $caption->setAttribute('class', 'rental-category-caption');
        $caption->appendChild($document->createTextNode($settings['caption']));
        $grid->parentNode->insertBefore($caption, $grid);
        $grid->parentNode->insertBefore($help, $grid);
        $selected = [];
        $selected_codes = [];
        foreach ($xpath->query('.//input[@checked]', $grid) as $choice) {
            $value = $choice->getAttribute('value');
            $selected[] = $value;
            if (preg_match('/\[car-category:([a-z0-9-]+)\]$/D', $value, $match)) {
                $selected_codes[] = $match[1];
            }
        }
        while ($grid->firstChild) $grid->removeChild($grid->firstChild);
        $in_hybrids = false;
        foreach ($options as $option) {
            if (!$in_hybrids && strpos($option['code'], 'hybrid-') === 0) {
                $heading = $document->createElement('h4');
                $heading->appendChild($document->createTextNode($settings['hybrids']));
                $heading->setAttribute('class', 'rental-category-heading');
                $grid->appendChild($heading);
                $in_hybrids = true;
            }
            $label = $document->createElement('label');
            $label->setAttribute('class', 'prc-car-card rental-category-card');
            $input = $document->createElement('input');
            $input->setAttribute('type', 'checkbox');
            $input->setAttribute('name', 'car_group[]');
            $input->setAttribute('value', $option['title'] . ' [car-category:' . $option['code'] . ']');
            if (in_array($input->getAttribute('value'), $selected, true) || in_array($option['code'], $selected_codes, true)) {
                $input->setAttribute('checked', 'checked');
            }
            $label->appendChild($input);
            $title = $document->createElement('strong');
            $title->appendChild($document->createTextNode($option['title']));
            $label->appendChild($title);
            $photo = $document->createElement('img');
            foreach (['src' => $option['photo'], 'alt' => '', 'loading' => 'lazy', 'width' => '480', 'height' => '300'] as $name => $value) {
                $photo->setAttribute($name, $value);
            }
            $label->appendChild($photo);
            if (isset($option['detail'])) {
                $card = $document->createElement('div');
                $card->setAttribute('class', 'rental-card-with-help');
                $card->appendChild($label);
                $detail = $document->createElement('details');
                $detail->setAttribute('class', 'rental-card-help');
                $control = $document->createElement('summary', '?');
                $control->setAttribute('aria-label', $option['detail_label']);
                $description = $document->createElement('p');
                $description->appendChild($document->createTextNode($option['detail']));
                $detail->appendChild($control);
                $detail->appendChild($description);
                $card->appendChild($detail);
                $grid->appendChild($card);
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
