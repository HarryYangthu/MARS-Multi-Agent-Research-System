"""Render the guide as self-contained HTML; optionally create a ReportLab fallback PDF."""

from __future__ import annotations

import argparse
import base64
import html
import mimetypes
import re
from pathlib import Path
from urllib.parse import unquote
from xml.etree import ElementTree

import mistune

HERE = Path(__file__).resolve().parent


def embedded_html(markdown: Path) -> str:
    body = mistune.create_markdown(plugins=['table'])(markdown.read_text(encoding='utf-8'))

    def embed(match):
        source = unquote(html.unescape(match[1]))
        if '://' in source or source.startswith('data:'):
            raise ValueError('Guide images must be local files')
        path = (markdown.parent / source).resolve()
        if not path.is_relative_to(markdown.parent.resolve()):
            raise ValueError('Guide image is outside docs')
        encoded = base64.b64encode(path.read_bytes()).decode()
        return (
            'src="data:'
            + (mimetypes.guess_type(path.name)[0] or 'application/octet-stream')
            + ';base64,'
            + encoded
            + '"'
        )

    body = re.sub(r'src="([^"]+)"', embed, body)
    css = '''
    @page { size:A4; margin:16mm; }
    body { max-width:960px; margin:44px auto; color:#26344a; font:15px/1.8 "Arial Unicode MS","PingFang SC","Microsoft YaHei",sans-serif; }
    h1 { font-size:32px; margin-bottom:28px; } h2 { margin-top:38px; border-top:2px solid #dde5f2; padding-top:16px; }
    h3 { margin-top:24px; } a { color:#2859b8; text-decoration:none; }
    pre { background:#f2f5fa; padding:14px; border-radius:8px; white-space:pre-wrap; overflow-wrap:anywhere; font-size:12px; line-height:1.6; }
    code, pre { font-family:Menlo,"SFMono-Regular",Consolas,"PingFang SC",monospace; }
    img { max-width:100%; border:1px solid #e3e8ef; border-radius:6px; }
    img { width:100%; height:auto; } table { width:100%; border-collapse:collapse; font-size:13px; }
    th,td { text-align:left; border-bottom:1px solid #dce3ee; padding:8px; vertical-align:top; } th { background:#eef3fb; }
    h2,h3 { break-after:avoid; } tr,img { break-inside:avoid; }
    @media print { body { margin:0; font-size:10pt; } h1 { font-size:22pt; } h2 { font-size:15pt; } h3 { font-size:12pt; } pre { font-size:8pt; } table { font-size:9pt; } }
    '''
    return (
        '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>MARS 使用指导书</title><style>'
        + css
        + '</style><body>'
        + body
        + '</body></html>'
    )


def fallback_pdf(markdown: Path, target: Path, font: Path) -> None:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import (
        Flowable,
        KeepTogether,
        Paragraph,
        Preformatted,
        SimpleDocTemplate,
        Spacer,
        Table,
        TableStyle,
    )

    pdfmetrics.registerFont(TTFont('Guide', str(font)))
    pdfmetrics.registerFontFamily('Guide', normal='Guide', bold='Guide', italic='Guide', boldItalic='Guide')
    styles = {
        'body': ParagraphStyle('body', fontName='Guide', fontSize=9, leading=15, spaceAfter=8, wordWrap='CJK'),
        'code': ParagraphStyle('code', fontName='Guide', fontSize=7, leading=10, spaceAfter=10),
    }
    for level, size in [(1, 23), (2, 16), (3, 11)]:
        styles[f'h{level}'] = ParagraphStyle(
            f'h{level}',
            fontName='Guide',
            fontSize=size,
            leading=size * 1.4,
            spaceBefore=16,
            spaceAfter=10,
            keepWithNext=True,
            textColor=colors.HexColor('#2859b8'),
            wordWrap='CJK',
        )

    class Diagram(Flowable):
        def __init__(self, path):
            super().__init__()
            self.tree = ElementTree.fromstring(path.read_text())
            self.width, self.height = 510, 92

        def draw(self):
            canvas = self.canv
            canvas.saveState()
            canvas.scale(self.width / 1200, self.height / 204)
            for element in self.tree.iter():
                kind = element.tag.rsplit('}', 1)[-1]
                if kind == 'rect':
                    canvas.setFillColor(colors.HexColor(element.get('fill', '#ffffff').replace('white', '#ffffff')))
                    canvas.setStrokeColor(colors.HexColor(element.get('stroke', '#ffffff')))
                    y = 204 - float(element.get('y', 0)) - float(element.get('height'))
                    canvas.roundRect(
                        float(element.get('x', 0)),
                        y,
                        float(element.get('width')),
                        float(element.get('height')),
                        float(element.get('rx', 0)),
                        fill=1,
                        stroke=1,
                    )
                elif kind == 'text':
                    canvas.setFont('Guide', float(element.get('font-size', 17)))
                    canvas.setFillColor(colors.HexColor(element.get('fill', '#26344a')))
                    canvas.drawCentredString(float(element.get('x')), 204 - float(element.get('y')), element.text or '')
                elif kind == 'path' and element.get('d', '').startswith('M '):
                    x, y, length = map(float, re.findall(r'[\d.]+', element.get('d')))
                    canvas.setStrokeColor(colors.HexColor('#8896ad'))
                    canvas.line(x, 204 - y, x + length, 204 - y)
                    canvas.line(x + length - 6, 204 - y + 4, x + length, 204 - y)
                    canvas.line(x + length - 6, 204 - y - 4, x + length, 204 - y)
            canvas.restoreState()

    def inline(tokens):
        return ''.join(
            html.escape(token.get('raw', ''))
            if token['type'] in ('text', 'codespan')
            else '<br/>'
            if token['type'] in ('softbreak', 'linebreak')
            else inline(token.get('children', []))
            for token in tokens
        )

    story = []
    tokens = mistune.create_markdown(renderer='ast', plugins=['table'])(markdown.read_text(encoding='utf-8'))

    def paragraph(token):
        story.append(Paragraph(inline(token.get('children', [])), styles['body']))

    def blocks(items):
        for token in items:
            kind = token['type']
            if kind == 'heading':
                story.append(
                    Paragraph(inline(token['children']), styles.get('h' + str(token['attrs']['level']), styles['h3']))
                )
            elif kind in ('paragraph', 'block_text'):
                image = next((x for x in token.get('children', []) if x['type'] == 'image'), None)
                if image:
                    story.append(Diagram(markdown.parent / unquote(image['attrs']['url'])))
                    story.append(Spacer(1, 8))
                else:
                    paragraph(token)
            elif kind == 'block_code':
                story.append(KeepTogether([Preformatted(token['raw'].rstrip(), styles['code'], maxLineLength=90)]))
            elif kind in ('list', 'list_item', 'block_quote'):
                blocks(token['children'])
            elif kind == 'table':
                rows = []
                for group in token['children']:
                    data = (
                        [group['children']]
                        if group['type'] == 'table_head'
                        else [x['children'] for x in group['children']]
                    )
                    rows.extend([[Paragraph(inline(cell['children']), styles['body']) for cell in row] for row in data])
                table = Table(rows, colWidths=[510 / len(rows[0])] * len(rows[0]), repeatRows=1, hAlign='LEFT')
                table.setStyle(
                    TableStyle(
                        [
                            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#eef3fb')),
                            ('LINEBELOW', (0, 0), (-1, -1), 0.4, colors.HexColor('#dce3ee')),
                            ('VALIGN', (0, 0), (-1, -1), 'TOP'),
                            ('TOPPADDING', (0, 0), (-1, -1), 6),
                        ]
                    )
                )
                story.extend([table, Spacer(1, 10)])

    def footer(canvas, document):
        canvas.setFont('Guide', 8)
        canvas.setFillColor(colors.HexColor('#65738c'))
        canvas.drawString(42, 24, 'MARS 1.0 使用指导书')
        canvas.drawRightString(A4[0] - 42, 24, str(document.page))

    blocks(tokens)
    document = SimpleDocTemplate(
        str(target),
        pagesize=A4,
        leftMargin=42,
        rightMargin=42,
        topMargin=38,
        bottomMargin=42,
        title='MARS 使用指导书',
        author='MARS contributors',
    )
    document.build(story, onFirstPage=footer, onLaterPages=footer)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--fallback-pdf', action='store_true')
    parser.add_argument('--font', type=Path)
    args = parser.parse_args()
    markdown = HERE.parent / '使用指导书.md'
    markdown.with_suffix('.html').write_text(embedded_html(markdown), encoding='utf-8')
    if args.fallback_pdf:
        if not args.font:
            parser.error('--font is required for fallback PDF')
        fallback_pdf(markdown, markdown.with_suffix('.pdf'), args.font)


if __name__ == '__main__':
    main()
