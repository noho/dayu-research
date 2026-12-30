import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory

from src.research_tools.capture import SETTINGS_SAMPLE
from src.research_tools.registration import FIELDS, claim_registration, record_registration, registration_fields


class RegistrationTest(unittest.TestCase):
    def test_only_required_fields_for_current_claim(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / 'config/setting.json'
            token = claim_registration('example', 'id', 'task', root=root)

            def fields(keys, **kwargs):
                return registration_fields('Example', 'id', token, keys, root=root, **kwargs)

            with self.assertRaisesRegex(ValueError, '占用'):
                registration_fields('example', 'id', 'wrong', ['email'], root=root)
            self.assertFalse(path.exists())
            with self.assertRaisesRegex(ValueError, 'email, country'):
                fields(['email', 'country'])
            self.assertEqual(path.read_bytes(), SETTINGS_SAMPLE.read_bytes())
            self.assertEqual(FIELDS, json.loads(path.read_bytes())['WEBCAST_REGISTRATION'].keys())
            profile = dict(email=' a@example.invalid ', organization='Private', other='private')
            path.write_text(json.dumps(dict(WEBCAST_REGISTRATION=profile)))
            self.assertEqual(fields(['email', 'country'], overrides={'country': 'HK'}),
                             {'email': 'a@example.invalid', 'country': 'HK'})
            with self.assertRaisesRegex(ValueError, 'email'):
                fields(['email'], overrides={'email': ' '})
            with self.assertRaisesRegex(ValueError, '覆盖字段'):
                fields(['email'], overrides={'emali': 'private'})
            for keys in ([], 'email', ['other'], ['email', 'SEC_USER_AGENT']):
                with self.subTest(keys=keys), self.assertRaises(ValueError):
                    fields(keys)
            path.write_text('{"private":1,"private":2}')
            with self.assertRaisesRegex(ValueError, '^无法读取登记配置$'):
                fields(['email'])
            record_registration('example', 'id', token, 'unknown', root=root)
            with self.assertRaisesRegex(ValueError, '占用'):
                fields(['email'])
            ledger, = (root / 'records').rglob('*.json')
            self.assertNotIn('example.invalid', ledger.read_text())

    def test_one_claim_across_tasks_and_restart(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            def claim(owner):
                return claim_registration('Example', 'event', owner, root=root)

            with ThreadPoolExecutor(2) as pool:
                claims = list(pool.map(claim, ['news', 'ir']))
            token, = filter(None, claims)
            self.assertIsNone(claim('ir'))
            self.assertTrue(claim_registration('example', 'other', 'ir', root=root))
            record_registration('example', 'event', token, 'unknown', root=root)
            self.assertIsNone(claim('news'))
            record_registration('example', 'event', token, 'not_submitted', root=root)
            fresh = claim('ir')
            self.assertTrue(fresh)
            with self.assertRaises(ValueError):
                record_registration('example', 'event', token, 'not_submitted', root=root)
            record_registration('example', 'event', fresh, 'submitted', root=root)
            with self.assertRaises(ValueError):
                record_registration('example', 'event', fresh, 'not_submitted', root=root)
            self.assertIsNone(claim('news'))
