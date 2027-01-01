"""Exercise real catalog, IPC projection, signed links and queue without any model."""
import json
import unittest
import uuid
from unittest.mock import patch

from fastapi.testclient import TestClient

from src.tasks.ir_public_events import catalog
from src.web_transcript.site import AUDIO_EXTENSIONS
from src.website.activities import activities, validate_selection
from src.website.app import create_app
from src.website.auth import AuthStore
from src.website.data import Conflict
from src.website.ipc import Server
from src.website.jobs import Jobs
from src.website.tests.helpers import example_activity, example_statement, fixture


class ActivityTests(unittest.TestCase):
    def setUp(self):
        temp, self.settings = fixture()
        self.addCleanup(temp.cleanup)
        root = self.root = self.settings.root
        self.settings.data['execution']['provider'] = 'synthetic'
        self.jobs = Jobs(self.settings, root / 'jobs', 'no-runner', 'no-codex', root)
        self.out = example_activity(root)

    def client(self):
        server = Server(self.root / 'test.sock', 'test', self.jobs)
        self.addCleanup(server.server_close)
        server.call = lambda method, **kw: server.dispatch(method, kw)
        auth = AuthStore.initialize(self.root / 'auth/auth.sqlite3', 'local-secret')
        client = TestClient(create_app(self.settings, auth, server),
                            base_url='http://127.0.0.1:8765', client=('127.0.0.1', 50000))
        self.addCleanup(client.close)
        self.assertEqual(client.get('/api/activities').status_code, 401)
        self.assertEqual(client.get('/public-events/index.html', follow_redirects=False).status_code, 303)
        client.post('/login', json={'username':'user','password':'local-secret'},
                    headers={'Origin': 'http://127.0.0.1:8765'})
        return client

    def test_no_private_links_and_only_signed_sources(self):
        client = self.client()
        response = client.get('/api/activities')
        self.assertEqual(response.status_code, 200)
        for private in ('1财报/', 'records/', 'review_paths', 'PRIVATE_REVIEW', 'config/'):
            self.assertNotIn(private, response.text)
        item, = response.json()['items']
        self.assertEqual(item['category'], '公开活动')
        self.assertEqual(item['limitations'], '见说明')
        self.assertEqual(item['status'], '缺篇')
        url = item['materials'][0]['url']
        self.assertIn('示例发言', client.get(url).text)
        self.assertEqual(client.get(url+'0').status_code, 400)

    def test_verified_template_scripts_only_and_recording_ranges(self):
        client = self.client()
        (self.out / 'index.html').write_text('<script>notTrusted()</script>')
        (self.out / 'secret.json').write_text('hidden')
        (self.out / 'other.html').symlink_to(self.root / 'AGENTS.md')
        assets = self.out / 'assets/page'
        assets.mkdir(parents=True)
        (assets / 'other.ogg').write_bytes(b'not a recording')
        (assets / 'audio.txt').write_bytes(b'not a recording')
        page = client.get('/public-events/index.html')
        csp = page.headers['Content-Security-Policy']
        self.assertRegex(csp, r"script-src 'sha256-[^']+';")
        self.assertNotIn('sha256-', client.get('/').headers['Content-Security-Policy'])
        for bad in ('other.html', 'secret.json', 'assets/page/data.json', 'assets/index.html',
                    'assets/page/other.ogg', 'assets/page/audio.txt'):
            self.assertEqual(client.get('/public-events/'+bad).status_code,404)
        for suffix in AUDIO_EXTENSIONS:
            with self.subTest(suffix=suffix):
                (assets / ('audio' + suffix)).write_bytes(b'123456789')
                url = '/public-events/assets/page/audio' + suffix
                response = client.get(url)
                self.assertEqual((response.status_code, response.content), (200, b'123456789'))
                self.assertEqual(response.headers['content-type'],
                                 {'.mp3': 'audio/mpeg', '.m4a': 'audio/mp4'}.get(suffix, 'audio/' + suffix[1:]))
                audio = client.get(url, headers={'Range':'bytes=3-6'})
                self.assertEqual((audio.status_code,audio.content),(206,b'4567'))
        client.cookies.clear()
        self.assertEqual(client.get('/public-events/assets/page/audio.ogg', follow_redirects=False).status_code, 303)

    def test_multiple_reports_only_link_verified_editions(self):
        pages = [dict(title='主会', html='main.html', status='同版', reading_sha256='a'*64),
                 dict(title='问答', html='qa.html', status='旧版', reading_sha256='b'*64),
                 dict(title='待核', html='pending.html', status='待核', reading_sha256='c'*64),
                 dict(html='legacy.html', localId='possible')]
        row = dict(materials=[], limitations=None, status='待核', candidates=pages)
        with patch('src.website.activities._rows', return_value=([row], [])):
            item, = activities(self.settings)['items']
        self.assertEqual(item['pages'], [dict(title='主会', html='main.html', status='同版'),
                                         dict(title='问答', html='qa.html', status='旧版')])
        self.assertNotIn('page', item)
        self.assertNotIn('selection', item)

    def test_statements_are_selectable_even_with_an_incomplete_meeting_view(self):
        example_statement(self.root)
        (self.root / 'output/股东大会.md').write_text('missing JSON')
        rows = activities(self.settings)
        activity, statement = rows['items']
        self.assertIn('股东大会', rows['warnings'][0])
        self.assertEqual((statement['category'], statement['event_date']), ('公司重大声明', '2026-03-01'))
        self.assertEqual(statement['selection']['source'], 'statements')
        validate_selection(self.settings, [activity['selection'], statement['selection']])
        (self.root / '1财报/Example/声明.html').write_text('revision')
        with self.assertRaises(Conflict):
            validate_selection(self.settings, [statement['selection']])
        validate_selection(self.settings, [activity['selection']])

    def test_partial_error_and_fresh_install(self):
        (self.root / 'output/股东大会.md').write_text('missing JSON')
        value = activities(self.settings)
        self.assertEqual(len(value['items']),1)
        self.assertIn('股东大会',value['warnings'][0])
        for name in (catalog.VIEW, catalog.CATALOG, 'output/股东大会.md'):
            (self.root / name).unlink()
        self.assertEqual(activities(self.settings),dict(items=[],warnings=[]))

    def test_validate_selection_checks_only_requested_materials_even_with_partial_catalog(self):
        data, checks = catalog.read_catalog(self.root)
        first, = data['events']
        other = self.root / '1财报/Other/other.md'
        other.parent.mkdir()
        other.write_text('other')
        material = dict(first['materials'][0], path=other.relative_to(self.root).as_posix(),
                        sha256=catalog.digest(other))
        second = dict(first, company='Other', event_id='two', materials=[material])
        data['events'].append(second)
        (self.root / catalog.FOLLOWUP).write_text(json.dumps({'events': {'opaque:one': first, 'two': second}}))
        catalog.publish(data, checks['json_sha256'], self.root)
        a, b = [row['selection'] for row in activities(self.settings)['items']]
        other.write_text('未核更改')
        self.assertEqual(activities(self.settings)['items'], [])
        validate_selection(self.settings, [a])
        (self.root / 'output/股东大会.md').write_text('未完成')
        validate_selection(self.settings, [a])
        for invalid in ([b], [a, b], [a, a], [dict(a, source='meetings')], [dict(a, catalog_sha256='old')]):
            with self.assertRaises(Conflict):
                validate_selection(self.settings, invalid)

    def test_validate_selection_does_not_mix_snapshots_after_transfer(self):
        selected = activities(self.settings)['items'][0]['selection']
        (self.root / 'output/股东大会.md').write_text('模拟跨表变化')
        with patch('src.website.activities.library.catalog',
                   side_effect=[ValueError('跨清单变化'), {'events': [], 'checks': {}}, {'events': [], 'checks': {}}]) as read:
            with self.assertRaisesRegex(Conflict, '清单正在变化'):
                validate_selection(self.settings, [selected])
            self.assertEqual([c.kwargs['event_ids'] for c in read.call_args_list],
                             [['opaque:one'], ['opaque:one'], []])

    def test_selection_integrity_replay_and_continuation(self):
        selected = activities(self.settings)['items'][0]['selection']
        payload = dict(id=str(uuid.uuid4()), action='execute', protocol='activity',
                       prompt='仅用本地资料。', activities=[selected])
        for invalid in ([], [selected,selected], [dict(selected, source='meetings')],
                        [dict(selected, reading_sha256='a'*64)], [dict(selected, title='其他场次')]):
            with self.assertRaises(ValueError):
                self.jobs.submit(dict(payload, activities=invalid))
        with self.assertRaises(ValueError):
            self.jobs.submit(dict(payload, protocol='download'))
        self.assertEqual(self.jobs.submit(payload)['status'],'queued')
        with patch('src.website.jobs.subprocess.run') as run:
            run.return_value.returncode = 1
            self.jobs.run_one()
        prompt = (self.jobs.state / payload['id'] / 'prompt.md').read_text()
        for value in ('仅用本地资料。','opaque:one','不对外部署',selected['catalog_sha256']):
            self.assertIn(value,prompt)
        (self.root / catalog.VIEW).write_text('unverified')
        self.assertEqual(self.jobs.submit(payload)['status'],'failed')
        with self.assertRaises(Conflict):
            self.jobs.submit(dict(payload,id=str(uuid.uuid4())))
        continuation = dict(payload, id=str(uuid.uuid4()), parent_id=payload['id'])
        with self.assertRaises(ValueError):
            self.jobs.submit(continuation)
        continuation.pop('activities')
        self.assertEqual(self.jobs.submit(continuation)['status'],'queued')
