from types import SimpleNamespace
from django.template.loader import render_to_string
from django.test import SimpleTestCase
from django.urls import reverse


class OperatorNavigationTests(SimpleTestCase):
    def test_operator_buttons_do_not_appear_in_customer_email(self):
        html = render_to_string('quotes/quote_preview.html', {'is_email':True, 'is_ltr':True,
            'quote':SimpleNamespace(quote_number='OF-TEST', customer=SimpleNamespace(email='test@example.test'))})
        self.assertNotIn('class="workflow"', html)
        self.assertNotIn('class="workflow-home"', html)
        self.assertNotIn('class="preview-home"', html)

    def test_offer_navigation_has_home_and_separate_order_action(self):
        html = render_to_string('quotes/offer_navigation.html', {'quote':SimpleNamespace(customer_id=7, quote_number='OF-TEST')})
        self.assertIn(f'href="{reverse("quotes:home")}"', html)
        self.assertIn('class="workflow-home"', html)
        self.assertIn('class="workflow-book"', html)
        self.assertEqual(html.count('<li'), 4)
        self.assertIn('aria-current="step"', html)
        self.assertIn('dir="ltr"', html)

    def test_sidebar_groups_keep_permissions_language_and_attention_count(self):
        user = SimpleNamespace(is_staff=False, username='TEST OPERATOR')
        request = SimpleNamespace(user=user, LANGUAGE_CODE='ru', get_full_path=lambda:'/offers/')
        context = {'request':request, 'active_menu':'attention', 'booking_attention_count':2}
        html = render_to_string('quotes/sidebar.html', context)
        self.assertIn('app-attention-count has-attention">2', html)
        self.assertIn('aria-controls="app-menu-content"', html)
        self.assertIn('name="language"', html)
        self.assertNotIn(reverse('admin:index'), html)
        self.assertNotIn(reverse('quotes:statistics'), html)
        user.is_staff = True
        context['can_view_statistics'] = True
        html = render_to_string('quotes/sidebar.html', context)
        self.assertIn(reverse('admin:index'), html)
        self.assertIn(reverse('quotes:statistics'), html)
        self.assertIn(reverse('quotes:order_file'), html)
