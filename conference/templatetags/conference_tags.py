from django import template
from wagtail.models import Site

from conference.models import Edition

register = template.Library()


def _root(context):
    request = context.get('request')
    site = Site.find_for_request(request) if request else Site.objects.filter(is_default_site=True).first()
    return site.root_page if site else None


def _children(context):
    root = _root(context)
    return list(root.get_children().live().specific()) if root else []


@register.simple_tag(takes_context=True)
def menu_pages(context):
    """Top-bar pages: in the menu and not filed under About."""
    return [p for p in _children(context) if p.show_in_menus and not getattr(p, 'in_about_menu', False)]


@register.simple_tag(takes_context=True)
def about_pages(context):
    """Pages listed in the About dropdown."""
    return [p for p in _children(context) if getattr(p, 'in_about_menu', False)]


@register.filter
def split_csv(value):
    """'a,b,c' -> ['a', 'b', 'c'] (for exact membership tests in templates)."""
    return [s.strip() for s in value.split(',')]


@register.simple_tag
def current_edition():
    return Edition.objects.first()
