"""Behavior checks for the read-only, scoped recall CLI."""

import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    import recall
finally:
    sys.path.pop(0)


class RecallTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / 'inventory').mkdir()
        (self.root / 'index').mkdir()
        self.projects = [
            {'project_key': 'alpha', 'projectId': 'id-alpha', 'label': 'Alpha',
             'path': 'C:\\Work\\Alpha'},
            {'project_key': 'beta', 'projectId': 'id-beta', 'label': 'Beta',
             'path': 'C:\\Work\\Alpha\\Child'},
        ]
        self.items = [
            self.item('one', 'alpha', 'Chrome route', ['send'], 'Send via browser'),
            self.item('two', 'alpha', 'Chrome route', ['receive'], 'Receive via browser'),
            self.item('three', 'alpha', 'Chrome route', ['send'], 'Send via browser'),
            self.item('four', 'alpha', 'Chrome route', ['send'], 'Send via browser'),
            self.item('five', 'beta', 'Chrome route', ['send'], 'Send via browser'),
        ]
        self.save()

    @staticmethod
    def item(item_id, project_key, title, keywords, claim):
        return {'id': item_id, 'project_key': project_key, 'title': title,
                'keywords': keywords, 'claim': claim, 'resolution': 'Confirm route',
                'status': 'current', 'evidence_level': 'recorded',
                'observed_at': '2026-09-24',
                'markdown_path': f'absent/{item_id}.md'}

    def save(self):
        (self.root / 'inventory/projects.json').write_text(
            json.dumps({'format': 'ewah-public-v1', 'projects': self.projects}), encoding='utf-8')
        (self.root / 'index/insights.json').write_text(
            json.dumps({'updated_at': '2026-09-24', 'items': self.items}),
            encoding='utf-8')

    def assert_invalid_catalog(self, field):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            status = recall.main(['--project', 'alpha', '--query', 'Chrome'], root=self.root)
        self.assertEqual(status, 1)
        result = json.loads(output.getvalue())
        self.assertEqual(set(result), {'error'})
        self.assertEqual(result['error']['code'], 'invalid_catalog')
        self.assertIn(field, result['error']['message'])
        self.assertNotIn('private', output.getvalue())
        self.assertNotIn(str(self.root), output.getvalue())

    def test_duplicate_json_fields_cannot_redefine_scope(self):
        for relative, duplicate in (
            ('inventory/projects.json', '"recall_groups":[],"recall_groups":[["alpha","beta"]]'),
            ('index/insights.json', '"items":[]'),
        ):
            with self.subTest(relative=relative):
                self.save()
                path = self.root / relative
                path.write_text('{' + duplicate + ',' + path.read_text(encoding='utf-8')[1:], encoding='utf-8')
                self.assert_invalid_catalog('Duplicate field')

    def test_recall_groups_validate_every_group_before_matching(self):
        self.projects.append({'project_key': 'b'})
        self.items[-1]['project_key'] = 'b'
        self.save()
        inventory = self.root / 'inventory/projects.json'
        for groups in ('alpha-beta', ['alpha-beta'], [{'alpha': 1, 'b': 1}], None,
                       [2], [['alpha', 'alpha']], [['alpha', None]], [['alpha', {}]], [['alpha', ' ']],
                       [['alpha', 'b'], ['beta', 'private-unknown']]):
            with self.subTest(groups=groups):
                inventory.write_text(json.dumps(dict(format='ewah-public-v1', projects=self.projects, recall_groups=groups)),
                                     encoding='utf-8')
                self.assert_invalid_catalog('recall_groups')
                with self.assertRaises(recall.RecallError):
                    recall.recall(self.root, all_projects=True, queries=['Chrome'])
        inventory.write_text(json.dumps(dict(format='ewah-public-v1', projects=self.projects,
                                             recall_groups=[['alpha', 'beta'], ['beta', 'b']])),
                             encoding='utf-8')
        result = recall.recall(self.root, project='alpha', queries=['Chrome'])
        self.assertEqual(result['total_match_count'], 4)  # sharing is not transitive
        result = recall.recall(self.root, project='beta', queries=['receive'])
        self.assertEqual([hit['id'] for hit in result['hits']], ['two'])

    def test_invalid_metadata_outside_matches_rejects_entire_catalog(self):
        original = self.items[-1]
        for field, value in [('keywords', 'private'), ('keywords', [{}]), ('title', None),
                             ('claim', ['private']), ('resolution', False), ('scope', [1]),
                             ('unknowns', [{}]), ('source_thread_ids', 'private'),
                             ('project_key', 'private'), ('id', 'one'), ('id', []),
                             ('id', ' '), ('markdown_path', {}), ('status', [])]:
            with self.subTest(field=field, value=value):
                self.items[-1] = dict(original, **{field: value})
                self.save()
                self.assert_invalid_catalog(field)

    def test_duplicate_project_identifiers(self):
        for field in ('project_key', 'projectId'):
            with self.subTest(field=field):
                self.projects.append({'project_key': 'third', field: self.projects[0][field]})
                self.save()
                self.assert_invalid_catalog(field)
                self.projects.pop()

    def test_exact_project_key_id_label_and_path(self):
        for selector in ('alpha', 'id-alpha', 'Alpha'):
            with self.subTest(selector=selector):
                result = recall.recall(self.root, project=selector,
                                       queries=['Chrome send'])
                self.assertEqual(result['total_match_count'], 3)
                self.assertTrue(all(hit['project_key'] == 'alpha'
                                    for hit in result['hits']))
        result = recall.recall(self.root, cwd='\\\\?\\c:/WORK/alpha\\',
                               queries=['send'])
        self.assertEqual(result['total_match_count'], 3)
        result = recall.recall(self.root, cwd='C:\\Work\\Alpha\\Child',
                               queries=['send'])
        self.assertEqual([hit['id'] for hit in result['hits']], ['five'])
        with self.assertRaisesRegex(recall.RecallError, 'Unknown'):
            recall.recall(self.root, cwd='C:\\Work\\Alpha\\Other',
                          queries=['send'])

    def test_ambiguous_and_unknown_label(self):
        self.projects.append({'project_key': 'gamma', 'projectId': 'beta',
                              'label': 'Alpha', 'path': 'C:\\Other'})
        self.save()
        with self.assertRaisesRegex(recall.RecallError, 'Ambiguous'):
            recall.recall(self.root, project='Alpha', queries=['Chrome'])
        with self.assertRaisesRegex(recall.RecallError, 'Ambiguous'):
            recall.recall(self.root, project='beta', queries=['Chrome'])
        with self.assertRaisesRegex(recall.RecallError, 'Unknown'):
            recall.recall(self.root, project='Alph', queries=['Chrome'])

    def test_and_or_count_before_cap_and_zero(self):
        result = recall.recall(self.root, project='alpha',
                               queries=['Chrome send', 'receive'], limit=2)
        self.assertEqual(result['total_match_count'], 4)
        self.assertEqual([hit['id'] for hit in result['hits']], ['one', 'two'])
        self.assertEqual(set(result['hits'][0]), set(recall.HIT_FIELDS))
        self.assertEqual(result['updated_at'], '2026-09-24')
        empty = recall.recall(self.root, project='alpha', queries=['missing'])
        self.assertEqual(empty['total_match_count'], 0)
        self.assertEqual(empty['hits'], [])

        # An exclusion may match. Preserve it for review, without treating it
        # as evidence of applicability or displacing a primary match.
        self.items[0]['scope'] = '再送時のみ。初回は適用外。'
        self.items[1]['scope'] = ['再送時', 'V2']
        self.items[2]['scope'] = None
        self.items[3]['keywords'].append('再送')
        self.items[4]['scope'] = '再送時のみ。初回は適用外。'
        self.save()
        for queries, expected in [
                (['初回'], ['one']),
                (['Chrome 再送'], ['four', 'one', 'two']),
                (['再送', 'receive'], ['two', 'four', 'one']),
                (['receive v2'], ['two']),
                (['receive 初回'], [])]:
            with self.subTest(queries=queries):
                result = recall.recall(self.root, project='alpha', queries=queries,
                                       summary=True, limit=2)
                self.assertEqual(result['total_match_count'], len(expected))
                self.assertEqual([hit['id'] for hit in result['hits']], expected[:2])
                if queries == ['初回']:
                    self.assertEqual(result['hits'][0]['scope'], self.items[0]['scope'])

    def test_exact_match_panel(self):
        # Synthetic comparison panel: expected first hit and stable runners-up.
        self.items = [
            self.item('w', 'alpha', 'width', ['再送信'], 'route'),
            self.item('v', 'alpha', 'valid', ['再送時'], 'route'),
            self.item('a', 'alpha', 'android', ['再送先'], 'route'),
            self.item('k', 'alpha', '識別子', ['ID', '再送'], 'route'),
            self.item('t', 'alpha', 'id', [], 'route'),
            self.item('j', 'alpha', '再送', [], 'route'),
            self.item('p', 'alpha', 'id route', [], ''),
            self.item('x', 'beta', 'ID', ['再送'], 'route'),
        ]
        self.save()
        for queries, expected, total in [
                (['Id'], ['k', 't', 'w'], 6),
                (['再送'], ['k', 'j', 'w'], 5),
                (['id 再送'], ['k', 'w', 'v'], 4),
                (['再送', 'id'], ['k', 't', 'j'], 7),
                (['ID route'], ['p', 'k', 't'], 6),
                (['android'], ['a'], 1),
                (['route'], ['w', 'v', 'a'], 7),
                (['id 不明'], [], 0)]:
            with self.subTest(queries=queries):
                result = recall.recall(self.root, project='alpha', queries=queries)
                self.assertEqual(result['total_match_count'], total)
                self.assertEqual([hit['id'] for hit in result['hits']], expected)

    def test_exact_rank_respects_tiers_and_only_completed_alternatives(self):
        self.items = [
            self.item('old', 'alpha', 'ID', ['route'], ''),
            self.item('scope', 'alpha', 'id', [], ''),
            self.item('partial', 'alpha', 'width route', [], ''),
            self.item('other', 'beta', 'id route', [], ''),
        ]
        self.items[0]['status'] = 'superseded'
        self.items[1]['scope'] = ['route']
        for item in self.items:
            item['resolution'] = None
        self.save()
        result = recall.recall(self.root, project='alpha', queries=['id route'])
        self.assertEqual([hit['id'] for hit in result['hits']], ['partial', 'scope', 'old'])
        inventory = self.root / 'inventory/projects.json'
        inventory.write_text(json.dumps(dict(format='ewah-public-v1', projects=self.projects,
                                             recall_groups=[['alpha', 'beta']])), encoding='utf-8')
        result = recall.recall(self.root, project='alpha', queries=['id route'], limit=1)
        self.assertEqual(result['total_match_count'], 4)
        self.assertEqual(result['hits'][0]['project_key'], 'beta')
        self.items[1].update(claim='width', scope='missing')
        self.items[1], self.items[2] = self.items[2], self.items[1]
        self.save()
        result = recall.recall(self.root, project='alpha', queries=['width', 'id missing'])
        self.assertEqual([hit['id'] for hit in result['hits']], ['partial', 'scope'])

    def test_superseded_last_across_primary_and_scope_matches(self):
        for item in self.items[:3]:
            item['status'] = 'superseded'
        self.items[0]['scope'] = 'restore'
        self.items[3].update(keywords=[], claim='review', scope='restore only, not initial setup')
        self.save()
        for terms, limit, expected, count in [
                (['send', 'receive'], 3, ['one', 'two', 'three'], 3),
                (['restore', 'send'], 2, ['four', 'one'], 3),
                (['restore', 'receive'], 3, ['four', 'two', 'one'], 3),
                # Within superseded primary hits, exact send outranks partial Chrome.
                (['Chrome', 'send'], 3, ['four', 'one', 'three'], 4)]:
            with self.subTest(terms=terms):
                output = io.StringIO()
                flags = [v for term in terms for v in ('--query', term)]
                with contextlib.redirect_stdout(output):
                    code = recall.main(['--project', 'alpha', '--summary', '--limit',
                                        str(limit), *flags], root=self.root)
                self.assertEqual(code, 0)
                result = json.loads(output.getvalue())
                self.assertEqual(result['total_match_count'], count)
                self.assertEqual([h['id'] for h in result['hits']], expected)
                for hit in result['hits']:
                    self.assertEqual(hit['status'], 'current' if hit['id'] == 'four'
                                     else 'superseded')

    def test_unsuperseded_order_is_not_a_freshness_claim(self):
        self.items[0].update(status='superseded')
        self.items[1].update(status='historical')
        self.items[2].update(status='unresolved')
        self.save()
        result = recall.recall(self.root, project='alpha', queries=['Chrome'])
        self.assertEqual([hit['status'] for hit in result['hits']],
                         ['historical', 'unresolved', 'current'])

    def test_no_markdown_or_source_reads_and_explicit_cross_project(self):
        # Markdown paths in this fixture do not exist. A source path is also
        # deliberately absent, so only the two JSON files can supply results.
        self.items[0]['evidence'] = [{'path_or_url': 'absent/source.log'}]
        self.save()
        result = recall.recall(self.root, all_projects=True, queries=['send'])
        self.assertEqual(result['total_match_count'], 4)
        self.assertFalse((self.root / 'absent').exists())

    def test_summary_preserves_full_conditions_negations_and_metadata(self):
        self.items[0].update({
            'claim': 'When version A applies, use route X. Do not merge editions.',
            'resolution': 'Confirmed then; current runtime remains unverified.',
            'scope': 'Version A only; not all environments.',
            'unknowns': ['Current environment is unknown'],
            'source_thread_ids': ['same-source'], 'status': 'historical'})
        self.save()
        result = recall.recall(self.root, project='alpha', queries=['Chrome'],
                               summary=True)
        hit = result['hits'][0]
        for field in (*recall.HIT_FIELDS, *recall.SUMMARY_FIELDS):
            self.assertEqual(hit[field], self.items[0][field])
        self.assertEqual(hit['summary_missing_fields'], [])
        self.assertEqual(len(result['hits']), 3)
        self.assertEqual(result['total_match_count'], 4)

    def test_summary_missing_is_explicit_without_invented_content(self):
        del self.items[0]['claim']
        self.items[0]['resolution'] = '   '
        self.save()
        hit = recall.recall(self.root, project='alpha', queries=['Chrome'],
                             summary=True)['hits'][0]
        self.assertIsNone(hit['claim'])
        self.assertEqual(hit['resolution'], '   ')
        self.assertEqual(hit['summary_missing_fields'], ['claim', 'resolution'])
        self.assertIsNone(hit['scope'])
        self.assertIsNone(hit['unknowns'])

    def test_both_modes_read_only_inventory_and_catalog(self):
        # Existing body/source files make accidental reads observable. The spy
        # rejects every other path even if a future implementation ignores it.
        (self.root / 'absent').mkdir()
        for name in ('one.md', 'source.log'):
            (self.root / 'absent' / name).write_text('secret body', encoding='utf-8')
        self.items[0]['evidence'] = [{'path_or_url': 'absent/source.log'}]
        self.save()
        original_read = Path.read_text
        allowed = {self.root / 'inventory/projects.json',
                   self.root / 'index/insights.json'}
        for summary in (False, True):
            reads = []

            def guarded_read(path, *args, **kwargs):
                self.assertIn(path, allowed)
                reads.append(path)
                return original_read(path, *args, **kwargs)

            with mock.patch.object(Path, 'read_text', guarded_read):
                result = recall.recall(self.root, project='alpha',
                                       queries=['Chrome'], summary=summary)
            self.assertEqual(reads, [self.root / 'inventory/projects.json',
                                     self.root / 'index/insights.json'])
            self.assertEqual(len(result['hits']), 3)

    def test_cli_summary_opt_in_and_default_contract(self):
        results = []
        for flags in ([], ['--summary']):
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                status = recall.main(['--project', 'alpha', '--query', 'Chrome',
                                      *flags], root=self.root)
            self.assertEqual(status, 0)
            results.append(json.loads(output.getvalue()))
        default, summary = results
        self.assertEqual(set(default), {'total_match_count', 'hits', 'updated_at'})
        self.assertEqual(set(default['hits'][0]), set(recall.HIT_FIELDS) - {'markdown_path'})
        self.assertEqual(default, {
            **summary, 'hits': [{field: hit[field] for field in recall.HIT_FIELDS if field != 'markdown_path'}
                                for hit in summary['hits']]})

    def test_diagnostics_and_validation(self):
        with self.assertRaisesRegex(recall.RecallError, 'one or two'):
            recall.recall(self.root, project='alpha', queries=['a', 'b', 'c'])
        with self.assertRaisesRegex(recall.RecallError, 'between 1 and 3'):
            recall.recall(self.root, project='alpha', queries=['a'], limit=4)
        (self.root / 'index/insights.json').unlink()
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            status = recall.main(['--project', 'alpha', '--query', 'Chrome'],
                                 root=self.root)
        self.assertEqual(status, 1)
        self.assertEqual(json.loads(output.getvalue())['error']['code'],
                         'missing_catalog')
        self.save()
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            status = recall.main(['--project', 'Alph', '--query', 'Chrome'],
                                 root=self.root)
        self.assertEqual(status, 1)
        self.assertEqual(json.loads(output.getvalue())['error']['code'],
                         'unknown_project')
        (self.root / 'inventory/projects.json').unlink()
        with self.assertRaises(recall.RecallError) as error:
            recall.recall(self.root, project='alpha', queries=['Chrome'])
        self.assertEqual(error.exception.code, 'missing_catalog')


if __name__ == '__main__':
    unittest.main()
