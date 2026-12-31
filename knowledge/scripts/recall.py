"""Small, read-only lookup over the knowledge index metadata."""

import argparse
import json
import ntpath
from pathlib import Path
import sys
import stat


HIT_FIELDS = ('id', 'project_key', 'title', 'status', 'evidence_level',
              'observed_at', 'markdown_path')
SUMMARY_FIELDS = ('claim', 'resolution', 'scope', 'unknowns', 'source_thread_ids')


class RecallError(Exception):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


def normalized_windows_path(value):
    """Normalize an exact Windows project path, without matching descendants."""
    path = value.replace('/', '\\')
    if path.startswith('\\\\?\\UNC\\'):
        path = '\\\\' + path[8:]
    elif path.startswith('\\\\?\\'):
        path = path[4:]
    return ntpath.normcase(ntpath.normpath(path))


def unique_fields(pairs):
    values = dict(pairs)
    if len(values) != len(pairs):
        raise RecallError('invalid_catalog', 'Duplicate field in catalog JSON')
    return values


def local_file(root, relative):
    name = Path(relative)
    if (not root.is_absolute() or root.drive.startswith(chr(92)) or '..' in root.parts
            or name.anchor or not name.parts or '..' in name.parts
            or any(ntpath.isreserved(p) for p in (*root.parts[1:], *name.parts))):
        raise ValueError
    if sys.platform == 'win32':
        import ctypes
        if ctypes.windll.kernel32.GetDriveTypeW(str(root.anchor)) not in (2, 3, 6):
            raise ValueError
    path = root / name
    for part in (*reversed(path.parents), path):
        if (part.is_symlink() or part.is_junction()
                or getattr(part.lstat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise ValueError
    if path.stat().st_nlink != 1 or not path.is_file():
        raise ValueError
    return path


def read_json(root, relative):
    try:
        path = local_file(root, relative)
        return json.loads(path.read_text(encoding='utf-8-sig'), object_pairs_hook=unique_fields)
    except FileNotFoundError as exc:
        raise RecallError('missing_catalog', f'Missing required file: {relative}') from exc
    except (OSError, ValueError, RecursionError) as exc:
        raise RecallError('invalid_catalog', f'Cannot read {relative}') from exc


def require_catalog(condition, field):
    if not condition:
        raise RecallError('invalid_catalog', f'Invalid or missing catalog field: {field}')


def text_list(value):
    return isinstance(value, list) and all(isinstance(v, str) for v in value)


def load_catalog(root):
    """Check both metadata files before scope selection, ranking or body reads."""
    inventory = read_json(root, 'inventory/projects.json')
    require_catalog(isinstance(inventory, dict) and inventory.get('format') == 'ewah-public-v1', 'format')
    catalog = read_json(root, 'index/insights.json')
    require_catalog(isinstance(inventory, dict) and isinstance(inventory.get('projects'), list),
                    'projects')
    keys, project_ids = set(), set()
    for entry in inventory['projects']:
        require_catalog(isinstance(entry, dict), 'projects[]')
        key = entry.get('project_key')
        require_catalog(isinstance(key, str) and key.strip(), 'project_key')
        if key in keys:
            raise RecallError('invalid_catalog', 'Duplicate project_key')
        keys.add(key)
        for field in ('label', 'path', 'projectId'):
            value = entry.get(field)
            require_catalog(value is None or isinstance(value, str), field)
        identifier = entry.get('projectId')
        if identifier is not None:
            require_catalog(identifier.strip(), 'projectId')
            if identifier in project_ids:
                raise RecallError('invalid_catalog', 'Duplicate projectId')
            project_ids.add(identifier)

    groups = inventory.get('recall_groups', [])
    require_catalog(isinstance(groups, list), 'recall_groups')
    for group in groups:
        require_catalog(text_list(group) and all(key in keys for key in group), 'recall_groups[]')
        if len(set(group)) != len(group):
            raise RecallError('invalid_catalog', 'Duplicate project_key in recall_groups[]')

    require_catalog(isinstance(catalog, dict) and isinstance(catalog.get('items'), list), 'items')
    require_catalog(isinstance(catalog.get('updated_at'), str), 'updated_at')
    ids = set()
    for item in catalog['items']:
        require_catalog(isinstance(item, dict), 'items[]')
        for field in HIT_FIELDS:
            require_catalog(isinstance(item.get(field), str), field)
        require_catalog(item['project_key'] in keys, 'project_key')
        require_catalog(item['id'].strip(), 'id')
        if item['id'] in ids:
            raise RecallError('invalid_catalog', 'Duplicate insight id')
        ids.add(item['id'])
        require_catalog(text_list(item.get('keywords')), 'keywords')
        for field in ('claim', 'resolution'):
            require_catalog(item.get(field) is None or isinstance(item[field], str), field)
        scope = item.get('scope')
        require_catalog(scope is None or isinstance(scope, str) or text_list(scope), 'scope')
        for field in ('unknowns', 'source_thread_ids'):
            require_catalog(item.get(field) is None or text_list(item[field]), field)
    return inventory, catalog


def resolve_project(projects, project=None, cwd=None):
    if project is not None:
        matches = [entry for entry in projects
                   if project in (entry.get('project_key'), entry.get('projectId'),
                                  entry.get('label'))]
    else:
        target = normalized_windows_path(cwd)
        matches = [entry for entry in projects if entry.get('path') and
                   normalized_windows_path(entry['path']) == target]
    keys = {entry['project_key'] for entry in matches}
    if len(keys) > 1:
        raise RecallError('ambiguous_project', 'Ambiguous project selector')
    if not keys:
        raise RecallError('unknown_project', 'Unknown project selector')
    return keys.pop()


def matching_items(items, queries):
    """Keep status and scope tiers ahead of relevance, then preserve catalog ties."""
    alternatives = [query.casefold().split() for query in queries]
    ranked = []
    for item in items:
        labels = [item['title'], *item['keywords']]
        primary = ' '.join((*labels, item.get('claim') or '',
                            item.get('resolution') or '')).casefold()
        scope = item.get('scope') or ''
        conditions = (' '.join(scope) if isinstance(scope, list) else scope).casefold()
        exact = {' '.join(label.casefold().split()) for label in labels}
        best = None
        for terms in alternatives:
            missing = {term for term in terms if term not in primary}
            if any(term not in conditions for term in missing):
                continue
            # Score only a completed AND branch. Repeated words add no weight.
            words = set(terms)
            score = len(words) if ' '.join(terms) in exact else len(words & exact)
            rank = (item.get('status') == 'superseded', bool(missing), -score)
            if best is None or rank < best:
                best = rank
        if best is not None:
            ranked.append((best, item))
    for _, item in sorted(ranked, key=lambda pair: pair[0]):
        yield item


def recall(root, *, project=None, cwd=None, all_projects=False,
           queries=(), limit=3, summary=False):
    if sum((project is not None, cwd is not None, all_projects)) != 1:
        raise RecallError('invalid_scope', 'Choose exactly one of --project, --cwd, --all-projects')
    if not queries or len(queries) > 2 or any(not query.strip() for query in queries):
        raise RecallError('invalid_query', 'Supply one or two nonempty --query values')
    if not 1 <= limit <= 3:
        raise RecallError('invalid_limit', '--limit must be between 1 and 3')

    inventory, catalog = load_catalog(Path(root))
    project_key = None if all_projects else resolve_project(
        inventory['projects'], project=project, cwd=cwd)
    # Only explicit project consolidations share results. Keep source IDs intact.
    scope_keys = {project_key}
    for group in inventory.get('recall_groups', []):
        if project_key in group:
            scope_keys.update(group)
    items = catalog['items']
    updated_at = catalog['updated_at']

    eligible = (item for item in items
                if project_key is None or item['project_key'] in scope_keys)
    matches = []
    for item in matching_items(eligible, queries):
        hit = {field: item[field] for field in HIT_FIELDS}
        if summary:
            # Preserve catalog text, including conditions and negations.
            # Never open markdown_path or evidence to fill missing text.
            hit.update({field: item.get(field) for field in SUMMARY_FIELDS})
            hit['summary_missing_fields'] = [
                field for field in ('claim', 'resolution')
                if not isinstance(item.get(field), str) or
                not item[field].strip()]
        matches.append(hit)
    return {'total_match_count': len(matches), 'hits': matches[:limit],
            'updated_at': updated_at}


def main(argv=None, root=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=root is None, default=root)
    scope = parser.add_mutually_exclusive_group(required=True)
    scope.add_argument('--project', help='Exact project key, ID, or inventory label')
    scope.add_argument('--cwd', help='Exact inventory project path')
    scope.add_argument('--all-projects', action='store_true',
                       help='Explicit cross-project mechanism search')
    parser.add_argument('--query', action='append', required=True,
                        help='Space-separated AND terms; repeat once for OR')
    parser.add_argument('--limit', type=int, default=3)
    parser.add_argument('--summary', action='store_true',
                        help='Include filtered summaries without reading bodies')
    args = parser.parse_args(argv)
    try:
        result = recall(args.root, project=args.project, cwd=args.cwd,
                        all_projects=args.all_projects, queries=args.query,
                        limit=args.limit, summary=args.summary)
    except RecallError as exc:
        print(json.dumps({'error': {'code': exc.code, 'message': str(exc)}},
                         ensure_ascii=False))
        return 1
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    try:
        from ehlib.adapters import _safe_fields
    finally:
        sys.path.pop(0)
    result.update(_safe_fields(result, ('updated_at',)))
    result['hits'] = [_safe_fields(hit, [key for key in hit
                                         if key not in ('markdown_path', 'source_thread_ids')])
                      for hit in result['hits']]
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    sys.exit(main())
