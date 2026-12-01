<?php
/**
 * Plugin Name: Rental Form Monitor
 * Description: Authenticated form probes and privacy-safe failure notifications.
 * Version: 1.0.0
 */
defined('ABSPATH') || exit;

final class Rental_Form_Monitor {
    private static $testing = false;
    const WEBHOOK = 'https://rentalcar-helptool.onrender.com/form-monitor/event/';

    public static function settings() {
        $settings = get_option('rental_form_monitor_settings', []);
        if (empty($settings['key'])) {
            $settings = ['key'=>wp_generate_password(64, false, false)];
            add_option('rental_form_monitor_settings', $settings, '', false);
            $settings = get_option('rental_form_monitor_settings', []);
        }
        return $settings;
    }

    public static function authorize($request) {
        $time = $request->get_header('x-rental-time');
        $signature = $request->get_header('x-rental-signature');
        $settings = self::settings();
        return ctype_digit((string)$time) && abs(time() - (int)$time) <= 120 &&
            hash_equals(hash_hmac('sha256', $time . "\n" . $request->get_body(), $settings['key']), (string)$signature);
    }

    public static function engine() {
        global $shortcode_tags;
        foreach (['poland_car_request_form', 'trip_car_request_form'] as $tag) {
            $callback = $shortcode_tags[$tag] ?? null;
            if (is_array($callback) && is_object($callback[0])) return $callback[0];
        }
        throw new RuntimeException('handler_missing');
    }

    public static function invoke($engine, $method, ...$args) {
        $reflection = new ReflectionMethod($engine, $method);
        $reflection->setAccessible(true);
        return $reflection->invoke($engine, ...$args);
    }

    public static function probe($request) {
        nocache_headers();
        $input = $request->get_json_params();
        $old_post = $_POST;
        $id = 0;
        $block_mail = function () { return false; };
        self::$testing = true;
        add_filter('pre_wp_mail', $block_mail, PHP_INT_MAX);
        $private = function ($data) { $data['post_status'] = 'private'; return $data; };
        try {
            $engine = self::engine();
            $class = get_class($engine);
            $nonce_action = constant($class . '::NONCE_ACTION');
            if (!wp_verify_nonce((string)($input['nonce'] ?? ''), $nonce_action)) throw new RuntimeException('nonce_expired');
            $expected_action = $nonce_action;
            if (!has_action('admin_post_nopriv_' . $expected_action)) throw new RuntimeException('submit_handler_missing');
            $now = new DateTimeImmutable('now', new DateTimeZone('Europe/Warsaw'));
            $_POST = ['full_name'=>'RENTAL FORM MONITOR', 'email'=>'monitor@example.invalid', 'phone'=>'000000000',
                'driver_age'=>'כן', 'pickup_city'=>'Kraków', 'dropoff_city'=>'Kraków',
                'pickup_place'=>'נמל תעופה', 'dropoff_place'=>'נמל תעופה',
                'pickup_date'=>$now->modify('+3 days')->format('Y-m-d'),
                'dropoff_date'=>$now->modify('+5 days')->format('Y-m-d'),
                'pickup_time'=>'10:30', 'dropoff_time'=>'11:00', 'passengers'=>'2', 'luggage'=>'2',
                'transmission'=>'אוטומטי', 'abroad'=>'לא', 'confirm'=>'כן', 'gps'=>'לא'];
            $data = self::invoke($engine, 'collect_data');
            $normalized = self::invoke($engine, 'validate_and_normalize_data', $data);
            if (is_wp_error($normalized)) throw new RuntimeException('validation_failed');
            // Use the real save/read methods, but never the send/dedup/retry workflow.
            add_filter('wp_insert_post_data', $private, PHP_INT_MAX);
            $id = self::invoke($engine, 'save_request', 'RENTAL-MONITOR-' . wp_generate_uuid4(), $normalized);
            remove_filter('wp_insert_post_data', $private, PHP_INT_MAX);
            if (is_wp_error($id) || !$id) { $id = 0; throw new RuntimeException('storage_failed'); }
            $saved = self::invoke($engine, 'get_saved_request_data', $id);
            foreach (['full_name','email','pickup_city','dropoff_city','pickup_date','dropoff_date',
                      'pickup_time','dropoff_time','passengers','luggage'] as $field) {
                if (($saved[$field] ?? null) !== ($normalized[$field] ?? null)) throw new RuntimeException('data_roundtrip_failed');
            }
            $body = self::invoke($engine, 'build_email_body', $saved, 'MONITOR', $id);
            if (!is_string($body) || strpos($body, 'monitor@example.invalid') === false || strpos($body, '10:30') === false)
                throw new RuntimeException('email_render_failed');
            $recipient = defined($class . '::EMAIL_TO') ? constant($class . '::EMAIL_TO') : self::invoke($engine, 'recipient');
            if (!array_filter(array_map('is_email', preg_split('/[,;\s]+/', $recipient)))) throw new RuntimeException('recipient_missing');
            if (get_option('rental_form_monitor_mail_failed', false)) throw new RuntimeException('smtp_failed');
            $result = ['ok'=>true, 'checks'=>['nonce','handler','validation','storage','data_roundtrip','email_render','recipient'],
                       'mail_sent'=>false, 'incident'=>get_option('rental_form_monitor_incident', [])];
        } catch (Throwable $error) {
            $known = ['handler_missing','nonce_expired','submit_handler_missing','validation_failed','storage_failed',
                      'data_roundtrip_failed','email_render_failed','recipient_missing','smtp_failed'];
            $result = ['ok'=>false, 'error'=>in_array($error->getMessage(), $known, true) ? $error->getMessage() : 'probe_exception'];
        } finally {
            remove_filter('wp_insert_post_data', $private, PHP_INT_MAX);
            if ($id) {
                wp_delete_post($id, true);
                if (get_post($id)) $result = ['ok'=>false, 'error'=>'probe_cleanup_failed'];
            }
            remove_filter('pre_wp_mail', $block_mail, PHP_INT_MAX);
            $_POST = $old_post;
            self::$testing = false;
        }
        $response = new WP_REST_Response($result, $result['ok'] ? 200 : 503);
        $response->header('Cache-Control', 'no-store, private');
        return $response;
    }

    public static function incident($code) {
        if (self::$testing) return;
        $old = get_option('rental_form_monitor_incident', []);
        if (($old['code'] ?? '') === $code && time() - ($old['time'] ?? 0) < 300) return;
        $event = ['site'=>wp_parse_url(home_url(), PHP_URL_HOST), 'code'=>$code, 'time'=>time(), 'id'=>wp_generate_uuid4()];
        update_option('rental_form_monitor_incident', $event, false);
        $settings = self::settings();
        $body = wp_json_encode($event);
        $time = (string)time();
        wp_remote_post(self::WEBHOOK, ['timeout'=>5, 'redirection'=>0, 'body'=>$body,
            'headers'=>['Content-Type'=>'application/json', 'X-Rental-Time'=>$time,
                'X-Rental-Signature'=>hash_hmac('sha256', $time . "\n" . $body, $settings['key'])]]);
    }

    public static function redirect($location) {
        if (!in_array($_POST['action'] ?? '', ['poland_car_request_submit','trip_car_request_submit'], true)) return $location;
        parse_str((string)wp_parse_url($location, PHP_URL_QUERY), $query);
        $code = $query['prc_error'] ?? $query['trip_error'] ?? '';
        if (in_array($code, ['security','recipient','save_failed'], true)) self::incident($code);
        return $location;
    }
}

add_action('init', ['Rental_Form_Monitor','settings']);
add_action('rest_api_init', function () {
    register_rest_route('rental-monitor/v1', '/probe', ['methods'=>'POST',
        'permission_callback'=>['Rental_Form_Monitor','authorize'], 'callback'=>['Rental_Form_Monitor','probe']]);
});
add_filter('wp_redirect', ['Rental_Form_Monitor','redirect']);
add_action('wp_mail_failed', function () {
    if (in_array($_POST['action'] ?? '', ['poland_car_request_submit','trip_car_request_submit'], true))
        Rental_Form_Monitor::incident('smtp_failed');
});
foreach (['added_post_meta','updated_post_meta'] as $hook) {
    add_action($hook, function ($meta_id, $post_id, $key, $value) {
        if (in_array($key, ['_prc_email_status','_trip_email_status'], true) &&
            in_array(get_post_type($post_id), ['prc_request','trip_request'], true)) {
            if ($value === 'failed') {
                update_option('rental_form_monitor_mail_failed', true, false);
                Rental_Form_Monitor::incident('smtp_failed');
            } elseif ($value === 'sent') update_option('rental_form_monitor_mail_failed', false, false);
        }
    }, 10, 4);
}
add_action('wp_abilities_api_categories_init', function () {
    wp_register_ability_category('rental-monitor', ['label'=>'Rental monitor', 'description'=>'Form health monitoring']);
});
add_action('wp_abilities_api_init', function () {
    wp_register_ability('rental-monitor/configuration', ['label'=>'Monitor connection configuration',
        'description'=>'Admin-only connection key for the approved external form monitor. Contains a secret; do not display or publish it.',
        'category'=>'rental-monitor', 'input_schema'=>['type'=>'object'],
        'permission_callback'=>function () { return current_user_can('manage_options'); },
        'execute_callback'=>function () { return ['site'=>wp_parse_url(home_url(), PHP_URL_HOST),
            'endpoint'=>rest_url('rental-monitor/v1/probe'), 'key'=>Rental_Form_Monitor::settings()['key']]; },
        'meta'=>['show_in_rest'=>true,'mcp'=>['public'=>true,'type'=>'tool'],
            'annotations'=>['readOnlyHint'=>true,'destructiveHint'=>false]]]);
});
