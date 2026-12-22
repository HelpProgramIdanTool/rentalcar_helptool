<?php
defined('ABSPATH') || exit;

final class Rental_Request_Email {
    private static function key(): string {
        $key = defined('RENTAL_HANDOFF_KEY') ? RENTAL_HANDOFF_KEY : getenv('RENTAL_HANDOFF_KEY');
        if (!$key && function_exists('get_option')) {
            $key = get_option('_rental_handoff_key', '');
        }
        return is_string($key) && strlen($key) >= 32 ? $key : '';
    }

    public static function routes() {
        if (!self::key()) return;
        register_rest_route('rental-inquiry/v1', '/read', [
            'methods' => 'POST',
            'permission_callback' => [self::class, 'authorized'],
            'callback' => [self::class, 'read_request'],
        ]);
    }

    public static function authorized($request): bool {
        $data = $request->get_json_params();
        $site = $data['site'] ?? '';
        $id = $data['id'] ?? 0;
        $time = (string) $request->get_header('X-Rental-Time');
        if (!self::key() || !in_array($site, ['prc','trip'], true) || !is_int($id) || $id <= 0
            || !ctype_digit($time) || abs(time() - (int)$time) > 90) return false;
        return hash_equals(hash_hmac('sha256', "read:$site:$id:$time", self::key()),
            (string) $request->get_header('X-Rental-Signature'));
    }

    public static function read_request($request) {
        $data = $request->get_json_params();
        $id = $data['id'];
        if (get_post_type($id) !== $data['site'] . '_request'
            || in_array(get_post_status($id), [false, 'trash', 'auto-draft'], true)) {
            return new WP_Error('missing', 'Unavailable', ['status' => 404]);
        }
        $text = get_post_meta($id, '_rental_request_import_text', true);
        return new WP_REST_Response(['id' => $id, 'text' => $text], 200, ['Cache-Control' => 'private, no-store']);
    }

    public static function shorten(array $mail) {
        $body = $mail['message'] ?? '';
        if (!preg_match('/\A(?:Client language: (?:English|Hebrew)\R)?מספר פנייה: ((?:PRC|TRIP)-[0-9A-Z-]+)\Rקישור לבקשה במערכת: (https?:\/\/[^\s]+)/u', $body, $match)) {
            return $mail;
        }
        $url = $match[2];
        if (wp_parse_url($url, PHP_URL_HOST) !== wp_parse_url(admin_url(), PHP_URL_HOST)) return $mail;
        if (wp_parse_url($url, PHP_URL_PATH) !== wp_parse_url(admin_url('post.php'), PHP_URL_PATH)) return $mail;
        parse_str((string) wp_parse_url($url, PHP_URL_QUERY), $query);
        $id = absint($query['post'] ?? 0);
        $type = get_post_type($id);
        if (!in_array($type, ['prc_request', 'trip_request'], true)) return $mail;
        $prefix = $type === 'prc_request' ? '_prc_' : '_trip_';
        if (get_post_meta($id, $prefix . 'request_id', true) !== $match[1]) return $mail;
        if (!str_starts_with($mail['subject'] ?? '', '[' . $match[1] . '] ')) return $mail;

        $get = static fn($key) => get_post_meta($id, $prefix . $key, true);
        // The authorized request screen offers the original parser-compatible text.
        if (get_post_meta($id, '_rental_request_import_text', true) !== $body) {
            if (!update_post_meta($id, '_rental_request_import_text', wp_slash($body))) return $mail;
        }
        $edit_url = admin_url('post.php?post=' . $id . '&action=edit');
        $summary = self::summary($get, $edit_url, $type === 'prc_request');
        $button = '';
        if (self::key()) {
            $site = $type === 'prc_request' ? 'prc' : 'trip';
            $signature = hash_hmac('sha256', "open:$site:$id", self::key());
            $link = "https://rentalcar-helptool.onrender.com/offers/from-site/$site/$id/$signature/";
            $button = '<div dir="ltr" align="right" style="padding:14px 0"><a href="' . $link
                . '" style="display:inline-block;background:#075e55;color:#fff;font:bold 17px Arial;padding:14px 20px;border-radius:8px;text-decoration:none">Передать программе</a></div>';
        }
        $mail['message'] = self::owner_html($summary, $edit_url, $button);
        $headers = $mail['headers'] ?? [];
        if (!is_array($headers)) $headers = preg_split('/\r\n|\r|\n/', $headers);
        $mail['headers'] = array_values(array_filter($headers, static fn($header) =>
            trim($header) !== '' && !preg_match('/^\s*Content-Type\s*:/i', $header)
        ));
        $mail['headers'][] = 'Content-Type: text/html; charset=UTF-8';
        return $mail;
    }

    private static function owner_html(string $summary, string $edit_url, string $button): string {
        // Keep the text and line breaks intact when copied from the email to the quote form.
        $escape = static fn($value) => htmlspecialchars($value, ENT_QUOTES | ENT_SUBSTITUTE, 'UTF-8');
        $ltr = static fn($value) => '<span dir="ltr" style="direction:ltr;unicode-bidi:isolate">' . $value . '</span>';
        $lines = preg_split('/\r\n|\r|\n/', rtrim($summary, "\n"));
        $link_index = count($lines) - 1;
        foreach ($lines as $index => $line) {
            $parts = explode(': ', $line, 2);
            if (count($parts) !== 2) {
                $lines[$index] = $escape($line);
                continue;
            }
            [$label, $raw] = $parts;
            $value = $escape($raw);
            if ($index === $link_index && $raw === $edit_url) {
                $value = $ltr('<a href="' . $value . '" style="word-break:break-all">' . $value . '</a>');
            } elseif (in_array($label, ['דוא״ל', 'טלפון / וואטסאפ'], true)) {
                $value = $ltr($value);
            } elseif (in_array($label, ['קבלת הרכב', 'החזרת הרכב'], true)) {
                $value = preg_replace_callback('~\d{2}/\d{2}/\d{4} \d{2}:\d{2}$~', static fn($m) =>
                    '<span style="white-space:nowrap">' . $ltr($m[0]) . '</span>', $value);
            } elseif ($label === 'קבוצות רכב') {
                $groups = explode(' · ', $value);
                foreach ($groups as &$group) {
                    $dir = preg_match('/\p{Hebrew}/u', $group) ? 'rtl' : 'ltr';
                    $group = '<span dir="' . $dir . '" style="display:inline-block;max-width:100%;unicode-bidi:isolate">'
                        . str_replace('(5+2)', $ltr('(5+2)'), $group) . '</span>';
                }
                unset($group);
                $value = implode(' · ', $groups);
            }
            $lines[$index] = '<strong>' . $escape($label) . ':</strong> ' . $value;
        }
        return '<!doctype html><html lang="he" dir="rtl"><body dir="rtl" style="text-align:right">'
            . '<div lang="he" dir="rtl" align="right" style="direction:rtl;text-align:right;font-family:Arial,sans-serif;font-size:17px;line-height:1.55;overflow-wrap:anywhere">'
            . implode('<br>', $lines) . '</div>' . $button . '</body></html>';
    }

    private static function driver_summary(string $notes, string $standard): string {
        // The two forms append their validated declaration to the stored notes.
        // Only drivers below the age or experience threshold have individual rows.
        $label = 'נהגים צעירים או חדשים: ';
        $missing = $label . 'יש לבדוק את הגיל ואת ותק הרישיון לפני החישוב';
        if (!preg_match_all('/^Driver requirements JSON:([^\r\n]*)/m', $notes, $matches)) {
            if ($standard === 'כן') return $label . 'אין';
            return $standard === '' ? '' : $missing;
        }
        $declaration = json_decode(trim(end($matches[1])), true);
        $drivers = $declaration['drivers'] ?? null;
        if (($declaration['exception'] ?? null) !== true || !is_array($drivers)
            || !$drivers || count($drivers) > 9 || !array_is_list($drivers)) return $missing;
        $lines = [$label . count($drivers)];
        foreach ($drivers as $index => $driver) {
            $age = $driver['age'] ?? null;
            $months = $driver['license_months'] ?? null;
            if (!is_int($age) || !is_int($months)) return $missing;
            $lines[] = sprintf('נהג %d: גיל %d · ותק רישיון בחודשים: %d', $index + 1, $age, $months);
        }
        return implode("\n", $lines);
    }

    public static function summary(callable $get, string $url, bool $include_location_notes): string {
        $trip = json_decode((string) $get('trip_ui'), true);
        $route = static function ($side) use ($get, $trip) {
            $date = $get($side . '_date');
            if (preg_match('/^(\d{4})-(\d{2})-(\d{2})$/', $date, $parts)) {
                $date = $parts[3] . '/' . $parts[2] . '/' . $parts[1];
            }
            $city = $get($side . '_city');
            $trip_side = $side === 'pickup' ? 'pickup' : 'return';
            $address = (string) ($trip[$trip_side . 'Address'] ?? '');
            if ($city === 'OTHER' && !empty($trip[$trip_side . 'OtherCity'])) {
                $city = trim($trip[$trip_side . 'OtherCity'] . ', ' . ($trip[$trip_side . 'Country'] ?? ''), ', ');
            }
            return implode(' · ', array_filter([
                $city, $get($side . '_place'), $address,
                trim($date . ' ' . $get($side . '_time')),
            ]));
        };
        $contact = ['שם ושם משפחה: ' . $get('full_name')];
        foreach (['email' => 'דוא״ל', 'phone' => 'טלפון / וואטסאפ'] as $field => $label) {
            $value = trim((string) $get($field));
            if ($value !== '') $contact[] = $label . ': ' . $value;
        }
        $blocks = [
            implode("\n", $contact),
            'קבלת הרכב: ' . $route('pickup') . "\n" . 'החזרת הרכב: ' . $route('dropoff'),
            'ימי השכרה: ' . $get('rental_days'),
        ];
        $vehicle_details = [];
        foreach (['passengers' => 'מספר נוסעים כולל הנהג', 'luggage' => 'מספר מזוודות משוער'] as $field => $label) {
            $value = trim((string) $get($field));
            if ($value !== '') $vehicle_details[] = $label . ': ' . $value;
        }
        $transmission = trim((string) $get('transmission'));
        if ($transmission !== '') $vehicle_details[] = 'תיבת הילוכים: ' . $transmission;
        if ($vehicle_details) $blocks[] = implode("\n", $vehicle_details);
        $stored_notes = (string) $get('notes');
        $drivers = self::driver_summary($stored_notes, trim((string) $get('driver_age')));
        if ($drivers !== '') $blocks[] = $drivers;
        $groups = [];
        foreach ((array) $get('car_group') as $group) {
            if (preg_match('/\[car-category:(?:website-v1|hybrid-only)\]\s*$/i', $group)) continue;
            $label = trim(preg_replace('/\s*\[car-category:[a-z0-9-]+\]\s*$/i', '', $group));
            if ($label !== '') $groups[] = $label;
        }
        if ($groups) $blocks[] = 'קבוצות רכב: ' . implode(' · ', array_unique($groups));

        $extras = [];
        $seats = $get('child_seats');
        if ($seats !== '') $extras[] = 'כיסאות / בוסטרים: ' . $seats;
        if ($seats === 'כן' && $get('child_seat_count') !== '') {
            $extras[] = 'מספר כיסאות / בוסטרים: ' . $get('child_seat_count');
        }
        $abroad = $get('abroad');
        if ($abroad !== '') $extras[] = 'יציאה מחוץ לפולין: ' . $abroad;
        if ($abroad !== 'לא' && $get('abroad_countries') !== '') {
            $extras[] = 'מדינות: ' . $get('abroad_countries');
        }
        $chains = $get('snow_chains');
        if ($chains !== '') $extras[] = 'שרשראות שלג: ' . $chains;
        if ($get('gps') === 'כן') $extras[] = 'GPS: כן';
        $priorities = array_filter((array) $get('priorities'));
        $advice = 'צריך המלצה על תוספות';
        if (in_array($advice, $priorities, true)) $extras[] = 'המלצה על תוספות: כן';
        if ($extras) $blocks[] = "תוספות:\n" . implode("\n", $extras);

        $notes = trim(preg_replace('/^Driver requirements JSON:[^\r\n]*\R?/m', '', $stored_notes));
        $priorities = implode(', ', array_diff($priorities, [$advice]));
        if ($priorities && $priorities !== 'לא צוין') $blocks[] = 'מה חשוב ללקוח: ' . $priorities;
        if ($include_location_notes && trim($get('location_notes'))) {
            $blocks[] = "הערות לקבלה ולהחזרה:\n" . trim($get('location_notes'));
        }
        if ($notes) $blocks[] = "הערות הלקוח:\n" . $notes;
        $blocks[] = 'פתיחת הבקשה המלאה: ' . $url;
        return implode("\n\n", $blocks) . "\n";
    }

    public static function add_copy_box($post) {
        $body = get_post_meta($post->ID, '_rental_request_import_text', true);
        if (!$body || !current_user_can('edit_post', $post->ID)) return;
        add_meta_box('rental-request-copy', 'Text for importing this request', static function () use ($body) {
            echo '<textarea readonly rows="8" class="large-text" dir="auto" aria-label="Full request for import">';
            echo esc_textarea($body);
            echo '</textarea>';
        }, $post->post_type, 'normal', 'high');
    }
}

add_filter('wp_mail', ['Rental_Request_Email', 'shorten'], 100);
add_action('add_meta_boxes_prc_request', ['Rental_Request_Email', 'add_copy_box']);
add_action('add_meta_boxes_trip_request', ['Rental_Request_Email', 'add_copy_box']);
