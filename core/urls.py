"""
URL configuration for core project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/5.2/topics/http/urls/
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
from django.views.generic import RedirectView
from django.conf import settings
from django.conf.urls.static import static
from wagtail import urls as wagtail_urls
from wagtail.admin import urls as wagtailadmin_urls
from wagtail.documents import urls as wagtaildocs_urls
from climaviz import views
from core.views import pw_gate

def moved(name):
    """Old top-level 2026 page -> its new home under /archive/2026/."""
    return RedirectView.as_view(pattern_name=name, permanent=False)


archive_2026 = [
    path('', views.archive_2026_index, name='archive_2026'),
    path('institutions/', views.institutions, name='about'),
    path('venue/', views.venue, name='venue'),
    path('submissions/', views.submissions, name='submissions'),
    path('terms-conditions/', views.terms_conditions, name='terms_conditions'),
    path('contact/', views.contact, name='contact'),
    path('programme/', views.program, name='programme'),
    path('info/', views.info, name='info'),
    path('privacy/', views.privacy, name='privacy'),
    path('abstract_book', views.abstract_book, name='preview_abstract_book'),
]

urlpatterns = [
    path("pw/", pw_gate, name="pw_gate"),
    path('archive/2026/', include(archive_2026)),
    # Old top-level 2026 URLs (/programme/, /venue/, ...) are now the Wagtail 2027 pages.
    path('abstract_book', moved('preview_abstract_book')),
    path('django-admin/', admin.site.urls),
    path('admin/', include(wagtailadmin_urls)),
    path('documents/', include(wagtaildocs_urls)),
    path('', include('submissions.urls')),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)

# Wagtail serves everything else (home page, programme, etc.); must stay last
urlpatterns += [path('', include(wagtail_urls))]
