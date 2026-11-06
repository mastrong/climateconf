from django import forms
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.forms import formset_factory

from .models import REVIEWERS_GROUP, Review, Submission, Submitter

# One message for wrong PIN, locked account and unknown email, so the form can't be used to find out
# which emails have submitted.
LOGIN_ERROR = 'Incorrect email or PIN, or too many attempts. Please wait a few minutes and try again.'

PIN_WIDGET = dict(attrs={'inputmode': 'numeric', 'pattern': '[0-9]{6}', 'maxlength': 6, 'autocomplete': 'off'})


class SubmissionForm(forms.ModelForm):
    class Meta:
        model = Submission
        fields = ['track', 'presentation_type', 'title', 'abstract', 'keywords']
        widgets = {'abstract': forms.Textarea(attrs={'rows': 12})}

    def __init__(self, *args, edition, call, **kwargs):
        super().__init__(*args, **kwargs)
        self.call = call
        tracks = edition.tracks.all()
        if tracks:
            self.fields['track'].queryset = tracks
            self.fields['track'].required = True
            self.fields['track'].empty_label = 'Choose a track'
        else:
            del self.fields['track']
        self.fields['abstract'].help_text = f'Maximum {call.abstract_max_words} words.'

    def clean_abstract(self):
        text = self.cleaned_data['abstract'].strip()
        words = len(text.split())
        if words > self.call.abstract_max_words:
            raise ValidationError(f'Your abstract is {words} words; the limit is {self.call.abstract_max_words}.')
        return text


class NewSubmissionForm(SubmissionForm):
    """Submission plus identity. A first-time email chooses a PIN; a returning email must give its existing PIN.
    The PIN is always typed twice, so the two cases look identical to the user and to an attacker."""
    email = forms.EmailField(label='Your email address')
    pin = forms.CharField(label='6-digit PIN', widget=forms.PasswordInput(**PIN_WIDGET),
                          help_text='Choose a PIN you will remember: with your email it lets you edit your '
                                    'submission later. If you have submitted before, enter the PIN you used then.')
    pin_confirm = forms.CharField(label='Repeat PIN', widget=forms.PasswordInput(**PIN_WIDGET))

    field_order = ['email', 'pin', 'pin_confirm']

    def __init__(self, *args, edition, **kwargs):
        super().__init__(*args, edition=edition, **kwargs)
        self.edition = edition
        self.submitter = None      # set to the verified existing Submitter, if any
        self.pin_failed = False    # True when an existing account rejected the PIN (for IP throttling)

    def clean(self):
        data = super().clean()
        email, pin, confirm = data.get('email'), data.get('pin'), data.get('pin_confirm')
        if not (email and pin and confirm):
            return data
        try:
            Submitter.validate_pin(pin)
        except ValidationError as exc:
            self.add_error('pin', exc)
            return data
        if pin != confirm:
            self.add_error('pin_confirm', 'The two PINs do not match.')
            return data
        existing = Submitter.objects.filter(edition=self.edition, email=email.strip().lower()).first()
        if existing:
            if existing.check_pin(pin):
                self.submitter = existing
            else:
                self.pin_failed = True
                raise ValidationError(LOGIN_ERROR)
        return data


class AccessForm(forms.Form):
    email = forms.EmailField(label='Email address')
    pin = forms.CharField(label='6-digit PIN', widget=forms.PasswordInput(**PIN_WIDGET))


class AuthorForm(forms.Form):
    name = forms.CharField(max_length=200)
    email = forms.EmailField(required=False)
    affiliation = forms.CharField(max_length=300, required=False)
    is_presenting = forms.BooleanField(required=False, label='Presenting')
    is_corresponding = forms.BooleanField(required=False, label='Corresponding')


AuthorFormSet = formset_factory(AuthorForm, extra=4, min_num=1, validate_min=True, max_num=15, can_delete=True)


def authors_from_formset(formset):
    """Cleaned author dicts in order, skipping blank and deleted rows."""
    return [f.cleaned_data for f in formset.forms if f.cleaned_data and not f.cleaned_data.get('DELETE')]


# ---------------------------------------------------------------------------
# Reviewing (admin side)
# ---------------------------------------------------------------------------

class ReviewForm(forms.Form):
    """One score field per criterion of the edition, then recommendation and comments."""
    recommendation = forms.ChoiceField(choices=Review.RECOMMENDATIONS, widget=forms.RadioSelect)
    comment_to_authors = forms.CharField(
        widget=forms.Textarea(attrs={'rows': 5}), required=False,
        help_text='Shared with the authors if the organisers choose to include reviewer comments.')
    confidential_comment = forms.CharField(
        widget=forms.Textarea(attrs={'rows': 4}), required=False, help_text='Seen by the organisers only.')

    def __init__(self, *args, criteria, **kwargs):
        super().__init__(*args, **kwargs)
        self.criteria = list(criteria)
        score_fields = {}
        for c in self.criteria:
            score_fields[f'score_{c.pk}'] = forms.TypedChoiceField(
                label=c.name, help_text=c.description, coerce=int, widget=forms.RadioSelect,
                choices=[(i, str(i)) for i in range(1, c.max_score + 1)])
        self.fields = {**score_fields, **self.fields}

    def scores(self):
        return {c: self.cleaned_data[f'score_{c.pk}'] for c in self.criteria}


class AssignForm(forms.Form):
    reviewers = forms.ModelMultipleChoiceField(queryset=None, widget=forms.CheckboxSelectMultiple)
    per_submission = forms.IntegerField(
        required=False, min_value=1, max_value=20, label='Reviewers per abstract',
        help_text='Leave blank to give every selected reviewer every selected abstract. With a number, reviewers '
                  'are chosen automatically, least-loaded first, topping each abstract up to that many.')
    notify = forms.BooleanField(required=False, label='Email reviewers about their new assignments')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['reviewers'].queryset = (
            get_user_model().objects.filter(groups__name=REVIEWERS_GROUP, is_active=True)
            .select_related('reviewer_profile').order_by('last_name', 'first_name', 'username'))
        self.fields['reviewers'].label_from_instance = lambda u: (
            f'{u.get_full_name() or u.get_username()}'
            + (f' ({u.reviewer_profile.affiliation})' if hasattr(u, 'reviewer_profile') and u.reviewer_profile.affiliation else ''))
