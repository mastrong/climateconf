from datetime import date, timedelta
from unittest import mock

from django.core import mail
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.utils import timezone

from conference.models import Edition
from submissions.emails import create_default_templates, send_template
from submissions.models import (
    EmailLog, EmailTemplate, MAX_PIN_FAILURES, SUBMISSION_ID_OFFSET, Submission, SubmissionAuthor, SubmissionCall,
    SubmissionNumberSequence, Submitter, Track, damm_digit)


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
        # Check digits: damm('1001') == 9, damm('1002') == 4.
        self.assertEqual((a.submission_id, b.submission_id, c.submission_id),
                         ('10019-2027', '10024-2027', '10019-2028'))
        self.assertEqual(Submission(edition=self.edition).submission_id, '')

    def test_damm_known_vector(self):
        self.assertEqual(damm_digit('572'), 4)
        self.assertEqual(damm_digit('5724'), 0)

    def test_numbers_never_reused_after_delete(self):
        subs = [self.make_submission() for _ in range(3)]
        subs[-1].delete()
        self.assertEqual(self.make_submission().number, 4)

    def test_sequence_seeds_from_existing_submissions(self):
        self.make_submission(), self.make_submission()
        SubmissionNumberSequence.objects.filter(edition=self.edition).delete()
        self.assertEqual(self.make_submission().number, 3)

    def test_sequence_skips_explicitly_numbered_submissions(self):
        self.make_submission()  # counter now exists at 1
        self.make_submission(number=2)  # e.g. an import, bypasses the counter
        self.assertEqual(self.make_submission().number, 3)

    def test_from_submission_id_round_trip_and_tolerant_input(self):
        sub = self.make_submission()
        first, year = sub.submission_id.split('-')
        for text in (sub.submission_id, f'#{sub.submission_id}', f'{first} {year}', f'{first}/{year}',
                     f'  {first} - {year}  ', f'# {first}.{year}'):
            self.assertEqual(Submission.from_submission_id(text), sub, text)
        for text in ('', None, 'abc', first, f'{first}-2028', f'{first}-27', '10003-2027',
                     f'{SUBMISSION_ID_OFFSET + 99}{damm_digit(str(SUBMISSION_ID_OFFSET + 99))}-2027'):
            self.assertIsNone(Submission.from_submission_id(text), text)

    def test_from_submission_id_rejects_typos(self):
        subs = [self.make_submission() for _ in range(40)]
        valid = {s.submission_id.split('-')[0] for s in subs}
        first = subs[-1].submission_id.split('-')[0]
        typos = set()
        for i, ch in enumerate(first):
            typos |= {first[:i] + d + first[i + 1:] for d in '0123456789' if d != ch}
            if i + 1 < len(first) and first[i] != first[i + 1]:
                typos.add(first[:i] + first[i + 1] + first[i] + first[i + 2:])
        for typo in typos - valid:
            self.assertIsNone(Submission.from_submission_id(f'{typo}-2027'), typo)
        self.assertFalse(typos & valid)  # no typo of one ID is another real ID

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
