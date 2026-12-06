"""Migration 0007 must convert user-based review assignments to committee members without losing reviews."""
from datetime import date

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase

BEFORE = [('submissions', '0006_submissionnumbersequence'), ('conference', '0006_committee_member_login')]
AFTER = [('submissions', '0007_reviewer_is_committee_member')]


class ConvertAssignmentsMigrationTests(TransactionTestCase):
    def setUp(self):
        executor = MigrationExecutor(connection)
        executor.migrate(BEFORE)
        self.old = executor.loader.project_state(BEFORE).apps

    def tearDown(self):
        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate(executor.loader.graph.leaf_nodes())

    def migrate_forward(self):
        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate(AFTER)
        return executor.loader.project_state(AFTER).apps

    def test_assignments_reviews_and_scores_survive(self):
        old = self.old
        User = old.get_model('auth', 'User')
        Edition = old.get_model('conference', 'Edition')
        Member = old.get_model('conference', 'ReviewCommitteeMember')
        Submitter = old.get_model('submissions', 'Submitter')
        Submission = old.get_model('submissions', 'Submission')
        Profile = old.get_model('submissions', 'ReviewerProfile')
        Assignment = old.get_model('submissions', 'ReviewAssignment')
        Review = old.get_model('submissions', 'Review')
        Criterion = old.get_model('submissions', 'ReviewCriterion')
        Score = old.get_model('submissions', 'ReviewScore')

        ed = Edition.objects.create(year=2027, city='X', country='Y',
                                    start_date=date(2027, 11, 3), end_date=date(2027, 11, 5))
        submitter = Submitter.objects.create(edition=ed, email='a@x.org', pin_hash='x')
        s1 = Submission.objects.create(edition=ed, submitter=submitter, number=1, title='One', abstract='a')
        s2 = Submission.objects.create(edition=ed, submitter=submitter, number=2, title='Two', abstract='b')
        crit = Criterion.objects.create(edition=ed, name='Quality')

        # 1. Linked through ReviewerProfile.committee_member (member has no email yet).
        ann = User.objects.create(username='ann', email='ann@uni.org', first_name='Ann', last_name='Lee')
        ann_member = Member.objects.create(edition=ed, name='Ann Lee')
        Profile.objects.create(user=ann, committee_member=ann_member, affiliation='Uni A')
        # 2. Matched by email.
        bob = User.objects.create(username='bob', email='Bob@uni.org')
        bob_member = Member.objects.create(edition=ed, name='Bob', email='bob@uni.org')
        # 3. No committee entry at all: a hidden member is created.
        cat = User.objects.create(username='cat', email='cat@uni.org', first_name='Cat', last_name='Ng')

        a1 = Assignment.objects.create(submission=s1, reviewer=ann, state='completed')
        review = Review.objects.create(assignment=a1, recommendation='accept', comment_to_authors='Good')
        Score.objects.create(review=review, criterion=crit, value=4)
        a2 = Assignment.objects.create(submission=s1, reviewer=bob, state='assigned')
        a3 = Assignment.objects.create(submission=s2, reviewer=cat, state='declined')

        new = self.migrate_forward()
        Assignment = new.get_model('submissions', 'ReviewAssignment')
        Member = new.get_model('conference', 'ReviewCommitteeMember')
        Review = new.get_model('submissions', 'Review')

        self.assertEqual(Assignment.objects.count(), 3)
        self.assertEqual(Assignment.objects.get(pk=a1.pk).reviewer_id, ann_member.pk)
        self.assertEqual(Assignment.objects.get(pk=a2.pk).reviewer_id, bob_member.pk)
        self.assertEqual(Assignment.objects.get(pk=a3.pk).state, 'declined')

        ann_member = Member.objects.get(pk=ann_member.pk)
        self.assertEqual((ann_member.user_id, ann_member.email, ann_member.institution),
                         (ann.pk, 'ann@uni.org', 'Uni A'))
        cat_member = Member.objects.get(pk=Assignment.objects.get(pk=a3.pk).reviewer_id)
        self.assertEqual((cat_member.name, cat_member.user_id, cat_member.show_on_homepage),
                         ('Cat Ng', cat.pk, False))

        review = Review.objects.get(pk=review.pk)
        self.assertEqual((review.assignment_id, review.comment_to_authors), (a1.pk, 'Good'))
        self.assertEqual(review.scores.get().value, 4)
