"""The Metal permission is an installation choice, scoped to the Agent."""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from src.website import launch
from src.website.tests.helpers import fixture


class MetalPolicyTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == 'darwin' and Path('/usr/bin/sandbox-exec').exists(),
                         'Installer requires macOS Seatbelt')
    def test_only_agent_gains_metal_lookup_until_next_default_install(self):
        temp, settings = fixture()
        self.addCleanup(temp.cleanup)
        root = settings.root
        (root / 'config/website.json').write_text(json.dumps(settings.data))
        lookup = '(global-name "com.apple.MTLCompilerService")'

        def install(*options):
            argv = ['launch', '--root', str(root), *options]
            # Use the real installer and profile generator without local tools or web dependencies.
            with (patch.object(sys, 'argv', argv), redirect_stdout(io.StringIO()),
                  patch.dict(os.environ, {'HOME': str(root), 'PATH': ''}, clear=True),
                  patch.object(launch, 'migrate_legacy'), patch.object(launch, 'freeze_web_dependencies')):
                launch.main()
            release = Path((root / '.website-control/current').read_text())
            return {role: next(line for line in (release / f'{role}.sb').read_text().splitlines()
                               if line.startswith('(deny mach-lookup '))
                    for role in ('agent', 'web', 'scheduler-bridge')}

        default = install()
        enabled = install('--allow-agent-metal')
        for role, policy in default.items():
            with self.subTest(role=role):
                self.assertNotIn(lookup, policy)
                if role == 'agent':
                    self.assertEqual(enabled[role].count(lookup), 1)
                    self.assertEqual(enabled[role].replace(' ' + lookup, ''), policy)
                else:
                    self.assertEqual(enabled[role], policy)
        self.assertEqual(install(), default)

    def test_metal_requires_an_explicit_boolean(self):
        for value in ('false', 1, ['com.apple.OtherService']):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, 'allow_agent_metal'):
                launch.install(None, None, allow_agent_metal=value)
