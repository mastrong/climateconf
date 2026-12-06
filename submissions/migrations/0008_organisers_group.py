from django.apps import apps as global_apps
from django.contrib.auth.management import create_permissions
from django.db import migrations

GROUP = 'Organisers'

# (app_label, model, actions). Organisers run the call for abstracts and the review process; they get no page,
# image or document rights (that's what Editors / Moderators are for) and no user or group management.
PERMISSIONS = [
    ('submissions', 'submission', ['view', 'change']),
    ('submissions', 'submissioncall', ['add', 'change', 'delete', 'view']),
    ('submissions', 'track', ['add', 'change', 'delete', 'view']),
    ('submissions', 'reviewcriterion', ['add', 'change', 'delete', 'view']),
    ('submissions', 'emailtemplate', ['add', 'change', 'delete', 'view']),
    ('submissions', 'reviewassignment', ['add', 'view']),     # "Assign reviewers" screen
    # Django admin (/django-admin/), which also needs the per-user "staff status" flag:
    ('submissions', 'emaillog', ['view']),
    ('submissions', 'submitter', ['view']),                   # includes the "Reset PIN" action
    ('conference', 'reviewcommitteemember', ['add', 'change', 'delete', 'view']),
]


def create_group(apps, schema_editor):
    # On a fresh database, model permissions are only created after all migrations run; make them now.
    for label in ('submissions', 'conference'):
        create_permissions(global_apps.get_app_config(label), apps=apps, verbosity=0)
    ContentType = apps.get_model('contenttypes.ContentType')
    Permission = apps.get_model('auth.Permission')
    Group = apps.get_model('auth.Group')

    group, _ = Group.objects.get_or_create(name=GROUP)
    admin_ct, _ = ContentType.objects.get_or_create(app_label='wagtailadmin', model='admin')
    access, _ = Permission.objects.get_or_create(
        content_type=admin_ct, codename='access_admin', defaults={'name': 'Can access Wagtail admin'})
    perms = [access]
    for app_label, model, actions in PERMISSIONS:
        ct = ContentType.objects.get(app_label=app_label, model=model)
        perms += [Permission.objects.get(content_type=ct, codename=f'{action}_{model}') for action in actions]
    group.permissions.add(*perms)


def remove_group(apps, schema_editor):
    apps.get_model('auth.Group').objects.filter(name=GROUP).delete()


class Migration(migrations.Migration):
    dependencies = [
        ('submissions', '0007_reviewer_is_committee_member'),
        ('conference', '0006_committee_member_login'),
        ('wagtailadmin', '0001_create_admin_access_permissions'),
        ('contenttypes', '0002_remove_content_type_name'),
        ('auth', '0012_alter_user_first_name_max_length'),
    ]
    operations = [migrations.RunPython(create_group, remove_group)]
