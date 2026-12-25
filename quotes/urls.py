from django.urls import path

from . import views
from .validity import update_validity
from bookings import quote_conversion
from bookings import workspace
from bookings.mail_status import retry_receipt
from bookings.followups import download_task_file
from bookings.customer_review import customer_review
from bookings import manual
from bookings import amendments
from bookings.amendment_estimate import amendment_estimate
from config.version import version_history
from bookings.statistics import statistics
from bookings.geography import geography
from bookings.operations import operations
from bookings import order_file_views
from .inquiry_import import import_inquiry
from .price_preview import preview_prices
from bookings.paste_entry import paste_booking
from .customer_booking import customer_booking
from .location_catalog import public_locations
from .website_report import report as website_report
from .website_quote_pilot import website_quote_pilot, website_quote_pilot_seat_guide, website_quote, website_seat_guide

app_name = "quotes"

urlpatterns = [
    path('public/locations/', public_locations, name='public_locations'),
    path('statistics/website/', website_report, name='website_report'),
    path('website-quote/', website_quote, name='website_quote'),
    path('website-quote/child-seat/<str:code>/', website_seat_guide, name='website_seat_guide'),
    path('website-quote/pilot/', website_quote_pilot, name='website_quote_pilot'),
    path('website-quote/pilot/child-seat/<str:code>/', website_quote_pilot_seat_guide, name='website_quote_pilot_seat_guide'),
    path('customer-booking/<str:token>/<int:option_id>/', customer_booking, name='customer_booking'),
    path('statistics/operations/', operations, name='operations'),
    path("statistics/geography/", geography, name="geography"),
    path("order-file/", order_file_views.order_file, name="order_file"),
    path("order-file/<uuid:pk>/download/", order_file_views.download, name="order_file_download"),
    path("statistics/", statistics, name="statistics"),
    path("version-history/", version_history, name="version_history"),
    path("offer-price-preview/", preview_prices, name="preview_prices"),
    path("bookings/paste/", paste_booking, name="paste_booking"),
    path("inquiry-import/", import_inquiry, name="import_inquiry"),
    path("offers/<str:quote_number>/copy/", views.copy_quote, name="copy_quote"),
    path("offers/<str:quote_number>/book/<int:option_id>/", quote_conversion.from_offer, name="booking_from_offer"),
    path("bookings/", workspace.booking_list, name="booking_list"),
    path("bookings/attention/", workspace.attention_queue, name="attention_queue"),
    path("bookings/reviews/<uuid:pk>/", customer_review, name="customer_review"),
    path("bookings/new/", manual.new_booking, name="new_booking"),
    path("bookings/<int:pk>/edit/", amendments.edit_booking, name="edit_booking"),
    path("bookings/<int:pk>/estimate/", amendment_estimate, name="booking_amendment_estimate"),
    path("bookings/<int:pk>/cancel/", amendments.cancel_booking, name="cancel_booking"),
    path("bookings/<int:pk>/amendments/<int:amendment_id>/", amendments.amendment_messages, name="booking_amendment"),
    path("bookings/<int:pk>/supplier-message/", workspace.supplier_message, name="supplier_message"),
    path("bookings/<int:pk>/receipt/<int:event_id>/retry/", retry_receipt, name="retry_receipt"),
    path("bookings/<int:pk>/vouchers/", workspace.upload_voucher, name="upload_voucher"),
    path("bookings/<int:pk>/tasks/files/<int:file_id>/", download_task_file, name="download_task_file"),
    path("bookings/<int:pk>/vouchers/<int:voucher_id>/download/", workspace.download_voucher, name="download_voucher"),
    path("bookings/<int:pk>/", workspace.booking_detail, name="booking_detail"),
    path("bookings/<int:pk>/archive/", workspace.archive_booking, name="archive_booking"),
    path("offers/<str:quote_number>/email/", views.email_editor, name="email_editor"),
    path("offers/<str:quote_number>/guides/<str:code>/", views.quote_guide, name="quote_guide"),
    path("offers/<str:quote_number>/deliveries/<int:delivery_id>/", views.email_delivery, name="email_delivery"),
    path("customers/<int:customer_id>/offer/", views.new_inquiry, name="customer_offer"),
    path("customer-lookup/", views.customer_lookup, name="customer_lookup"),
    path("", views.quote_list, name="home"),
    path("offers/", views.quote_list, name="quote_list"),
    path("offers/new/", views.new_inquiry, name="new_inquiry"),
    path("offers/from-site/<slug:site>/<int:post_id>/<slug:signature>/",
         views.new_inquiry, name="website_inquiry"),
    path("offers/new/", views.new_inquiry, name="new_inquiry_alias"),
    path("offers/<str:quote_number>/", views.inquiry_saved, name="inquiry_saved"),
    path("offers/<str:quote_number>/edit/", views.edit_quote, name="edit_quote"),
    path("offers/<str:quote_number>/duplicate/", views.duplicate_quote, name="duplicate_quote"),
    path("offers/<str:quote_number>/calculate/", views.calculate_quote, name="calculate_quote"),
    path("offers/<str:quote_number>/preview/", views.quote_preview, name="quote_preview"),
    path("offers/<str:quote_number>/send/", views.send_quote, name="send_quote"),
    path("offers/<str:quote_number>/validity/", update_validity, name="quote_validity"),
    path("offers/<str:quote_number>/preview-v2/", views.quote_preview, name="quote_preview_v2"),
]
