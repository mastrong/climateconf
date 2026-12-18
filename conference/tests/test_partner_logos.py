from datetime import date

from django.core.exceptions import ValidationError
from django.template import Context, Template
from django.test import RequestFactory, TestCase
from wagtail.images.tests.utils import get_test_image_file
from wagtail.images.models import Image
from wagtail.models import Site

from conference.models import (
    Edition, Institution, InstitutionCategory, InstitutionLogo, PartnerLogo, SiteSettings,
)


class PartnerLogoTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        ed = Edition.objects.create(
            year=2027, city='X', country='Y', start_date=date(2027, 11, 3), end_date=date(2027, 11, 5))
        cat = InstitutionCategory.objects.create(edition=ed, name='Hosts')
        cls.inst = Institution.objects.create(category=cat, name='BSC')
        cls.img = Image.objects.create(title='bsc', file=get_test_image_file())
        cls.other_img = Image.objects.create(title='other', file=get_test_image_file())
        InstitutionLogo.objects.create(institution=cls.inst, image=cls.img, href='https://bsc.es')
        cls.settings = SiteSettings.objects.create(site=Site.objects.get(is_default_site=True))

    def test_uses_institution_logo(self):
        p = PartnerLogo(settings=self.settings, institution=self.inst)
        p.full_clean()
        self.assertEqual((p.display_image, p.display_href, p.display_alt), (self.img, 'https://bsc.es', 'BSC logo'))

    def test_own_fields_override_institution(self):
        p = PartnerLogo(settings=self.settings, institution=self.inst, image=self.other_img,
                        href='https://x.org', alt='X')
        self.assertEqual((p.display_image, p.display_href, p.display_alt), (self.other_img, 'https://x.org', 'X'))

    def test_standalone_partner_still_works(self):
        p = PartnerLogo(settings=self.settings, image=self.other_img, href='https://x.org', alt='X')
        p.full_clean()
        self.assertEqual(p.display_image, self.other_img)

    def test_requires_institution_or_image(self):
        with self.assertRaises(ValidationError):
            PartnerLogo(settings=self.settings).full_clean()

    def test_rejects_institution_without_logo(self):
        bare = Institution.objects.create(category=self.inst.category, name='No logo')
        with self.assertRaises(ValidationError):
            PartnerLogo(settings=self.settings, institution=bare).full_clean()

    def test_institution_label_includes_year(self):
        self.assertEqual(str(self.inst), 'BSC (2027)')

    def test_footer_renders_institution_logo(self):
        PartnerLogo.objects.create(settings=self.settings, institution=self.inst, row='hosts')
        request = RequestFactory().get('/')
        request.site = Site.objects.get(is_default_site=True)
        html = Template('{% include "conference/includes/partners.html" %}').render(
            Context({'request': request, 'settings': {'conference': {'SiteSettings': self.settings}}}))
        self.assertIn('href="https://bsc.es"', html)
        self.assertIn('alt="BSC logo"', html)
