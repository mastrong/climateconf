from django.db import migrations

GROUP = 'Reviewers'


def create_group(apps, schema_editor):
    """A group that can log into the Wagtail admin and nothing else: reviewers only ever see
    the 'My reviews' screens, which check ownership themselves."""
    ContentType = apps.get_model('contenttypes.ContentType')
    Permission = apps.get_model('auth.Permission')
    Group = apps.get_model('auth.Group')
    content_type, _ = ContentType.objects.get_or_create(app_label='wagtailadmin', model='admin')
    permission, _ = Permission.objects.get_or_create(
        content_type=content_type, codename='access_admin', defaults={'name': 'Can access Wagtail admin'})
    group, _ = Group.objects.get_or_create(name=GROUP)
    group.permissions.add(permission)


def remove_group(apps, schema_editor):
    apps.get_model('auth.Group').objects.filter(name=GROUP).delete()


class Migration(migrations.Migration):
    dependencies = [
        ('submissions', '0002_reviewerprofile'),
        ('wagtailadmin', '0001_create_admin_access_permissions'),
    ]
    operations = [migrations.RunPython(create_group, remove_group)]
