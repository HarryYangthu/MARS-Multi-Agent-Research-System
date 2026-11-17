"""Native Office blocks; use installed application dependencies and project templates."""

from pathlib import Path
import json
import zipfile
from xml.etree import ElementTree as ET

from mars.report import number_text, source_text

W = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
P = 'http://schemas.openxmlformats.org/presentationml/2006/main'
A = 'http://schemas.openxmlformats.org/drawingml/2006/main'
R = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
REL = 'http://schemas.openxmlformats.org/package/2006/relationships'
CT = 'http://schemas.openxmlformats.org/package/2006/content-types'


def _xml(element):
    return ET.tostring(element, encoding='utf-8', xml_declaration=True)


def write(path: Path, prepared: dict, template: Path | None = None):
    if path.suffix == '.docx':
        from docx import Document
        from docx.shared import Inches
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn

        document = Document(str(template)) if template else Document()
        document.add_heading(prepared['title'], 0)
        notes = ET.Element(f'{{{W}}}footnotes')
        for id, block in enumerate(prepared['blocks'], 1):
            kind = block['type']
            if kind == 'text':
                document.add_paragraph(block['text'])
            elif kind == 'number':
                document.add_paragraph(number_text(block['value']))
            elif kind == 'figure':
                document.add_picture(block['image'], width=Inches(6))
                document.add_paragraph(block['spec']['title'])
            else:
                table = document.add_table(rows=1, cols=len(block['columns']))
                table.style = 'Table Grid'
                for cell, text in zip(table.rows[0].cells, block['columns']):
                    cell.text = text
                for row in block['rows']:
                    for cell, value in zip(table.add_row().cells, row):
                        cell.text = '' if value is None else str(value)
            if block.get('sources'):
                paragraph = document.add_paragraph()
                ref = OxmlElement('w:footnoteReference')
                ref.set(qn('w:id'), str(id))
                paragraph.add_run()._r.append(ref)
                note = ET.SubElement(notes, f'{{{W}}}footnote', {f'{{{W}}}id': str(id)})
                p = ET.SubElement(note, f'{{{W}}}p')
                run = ET.SubElement(p, f'{{{W}}}r')
                ET.SubElement(run, f'{{{W}}}footnoteRef')
                ET.SubElement(ET.SubElement(p, f'{{{W}}}r'), f'{{{W}}}t').text = source_text(block)
        document.save(path)
        with zipfile.ZipFile(path) as archive:
            parts = {n: archive.read(n) for n in archive.namelist()}
        existing = ET.fromstring(parts.get('word/footnotes.xml', _xml(ET.Element(f'{{{W}}}footnotes'))))
        old_ids = [int(n.get(f'{{{W}}}id', '0')) for n in existing]
        offset = max([0, *old_ids])
        doc = ET.fromstring(parts['word/document.xml'])
        # Only newly appended references lack a corresponding template footnote id offset.
        refs = doc.findall(f'.//{{{W}}}footnoteReference')
        new_notes = list(notes)
        for ref, note in zip(refs[-len(new_notes) :] if new_notes else [], new_notes):
            new_id = str(int(note.get(f'{{{W}}}id')) + offset)
            ref.set(f'{{{W}}}id', new_id)
            note.set(f'{{{W}}}id', new_id)
            existing.append(note)
        parts['word/document.xml'], parts['word/footnotes.xml'] = _xml(doc), _xml(existing)
        rels = ET.fromstring(parts['word/_rels/document.xml.rels'])
        if not any(r.get('Type') == R + '/footnotes' for r in rels):
            ET.SubElement(
                rels, f'{{{REL}}}Relationship', Id='marsFootnotes', Type=R + '/footnotes', Target='footnotes.xml'
            )
        types = ET.fromstring(parts['[Content_Types].xml'])
        if not any(e.get('PartName') == '/word/footnotes.xml' for e in types):
            ET.SubElement(
                types,
                f'{{{CT}}}Override',
                PartName='/word/footnotes.xml',
                ContentType='application/vnd.openxmlformats-officedocument.wordprocessingml.footnotes+xml',
            )
        parts['word/_rels/document.xml.rels'], parts['[Content_Types].xml'] = _xml(rels), _xml(types)
        _zip(path, parts)
    elif path.suffix == '.xlsx':
        from openpyxl import Workbook

        book = Workbook()
        sheet = book.active
        sheet.title = 'Report'
        sheet.append([prepared['title']])
        for block in prepared['blocks']:
            if block['type'] == 'table':
                sheet.append(block['columns'])
                for row in block['rows']:
                    sheet.append([json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v for v in row])
            elif block['type'] == 'figure':
                from openpyxl.drawing.image import Image

                image = Image(block['image'])
                image.width, image.height = 720, 400
                sheet.add_image(image, f'A{sheet.max_row + 1}')
                for _ in range(22):
                    sheet.append([''])
            else:
                sheet.append([block.get('text', number_text(block.get('value')))])
            sheet.append([source_text(block)])
        for row in sheet:
            for cell in row:
                if isinstance(cell.value, str):
                    cell.data_type = 's'
        book.save(path)
    else:
        _ppt(path, prepared, template)


def _zip(path, parts):
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as archive:
        for name, value in parts.items():
            archive.writestr(name, value)


def _ppt(path, prepared, template):
    """Append native slides to a template, keeping its masters, layouts and original slides."""
    from xml.sax.saxutils import escape

    def text(value):
        return escape(str(value))

    def relationships(items):
        root = ET.Element(f'{{{REL}}}Relationships')
        for id, kind, target in items:
            ET.SubElement(root, f'{{{REL}}}Relationship', Id=id, Type=R + '/' + kind, Target=target)
        return _xml(root)

    if template:
        with zipfile.ZipFile(template) as archive:
            parts = {n: archive.read(n) for n in archive.namelist()}
    else:
        # A standard blank master/layout, reused for every generated slide.
        ns = f'xmlns:p="{P}" xmlns:a="{A}" xmlns:r="{R}"'
        tree = '<p:spTree><p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr/></p:spTree>'
        parts = {
            'ppt/presentation.xml': f'<p:presentation {ns}><p:sldMasterIdLst><p:sldMasterId id="2147483648" r:id="master"/></p:sldMasterIdLst><p:sldIdLst/><p:sldSz cx="12192000" cy="6858000"/><p:notesSz cx="6858000" cy="9144000"/></p:presentation>'.encode(),
            'ppt/_rels/presentation.xml.rels': relationships(
                [('master', 'slideMaster', 'slideMasters/slideMaster1.xml')]
            ),
            '_rels/.rels': relationships([('office', 'officeDocument', 'ppt/presentation.xml')]),
            'ppt/slideMasters/slideMaster1.xml': f'<p:sldMaster {ns}><p:cSld>{tree}</p:cSld><p:clrMap accent1="accent1" accent2="accent2" accent3="accent3" accent4="accent4" accent5="accent5" accent6="accent6" bg1="lt1" bg2="lt2" folHlink="folHlink" hlink="hlink" tx1="dk1" tx2="dk2"/><p:sldLayoutIdLst><p:sldLayoutId id="2147483649" r:id="layout"/></p:sldLayoutIdLst><p:txStyles/></p:sldMaster>'.encode(),
            'ppt/slideMasters/_rels/slideMaster1.xml.rels': relationships(
                [('layout', 'slideLayout', '../slideLayouts/slideLayout1.xml')]
            ),
            'ppt/slideLayouts/slideLayout1.xml': f'<p:sldLayout {ns} type="blank"><p:cSld>{tree}</p:cSld><p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sldLayout>'.encode(),
            'ppt/slideLayouts/_rels/slideLayout1.xml.rels': relationships(
                [('master', 'slideMaster', '../slideMasters/slideMaster1.xml')]
            ),
        }
        types = ET.Element(f'{{{CT}}}Types')
        for ext, mime in [
            ('rels', 'application/vnd.openxmlformats-package.relationships+xml'),
            ('xml', 'application/xml'),
            ('png', 'image/png'),
        ]:
            ET.SubElement(types, f'{{{CT}}}Default', Extension=ext, ContentType=mime)
        for name, kind in [
            ('presentation', 'presentation.main'),
            ('slideMasters/slideMaster1', 'slideMaster'),
            ('slideLayouts/slideLayout1', 'slideLayout'),
        ]:
            ET.SubElement(
                types,
                f'{{{CT}}}Override',
                PartName=f'/ppt/{name}.xml',
                ContentType=f'application/vnd.openxmlformats-officedocument.presentationml.{kind}+xml',
            )
        parts['[Content_Types].xml'] = _xml(types)
    presentation = ET.fromstring(parts['ppt/presentation.xml'])
    rels = ET.fromstring(parts['ppt/_rels/presentation.xml.rels'])
    types = ET.fromstring(parts['[Content_Types].xml'])
    slide_list = presentation.find(f'{{{P}}}sldIdLst')
    if slide_list is None:
        slide_list = ET.SubElement(presentation, f'{{{P}}}sldIdLst')
    size = presentation.find(f'{{{P}}}sldSz')
    width, height = int(size.get('cx')), int(size.get('cy'))
    layout = next(n for n in parts if n.startswith('ppt/slideLayouts/') and n.endswith('.xml'))
    max_id = max([255, *[int(s.get('id')) for s in slide_list]])
    pages = []
    for block in prepared['blocks']:
        if block['type'] == 'table':
            for start in range(0, max(1, len(block['rows'])), 6):
                ids = set(block['row_sources'][start : start + 6])
                pages.append(
                    {
                        **block,
                        'rows': block['rows'][start : start + 6],
                        'sources': [s for s in block['sources'] if s['experiment'] in ids],
                        'estimates': [e for e in block.get('estimates', []) if e['experiment'] in ids],
                    }
                )
        elif block['type'] in {'text', 'number'}:
            value = block.get('text', number_text(block.get('value')))
            for start in range(0, max(1, len(value)), 800):
                pages.append({**block, 'display_text': value[start : start + 800]})
        else:
            pages.append(block)
    for i, block in enumerate(pages, 1):
        name = f'mars-{i}'
        while f'ppt/slides/{name}.xml' in parts:
            name += 'x'
        ns = f'xmlns:p="{P}" xmlns:a="{A}" xmlns:r="{R}"'

        def shape(id, value, y, size, h):
            paras = ''.join(
                f'<a:p><a:r><a:rPr sz="{size}"/><a:t>{text(line)}</a:t></a:r></a:p>' for line in str(value).splitlines()
            )
            return f'<p:sp><p:nvSpPr><p:cNvPr id="{id}" name="Block"/><p:cNvSpPr txBox="1"/><p:nvPr/></p:nvSpPr><p:spPr><a:xfrm><a:off x="300000" y="{y}"/><a:ext cx="{width - 600000}" cy="{h}"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr><p:txBody><a:bodyPr/><a:lstStyle/>{paras}</p:txBody></p:sp>'

        body = shape(2, prepared['title'], 200000, 2400, 700000)
        entries = [('layout', 'slideLayout', '../slideLayouts/' + Path(layout).name)]
        if block['type'] == 'figure':
            image_name = name + '.png'
            parts['ppt/media/' + image_name] = Path(block['image']).read_bytes()
            entries.append(('image', 'image', '../media/' + image_name))
            body += f'<p:pic><p:nvPicPr><p:cNvPr id="3" name="Figure"/><p:cNvPicPr/><p:nvPr/></p:nvPicPr><p:blipFill><a:blip r:embed="image"/><a:stretch><a:fillRect/></a:stretch></p:blipFill><p:spPr><a:xfrm><a:off x="600000" y="1000000"/><a:ext cx="{width - 1200000}" cy="{height - 2200000}"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr></p:pic>'
        elif block['type'] == 'table':
            rows = [block['columns'], *block['rows']]
            col_width = (width - 600000) // len(block['columns'])
            grid = ''.join(f'<a:gridCol w="{col_width}"/>' for _ in block['columns'])
            cells = ''.join(
                '<a:tr h="520000">'
                + ''.join(
                    '<a:tc><a:txBody><a:bodyPr/><a:lstStyle/><a:p><a:r><a:rPr sz="1100"/><a:t>'
                    + text('' if v is None else v)
                    + '</a:t></a:r></a:p></a:txBody><a:tcPr/></a:tc>'
                    for v in row
                )
                + '</a:tr>'
                for row in rows
            )
            body += f'<p:graphicFrame><p:nvGraphicFramePr><p:cNvPr id="3" name="Report table"/><p:cNvGraphicFramePr/><p:nvPr/></p:nvGraphicFramePr><p:xfrm><a:off x="300000" y="1100000"/><a:ext cx="{width - 600000}" cy="{520000 * len(rows)}"/></p:xfrm><a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/table"><a:tbl><a:tblPr firstRow="1"/><a:tblGrid>{grid}</a:tblGrid>{cells}</a:tbl></a:graphicData></a:graphic></p:graphicFrame>'
        else:
            body += shape(3, block['display_text'], 1100000, 1600, height - 2300000)
        body += shape(4, source_text(block), height - 1000000, 900, 800000)
        tree = '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr/>'
        parts[f'ppt/slides/{name}.xml'] = (
            f'<p:sld {ns}><p:cSld><p:spTree>{tree}{body}</p:spTree></p:cSld><p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sld>'.encode()
        )
        parts[f'ppt/slides/_rels/{name}.xml.rels'] = relationships(entries)
        rid = 'mars' + name
        ET.SubElement(rels, f'{{{REL}}}Relationship', Id=rid, Type=R + '/slide', Target=f'slides/{name}.xml')
        ET.SubElement(slide_list, f'{{{P}}}sldId', id=str(max_id + i), **{f'{{{R}}}id': rid})
        ET.SubElement(
            types,
            f'{{{CT}}}Override',
            PartName=f'/ppt/slides/{name}.xml',
            ContentType='application/vnd.openxmlformats-officedocument.presentationml.slide+xml',
        )
    if not any(e.get('Extension') == 'png' for e in types):
        ET.SubElement(types, f'{{{CT}}}Default', Extension='png', ContentType='image/png')
    parts['ppt/presentation.xml'], parts['ppt/_rels/presentation.xml.rels'], parts['[Content_Types].xml'] = (
        _xml(presentation),
        _xml(rels),
        _xml(types),
    )
    _zip(path, parts)
