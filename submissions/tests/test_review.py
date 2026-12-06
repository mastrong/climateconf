from unittest import mock

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core import mail
from django.test import override_settings
from django.urls import reverse

from conference.models import ReviewCommitteeMember
from submissions.emails import create_default_templates
from submissions.models import (
    REVIEWERS_GROUP, EmailLog, Review, ReviewAssignment, ReviewCriterion, ReviewScore, Submission,
    SubmissionAuthor, Submitter, Track)
from submissions.reviewing import assign_reviewers, conflict_reason, score_rows
from submissions.tests.test_views import STORAGES
from submissions.tests.test_models import Base

User = get_user_model()


class ReviewBase(Base):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.track = Track.objects.create(edition=cls.edition, name='Science')
        cls.crit = [ReviewCriterion.objects.create(edition=cls.edition, name=n, max_score=5, sort_order=i)
                    for i, n in enumerate(['Relevance', 'Quality', 'Clarity'])]
        cls.group = Group.objects.get(name=REVIEWERS_GROUP)

    def make_reviewer(self, name, email='', affiliation=''):
        """A committee member with an email, which gives them a login in the Reviewers group."""
        return ReviewCommitteeMember.objects.create(
            edition=self.edition, name=name, email=email or f'{name}@rev.org', institution=affiliation)

    def make_submission(self, authors=(('Ann', 'ann@example.com', 'Uni A'),), **kw):
        sub = super().make_submission(track=self.track, **kw)
        for i, (name, email, aff) in enumerate(authors):
            SubmissionAuthor.objects.create(submission=sub, sort_order=i, name=name, email=email, affiliation=aff)
        return sub

    def all_subs(self):
        return list(Submission.objects.prefetch_related('authors', 'assignments').select_related('submitter'))


class GroupTests(ReviewBase):
    def test_reviewers_group_has_no_edit_rights(self):
        codenames = set(self.group.permissions.values_list('codename', flat=True))
        self.assertIn('access_admin', codenames)
        # Wagtail adds harmless 'choose_*' permissions to any group that can access the admin
        self.assertFalse({c for c in codenames if not c.startswith('choose_')} - {'access_admin'})


@override_settings(STORAGES=STORAGES)
class OrganisersGroupTests(ReviewBase):
    def test_organisers_run_abstracts_and_reviewing_but_not_pages_or_users(self):
        organiser = User.objects.create_user('org', 'org@example.com', 'pw')
        organiser.groups.add(Group.objects.get(name='Organisers'))
        self.client.force_login(organiser)
        sub = self.make_submission()
        allowed = [reverse('submissions_assign'), reverse('submissions_scores'),
                   reverse('submissions_submission_reviews', args=[sub.pk]),
                   '/admin/snippets/submissions/submission/', '/admin/snippets/submissions/submissioncall/',
                   '/admin/snippets/submissions/emailtemplate/', '/admin/snippets/conference/reviewcommitteemember/']
        for url in allowed:
            self.assertEqual(self.client.get(url).status_code, 200, url)
        home = reverse('wagtailadmin_home')
        for url in ['/admin/pages/', '/admin/users/', '/admin/groups/', '/admin/images/',
                    reverse('wagtailsnippets_submissions_submission:delete', args=[sub.pk])]:
            self.assertRedirects(self.client.get(url), home, msg_prefix=url, fetch_redirect_response=False)
        self.assertFalse(organiser.has_perm('submissions.delete_submission'))


class ConflictTests(ReviewBase):
    def test_conflicts(self):
        sub = self.make_submission(authors=(('Ann', 'ann@example.com', 'Uni A'), ('Bo', '', 'Uni B')))
        sub = self.all_subs()[0]
        self.assertIn('submitter', conflict_reason(self.make_reviewer('r1', email='ANN@example.com '), sub))
        self.assertIn('same affiliation', conflict_reason(self.make_reviewer('r2', affiliation=' uni  b'), sub))
        self.assertEqual(conflict_reason(self.make_reviewer('r3', affiliation='Other Uni'), sub), '')

    def test_coauthor_email_conflict(self):
        self.make_submission(authors=(('Ann', '', ''), ('Cy', 'cy@x.org', '')))
        self.assertIn('Cy', conflict_reason(self.make_reviewer('r1', email='cy@x.org'), self.all_subs()[0]))

    def test_blank_values_never_conflict(self):
        reviewer = ReviewCommitteeMember.objects.create(edition=self.edition, name='Blank')
        self.make_submission(authors=(('Ann', '', ''),))
        self.assertEqual(conflict_reason(reviewer, self.all_subs()[0]), '')


class AssignTests(ReviewBase):
    def setUp(self):
        self.subs = [self.make_submission(title=f't{i}') for i in range(4)]
        self.revs = [self.make_reviewer(f'r{i}') for i in range(3)]

    def test_everyone_gets_everything_by_default(self):
        result = assign_reviewers(self.all_subs(), self.revs)
        self.assertEqual(len(result.assignments), 12)
        self.assertEqual(ReviewAssignment.objects.count(), 12)
        self.assertEqual(set(Submission.objects.values_list('status', flat=True)), {'under_review'})

    def test_balanced_two_per_abstract(self):
        assign_reviewers(self.all_subs(), self.revs, per_submission=2)
        counts = {r.pk: ReviewAssignment.objects.filter(reviewer=r).count() for r in self.revs}
        self.assertEqual(sum(counts.values()), 8)
        self.assertLessEqual(max(counts.values()) - min(counts.values()), 1)
        for s in Submission.objects.all():
            self.assertEqual(s.assignments.count(), 2)

    def test_rerun_is_idempotent_and_tops_up(self):
        assign_reviewers(self.all_subs(), self.revs, per_submission=1)
        result = assign_reviewers(self.all_subs(), self.revs, per_submission=1)
        self.assertEqual(result.assignments, [])
        assign_reviewers(self.all_subs(), self.revs, per_submission=2)
        self.assertEqual(ReviewAssignment.objects.count(), 8)

    def test_conflicts_skipped_and_short_reported(self):
        conflicted = self.make_reviewer('c', email='ann@example.com')
        result = assign_reviewers(self.all_subs(), [conflicted], per_submission=1)
        self.assertEqual(result.assignments, [])
        self.assertEqual(result.conflicts, 4)
        self.assertEqual(sorted(result.short), sorted(s.submission_id for s in self.all_subs()))

    def test_declined_reviewer_is_not_reassigned(self):
        assign_reviewers(self.all_subs()[:1], self.revs[:1])
        ReviewAssignment.objects.update(state=ReviewAssignment.DECLINED)
        result = assign_reviewers(self.all_subs()[:1], self.revs[:1])
        self.assertEqual(result.assignments, [])
        # but a declined slot no longer counts toward the target
        result = assign_reviewers(self.all_subs()[:1], self.revs, per_submission=1)
        self.assertEqual(len(result.assignments), 1)
        self.assertNotEqual(result.assignments[0].reviewer, self.revs[0])


@override_settings(STORAGES=STORAGES)
class ReviewerViewTests(ReviewBase):
    def setUp(self):
        self.sub = self.make_submission(title='Melting')
        self.rev = self.make_reviewer('rev')
        self.other = self.make_reviewer('other')
        assign_reviewers(self.all_subs(), [self.rev, self.other])
        self.assignment = ReviewAssignment.objects.get(reviewer=self.rev)
        self.client.force_login(self.rev.user)
        self.url = reverse('submissions_review', args=[self.assignment.pk])

    def post_review(self, **over):
        data = {f'score_{c.pk}': 4 for c in self.crit}
        data.update(recommendation='accept', comment_to_authors='Nice', confidential_comment='Hmm')
        data.update(over)
        return self.client.post(self.url, data)

    def test_my_reviews_lists_only_own(self):
        resp = self.client.get(reverse('submissions_my_reviews'))
        self.assertContains(resp, 'Melting')
        self.assertEqual(len(resp.context['assignments']), 1)

    def test_review_page_shows_authors_non_blind(self):
        self.assertContains(self.client.get(self.url), 'Ann')

    def test_cannot_open_someone_elses_assignment(self):
        theirs = ReviewAssignment.objects.get(reviewer=self.other)
        self.assertEqual(self.client.get(reverse('submissions_review', args=[theirs.pk])).status_code, 404)
        resp = self.client.post(reverse('submissions_review', args=[theirs.pk]), {'decline': '1'})
        self.assertEqual(resp.status_code, 404)

    def test_submit_review_saves_scores_and_completes(self):
        self.assertRedirects(self.post_review(), reverse('submissions_my_reviews'))
        review = Review.objects.get()
        self.assertEqual((review.recommendation, review.total_score), ('accept', 12))
        self.assertEqual(ReviewScore.objects.count(), 3)
        self.assignment.refresh_from_db()
        self.assertEqual(self.assignment.state, ReviewAssignment.COMPLETED)

    def test_resubmitting_updates_rather_than_duplicates(self):
        self.post_review()
        self.post_review(recommendation='reject', **{f'score_{self.crit[0].pk}': 1})
        self.assertEqual(Review.objects.count(), 1)
        self.assertEqual(ReviewScore.objects.count(), 3)
        self.assertEqual(Review.objects.get().total_score, 9)

    def test_invalid_scores_rejected(self):
        for over in [{f'score_{self.crit[0].pk}': 6}, {f'score_{self.crit[0].pk}': 0}, {'recommendation': 'yes'}]:
            self.post_review(**over)
        self.post_review(**{f'score_{self.crit[1].pk}': ''})
        self.assertEqual(Review.objects.count(), 0)

    def test_decline_flags_conflict(self):
        self.assertRedirects(self.client.post(self.url, {'decline': '1'}), reverse('submissions_my_reviews'))
        self.assignment.refresh_from_db()
        self.assertEqual(self.assignment.state, ReviewAssignment.DECLINED)
        self.assertTrue(self.assignment.conflict_of_interest)

    def test_cannot_decline_after_reviewing(self):
        self.post_review()
        self.client.post(self.url, {'decline': '1'})
        self.assignment.refresh_from_db()
        self.assertEqual(self.assignment.state, ReviewAssignment.COMPLETED)

    def test_locked_once_decided_or_withdrawn(self):
        Submission.objects.update(status='accepted')
        self.post_review()
        self.assertEqual(Review.objects.count(), 0)
        self.assertContains(self.client.get(self.url), 'can no longer be changed')

    def test_reviewer_cannot_use_organiser_screens(self):
        home = reverse('wagtailadmin_home')  # Wagtail turns PermissionDenied into a redirect home
        for name, args in [('submissions_assign', []), ('submissions_scores', []),
                           ('submissions_submission_reviews', [self.sub.pk])]:
            self.assertRedirects(self.client.get(reverse(name, args=args)), home, msg_prefix=name)
        before = ReviewAssignment.objects.count()
        resp = self.client.post(reverse('submissions_assign'),
                                {'submissions': [self.sub.pk], 'reviewers': [self.rev.pk]})
        self.assertRedirects(resp, home)
        self.assertEqual(ReviewAssignment.objects.count(), before)

    def test_reviewer_menu_item_visible(self):
        self.assertContains(self.client.get(reverse('submissions_my_reviews')), 'My reviews')


@override_settings(STORAGES=STORAGES)
class OrganiserViewTests(ReviewBase):
    def setUp(self):
        self.admin = User.objects.create_superuser('boss', 'boss@example.com', 'pw')
        self.client.force_login(self.admin)
        self.subs = [self.make_submission(title=f'T{i}') for i in range(3)]
        self.revs = [self.make_reviewer(f'r{i}') for i in range(2)]

    def test_assign_page_renders_and_filters(self):
        url = reverse('submissions_assign')
        self.assertContains(self.client.get(url), 'T0')
        self.assertContains(self.client.get(url, {'status': 'accepted'}), 'No abstracts match')
        self.assertContains(self.client.get(url, {'track': self.track.pk, 'under': 1}), 'T1')

    def _progress_fixture(self):
        """subs[0]: r0 completed, r1 assigned, r2 declined (ignored). Two authors so author joins would
        double-count without distinct."""
        sub = self.make_submission(title='Progress', authors=(('Ann', 'ann@example.com', 'Uni A'),
                                                              ('Annie', 'annie@example.com', 'Uni B')))
        r2 = self.make_reviewer('r2')
        ReviewAssignment.objects.create(submission=sub, reviewer=self.revs[0], state=ReviewAssignment.COMPLETED)
        ReviewAssignment.objects.create(submission=sub, reviewer=self.revs[1])
        ReviewAssignment.objects.create(submission=sub, reviewer=r2, state=ReviewAssignment.DECLINED)
        return sub

    def test_assign_page_marks_completed_reviewers(self):
        self._progress_fixture()
        resp = self.client.get(reverse('submissions_assign'))
        self.assertContains(resp, '2 <span class="rv-muted">· 1 done</span>', html=False)
        self.assertContains(resp, 'r0 <span title="Review completed"')
        self.assertNotContains(resp, 'r1 <span title="Review completed"')
        self.assertNotContains(resp, ', r2')  # declined reviewer left out of the column (still in the chooser)

    def test_submission_list_shows_review_progress(self):
        self._progress_fixture()
        url = reverse('wagtailsnippets_submissions_submission:list')
        resp = self.client.get(url)
        self.assertContains(resp, 'Reviews (done / assigned)')
        self.assertContains(resp, '1 / 2')
        self.assertContains(self.client.get(url, {'q': 'Ann'}), '1 / 2')  # search joins authors
        self.assertEqual(self.client.get(url, {'ordering': '-reviews'}).status_code, 200)

    def test_edition_with_assignments_can_be_deleted(self):
        assignment = ReviewAssignment.objects.create(submission=self.subs[0], reviewer=self.revs[0])
        review = Review.objects.create(assignment=assignment, recommendation=Review.ACCEPT)
        ReviewScore.objects.create(review=review, criterion=self.crit[0], value=3)
        self.edition.delete()
        self.assertFalse(ReviewAssignment.objects.filter(pk=assignment.pk).exists())
        self.assertFalse(ReviewCommitteeMember.objects.filter(pk=self.revs[0].pk).exists())

    def test_member_with_assignments_cannot_be_deleted_from_admin(self):
        ReviewAssignment.objects.create(submission=self.subs[0], reviewer=self.revs[0])
        url = reverse('wagtailsnippets_conference_reviewcommitteemember:delete', args=[self.revs[0].pk])
        resp = self.client.post(url, follow=True)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'has review assignments')
        self.assertTrue(ReviewCommitteeMember.objects.filter(pk=self.revs[0].pk).exists())
        # A member without assignments still deletes normally.
        self.client.post(reverse('wagtailsnippets_conference_reviewcommitteemember:delete', args=[self.revs[1].pk]))
        self.assertFalse(ReviewCommitteeMember.objects.filter(pk=self.revs[1].pk).exists())

    def test_scored_criterion_cannot_be_deleted_from_admin(self):
        assignment = ReviewAssignment.objects.create(submission=self.subs[0], reviewer=self.revs[0])
        review = Review.objects.create(assignment=assignment, recommendation=Review.ACCEPT)
        ReviewScore.objects.create(review=review, criterion=self.crit[0], value=3)
        url = reverse('wagtailsnippets_submissions_reviewcriterion:delete', args=[self.crit[0].pk])
        self.assertContains(self.client.post(url, follow=True), 'reviewers have already scored')
        self.assertTrue(ReviewCriterion.objects.filter(pk=self.crit[0].pk).exists())

    def test_assign_page_counts_members_with_deactivated_accounts(self):
        user = self.revs[0].user
        user.is_active = False
        user.save()
        ReviewCommitteeMember.objects.create(edition=self.edition, name='No email')
        resp = self.client.get(reverse('submissions_assign'))
        self.assertContains(resp, '2 committee members for this edition have no email yet or a deactivated account')

    def test_list_pages_query_count_does_not_grow_per_submission(self):
        """submission_id reads edition.year; the pages must load edition up front, not once per row."""
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        urls = [reverse('submissions_assign'), reverse('submissions_scores'),
                reverse('wagtailsnippets_submissions_submission:list')]

        def counts():
            result = []
            for url in urls:
                with CaptureQueriesContext(connection) as ctx:
                    self.assertEqual(self.client.get(url).status_code, 200)
                result.append(len(ctx))
            return result

        before = counts()
        for i in range(5):
            self.make_submission(title=f'Extra{i}')
        self.assertEqual(counts(), before)

    def post_assign(self, **over):
        data = {'submissions': [s.pk for s in self.subs], 'reviewers': [r.pk for r in self.revs]}
        data.update(over)
        return self.client.post(reverse('submissions_assign'), data)

    def test_bulk_assign_via_post(self):
        url = reverse('submissions_assign')
        self.assertRedirects(self.post_assign(per_submission=1), url)
        self.assertEqual(ReviewAssignment.objects.count(), 3)
        self.assertEqual(len(mail.outbox), 0)  # notify is off by default
        self.assertContains(self.client.get(url), 'r0')

    def test_notify_sends_one_digest_per_reviewer(self):
        create_default_templates(self.edition)
        self.post_assign(notify='on')  # everyone gets all 3 abstracts
        self.assertEqual(ReviewAssignment.objects.count(), 6)
        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual(sorted(m.to[0] for m in mail.outbox), ['r0@rev.org', 'r1@rev.org'])
        body = mail.outbox[0].body
        for title in ('T0', 'T1', 'T2'):
            self.assertIn(title, body)
        self.assertIn('Dear r', body)
        self.assertIn('3 new abstract(s)', mail.outbox[0].subject)
        self.assertIn(reverse('submissions_my_reviews'), body)
        ids = [f'#{s.submission_id} ' for s in sorted(self.subs, key=lambda s: s.number)]
        self.assertTrue(body.index(ids[0]) < body.index(ids[1]) < body.index(ids[2]))
        logs = EmailLog.objects.filter(template_slug='reviewer_assigned')
        self.assertEqual((logs.count(), logs.filter(status='sent').count()), (2, 2))
        self.assertTrue(all(log.submission_id is None for log in logs))

    def test_digest_only_lists_new_assignments_and_skips_reviewers_without_new_work(self):
        create_default_templates(self.edition)
        self.post_assign(notify='on', reviewers=[self.revs[0].pk])
        mail.outbox.clear()
        self.post_assign(notify='on')  # r0 already has everything; only r1 has new work
        self.assertEqual([m.to[0] for m in mail.outbox], ['r1@rev.org'])

    def test_digest_failure_is_logged_and_reported(self):
        create_default_templates(self.edition)
        with mock.patch('django.core.mail.message.EmailMessage.send', side_effect=OSError('smtp down')):
            self.post_assign(notify="on")
        self.assertEqual(EmailLog.objects.filter(status='failed').count(), 2)
        self.assertEqual(ReviewAssignment.objects.count(), 6)  # assignments are kept even if email fails

    def test_notify_without_template_or_email_address_does_not_break(self):
        self.post_assign(notify='on')  # no templates created
        self.assertEqual(len(mail.outbox), 0)
        self.assertEqual(ReviewAssignment.objects.count(), 6)
        create_default_templates(self.edition)
        ReviewCommitteeMember.objects.filter(pk=self.revs[0].pk).update(email='')
        ReviewAssignment.objects.all().delete()
        self.post_assign(notify='on')
        self.assertEqual([m.to[0] for m in mail.outbox], ['r1@rev.org'])

    def test_assign_requires_selection_and_reviewers(self):
        url = reverse('submissions_assign')
        self.client.post(url, {'reviewers': [self.revs[0].pk]})
        self.client.post(url, {'submissions': [self.subs[0].pk]})
        self.assertEqual(ReviewAssignment.objects.count(), 0)

    def test_assign_ignores_other_editions_and_withdrawn(self):
        Submission.objects.filter(pk=self.subs[0].pk).update(status='withdrawn')
        self.client.post(reverse('submissions_assign'),
                         {'submissions': [self.subs[0].pk], 'reviewers': [self.revs[0].pk]})
        self.assertEqual(ReviewAssignment.objects.count(), 0)

    def test_scores_math_and_sort(self):
        s0, s1, s2 = self.subs
        assign_reviewers([s0, s1], self.revs)
        for assignment, totals in [(ReviewAssignment.objects.get(submission=s0, reviewer=self.revs[0]), (5, 5, 5)),
                                   (ReviewAssignment.objects.get(submission=s0, reviewer=self.revs[1]), (3, 3, 3)),
                                   (ReviewAssignment.objects.get(submission=s1, reviewer=self.revs[0]), (1, 2, 3))]:
            review = Review.objects.create(assignment=assignment, recommendation='accept')
            for crit, v in zip(self.crit, totals):
                ReviewScore.objects.create(review=review, criterion=crit, value=v)
            assignment.state = ReviewAssignment.COMPLETED
            assignment.save()
        rows, criteria, max_total = score_rows(self.edition)
        by = {r['submission'].pk: r for r in rows}
        self.assertEqual(max_total, 15)
        self.assertEqual((by[s0.pk]['average'], by[s0.pk]['spread'], by[s0.pk]['percent']), (12.0, 6, 80))
        self.assertEqual((by[s0.pk]['completed'], by[s0.pk]['assigned']), (2, 2))
        self.assertEqual(by[s0.pk]['per_criterion'], [4.0, 4.0, 4.0])
        self.assertEqual((by[s1.pk]['average'], by[s1.pk]['spread']), (6.0, None))
        self.assertEqual(by[s1.pk]['completed'], 1)
        self.assertIsNone(by[s2.pk]['average'])
        self.assertEqual(by[s0.pk]['recommendations'], 'Accept ×2')
        order = lambda sort: [r['submission'].pk for r in score_rows(self.edition, sort=sort)[0]]
        self.assertEqual(order('average'), [s0.pk, s1.pk, s2.pk])  # unscored last
        self.assertEqual(order('spread'), [s0.pk, s1.pk, s2.pk])
        self.assertEqual(order('reviews')[0], s2.pk)

    def test_declined_assignments_do_not_count(self):
        assign_reviewers([self.subs[0]], self.revs)
        ReviewAssignment.objects.filter(reviewer=self.revs[0]).update(state=ReviewAssignment.DECLINED)
        self.assertEqual(score_rows(self.edition)[0][0]['assigned'], 1)

    def test_scores_and_detail_pages(self):
        assign_reviewers([self.subs[0]], self.revs)
        assignment = ReviewAssignment.objects.first()
        review = Review.objects.create(assignment=assignment, recommendation='maybe',
                                       comment_to_authors='for you', confidential_comment='secret note')
        ReviewScore.objects.create(review=review, criterion=self.crit[0], value=3)
        self.assertContains(self.client.get(reverse('submissions_scores')), 'T0')
        self.assertContains(self.client.get(reverse('submissions_scores'), {'sort': 'spread', 'status': 'under_review'}), 'T0')
        resp = self.client.get(reverse('submissions_submission_reviews', args=[self.subs[0].pk]))
        self.assertContains(resp, 'secret note')
        self.assertContains(resp, 'for you')
        self.assertEqual(self.client.get(reverse('submissions_submission_reviews', args=[9999])).status_code, 404)

    def test_menu_items_for_organiser(self):
        resp = self.client.get(reverse('submissions_scores'))
        for label in ('Assign reviewers', 'Review scores'):
            self.assertContains(resp, label)
