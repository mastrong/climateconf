import random

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models.signals import post_delete
from django.dispatch import receiver
from django.utils.functional import cached_property
from modelcluster.fields import ParentalKey
from modelcluster.models import ClusterableModel
from wagtail.admin.panels import FieldPanel, InlinePanel, MultiFieldPanel
from wagtail.contrib.settings.models import BaseSiteSetting, register_setting
from wagtail.fields import RichTextField, StreamField
from wagtail.models import Orderable, Page

from .blocks import ContentBlocks, RICH_FEATURES

# About callout: bold/italic/link plus the two stripe highlights registered in wagtail_hooks.py
CALLOUT_FEATURES = ['bold', 'italic', 'link', 'highlight-gold', 'highlight-sky']

STREAMS = [('Science', 'Science'), ('Media', 'Media'), ('Art', 'Art')]


# ---------------------------------------------------------------------------
# Edition: one row per year of the conference. Everything year-specific hangs
# off an Edition, so a new year is new rows, not new tables or code.
# ---------------------------------------------------------------------------

class Edition(models.Model):
    year = models.PositiveIntegerField(unique=True)
    city = models.CharField(max_length=100)
    country = models.CharField(max_length=100)
    start_date = models.DateField(null=True, blank=True)
    end_date = models.DateField(null=True, blank=True)
    timezone = models.CharField(
        max_length=64, default='UTC',
        help_text='IANA name used to highlight the live session, e.g. America/Mexico_City')

    panels = [
        FieldPanel('year'), FieldPanel('city'), FieldPanel('country'),
        FieldPanel('start_date'), FieldPanel('end_date'), FieldPanel('timezone'),
    ]

    class Meta:
        ordering = ['-year']

    def __str__(self):
        return f'Visualising Climate {self.year}'

    @property
    def place(self):
        return f'{self.city}, {self.country}'

    @property
    def date_range(self):
        s, e = self.start_date, self.end_date
        if not s:
            return ''
        if not e or e == s:
            return f'{s.day} {s:%B %Y}'
        if (s.month, s.year) == (e.month, e.year):
            return f'{s.day}–{e.day} {e:%B %Y}'
        return f'{s.day} {s:%B} – {e.day} {e:%B %Y}'


# ---------------------------------------------------------------------------
# People and committees
# ---------------------------------------------------------------------------

class Person(models.Model):
    ORGANISER, KEYNOTE = 'organiser', 'keynote'
    ROLES = [(ORGANISER, 'Organising committee'), (KEYNOTE, 'Featured speaker')]

    edition = models.ForeignKey(Edition, on_delete=models.CASCADE, related_name='people')
    role = models.CharField(max_length=20, choices=ROLES, default=ORGANISER, blank=True,
                            help_text='Leave blank to keep this person off the speakers and committee lists')
    name = models.CharField(max_length=200)
    affiliation = models.CharField(max_length=300, blank=True)
    photo = models.ForeignKey('wagtailimages.Image', null=True, blank=True, on_delete=models.SET_NULL,
                              related_name='+')
    bio = models.TextField(blank=True)
    sort_order = models.PositiveIntegerField(default=0)

    panels = [
        FieldPanel('edition'), FieldPanel('role'), FieldPanel('name'), FieldPanel('affiliation'),
        FieldPanel('photo'), FieldPanel('bio'), FieldPanel('sort_order'),
    ]

    class Meta:
        ordering = ['edition', 'role', 'sort_order', 'name']
        verbose_name_plural = 'people'

    def __str__(self):
        return f'{self.name} ({self.edition.year})'


REVIEWERS_GROUP = 'Reviewers'


class ReviewCommitteeMember(models.Model):
    """A review committee member for one edition: listed on the home page and, once they have an email, able to
    log into the admin and be assigned abstracts. The login is created (or an existing account with the same email
    reused) automatically on save; new reviewers set their password with the admin's "Forgot password?" link."""
    edition = models.ForeignKey(Edition, on_delete=models.CASCADE, related_name='reviewers')
    name = models.CharField(max_length=200)
    institution = models.CharField(max_length=300, blank=True,
                                   help_text='Also used to skip abstracts from the same institution')
    email = models.EmailField(blank=True, help_text='Needed to review: gives this person an admin login')
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                             editable=False, related_name='committee_memberships')
    show_on_homepage = models.BooleanField(default=True)
    sort_order = models.PositiveIntegerField(default=0)

    panels = [FieldPanel('edition'), FieldPanel('name'), FieldPanel('institution'), FieldPanel('email'),
              FieldPanel('show_on_homepage'), FieldPanel('sort_order')]

    class Meta:
        ordering = ['edition', 'sort_order', 'name']
        constraints = [
            models.UniqueConstraint(fields=['edition', 'user'], condition=models.Q(user__isnull=False),
                                    name='unique_committee_login_per_edition'),
        ]

    def __str__(self):
        return f'{self.name} ({self.edition.year})'

    @property
    def can_review(self):
        return self.user_id is not None

    def clean(self):
        super().clean()
        email = (self.email or '').strip().lower()
        if email and self.edition_id:
            clash = ReviewCommitteeMember.objects.filter(edition_id=self.edition_id, email=email).exclude(pk=self.pk)
            if clash.exists():
                raise ValidationError({'email': 'Another committee member for this edition has this email.'})
        if email and self._email_changing(email):
            matches = self._accounts_for(email)
            if matches.exists() and not matches.filter(is_active=True).exists():
                raise ValidationError({'email': 'This email belongs to a deactivated account. Reactivate it under '
                                                'Settings → Users first, or use a different email.'})

    def _stored(self):
        if not self.pk:
            return None
        return ReviewCommitteeMember.objects.filter(pk=self.pk).values('email', 'user_id').first()

    def _email_changing(self, email):
        stored = self._stored()
        return stored is None or stored['email'] != email

    @staticmethod
    def _accounts_for(email):
        """Accounts this email refers to: by email, or by username (logins are created with username = email)."""
        return get_user_model().objects.filter(models.Q(email__iexact=email) | models.Q(username__iexact=email))

    def save(self, *args, **kwargs):
        self.email = (self.email or '').strip().lower()
        stored = self._stored()
        if not self.email:
            self.user = None
        elif self.user_id is None or (stored and stored['email'] != self.email):
            # Only (re)link when the committee email itself changed. A reviewer later editing their own account
            # email must not move their assignments to a different account.
            self.user = self._login_for_email()
        super().save(*args, **kwargs)
        old_user_id = stored['user_id'] if stored else None
        if old_user_id and old_user_id != self.user_id:
            revoke_reviewer_access_if_unused(old_user_id)

    def _login_for_email(self):
        """The account for this email (preferring an active one), or a new one with an unusable password; either
        way added to the Reviewers group. A deactivated account is linked but stays deactivated (clean() warns)."""
        User = get_user_model()
        matches = self._accounts_for(self.email)
        user = matches.filter(is_active=True).order_by('pk').first() or matches.order_by('pk').first()
        if user is None:
            first, _, last = self.name.strip().rpartition(' ')
            user = User(username=self.email, email=self.email,
                        first_name=(first or last)[:150], last_name=(last if first else '')[:150])
            user.set_unusable_password()
            user.save()
        user.groups.add(Group.objects.get_or_create(name=REVIEWERS_GROUP)[0])
        return user


def revoke_reviewer_access_if_unused(user_id):
    """Take the account out of the Reviewers group once no committee entry (in any edition) points at it.
    Only the Reviewers group is removed: other groups, staff/superuser flags and the account itself are kept."""
    if not ReviewCommitteeMember.objects.filter(user_id=user_id).exists():
        group = Group.objects.filter(name=REVIEWERS_GROUP).first()
        if group:
            group.user_set.remove(user_id)


@receiver(post_delete, sender=ReviewCommitteeMember)
def _revoke_on_member_delete(sender, instance, **kwargs):
    # A signal rather than delete() so bulk deletes and edition cascades are covered too.
    if instance.user_id:
        revoke_reviewer_access_if_unused(instance.user_id)


# ---------------------------------------------------------------------------
# Institutions
# ---------------------------------------------------------------------------

class InstitutionCategory(models.Model):
    edition = models.ForeignKey(Edition, on_delete=models.CASCADE, related_name='institution_categories')
    name = models.CharField(max_length=100)
    sort_order = models.PositiveIntegerField(default=0)

    panels = [FieldPanel('edition'), FieldPanel('name'), FieldPanel('sort_order')]

    class Meta:
        ordering = ['edition', 'sort_order']
        verbose_name_plural = 'institution categories'

    def __str__(self):
        return f'{self.name} ({self.edition.year})'


class Institution(ClusterableModel):
    category = models.ForeignKey(InstitutionCategory, on_delete=models.CASCADE, related_name='institutions')
    name = models.CharField(max_length=200)
    text = models.TextField(blank=True)
    sort_order = models.PositiveIntegerField(default=0)

    panels = [
        FieldPanel('category'), FieldPanel('name'), FieldPanel('text'), FieldPanel('sort_order'),
        InlinePanel('logos', label='Logo'),
    ]

    class Meta:
        ordering = ['category', 'sort_order']

    def __str__(self):
        # Year disambiguates the same institution across editions (e.g. in the partner-logo picker)
        return f'{self.name} ({self.category.edition.year})'


class InstitutionLogo(Orderable):
    institution = ParentalKey(Institution, on_delete=models.CASCADE, related_name='logos')
    image = models.ForeignKey('wagtailimages.Image', on_delete=models.CASCADE, related_name='+')
    href = models.URLField(blank=True)
    alt = models.CharField(max_length=100, blank=True, help_text='Defaults to the institution name.')

    panels = [FieldPanel('image'), FieldPanel('href'), FieldPanel('alt')]

    @property
    def alt_text(self):
        return self.alt or f'{self.institution.name} logo'


# ---------------------------------------------------------------------------
# Programme
# ---------------------------------------------------------------------------

class ConferenceDay(models.Model):
    edition = models.ForeignKey(Edition, on_delete=models.CASCADE, related_name='days')
    number = models.PositiveSmallIntegerField()
    date = models.DateField()
    stream = models.CharField(max_length=20, choices=STREAMS)

    panels = [FieldPanel('edition'), FieldPanel('number'), FieldPanel('date'), FieldPanel('stream')]

    class Meta:
        ordering = ['edition', 'number']
        unique_together = [('edition', 'number')]

    def __str__(self):
        return f'{self.edition.year} day {self.number} ({self.short_label})'

    @property
    def short_label(self):
        return f'{self.date:%a} {self.date.day} {self.date:%b}'

    @property
    def weekday(self):
        return f'{self.date:%A}'

    @property
    def long_label(self):
        return f'{self.date:%A} {self.date.day} {self.date:%B}'


class Room(models.Model):
    edition = models.ForeignKey(Edition, on_delete=models.CASCADE, related_name='rooms')
    name = models.CharField(max_length=100)

    panels = [FieldPanel('edition'), FieldPanel('name')]

    class Meta:
        ordering = ['edition', 'name']

    def __str__(self):
        return f'{self.name} ({self.edition.year})'


class Session(ClusterableModel):
    TYPES = [(t, t) for t in ['Talk', 'Paper', 'Workshop', 'Keynote', 'Plenary', 'Round table', 'Social', 'Break']]

    day = models.ForeignKey(ConferenceDay, on_delete=models.CASCADE, related_name='sessions')
    room = models.ForeignKey(Room, null=True, blank=True, on_delete=models.SET_NULL, related_name='sessions')
    start = models.TimeField()
    end = models.TimeField()
    type = models.CharField(max_length=20, choices=TYPES, default='Talk')
    external_id = models.CharField(max_length=20, blank=True, help_text='Submission number; used in deep links')
    key = models.CharField(max_length=50, blank=True, help_text='Optional deep-link slug for sessions without a number')
    title = models.CharField(max_length=500)
    abstract = models.TextField(blank=True)
    phase = models.CharField(max_length=100, blank=True)
    authors = models.CharField(max_length=500, blank=True, help_text='Full author list, if different from speakers')
    sponsor = models.CharField(max_length=100, blank=True)
    # Lets the schedule board detect that someone else saved a session since it was loaded.
    updated_at = models.DateTimeField(auto_now=True, null=True, editable=False)

    panels = [
        FieldPanel('day'), FieldPanel('room'),
        MultiFieldPanel([FieldPanel('start'), FieldPanel('end')], heading='Time'),
        FieldPanel('type'), FieldPanel('external_id'), FieldPanel('key'), FieldPanel('title'),
        FieldPanel('abstract'), FieldPanel('phase'), FieldPanel('authors'), FieldPanel('sponsor'),
        InlinePanel('people', label='Person'),
    ]

    class Meta:
        ordering = ['day__edition', 'day__number', 'start', 'room__name']

    def __str__(self):
        return f'{self.day.edition.year} d{self.day.number} {self.start:%H:%M} {self.title[:60]}'

    def clean(self):
        super().clean()
        if self.start and self.end and self.end <= self.start:
            raise ValidationError({'end': 'End time must be after the start time.'})

    @property
    def speaker_names(self):
        return ', '.join(p.name for p in self.people.all() if p.role == SessionPerson.SPEAKER)

    def as_dict(self):
        """Shape consumed by the programme page's JavaScript (same as the 2026 SESSIONS records)."""
        people = list(self.people.all())
        by_role = lambda r: [p for p in people if p.role == r]
        names = [p.name for p in by_role(SessionPerson.SPEAKER)]
        if len(names) > 1:
            speaker = ', '.join(names[:-1]) + ' and ' + names[-1]
        else:
            speaker = names[0] if names else ''
        d = {
            'day': self.day.number, 'date': self.day.short_label, 'stream': self.day.stream,
            'room': self.room.name if self.room else '',
            'start': f'{self.start:%H:%M}', 'end': f'{self.end:%H:%M}', 'type': self.type,
            'id': self.external_id, 'title': self.title, 'speaker': speaker, 'phase': self.phase,
        }
        if len(names) > 1:
            d['speakers'] = names
        if self.key:
            d['key'] = self.key
        if self.abstract:
            d['abstract'] = self.abstract
        if self.authors:
            d['authors'] = self.authors
        if self.sponsor:
            d['sponsor'] = self.sponsor
        panel = by_role(SessionPerson.PANEL)
        if panel:
            d['panel'] = [[p.name, p.affiliation] for p in panel]
        for role in (SessionPerson.CHAIR, SessionPerson.INTRO):
            ps = by_role(role)
            if ps:
                d[role] = [ps[0].name, ps[0].affiliation]
        return d


class SessionPerson(Orderable):
    SPEAKER, PANEL, CHAIR, INTRO = 'speaker', 'panel', 'chair', 'intro'
    ROLES = [(SPEAKER, 'Speaker'), (PANEL, 'Panellist'), (CHAIR, 'Chair'), (INTRO, 'Introduction')]

    session = ParentalKey(Session, on_delete=models.CASCADE, related_name='people')
    role = models.CharField(max_length=20, choices=ROLES, default=SPEAKER)
    name = models.CharField(max_length=200)
    affiliation = models.CharField(max_length=300, blank=True)

    panels = [FieldPanel('role'), FieldPanel('name'), FieldPanel('affiliation')]


# ---------------------------------------------------------------------------
# Site-wide settings (footer, contact, social, partner strip)
# ---------------------------------------------------------------------------

@register_setting(icon='cogs')
class SiteSettings(ClusterableModel, BaseSiteSetting):
    brand_title = models.CharField(max_length=100, default='Visualising Climate')
    contact_email = models.EmailField(default='hello@visualisingclimate.com')
    linkedin_url = models.URLField(blank=True)
    instagram_url = models.URLField(blank=True)
    bluesky_url = models.URLField(blank=True)
    facebook_url = models.URLField(blank=True)
    mastodon_url = models.URLField(blank=True)
    past_edition_label = models.CharField(max_length=150, blank=True)
    past_edition_url = models.CharField(max_length=300, blank=True)

    panels = [
        FieldPanel('brand_title'), FieldPanel('contact_email'),
        MultiFieldPanel([
            FieldPanel('linkedin_url'), FieldPanel('instagram_url'), FieldPanel('bluesky_url'),
            FieldPanel('facebook_url'), FieldPanel('mastodon_url'),
        ], heading='Social links'),
        MultiFieldPanel([FieldPanel('past_edition_label'), FieldPanel('past_edition_url')],
                        heading='Link to previous edition (top nav)'),
        InlinePanel('partner_logos', label='Partner logo'),
    ]


class PartnerLogo(Orderable):
    ROWS = [('wide', 'Top row (large)'), ('row', 'Second row'), ('hosts', 'Third row (hosts)')]

    settings = ParentalKey(SiteSettings, on_delete=models.CASCADE, related_name='partner_logos')
    institution = models.ForeignKey(
        Institution, on_delete=models.CASCADE, null=True, blank=True, related_name='partner_logos',
        help_text="Use this institution's first logo, link and alt text. Fill the fields below only to override.")
    image = models.ForeignKey('wagtailimages.Image', on_delete=models.CASCADE, null=True, blank=True,
                              related_name='+')
    href = models.URLField(blank=True)
    alt = models.CharField(max_length=100, blank=True)
    row = models.CharField(max_length=10, choices=ROWS, default='row')

    panels = [FieldPanel('institution'), FieldPanel('image'), FieldPanel('href'), FieldPanel('alt'),
              FieldPanel('row')]

    def clean(self):
        super().clean()
        if not self.image_id and not self.institution_id:
            raise ValidationError('Choose an institution or an image.')
        if not self.image_id and not self.institution.logos.exists():
            raise ValidationError({'institution': 'This institution has no logo yet. Add one, or choose an image.'})

    @cached_property
    def _institution_logo(self):
        return self.institution.logos.first() if self.institution_id else None

    @property
    def display_image(self):
        logo = self._institution_logo
        return self.image or (logo.image if logo else None)

    @property
    def display_href(self):
        logo = self._institution_logo
        return self.href or (logo.href if logo else '')

    @property
    def display_alt(self):
        logo = self._institution_logo
        return self.alt or (logo.alt_text if logo else '')


# ---------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------

class MenuPage(Page):
    """Adds the 'About' dropdown option to the page's Promote tab."""
    in_about_menu = models.BooleanField(
        'Show under "About" in the menu', default=False,
        help_text='Lists this page in the About dropdown instead of the top bar.')

    promote_panels = Page.promote_panels + [FieldPanel('in_about_menu')]

    class Meta:
        abstract = True


class EditionPage(MenuPage):
    """Base for pages that list edition data. Falls back to the nearest ancestor's edition."""
    edition = models.ForeignKey(Edition, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        abstract = True

    @property
    def resolved_edition(self):
        if self.edition_id:
            return self.edition
        for anc in self.get_ancestors().reverse().specific():
            if getattr(anc, 'edition_id', None):
                return anc.edition
        return Edition.objects.first()


class HomePage(EditionPage):
    eyebrow = models.CharField(max_length=200, blank=True, help_text='Leave blank to use the edition place and dates')
    announce = models.CharField(max_length=300, blank=True)
    badge = models.CharField(max_length=200, blank=True)
    lede = models.TextField(blank=True)

    about_heading = models.CharField(max_length=100, default='About the Conference')
    about_body = RichTextField(features=['bold', 'italic', 'link'], blank=True)
    about_callout = RichTextField(
        features=CALLOUT_FEATURES, blank=True,
        help_text='Closing statement, shown in a highlighted box under the About text. '
                  'Use the gold and blue highlight buttons to colour key words.')

    speakers_heading = models.CharField(max_length=100, default='Featured Speakers')

    structure_heading = models.CharField(max_length=100, blank=True, default='Science · Media · Art')
    structure_kicker = models.CharField(max_length=200, blank=True)

    participate_heading = models.CharField(max_length=100, blank=True, default='How to Participate')
    participate_body = RichTextField(features=RICH_FEATURES, blank=True)

    organisers_heading = models.CharField(max_length=100, default='Organizing Committee')
    reviewers_heading = models.CharField(max_length=150, blank=True)

    content_panels = Page.content_panels + [
        FieldPanel('edition'),
        MultiFieldPanel([
            FieldPanel('eyebrow'), FieldPanel('announce'), FieldPanel('badge'), FieldPanel('lede'),
        ], heading='Hero'),
        MultiFieldPanel([FieldPanel('about_heading'), FieldPanel('about_body'), FieldPanel('about_callout')],
                        heading='About'),
        FieldPanel('speakers_heading'),
        MultiFieldPanel([
            FieldPanel('structure_heading'), FieldPanel('structure_kicker'),
            InlinePanel('topics', label='Key topic'),
        ], heading='Key topics (leave empty to hide)'),
        MultiFieldPanel([FieldPanel('participate_heading'), FieldPanel('participate_body')],
                        heading='How to participate (leave empty to hide)'),
        MultiFieldPanel([FieldPanel('organisers_heading'), FieldPanel('reviewers_heading')],
                        heading='Committees'),
    ]

    def get_context(self, request, *args, **kwargs):
        ctx = super().get_context(request, *args, **kwargs)
        ed = self.resolved_edition
        ctx['edition'] = ed
        ctx['keynotes'] = ed.people.filter(role=Person.KEYNOTE).select_related('photo') if ed else []
        # No hierarchy among committee members: shuffle on every render
        organisers = list(ed.people.filter(role=Person.ORGANISER).select_related('photo')) if ed else []
        reviewers = list(ed.reviewers.filter(show_on_homepage=True)) if ed else []
        random.shuffle(organisers)
        random.shuffle(reviewers)
        ctx['organisers'] = organisers
        ctx['reviewers'] = reviewers
        return ctx


class HomeTopic(Orderable):
    page = ParentalKey(HomePage, on_delete=models.CASCADE, related_name='topics')
    text = models.CharField(max_length=100)

    panels = [FieldPanel('text')]


class ProgrammePage(EditionPage):
    intro = models.TextField(blank=True)
    footnote = models.TextField(blank=True)

    content_panels = Page.content_panels + [FieldPanel('edition'), FieldPanel('intro'), FieldPanel('footnote')]

    def get_context(self, request, *args, **kwargs):
        ctx = super().get_context(request, *args, **kwargs)
        ed = self.resolved_edition
        sessions = Session.objects.filter(day__edition=ed).select_related('day', 'room').prefetch_related('people')
        days = list(ed.days.all()) if ed else []
        keynotes = Person.objects.filter(edition=ed, role=Person.KEYNOTE) if ed else []
        ctx.update({
            'edition': ed,
            'days': days,
            'program': {
                'sessions': [s.as_dict() for s in sessions],
                'days': [{'n': d.number, 'label': d.short_label, 'long': d.long_label,
                          'stream': d.stream, 'iso': d.date.isoformat()} for d in days],
                'affil': {p.name: p.affiliation for p in keynotes},
                'timezone': ed.timezone if ed else 'UTC',
                'storage_prefix': f'vc{str(ed.year)[-2:]}' if ed else 'vc',
            },
        })
        return ctx


class InstitutionsPage(EditionPage):
    intro = models.TextField(blank=True)

    content_panels = Page.content_panels + [FieldPanel('edition'), FieldPanel('intro')]

    def get_context(self, request, *args, **kwargs):
        ctx = super().get_context(request, *args, **kwargs)
        ed = self.resolved_edition
        ctx['categories'] = (
            ed.institution_categories.prefetch_related('institutions__logos__image') if ed else [])
        return ctx


class ContentPage(MenuPage):
    """Rich text page: info, venue, submissions, terms, privacy..."""
    body = StreamField(ContentBlocks(), blank=True)

    content_panels = Page.content_panels + [FieldPanel('body')]


class ContactPage(MenuPage):
    intro = RichTextField(features=['bold', 'italic', 'link'], blank=True)

    content_panels = Page.content_panels + [FieldPanel('intro')]


class ComingSoonPage(Page):
    """Teaser for the next edition. Standalone: no navigation to other pages."""
    eyebrow = models.CharField(max_length=200, default='Location and dates to be announced')
    headline = models.CharField(max_length=200, default='Visualising Climate')
    announce = models.CharField(max_length=300, blank=True)
    badge = models.CharField(max_length=200, blank=True)
    lede = models.TextField(blank=True)
    about_heading = models.CharField(max_length=100, default='About the Conference')
    about_body = RichTextField(features=['bold', 'italic', 'link'], blank=True)
    about_callout = RichTextField(
        features=CALLOUT_FEATURES, blank=True,
        help_text='Closing statement, shown in a highlighted box under the About text. '
                  'Use the gold and blue highlight buttons to colour key words.')

    content_panels = Page.content_panels + [
        MultiFieldPanel([
            FieldPanel('eyebrow'), FieldPanel('headline'), FieldPanel('announce'),
            FieldPanel('badge'), FieldPanel('lede'),
        ], heading='Hero'),
        MultiFieldPanel([FieldPanel('about_heading'), FieldPanel('about_body'), FieldPanel('about_callout')],
                        heading='About'),
    ]
    template = 'conference/coming_soon_page.html'
