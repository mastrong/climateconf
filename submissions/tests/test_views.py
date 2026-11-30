from datetime import date, timedelta

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from conference.models import Edition
from submissions import throttle
from submissions.emails import create_default_templates
from submissions.forms import LOGIN_ERROR
from submissions.models import (
    MAX_PIN_FAILURES, Submission, SubmissionCall, Submitter, Track)

STORAGES = {
    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
}


def author_data(prefix='authors', rows=(('Ann Author', 'ann@example.com', 'Uni A'),), extra=4):
    data = {f'{prefix}-TOTAL_FORMS': len(rows) + extra, f'{prefix}-INITIAL_FORMS': 0,
            f'{prefix}-MIN_NUM_FORMS': 1, f'{prefix}-MAX_NUM_FORMS': 15}
    for i, (name, email, aff) in enumerate(rows):
        data.update({f'{prefix}-{i}-name': name, f'{prefix}-{i}-email': email, f'{prefix}-{i}-affiliation': aff})
    return data


@override_settings(STORAGES=STORAGES)
class FlowBase(TestCase):
    def setUp(self):
        cache.clear()
        self.edition = Edition.objects.create(year=2027, city='X', country='Y', start_date=date(2027, 11, 3))
        now = timezone.now()
        self.call = SubmissionCall.objects.create(
            edition=self.edition, opens=now - timedelta(days=1), closes=now + timedelta(days=30),
            abstract_max_words=10)
        self.track = Track.objects.create(edition=self.edition, name='Science')
        create_default_templates(self.edition)

    def post_submission(self, email='ann@example.com', pin='123456', confirm=None, **over):
        data = {'email': email, 'pin': pin, 'pin_confirm': confirm or pin, 'track': self.track.pk,
                'presentation_type': 'Talk', 'title': 'Melting', 'abstract': 'Short abstract.', 'keywords': 'ice'}
        data.update(author_data())
        data.update(over)
        return self.client.post(reverse('submissions:submit'), data)

    def login(self, email='ann@example.com', pin='123456'):
        return self.client.post(reverse('submissions:access'), {'email': email, 'pin': pin})


class SubmitTests(FlowBase):
    def test_form_renders(self):
        self.assertContains(self.client.get(reverse('submissions:submit')), 'Submit an abstract')

    def test_successful_submission(self):
        resp = self.post_submission()
        self.assertRedirects(resp, reverse('submissions:mine'))
        sub = Submission.objects.get()
        self.assertEqual((sub.number, sub.status, sub.submitter.email), (1, 'submitted', 'ann@example.com'))
        self.assertEqual([a.name for a in sub.authors.all()], ['Ann Author'])
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('#1', mail.outbox[0].subject)
        self.assertContains(self.client.get(reverse('submissions:mine')), 'Melting')  # logged in after submit

    def test_closed_call(self):
        self.call.closes = timezone.now() - timedelta(hours=1)
        self.call.save()
        self.assertContains(self.client.get(reverse('submissions:submit')), 'closed')
        self.assertEqual(self.post_submission().status_code, 200)
        self.assertEqual(Submission.objects.count(), 0)

    def test_no_call_at_all(self):
        self.call.delete()
        self.assertContains(self.client.get(reverse('submissions:submit')), 'closed')

    def test_validation_errors(self):
        for over, text in [
            ({'pin_confirm': '654321'}, 'do not match'),
            ({'pin': '12345', 'pin_confirm': '12345'}, '6 digits'),
            ({'abstract': 'word ' * 11}, 'limit is 10'),
            ({'track': ''}, 'required'),
        ]:
            resp = self.post_submission(**over)
            self.assertContains(resp, text, msg_prefix=str(over))
        self.assertEqual(Submission.objects.count(), 0)

    def test_requires_an_author(self):
        resp = self.post_submission(**author_data(rows=(('', '', ''),)))
        self.assertEqual(Submission.objects.count(), 0)
        self.assertEqual(resp.status_code, 200)

    def test_returning_email_needs_existing_pin(self):
        self.post_submission()
        self.client.post(reverse('submissions:logout'))
        resp = self.post_submission(pin='999999', title='Second')
        self.assertContains(resp, LOGIN_ERROR)
        self.assertEqual(Submission.objects.count(), 1)
        resp = self.post_submission(pin='123456', title='Second')
        self.assertRedirects(resp, reverse('submissions:mine'))
        self.assertEqual(sorted(Submission.objects.values_list('number', flat=True)), [1, 2])
        self.assertEqual(Submitter.objects.count(), 1)

    def test_attacker_cannot_add_to_someone_elses_email(self):
        self.post_submission()
        self.client.post(reverse('submissions:logout'))
        for _ in range(MAX_PIN_FAILURES):
            self.post_submission(pin='000000')
        self.assertTrue(Submitter.objects.get().is_locked)
        self.assertEqual(Submission.objects.count(), 1)
        # even the right PIN is refused while locked
        self.assertContains(self.post_submission(pin='123456'), LOGIN_ERROR)
        self.assertEqual(Submission.objects.count(), 1)


class AccessTests(FlowBase):
    def setUp(self):
        super().setUp()
        self.post_submission()
        self.client.post(reverse('submissions:logout'))

    def test_login_success_and_logout(self):
        self.assertRedirects(self.login(), reverse('submissions:mine'))
        self.assertContains(self.client.get(reverse('submissions:mine')), 'Melting')
        self.client.post(reverse('submissions:logout'))
        self.assertRedirects(self.client.get(reverse('submissions:mine')), reverse('submissions:access'))

    def test_email_is_case_insensitive(self):
        self.assertRedirects(self.login(email='ANN@Example.com'), reverse('submissions:mine'))

    def test_wrong_pin_and_unknown_email_look_identical(self):
        wrong = self.login(pin='000000')
        unknown = self.login(email='nobody@example.com')
        self.assertContains(wrong, LOGIN_ERROR)
        self.assertContains(unknown, LOGIN_ERROR)

    def test_lockout_after_failures(self):
        for _ in range(MAX_PIN_FAILURES):
            self.login(pin='000000')
        self.assertContains(self.login(pin='123456'), LOGIN_ERROR)
        Submitter.objects.update(locked_until=timezone.now() - timedelta(seconds=1))
        self.assertRedirects(self.login(pin='123456'), reverse('submissions:mine'))

    def test_ip_throttle_blocks_spraying_across_emails(self):
        for i in range(throttle.IP_LIMIT):
            self.login(email=f'x{i}@example.com', pin='123456')
        resp = self.login()  # correct credentials, but this IP is over the limit
        self.assertEqual(resp.status_code, 429)

    @override_settings(TRUST_X_FORWARDED_FOR=True)
    def test_forwarded_ip_uses_proxy_appended_entry_only(self):
        for i in range(throttle.IP_LIMIT):
            self.client.post(reverse('submissions:access'), {'email': f'x{i}@example.com', 'pin': '000000'},
                             HTTP_X_FORWARDED_FOR=f'6.6.6.{i}, 9.9.9.9')  # client forges the first entry
        resp = self.client.post(reverse('submissions:access'), {'email': 'ann@example.com', 'pin': '123456'},
                                HTTP_X_FORWARDED_FOR='7.7.7.7, 9.9.9.9')
        self.assertEqual(resp.status_code, 429)

    def test_pages_require_login(self):
        self.assertRedirects(self.client.get(reverse('submissions:edit', args=[1])), reverse('submissions:access'))


class EditTests(FlowBase):
    def setUp(self):
        super().setUp()
        self.post_submission()
        self.url = reverse('submissions:edit', args=[1])

    def edit_data(self, **over):
        data = {'track': self.track.pk, 'presentation_type': 'Paper', 'title': 'Melting 2', 'abstract': 'New text.',
                'keywords': ''}
        data.update(author_data(rows=(('Ann Author', '', ''), ('Bob Co', '', 'Uni B'))))
        data.update(over)
        return data

    def test_edit_updates_submission_and_authors(self):
        self.assertRedirects(self.client.post(self.url, self.edit_data()), reverse('submissions:mine'))
        sub = Submission.objects.get()
        self.assertEqual((sub.title, sub.presentation_type), ('Melting 2', 'Paper'))
        self.assertEqual([a.name for a in sub.authors.all()], ['Ann Author', 'Bob Co'])
        self.assertEqual(sub.number, 1)

    def test_edit_form_prefilled(self):
        self.assertContains(self.client.get(self.url), 'Ann Author')

    def test_cannot_edit_someone_elses_submission(self):
        self.client.post(reverse('submissions:logout'))
        self.post_submission(email='bob@example.com', pin='222222', title='Bobs')
        self.assertEqual(self.client.get(reverse('submissions:edit', args=[1])).status_code, 404)
        self.assertEqual(self.client.get(reverse('submissions:edit', args=[2])).status_code, 200)

    def test_edit_blocked_after_deadline_or_decision(self):
        self.call.edits_close = timezone.now() - timedelta(hours=1)
        self.call.save()
        self.client.post(self.url, self.edit_data())
        self.assertEqual(Submission.objects.get().title, 'Melting')
        self.call.edits_close = timezone.now() + timedelta(days=1)
        self.call.save()
        Submission.objects.update(status='accepted')
        self.client.post(self.url, self.edit_data())
        self.assertEqual(Submission.objects.get().title, 'Melting')

    def test_withdraw(self):
        self.assertRedirects(self.client.post(self.url, {'withdraw': '1'}), reverse('submissions:mine'))
        self.assertEqual(Submission.objects.get().status, 'withdrawn')
        # a withdrawn submission can't be edited back to life
        self.client.post(self.url, self.edit_data())
        self.assertEqual(Submission.objects.get().title, 'Melting')


class PinResetAdminTests(FlowBase):
    def test_reset_pin_action(self):
        self.post_submission()
        sub = Submitter.objects.get()
        for _ in range(MAX_PIN_FAILURES):
            sub.refresh_from_db()
            sub.check_pin('000000')
        admin = get_user_model().objects.create_superuser('a', 'a@example.com', 'pw')
        self.client.force_login(admin)
        resp = self.client.post(reverse('admin:submissions_submitter_changelist'),
                                {'action': 'reset_pin', '_selected_action': [sub.pk]}, follow=True)
        pin = next(m.message.split()[-1] for m in resp.context['messages'] if 'new PIN' in m.message)
        self.client.post(reverse('submissions:logout'))
        self.client.logout()
        self.assertRedirects(self.login(pin=pin), reverse('submissions:mine'))
