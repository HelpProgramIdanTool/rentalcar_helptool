"""
URL configuration for config project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/6.1/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.contrib import admin
from django.urls import include, path
from .cutover_upload import upload_package
from .category_upload import category_upload
from .operator_language import set_operator_language
from .form_monitor import event as form_monitor_event

urlpatterns = [
    path('form-monitor/event/', form_monitor_event, name='form_monitor_event'),
    path('interface-language/', set_operator_language, name='operator_language'),
    path('partners/', include('partners.urls')),
    path('customers/', include('customers.urls')),
    path('', include('quotes.urls')),
    path('admin/cutover-upload/', upload_package, name='cutover_upload'),
    path('admin/vehicle-category-map/', category_upload, name='category_upload'),
    path('admin/', admin.site.urls),
]
