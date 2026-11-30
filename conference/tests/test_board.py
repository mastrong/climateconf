import json
from datetime import date, time

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from conference.models import ConferenceDay, Edition, Room, Session


class BoardTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.edition = Edition.objects.create(
            year=2027, city='X', country='Y', start_date=date(2027, 11, 3), end_date=date(2027, 11, 5))
        cls.day = ConferenceDay.objects.create(edition=cls.edition, number=1, date=date(2027, 11, 3), stream='Science')
        cls.day2 = ConferenceDay.objects.create(edition=cls.edition, number=2, date=date(2027, 11, 4), stream='Media')
        cls.room = Room.objects.create(edition=cls.edition, name='Main hall')
        cls.session = Session.objects.create(
            day=cls.day, room=cls.room, start=time(9), end=time(9, 20), title='Hello')
        cls.admin = get_user_model().objects.create_superuser('a', 'a@example.com', 'pw')

    def save(self, **body):
        return self.client.post(reverse('schedule_board_save'), json.dumps(body), content_type='application/json')

    def test_clean_rejects_end_before_start(self):
        s = Session(day=self.day, start=time(10), end=time(9), title='x')
        with self.assertRaises(ValidationError):
            s.full_clean()

    def test_move_updates_times(self):
        self.client.force_login(self.admin)
        r = self.save(pk=self.session.pk, start='10:05', end='10:25')
        self.assertEqual(r.status_code, 200)
        self.session.refresh_from_db()
        self.assertEqual((self.session.start, self.session.end), (time(10, 5), time(10, 25)))

    def test_move_rejects_bad_times(self):
        self.client.force_login(self.admin)
        self.assertEqual(self.save(pk=self.session.pk, start='11:00', end='10:00').status_code, 400)

    def test_create(self):
        self.client.force_login(self.admin)
        r = self.save(day=self.day.pk, room=self.room.pk, start='12:00', end='13:00', type='Break', title='Lunch')
        self.assertEqual(r.status_code, 200)
        self.assertTrue(Session.objects.filter(title='Lunch', type='Break').exists())

    def test_duplicate_day(self):
        self.client.force_login(self.admin)
        r = self.client.post(reverse('schedule_board_duplicate'),
                             json.dumps({'source': self.day.pk, 'target': self.day2.pk}), content_type='application/json')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.day2.sessions.count(), 1)

    def test_move_to_another_day(self):
        self.client.force_login(self.admin)
        self.assertEqual(self.save(pk=self.session.pk, day=self.day2.pk).status_code, 200)
        self.session.refresh_from_db()
        self.assertEqual(self.session.day, self.day2)

    def test_stale_version_is_refused(self):
        self.client.force_login(self.admin)
        version = self.save(pk=self.session.pk, start='10:00', end='10:20').json()['session']['version']
        # a second editor saves with the version they loaded earlier
        stale = self.save(pk=self.session.pk, start='11:00', end='11:20', version='old')
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(self.save(pk=self.session.pk, start='11:00', end='11:20', version=version).status_code, 200)

    def test_deleted_session_gives_404_json(self):
        self.client.force_login(self.admin)
        r = self.save(pk=99999, start='10:00', end='10:20')
        self.assertEqual(r.status_code, 404)
        self.assertIn('error', r.json())

    def test_data_includes_version(self):
        self.client.force_login(self.admin)
        r = self.client.get(reverse('schedule_board_data'), {'day': self.day.pk})
        self.assertIn('version', r.json()['sessions'][0])

    def test_permission_required(self):
        user = get_user_model().objects.create_user('u', 'u@example.com', 'pw')
        user.user_permissions.add(Permission.objects.get(codename='access_admin'))
        self.client.force_login(user)
        # Wagtail turns PermissionDenied into a redirect to the admin home with an error message.
        r = self.client.get(reverse('schedule_board'))
        self.assertRedirects(r, reverse('wagtailadmin_home'), fetch_redirect_response=False)
        self.assertEqual(self.save(pk=self.session.pk, start='10:00', end='10:20').status_code, 302)
        self.session.refresh_from_db()
        self.assertEqual(self.session.start, time(9))
