"""Review exports retaining every original citation and its date basis."""
import csv
import io
import json

from .export_rendering import safe, md_inline, md_block_quoted


def export_timeline(payload, format_name):
    if format_name == 'json':
        return json.dumps(payload, ensure_ascii=False, indent=2)
    entries = payload['entries'] + payload['undated']
    if format_name == 'csv':
        stream = io.StringIO(newline='')
        writer = csv.writer(stream)
        writer.writerow(('date_label', 'precision', 'uncertainty', 'description', 'source', 'locator', 'excerpt', 'conflict_group',
                         'row_type', 'notice', 'coverage_notice', 'capped', 'unit_count', 'total_unit_count',
                         'coverage_status', 'format'))
        # A metadata row preserves disclosure even when no date entries exist.
        writer.writerow([''] * 8 + ['metadata', safe(payload['notice']), safe(payload['coverage_notice']),
                                   str(payload['capped']), payload['unit_count'], payload['total_unit_count'], '', payload['format']])
        for record in payload['coverage_records']:
            writer.writerow([''] * 4 + [safe(record['source_id'] + ' · ' + record['source_name'])] + [''] * 3 +
                            ['coverage', '', safe(record['source_name']), '', '', '', record['status'], payload['format']])
        for entry in entries:
            for citation in entry['citations']:
                writer.writerow([safe(v) for v in (entry['date_label'], entry['precision'], entry['uncertainty'], entry['description'],
                    citation['source_id'] + ' · ' + citation['document_title'], json.dumps(citation['locator']), citation['excerpt'], entry['conflict_group'])] + ['citation'] + [''] * 6 + [payload['format']])
        return stream.getvalue()
    lines = ['# Draft timeline', '', md_inline(payload['notice']), '', md_inline(payload['coverage_notice']),
             '', ' '.join(filter(None, ['Capped:', md_inline(str(payload['capped']))])), '']
    for record in payload['coverage_records']:
        lines += [' '.join(filter(None, ['Source coverage:', md_inline(record['source_name']),
                                         '(' + md_inline(record['source_id']) + ')',
                                         '—', md_inline(record['status'])])), '']
    for entry in entries:
        date_label = md_inline(entry['date_label'])
        lines += ['## Date: ' + date_label if date_label else '## No date label',
                  '', md_block_quoted(entry['description']), '',
                  ' '.join(filter(None, ['Date uncertainty:', md_inline(entry['uncertainty'])])),
                  'Conflict group: ' + (md_inline(entry['conflict_group']) or 'None')]
        for c in entry['citations']:
            lines += ['', ' '.join(filter(None, ['Source:', md_inline(c['source_id']),
                                                '·', md_inline(c['document_title'])])),
                      ' '.join(filter(None, ['Locator:', md_inline(json.dumps(c['locator']))])),
                      '', md_block_quoted(c['excerpt'])]
    return '\n'.join(lines) + '\n'
