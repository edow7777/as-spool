"""Read-only validation and keyword lookup for the local knowledge catalog."""
import argparse
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
try:
    from recall import local_file, RecallError, load_catalog, matching_items, require_catalog, text_list
finally:
    sys.path.pop(0)

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
try:
    from ehlib.adapters import _safe_fields
finally:
    sys.path.pop(0)

REQUIRED = {
    'id', 'project_key', 'title', 'keywords', 'claim', 'evidence_level', 'status',
    'observed_at', 'scope', 'resolution', 'failed_attempts', 'unknowns', 'evidence',
    'related_ids', 'supersedes', 'reviewed_at', 'markdown_path',
}


def check(root, project=None, queries=()):
    try:
        inventory, catalog = load_catalog(root)
        if project is not None:
            require_catalog(any(entry['project_key'] == project for entry in inventory['projects']),
                            'project_key')
        all_items = catalog['items']
        items = [item for item in all_items if project is None or item['project_key'] == project]
        # The maintenance checker also needs complete fields for its Markdown and reference checks.
        for item in items:
            missing = REQUIRED - item.keys()
            if missing:
                raise RecallError('invalid_catalog', f'Missing catalog fields: {sorted(missing)}')
            for field in ('claim', 'resolution', 'reviewed_at'):
                require_catalog(isinstance(item[field], str), field)
            for field in ('related_ids', 'supersedes'):
                require_catalog(text_list(item[field]), field)
            require_catalog(isinstance(item['evidence'], list), 'evidence')
            for evidence in item['evidence']:
                require_catalog(isinstance(evidence, dict) and
                                isinstance(evidence.get('path_or_url'), str), 'evidence.path_or_url')
    except RecallError as exc:
        return {'ok': False, 'project_key': None, 'items_checked': 0, 'queries': [],
                'errors': [str(exc)], 'error': {'code': exc.code, 'message': str(exc)}}

    errors = []
    ids = {item['id'] for item in all_items}
    for number, item in enumerate(items, 1):
        prefix = f"Item {number}: "
        try:
            md = local_file(root, item['markdown_path']).read_text(encoding='utf-8-sig')
        except (OSError, ValueError):
            errors.append(prefix + "invalid or inaccessible Markdown")
            continue
        if any(text not in md for text in [item['id'], item['claim'], item['resolution'],
                                           *(item.get('source_thread_ids') or [])]):
            errors.append(prefix + "Markdown missing catalog text")
        if item['evidence_level'] not in {'observed', 'recorded', 'hypothesis'}:
            errors.append(prefix + "invalid evidence level")
        if item['status'] not in {'current', 'historical', 'superseded', 'unresolved'}:
            errors.append(prefix + "invalid status")
        for evidence in item['evidence']:
            target = evidence['path_or_url']
            if not evidence.get('locator'):
                errors.append(prefix + "missing evidence locator")
            if not target.startswith(('https://', 'http://')):
                try:
                    local_file(root, target)
                except (OSError, ValueError):
                    errors.append(prefix + "invalid or missing local evidence")
        if not ids.issuperset(item['related_ids'] + item['supersedes']):
            errors.append(prefix + "unknown related ID")
    results = []
    for number, query in enumerate(queries, 1):
        hits = [_safe_fields(item, ('id', 'title', 'resolution'))
                for item in matching_items(items, [query])]
        results.append({'number': number, 'hits': hits})
        if not hits:
            errors.append(f'Query {number} returned no results')
    return {'ok': not errors, **_safe_fields({'project_key': project}, ('project_key',)), 'items_checked': len(items),
            'errors': errors, 'queries': results,
            'boundary': 'Local catalog and evidence path validation only; no remote link or runtime execution.'}


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', type=pathlib.Path, required=True)
    parser.add_argument('--project')
    parser.add_argument('--query', action='append', default=[])
    args = parser.parse_args()
    result = check(args.root, args.project, args.query)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    sys.exit(0 if result['ok'] else 1)
