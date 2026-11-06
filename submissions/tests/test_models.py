from datetime import date, timedelta
from unittest import mock

from django.core import mail
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.utils import timezone

from conference.models import Edition
from submissions.emails import create_default_templates, send_template
from submissions.models import (
    EmailLog, EmailTemplate, MAX_PIN_FAILURES, Submission, SubmissionAuthor, SubmissionCall, Submitter, Track)


class Base(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.edition = Edition.objects.create(
            year=2027, city='X', country='Y', start_date=date(2027, 11, 3), end_date=date(2027, 11, 5))
        cls.submitter = Submitter(edition=cls.edition, email='  Ann@Example.com ')
        cls.submitter.set_pin('123456')
        cls.submitter.save()

    def make_submission(self, **kw):
        defaults = dict(edition=self.edition, submitter=self.submitter, title='Ice', abstract='Words here')
        defaults.update(kw)
        return Submission.objects.create(**defaults)


class SubmitterTests(Base):
    def test_email_normalised_and_pin_hashed(self):
        self.assertEqual(self.submitter.email, 'ann@example.com')
        self.assertNotIn('123456', self.submitter.pin_hash)

    def test_pin_must_be_six_digits(self):
        for bad in ['12345', '1234567', 'abcdef', '12 456', '', None]:
            with self.assertRaises(ValidationError, msg=bad):
                Submitter.validate_pin(bad)

    def test_correct_pin_passes_and_clears_failures(self):
        self.assertFalse(self.submitter.check_pin('000000'))
        self.assertEqual(self.submitter.failed_attempts, 1)
        self.assertTrue(self.submitter.check_pin('123456'))
        self.submitter.refresh_from_db()
        self.assertEqual(self.submitter.failed_attempts, 0)

    def test_lockout_after_repeated_failures_even_for_right_pin(self):
        for _ in range(MAX_PIN_FAILURES):
            self.assertFalse(self.submitter.check_pin('000000'))
        self.assertTrue(self.submitter.is_locked)
        self.assertFalse(self.submitter.check_pin('123456'))
        self.submitter.locked_until = timezone.now() - timedelta(seconds=1)
        self.assertTrue(self.submitter.check_pin('123456'))

    def test_reset_pin_clears_lockout(self):
        for _ in range(MAX_PIN_FAILURES):
            self.submitter.check_pin('000000')
        self.submitter.set_pin('654321')
        self.assertFalse(self.submitter.is_locked)
        self.assertTrue(self.submitter.check_pin('654321'))


class SubmissionTests(Base):
    def test_numbers_are_sequential_per_edition(self):
        other = Edition.objects.create(year=2028, city='A', country='B')
        other_sub = Submitter(edition=other, email='b@example.com')
        other_sub.set_pin('111111')
        other_sub.save()
        a, b = self.make_submission(), self.make_submission()
        c = Submission.objects.create(edition=other, submitter=other_sub, title='t', abstract='x')
        self.assertEqual((a.number, b.number, c.number), (1, 2, 1))

    def test_word_limit_from_call(self):
        SubmissionCall.objects.create(edition=self.edition, abstract_max_words=3)
        with self.assertRaises(ValidationError):
            self.make_submission(abstract='one two three four').full_clean()
        self.make_submission(abstract='one two three').full_clean()

    def test_track_and_submitter_must_match_edition(self):
        other = Edition.objects.create(year=2028, city='A', country='B')
        track = Track.objects.create(edition=other, name='Art')
        with self.assertRaises(ValidationError):
            Submission(edition=self.edition, submitter=self.submitter, track=track,
                       title='t', abstract='x').full_clean()

    def test_call_open_and_edit_windows(self):
        now = timezone.now()
        call = SubmissionCall(edition=self.edition, opens=now - timedelta(days=1), closes=now + timedelta(days=1))
        self.assertTrue(call.is_open and call.can_edit)
        call.closes = now - timedelta(hours=1)
        self.assertFalse(call.is_open or call.can_edit)
        call.edits_close = now + timedelta(days=1)
        self.assertTrue(call.can_edit)


class EmailTests(Base):
    def setUp(self):
        create_default_templates(self.edition)
        self.sub = self.make_submission(title='Ice {{ not_a_var }}')
        SubmissionAuthor.objects.create(submission=self.sub, name='Ann & Bob')

    def test_defaults_are_idempotent_and_do_not_overwrite(self):
        EmailTemplate.objects.filter(slug='received').update(subject='Custom')
        self.assertEqual(create_default_templates(self.edition), 0)
        self.assertEqual(EmailTemplate.objects.get(slug='received').subject, 'Custom')

    def test_send_renders_placeholders_without_escaping_and_logs(self):
        log = send_template('accepted', self.sub, comments='See you <there>')
        self.assertEqual(log.status, EmailLog.SENT)
        msg = mail.outbox[0]
        self.assertEqual(msg.to, ['ann@example.com'])
        self.assertIn('Ann & Bob', msg.body)
        self.assertIn('See you <there>', msg.body)
        self.assertIn(f'#{self.sub.number}', msg.subject)

    def test_placeholder_text_in_title_is_not_re_evaluated(self):
        send_template('received', self.sub)
        self.assertIn('Ice {{ not_a_var }}', mail.outbox[0].body)

    def test_templates_cannot_reach_model_internals(self):
        EmailTemplate.objects.filter(slug='received').update(body='{{ submission.submitter.pin_hash }}|{{ title }}')
        send_template('received', self.sub)
        self.assertEqual(mail.outbox[0].body, '|Ice {{ not_a_var }}')

    def test_missing_template_returns_none(self):
        EmailTemplate.objects.all().delete()
        self.assertIsNone(send_template('received', self.sub))
        self.assertEqual(mail.outbox, [])

    def test_failure_is_logged_not_raised(self):
        with mock.patch('django.core.mail.message.EmailMessage.send', side_effect=OSError('smtp down')):
            log = send_template('received', self.sub)
        self.assertEqual(log.status, EmailLog.FAILED)
        self.assertIn('smtp down', log.error)
