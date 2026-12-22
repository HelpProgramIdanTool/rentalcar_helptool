from unittest.mock import patch
from django.test import TestCase
from django.urls import reverse
from . import tests, handoff
from .models import Quote


@patch.dict("os.environ", PRC_HANDOFF_KEY="x"*40, TRIP_HANDOFF_KEY="y"*40)
class HandoffTests(TestCase):
    setUp = tests.FirstInquiryTests.setUp
    data = tests.FirstInquiryTests.data

    def link(self, site="prc"):
        self.user.is_staff = True
        self.user.save()
        signature = handoff.sign(("x" if site == "prc" else "y")*40, f"open:{site}:42")
        return reverse("quotes:website_inquiry", args=[site, 42, signature])

    @patch("quotes.handoff.read_request")
    def test_private(self, read):
        url = self.link()
        self.assertEqual(self.client.get(url.replace("/42/", "/43/")).status_code, 404)
        self.user.is_staff = False
        self.user.save()
        self.assertEqual(self.client.get(url).status_code, 404)
        self.client.logout()
        self.assertIn("next=", self.client.get(url).url)
        self.user.is_staff = True
        self.user.save()
        login = self.client.post("/admin/login/", {"username": self.user.username,
                                                  "password": "test-pass", "next": url})
        self.assertEqual(login.url, url)
        read.assert_not_called()

    @patch("quotes.handoff.http.client.HTTPSConnection")
    def test_sites(self, connect):
        import json
        for site in handoff.HOSTS:
            url = self.link(site)
            response = connect.return_value.getresponse.return_value
            response.status = 200
            text = "Client language: English\nמספר פנייה: " + site.upper() + "-TEST\nTest"
            response.read.return_value = json.dumps(dict(id=42, text=text)).encode()
            page = self.client.get(url)
            self.assertContains(page, text)
            self.assertContains(page, "querySelector('#import-inquiry').click()")
            self.assertIn("no-store", page["Cache-Control"])
            connect.assert_called_with(handoff.HOSTS[site], timeout=7)
            response.status = 302
            self.assertEqual(self.client.get(url).status_code, 503)
        self.assertFalse(Quote.objects.exists())

    @patch("quotes.handoff.read_request")
    def test_one_quote(self, read):
        url = self.link()
        self.assertNotContains(self.client.post(url, {"full_name":"Test"}), "querySelector('#import-inquiry').click()")
        data = self.data(imported_inquiry="1")
        self.assertEqual(self.client.post(url, data).status_code, 302)
        saved = reverse("quotes:inquiry_saved", args=[Quote.objects.get().quote_number])
        self.assertEqual(self.client.post(url, data).url, saved)
        self.assertEqual(self.client.get(url).url, saved)
        self.assertEqual(Quote.objects.count(), 1)
        read.assert_not_called()
