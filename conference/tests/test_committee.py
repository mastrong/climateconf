from datetime import date

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.test import RequestFactory, TestCase, override_settings

from conference.models import REVIEWERS_GROUP, Edition, HomePage, ReviewCommitteeMember
from submissions.tests.test_views import STORAGES

User = get_user_model()


class CommitteeLoginTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.edition = Edition.objects.create(
            year=2027, city='X', country='Y', start_date=date(2027, 11, 3), end_date=date(2027, 11, 5))

    def member(self, **kw):
        return ReviewCommitteeMember.objects.create(edition=self.edition, **{'name': 'Jane van Dyke', **kw})

    def test_no_email_means_no_login(self):
        self.assertIsNone(self.member().user)
        self.assertFalse(User.objects.exists())

    def test_email_creates_reviewer_login(self):
        m = self.member(email=' Jane@Uni.org ')
        self.assertEqual(m.email, 'jane@uni.org')
        self.assertEqual((m.user.username, m.user.first_name, m.user.last_name),
                         ('jane@uni.org', 'Jane van', 'Dyke'))
        self.assertFalse(m.user.has_usable_password())
        self.assertTrue(m.user.groups.filter(name=REVIEWERS_GROUP).exists())
        self.assertTrue(m.can_review)

    def test_existing_account_with_same_email_is_reused(self):
        boss = User.objects.create_superuser('boss', 'Jane@uni.org', 'pw')
        self.assertEqual(self.member(email='jane@uni.org').user, boss)
        self.assertEqual(User.objects.count(), 1)

    def test_same_person_next_edition_shares_the_login(self):
        first = self.member(email='jane@uni.org')
        later = Edition.objects.create(
            year=2028, city='X', country='Y', start_date=date(2028, 11, 3), end_date=date(2028, 11, 5))
        second = ReviewCommitteeMember.objects.create(edition=later, name='Jane van Dyke', email='jane@uni.org')
        self.assertEqual(first.user, second.user)

    def test_changing_or_clearing_email_relinks_without_deleting_users(self):
        m = self.member(email='jane@uni.org')
        old = m.user
        m.email = 'jane@new.org'
        m.save()
        self.assertNotEqual(m.user, old)
        m.email = ''
        m.save()
        self.assertIsNone(m.user)
        self.assertEqual(User.objects.count(), 2)

    def test_duplicate_email_in_edition_is_rejected_by_clean(self):
        self.member(email='jane@uni.org')
        dupe = ReviewCommitteeMember(edition=self.edition, name='Other', email='JANE@uni.org')
        with self.assertRaises(Exception):
            dupe.full_clean()

    def test_home_page_lists_only_members_shown_on_homepage(self):
        self.member(name='Listed')
        self.member(name='Hidden', show_on_homepage=False)
        page = HomePage(title='Home', edition=self.edition)
        ctx = page.get_context(RequestFactory().get('/'))
        self.assertEqual([m.name for m in ctx['reviewers']], ['Listed'])


@override_settings(STORAGES=STORAGES)
class BoardMenuTests(TestCase):
    def test_schedule_board_link_only_for_people_who_can_edit_sessions(self):
        edition = Edition.objects.create(
            year=2027, city='X', country='Y', start_date=date(2027, 11, 3), end_date=date(2027, 11, 5))
        reviewer = ReviewCommitteeMember.objects.create(edition=edition, name='Rev', email='rev@uni.org').user
        self.client.force_login(reviewer)
        self.assertNotContains(self.client.get('/admin/'), 'Schedule board')
        self.client.force_login(User.objects.create_superuser('boss', 'boss@uni.org', 'pw'))
        self.assertContains(self.client.get('/admin/'), 'Schedule board')


class CommitteeAccountEdgeCaseTests(TestCase):
    """Review findings: deactivated/username-only accounts, revoking access, and not relinking on account edits."""

    @classmethod
    def setUpTestData(cls):
        cls.edition = Edition.objects.create(
            year=2027, city='X', country='Y', start_date=date(2027, 11, 3), end_date=date(2027, 11, 5))

    def member(self, edition=None, **kw):
        return ReviewCommitteeMember.objects.create(edition=edition or self.edition, **{'name': 'Bob Ray', **kw})

    def in_reviewers(self, user):
        user.refresh_from_db()
        return user.groups.filter(name=REVIEWERS_GROUP).exists()

    def test_deactivated_account_is_flagged_by_clean_and_does_not_crash_save(self):
        old = User.objects.create_user('bob@x.org', 'bob@x.org', 'pw', is_active=False)
        m = ReviewCommitteeMember(edition=self.edition, name='Bob Ray', email='bob@x.org')
        with self.assertRaises(ValidationError) as ctx:
            m.full_clean()
        self.assertIn('deactivated', str(ctx.exception))
        m.save()  # code paths that skip clean() must not hit the unique-username IntegrityError
        self.assertEqual(m.user, old)
        self.assertEqual(User.objects.count(), 1)

    def test_account_whose_username_is_the_email_is_reused(self):
        staff = User.objects.create_user('bob@x.org', '', 'pw')  # email field blank
        self.assertEqual(self.member(email='Bob@X.org').user, staff)

    def test_clearing_email_revokes_reviewer_access(self):
        m = self.member(email='bob@x.org')
        user = m.user
        m.email = ''
        m.save()
        self.assertFalse(self.in_reviewers(user))

    def test_changing_email_revokes_old_account_only(self):
        m = self.member(email='bob@x.org')
        old = m.user
        m.email = 'bob@y.org'
        m.save()
        self.assertFalse(self.in_reviewers(old))
        self.assertTrue(self.in_reviewers(m.user))

    def test_access_kept_while_on_another_editions_committee(self):
        other = Edition.objects.create(
            year=2028, city='X', country='Y', start_date=date(2028, 11, 3), end_date=date(2028, 11, 5))
        first = self.member(email='bob@x.org')
        self.member(edition=other, email='bob@x.org')
        first.delete()
        self.assertTrue(self.in_reviewers(first.user))

    def test_deleting_member_revokes_but_keeps_other_groups_and_account(self):
        m = self.member(email='bob@x.org')
        user = m.user
        editors = Group.objects.get_or_create(name='Editors')[0]
        user.groups.add(editors)
        ReviewCommitteeMember.objects.filter(pk=m.pk).delete()  # bulk path, covered by the signal
        self.assertFalse(self.in_reviewers(user))
        self.assertTrue(user.groups.filter(pk=editors.pk).exists())
        self.assertTrue(User.objects.filter(pk=user.pk).exists())

    def test_reviewer_editing_own_account_email_does_not_relink(self):
        m = self.member(email='bob@x.org')
        user = m.user
        user.email = 'bob.personal@gmail.com'
        user.save()
        m.refresh_from_db()
        m.sort_order = 5
        m.save()
        self.assertEqual(m.user_id, user.pk)
        self.assertEqual(User.objects.count(), 1)
