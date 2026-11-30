from django.contrib.auth import get_user_model
from django.test import override_settings
from django.urls import reverse

from submissions.tests.test_models import Base
from submissions.models import SubmissionAuthor

VIEWSETS = ['submission', 'submissioncall', 'track', 'reviewcriterion', 'emailtemplate']


# The project uses a hashed-manifest static storage that needs collectstatic; tests don't.
@override_settings(STORAGES={
    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
})
class AdminSmokeTests(Base):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_superuser('a', 'a@example.com', 'pw'))

    def test_list_add_views_render(self):
        for name in VIEWSETS:
            for view in ('list', 'add'):
                url = reverse(f'wagtailsnippets_submissions_{name}:{view}')
                self.assertEqual(self.client.get(url).status_code, 200, url)

    def test_submission_edit_inspect_search_and_export(self):
        sub = self.make_submission()
        SubmissionAuthor.objects.create(submission=sub, name='Zed Author')
        base = 'wagtailsnippets_submissions_submission'
        for view in ('edit', 'inspect'):
            url = reverse(f'{base}:{view}', args=[sub.pk])
            self.assertEqual(self.client.get(url).status_code, 200, url)
        resp = self.client.get(reverse(f'{base}:list'), {'q': 'Zed'})
        self.assertContains(resp, 'Ice')
        resp = self.client.get(reverse(f'{base}:list'), {'export': 'csv'})
        self.assertEqual(resp.status_code, 200)
        self.assertIn('Ice', b''.join(resp.streaming_content).decode())

    def test_email_log_admin_is_read_only(self):
        self.assertEqual(self.client.get(reverse('admin:submissions_emaillog_changelist')).status_code, 200)
        self.assertEqual(self.client.get(reverse('admin:submissions_emaillog_add')).status_code, 403)
