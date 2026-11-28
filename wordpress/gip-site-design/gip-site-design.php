<?php
/**
 * Plugin Name: Guide in Poland Site Design
 * Description: Shared accessible navigation, footer and responsive visual styling for the association.
 * Version: 1.0.1
 */
defined('ABSPATH') || exit;

function gip_design_content() {
    $content = get_option('gip_design_content');
    if (!is_array($content)) {
        $content = json_decode(file_get_contents(__DIR__ . '/content.json'), true);
        add_option('gip_design_content', $content, '', false);
    }
    return $content;
}

function gip_design_editing() {
    return is_admin() || isset($_GET['et_fb']) || isset($_GET['et_bfb']) || is_feed();
}

add_action('wp_enqueue_scripts', function () {
    if (gip_design_editing()) { return; }
    wp_enqueue_style('gip-site-design', plugin_dir_url(__FILE__) . 'site.css', [], '1.0.1');
    wp_enqueue_script('gip-site-design', plugin_dir_url(__FILE__) . 'site.js', [], '1.0.1', true);
}, 99);

function gip_design_links($content) {
    foreach ($content['links'] as $link) {
        echo '<li><a href="' . esc_url(home_url($link['url'])) . '">' . esc_html($link['label']) . '</a></li>';
    }
}

add_action('wp_footer', function () {
    if (gip_design_editing()) { return; }
    $c = gip_design_content();
    ?>
    <div id="gip-site-shell" hidden dir="rtl">
      <a class="gip-skip" href="#main-content"><?php echo esc_html($c['skip_label']); ?></a>
      <header class="gip-header">
        <div class="gip-topline"><div class="gip-wrap"><span><?php echo esc_html($c['tagline']); ?></span><a href="mailto:<?php echo esc_attr($c['email']); ?>" dir="ltr"><?php echo esc_html($c['email']); ?></a></div></div>
        <div class="gip-wrap gip-header-main">
          <a class="gip-brand" href="<?php echo esc_url(home_url('/')); ?>" aria-label="<?php echo esc_attr($c['name']); ?>">
            <img src="<?php echo esc_url($c['logo']); ?>" width="164" height="60" alt="<?php echo esc_attr($c['name']); ?>">
          </a>
          <nav id="gip-navigation" class="gip-navigation" aria-label="<?php echo esc_attr($c['navigation_label']); ?>">
            <ul><li><a href="<?php echo esc_url(home_url('/')); ?>"><?php echo esc_html($c['home_label']); ?></a></li><?php gip_design_links($c); ?></ul>
          </nav>
          <a class="gip-contact" href="mailto:<?php echo esc_attr($c['email']); ?>"><?php echo esc_html($c['contact_label']); ?><span aria-hidden="true"> ←</span></a>
          <button class="gip-menu-toggle" type="button" aria-controls="gip-navigation" aria-expanded="false"><span class="gip-menu-icon" aria-hidden="true">☰</span><?php echo esc_html($c['menu_label']); ?></button>
        </div>
      </header>
    </div>
    <footer id="gip-footer" class="gip-footer" hidden dir="rtl">
      <div class="gip-wrap gip-footer-grid">
        <section class="gip-footer-about"><p class="gip-eyebrow"><?php echo esc_html($c['name']); ?></p><h2><?php echo esc_html($c['about_heading']); ?></h2><p><?php echo esc_html($c['about_text']); ?></p><a class="gip-footer-action" href="<?php echo esc_url(home_url($c['guide_url'])); ?>"><?php echo esc_html($c['guide_label']); ?> ←</a></section>
        <nav aria-label="<?php echo esc_attr($c['footer_navigation']); ?>"><h2><?php echo esc_html($c['footer_navigation']); ?></h2><ul><?php gip_design_links($c); ?></ul></nav>
        <section><h2><?php echo esc_html($c['footer_contact']); ?></h2><p><?php echo esc_html($c['footer_contact_text']); ?></p><a class="gip-footer-email" href="mailto:<?php echo esc_attr($c['email']); ?>" dir="ltr"><?php echo esc_html($c['email']); ?></a><p><a href="<?php echo esc_url(home_url($c['cooperation_url'])); ?>" lang="pl"><?php echo esc_html($c['cooperation_label']); ?></a></p></section>
      </div>
      <div class="gip-wrap gip-footer-bottom"><span>© <?php echo esc_html(wp_date('Y') . ' · ' . $c['name']); ?></span><a href="<?php echo esc_url($c['credit_url']); ?>"><?php echo esc_html($c['credit_label']); ?></a></div>
    </footer>
    <?php
}, 5);

// WordPress stores wording separately from the presentation files.
add_action('admin_menu', function () {
    add_theme_page('Guide in Poland Design', 'עיצוב אתר העמותה', 'manage_options', 'gip-design', function () {
        if (!current_user_can('manage_options')) { return; }
        $content = gip_design_content();
        if (isset($_POST['gip_content'])) {
            check_admin_referer('gip-design');
            foreach ($content as $key => $value) {
                if (is_string($value) && isset($_POST['gip_content'][$key])) {
                    $content[$key] = sanitize_text_field(wp_unslash($_POST['gip_content'][$key]));
                }
            }
            update_option('gip_design_content', $content, false);
        }
        echo '<div class="wrap"><h1>Guide in Poland Design</h1><form method="post">';
        wp_nonce_field('gip-design');
        foreach ($content as $key => $value) {
            if (!is_string($value)) { continue; }
            echo '<p><label>' . esc_html($key) . '<br><input style="width:min(100%,720px)" name="gip_content[' . esc_attr($key) . ']" value="' . esc_attr($value) . '"></label></p>';
        }
        submit_button();
        echo '</form></div>';
    });
});
