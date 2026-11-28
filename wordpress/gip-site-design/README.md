# Guide in Poland design

Presentation plugin for guideinpoland.com, with a shared RTL header, keyboard-accessible
mobile menu, footer and Divi typography overrides. No forms, tracking or external scripts.
The original site header/footer remain the fallback if the new shell cannot initialize.
Deactivating this plugin restores the original presentation.

Wording is initialized once from content.json into the WordPress option
`gip_design_content`. Appearance → עיצוב אתר העמותה edits the scalar fields.
Existing page content, URLs and SEO data are not rewritten.

Run `node wordpress/tests/gip_design.test.cjs` for syntax and interaction checks.
Visual review on real desktop and mobile browsers is still required.
