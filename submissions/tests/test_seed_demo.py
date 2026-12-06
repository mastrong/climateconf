from io import StringIO

from django.contrib.auth import get_user_model
from django.core.management import call_command

from conference.models import ReviewCommitteeMember
from submissions.models import (
    Review, ReviewAssignment, ReviewCriterion, Submission, SubmissionCall, Track)
from submissions.tests.test_models import Base

User = get_user_model()


class SeedDemoTests(Base):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()  # also creates a real (non-demo) submitter
        SubmissionCall.objects.create(edition=cls.edition)
        for i, name in enumerate(['Science', 'Media', 'Art']):
            Track.objects.create(edition=cls.edition, name=name, sort_order=i)
        for i, name in enumerate(['Relevance', 'Quality', 'Clarity']):
            ReviewCriterion.objects.create(edition=cls.edition, name=name, max_score=5, sort_order=i)

    def run_cmd(self, *args):
        out = StringIO()
        call_command('seed_demo', *args, stdout=out)
        return out.getvalue()

    def test_seed_is_idempotent_and_reset_and_clear_only_touch_demo_rows(self):
        real = self.make_submission(title='Real abstract')
        self.run_cmd()
        self.assertEqual(Submission.objects.filter(submitter__email__endswith='@demo.example').count(), 8)
        self.assertEqual(User.objects.filter(username__startswith='demo_reviewer').count(), 3)
        self.assertEqual(ReviewCommitteeMember.objects.filter(email__endswith='@demo.example').count(), 3)
        self.assertEqual(ReviewAssignment.objects.count(), 12)
        self.assertEqual(Review.objects.count(), 9)
        # #7 is unassigned; #2 had demo_reviewer3 skipped for a shared affiliation
        demo = Submission.objects.exclude(pk=real.pk).order_by('number')
        self.assertFalse(demo[6].assignments.exists())
        self.assertNotIn('demo_reviewer3@demo.example', demo[1].assignments.values_list('reviewer__email', flat=True))

        self.assertIn('already present', self.run_cmd())
        self.assertEqual(Submission.objects.count(), 9)

        self.run_cmd('--reset')
        self.assertEqual(Submission.objects.count(), 9)
        self.assertEqual(Review.objects.count(), 9)

        self.run_cmd('--clear')
        self.assertEqual(list(Submission.objects.all()), [real])
        self.assertFalse(User.objects.filter(username__startswith='demo_reviewer').exists())
        self.assertFalse(ReviewCommitteeMember.objects.exists())
        self.assertEqual(Track.objects.count(), 3)
        self.assertEqual(ReviewCriterion.objects.count(), 3)
