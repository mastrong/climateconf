from wagtail import blocks
from wagtail.images.blocks import ImageChooserBlock

RICH_FEATURES = ['h3', 'h4', 'bold', 'italic', 'ol', 'ul', 'hr', 'link', 'document-link']


class ImageWithCaptionBlock(blocks.StructBlock):
    image = ImageChooserBlock()
    caption = blocks.CharBlock(required=False)

    class Meta:
        icon = 'image'
        template = 'conference/blocks/image.html'


class CalloutBlock(blocks.RichTextBlock):
    class Meta:
        icon = 'warning'
        features = ['bold', 'italic', 'link']
        template = 'conference/blocks/callout.html'


class ContentBlocks(blocks.StreamBlock):
    section_heading = blocks.CharBlock(
        form_classname='title', icon='title', label='Section heading',
        help_text='Large: starts a main section of the page (e.g. Talks).',
        template='conference/blocks/section_heading.html')
    heading = blocks.CharBlock(
        form_classname='title', icon='title', label='Subheading',
        help_text='Smaller: a part within a section (e.g. Format, Submit).',
        template='conference/blocks/heading.html')
    paragraph = blocks.RichTextBlock(features=RICH_FEATURES, icon='pilcrow')
    image = ImageWithCaptionBlock()
    callout = CalloutBlock()
    raw_html = blocks.RawHTMLBlock(help_text='Developer use only: pasted HTML is not sanitised.', icon='code')
