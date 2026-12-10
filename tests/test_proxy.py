#!/usr/bin/env python3
"""End-to-end tests with a local HTTP proxy and an isolated Codex home."""
import copy
import http.server
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import tomllib
import unittest
import urllib.parse

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'codex-model-picker-policy'


class ProxyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                state = self.server.state
                state['requests'].append((self.path, dict(self.headers)))
                rich = 'client_version' in urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                status = state.get('rich_status' if rich else 'status', 200)
                payload = state['catalog'] if rich else state['listing']
                self.send_response(status)
                self.send_header('Content-Type', 'application/json')
                if status == 302:
                    self.send_header('Location', '/redirected')
                self.end_headers()
                data = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
                self.wfile.write(data)

            def log_message(self, *_):
                pass

        cls.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.url = f'http://127.0.0.1:{cls.server.server_port}'

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name) / 'codex home'
        self.home.mkdir()
        self.config = self.home / 'config.toml'
        self.catalog = self.home / 'model-catalog.json'
        self.env = {**os.environ, 'CODEX_HOME': str(self.home),
                    'PATH': f'{ROOT / "tests/bin"}:{os.environ["PATH"]}',
                    'CODEX_POLICY_TEST_ROOT': str(ROOT)}
        self.env.pop('CODEX_POLICY_REQUIRE_UNPINNED', None)
        for key in ('CODEX_POLICY_DAEMON_STATUS', 'CODEX_POLICY_DAEMON_LOG', 'CODEX_POLICY_DAEMON_RESTART_FAILS'):
            self.env.pop(key, None)
        self.models = [
            {'slug': 'coding-alias', 'display_name': 'Coding alias', 'visibility': 'hide',
             'context_window': 123456, 'input_modalities': ['text', 'image'],
             'supported_reasoning_levels': [{'effort': 'high', 'description': 'Think harder'}]},
            {'slug': 'gpt-image-2.5', 'visibility': 'list'},
            {'slug': 'vendor/FLUX-1', 'visibility': 'list'},
            {'slug': 'custom-renderer', 'visibility': 'list', 'output_modalities': ['image']},
            {'slug': 'codex-auto-review', 'visibility': 'list'},
            {'slug': 'vendor/GLM-5', 'visibility': 'list'},
            {'slug': 'deepseek-v4', 'visibility': 'list'},
        ]
        self.server.state = {'catalog': {'models': copy.deepcopy(self.models), 'revision': 'fixture'},
                             'listing': {'data': [{'id': m['slug']} for m in reversed(self.models)]},
                             'requests': []}
        self.config.write_text(
            'model = "coding-alias"\nmodel_provider = "proxy"\n\n'
            '[model_providers.inactive]\nbase_url = "https://unused.invalid/v1"\n\n'
            f'[model_providers.proxy]\nbase_url = "{self.url}/v1"\n'
            'experimental_bearer_token = "test-secret-only"\nwire_api = "responses"\n')

    def invoke(self, *args, ok=True):
        result = subprocess.run([str(SCRIPT), *args], env=self.env, capture_output=True, text=True, timeout=10)
        if ok:
            self.assertEqual(result.returncode, 0, result.stderr)
        else:
            self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertNotIn('test-secret-only', result.stdout + result.stderr)
        return result

    # --- helpers -------------------------------------------------------------

    def use_dynamic_discovery(self, models):
        """Codex reads model_catalog_url and resolves `models` (written as its live catalog)."""
        self.config.write_text(self.config.read_text().replace(
            'wire_api = "responses"\n', f'wire_api = "responses"\nmodel_catalog_url = "{self.url}/v1/models"\n'))
        live = Path(self.temp.name) / 'codex-live.json'
        live.write_text(json.dumps({'models': models}))
        self.env['CODEX_POLICY_LIVE_CATALOG'] = str(live)
        self.server.state['listing'] = {'data': [{'id': m['slug']} for m in models]}
        self.server.state['catalog'] = {'models': copy.deepcopy(models)}

    def use_bundle(self, models):
        bundle = Path(self.temp.name) / 'codex-bundle.json'
        bundle.write_text(json.dumps({'models': models}))
        self.env['CODEX_POLICY_BUNDLED_CATALOG'] = str(bundle)

    def prompt_model(self, slug, prompt=None, visibility='list', **extra):
        prompt = prompt or f'Full Codex instructions for {slug}. ' * 100
        return {'slug': slug, 'visibility': visibility, 'base_instructions': prompt,
                'model_messages': {'instructions_template': prompt, 'approvals': None}, **extra}

    def stub_model(self, slug):
        return {'slug': slug, 'visibility': 'list', 'tool_mode': 'direct', 'use_responses_lite': False,
                'context_window': 1000000, 'base_instructions': 'You are Codex, a coding agent.',
                'model_messages': {'instructions_template': 'You are Codex, a coding agent.', 'approvals': None}}

    def realistic_bundle(self):
        """A code-mode GPT prompt outranks the direct-tool prompt, as in Codex 0.175."""
        code_mode = self.prompt_model('gpt-code-mode', 'You are Codex, an agent based on GPT-6. Code mode. ' * 60,
                                      priority=1, tool_mode='code_mode_only', use_responses_lite=True)
        direct = self.prompt_model('gpt-direct', 'You are Codex, a coding agent based on GPT-5. Direct tools. ' * 60,
                                   priority=5)
        hidden = self.prompt_model('gpt-hidden-direct', 'Hidden. ' * 400, visibility='hide', priority=0)
        self.use_bundle([code_mode, direct, hidden])
        return code_mode, direct

    def pinned_path(self):
        return tomllib.loads(self.config.read_text()).get('model_catalog_json')

    # --- views ---------------------------------------------------------------

    def test_views_change_nothing(self):
        self.use_dynamic_discovery([self.prompt_model('coding-alias'), self.stub_model('glm-5.4'),
                                    self.prompt_model('gpt-image-2', visibility='hide')])
        before = sorted(self.home.iterdir()), self.config.read_bytes()
        for command in ('local', 'proxy', 'diff'):
            with self.subTest(command=command):
                self.invoke(command)
                self.assertEqual((sorted(self.home.iterdir()), self.config.read_bytes()), before)

    def test_no_arguments_shows_local(self):
        self.use_dynamic_discovery([self.prompt_model('coding-alias')])
        result = self.invoke()
        self.assertIn('Mode: live', result.stdout)
        self.assertIn('coding-alias', result.stdout)

    def test_local_reports_mode_and_short_prompts(self):
        self.use_dynamic_discovery([self.prompt_model('coding-alias'), self.stub_model('glm-5.4'),
                                    self.prompt_model('gpt-image-2', visibility='hide')])
        result = self.invoke('local')
        self.assertIn('Mode: live. Codex reads the model list from provider "proxy"', result.stdout)
        lines = {line.split()[0]: line.split()[1:] for line in result.stdout.splitlines()
                 if line.split() and line.split()[0] in ('coding-alias', 'glm-5.4', 'gpt-image-2')}
        self.assertEqual(lines['coding-alias'], ['list', 'full'])
        self.assertEqual(lines['glm-5.4'], ['list', 'short', '(30', 'chars)'])
        self.assertEqual(lines['gpt-image-2'], ['hide', '-'])
        self.assertIn('2 in the picker, 1 hidden.', result.stdout)
        self.assertIn('1 picker models get only a short placeholder prompt', result.stdout)
        self.assertEqual(self.server.state['requests'], [])

    def test_local_names_every_mode(self):
        self.assertIn('Mode: built-in', self.invoke('local').stdout)
        self.config.write_text('model_catalog_json = "/old/catalog.json"\n' + self.config.read_text())
        self.assertIn('Mode: pinned elsewhere', self.invoke('local').stdout)
        self.config.write_text(self.config.read_text().split('\n', 1)[1])
        self.invoke('factory', '--no-daemon-restart')
        self.assertIn('Mode: factory', self.invoke('local').stdout)
        self.invoke('pin', '--no-daemon-restart')
        self.assertIn('Mode: pinned', self.invoke('local').stdout)

    def test_local_marks_filled_prompts_in_a_pinned_list(self):
        self.realistic_bundle()
        self.use_dynamic_discovery([self.stub_model('claude-opus-5-5')])
        self.invoke('pin', '--no-daemon-restart')
        result = self.invoke('local')
        line = next(line for line in result.stdout.splitlines() if line.startswith('claude-opus-5-5'))
        self.assertEqual(line.split()[1:], ['list', 'filled'])

    def test_proxy_shows_the_provider_list_with_its_own_visibility(self):
        result = self.invoke('proxy')
        self.assertTrue(result.stdout.startswith('Mode: built-in.'), result.stdout)
        self.assertIn('Provider: "proxy"', result.stdout)
        rows = {line.split()[0]: line.split()[1] for line in result.stdout.splitlines()
                if line.split() and line.split()[0] in {m['slug'] for m in self.models}}
        self.assertEqual(rows, {m['slug']: m['visibility'] for m in self.models})
        self.assertIn(f'{len(self.models)} models advertised.', result.stdout)
        self.assertTrue(all(h.get('Authorization') == 'Bearer test-secret-only' for _, h in self.server.state['requests']))

    def test_proxy_marks_models_without_codex_metadata(self):
        self.server.state['catalog'] = copy.deepcopy(self.server.state['listing'])
        result = self.invoke('proxy')
        self.assertIn(f'{len(self.models)} have no Codex metadata', result.stdout)

    def test_diff_lines_up_codex_proxy_and_factory(self):
        self.use_bundle([self.prompt_model('coding-alias'), self.prompt_model('factory-only')])
        self.use_dynamic_discovery([self.prompt_model('coding-alias'), self.stub_model('glm-5.4')])
        self.server.state['listing']['data'].append({'id': 'proxy-only'})
        result = self.invoke('diff')
        rows = {line.split()[0]: line.split()[1:] for line in result.stdout.splitlines()
                if line.split() and line.split()[0] in ('coding-alias', 'glm-5.4', 'proxy-only', 'factory-only')}
        self.assertEqual(rows['coding-alias'], ['list', 'list', 'list', 'full'])
        self.assertEqual(rows['glm-5.4'], ['list', 'list', '-', 'short', '(30', 'chars)'])
        self.assertEqual(rows['proxy-only'], ['-', 'yes', '-', '-'])
        self.assertEqual(rows['factory-only'], ['-', '-', 'list', '-'])
        self.assertIn('In the proxy, not loaded by Codex: 1', result.stdout)
        self.assertIn('Loaded by Codex, not in the proxy: 0', result.stdout)
        self.assertIn('Built into Codex, not in the proxy: 1', result.stdout)
        self.assertIn('short placeholder prompt: 1', result.stdout)

    # --- pin -----------------------------------------------------------------

    def test_pin_preserves_metadata_and_unrelated_config(self):
        before = tomllib.loads(self.config.read_text())
        self.invoke('pin')
        catalog = json.loads(self.catalog.read_text())
        expected = copy.deepcopy(self.models)
        for model in expected:
            model['visibility'] = 'list' if model['slug'] in ('coding-alias', 'vendor/GLM-5', 'deepseek-v4') else 'hide'
            model['supported_in_api'] = True
        self.assertEqual({m['slug']: m for m in catalog['models']}, {m['slug']: m for m in expected})
        self.assertEqual(catalog['revision'], 'fixture')
        after = tomllib.loads(self.config.read_text())
        self.assertEqual(after.pop('model_catalog_json'), str(self.catalog))
        self.assertEqual(after, before)
        self.assertIn(f'model_catalog_json = "{self.catalog}" # managed by codex-model-picker-policy', self.config.read_text())
        self.assertEqual(self.catalog.stat().st_mode & 0o777, 0o600)
        requests = self.server.state['requests']
        self.assertEqual([p for p, _ in requests], ['/v1/models', '/v1/models?client_version=test'])
        self.assertTrue(all(h.get('Authorization') == 'Bearer test-secret-only' for _, h in requests))

    def test_repeated_pin_changes_nothing_and_skips_the_daemon(self):
        self.realistic_bundle()
        self.use_dynamic_discovery([self.stub_model('claude-opus-5-5')])
        self.invoke('pin', '--no-daemon-restart')
        files = sorted(self.home.iterdir())
        written = self.catalog.stat().st_mtime_ns
        log = Path(self.temp.name) / 'daemon.log'
        self.env.update(CODEX_POLICY_DAEMON_STATUS='running', CODEX_POLICY_DAEMON_LOG=str(log))
        result = self.invoke('pin')
        self.assertIn('Already up to date', result.stdout)
        self.assertEqual(self.catalog.stat().st_mtime_ns, written)
        self.assertEqual(sorted(self.home.iterdir()), files)
        self.assertFalse(log.exists())
        self.server.state['listing']['data'].append({'id': 'new-model'})
        self.invoke('pin')
        self.assertIn('new-model', self.catalog.read_text())
        self.assertEqual(log.read_text(), 'restart\n')

    def test_pin_dry_run_leaves_everything_untouched(self):
        before = self.config.read_bytes()
        result = self.invoke('pin', '--dry-run')
        self.assertIn('Dry run: no files changed.', result.stdout)
        self.assertIn('Added: ["coding-alias"', result.stdout)
        self.assertEqual(self.config.read_bytes(), before)
        self.assertEqual(list(self.home.iterdir()), [self.config])

    def test_placeholder_prompts_get_the_bundled_prompt_for_their_tool_setup(self):
        code_mode, direct = self.realistic_bundle()
        gpt = self.prompt_model('gpt-code-mode', 'Provider GPT prompt. ' * 200, tool_mode='code_mode_only')
        self.use_dynamic_discovery([gpt, self.stub_model('claude-opus-5-5'), self.stub_model('glm-5.4'), self.stub_model('gpt-image-9')])
        self.server.state['listing']['data'].append({'id': 'unknown-model'})
        result = self.invoke('pin')
        catalog = json.loads(self.catalog.read_text())
        models = {m['slug']: m for m in catalog['models']}
        expected = direct['base_instructions'].replace(' based on GPT-5', '', 1)
        self.assertTrue(expected.startswith('You are Codex, a coding agent. Direct tools.'))
        for slug in ('claude-opus-5-5', 'glm-5.4', 'unknown-model'):
            self.assertEqual(models[slug]['model_messages']['instructions_template'], expected, slug)
            self.assertEqual(models[slug]['base_instructions'], expected, slug)
        self.assertIsNone(models['claude-opus-5-5']['model_messages']['approvals'])
        self.assertEqual(models['claude-opus-5-5']['context_window'], 1000000)
        self.assertEqual(models['gpt-code-mode']['base_instructions'], gpt['base_instructions'])
        self.assertEqual(models['gpt-image-9']['base_instructions'], 'You are Codex, a coding agent.')
        self.assertEqual(catalog['_model_picker']['filled_prompts'],
                         {'codex_version': 'test', 'from': {'gpt-direct': ['claude-opus-5-5', 'glm-5.4', 'unknown-model']}})
        self.assertIn('3 models had a placeholder prompt; they now use the gpt-direct prompt from Codex test.', result.stdout)

    def test_standard_only_proxy_accepts_new_models_without_invented_capabilities(self):
        self.server.state['listing'] = {'data': [{'id': 'new-coding-model'}, {'id': 'gpt-image-9'},
                                               {'id': 'deepseek-v4'}, {'id': 'gpt-5.6-sol'}]}
        self.server.state['catalog'] = copy.deepcopy(self.server.state['listing'])
        self.invoke('pin')
        result = json.loads(self.catalog.read_text())
        models = {m['slug']: m for m in result['models']}
        self.assertEqual(set(models), {'new-coding-model', 'gpt-image-9', 'deepseek-v4', 'gpt-5.6-sol'})
        self.assertEqual(models['new-coding-model']['visibility'], 'list')
        self.assertEqual(models['deepseek-v4']['visibility'], 'list')
        self.assertEqual(models['gpt-image-9']['visibility'], 'hide')
        generic = models['new-coding-model']
        self.assertFalse(generic.get('context_window'))
        self.assertFalse(generic.get('supported_reasoning_levels'))
        self.assertEqual(generic.get('input_modalities'), ['text'])
        self.assertEqual(models['gpt-5.6-sol']['description'], 'normal')
        self.assertEqual(result['_model_picker']['generic_models'], ['deepseek-v4', 'gpt-image-9', 'new-coding-model'])

    def test_unsupported_rich_endpoint_falls_back(self):
        for status in (400, 404, 405, 422, 501):
            with self.subTest(status=status):
                self.server.state['rich_status'] = status
                self.server.state['catalog'] = b'extension unsupported'
                self.invoke('pin', '--no-daemon-restart')
                models = json.loads(self.catalog.read_text())['models']
                self.assertEqual({m['slug'] for m in models}, {m['slug'] for m in self.models})

    def test_inventory_is_authoritative_over_partial_rich_metadata(self):
        rich = copy.deepcopy(self.models[0])
        self.server.state['catalog']['models'] = [rich, {'slug': 'stale-not-in-inventory'}]
        self.invoke('pin')
        models = {m['slug']: m for m in json.loads(self.catalog.read_text())['models']}
        self.assertEqual(set(models), {m['slug'] for m in self.models})
        self.assertEqual(models['coding-alias']['context_window'], 123456)
        self.assertEqual(models['vendor/GLM-5']['visibility'], 'list')

    def test_direct_rich_catalog_is_supported(self):
        self.server.state['listing'] = copy.deepcopy(self.server.state['catalog'])
        self.invoke('pin')
        models = {m['slug']: m for m in json.loads(self.catalog.read_text())['models']}
        self.assertEqual(set(models), {m['slug'] for m in self.models})
        self.assertEqual(models['coding-alias']['context_window'], 123456)

    def test_exclusions_are_case_insensitive_and_saved(self):
        self.invoke('pin', '--exclude', '*GLM*', '--exclude', 'DEEPSEEK-*')
        result = json.loads(self.catalog.read_text())
        models = {m['slug']: m for m in result['models']}
        self.assertEqual(models['vendor/GLM-5']['visibility'], 'hide')
        self.assertEqual(models['deepseek-v4']['visibility'], 'hide')
        self.assertEqual(models['coding-alias']['visibility'], 'list')
        self.assertEqual(result['_model_picker']['exclude'], ['*GLM*', 'DEEPSEEK-*'])
        self.server.state['listing']['data'].append({'id': 'new-model'})
        self.invoke('pin')
        models = {m['slug']: m for m in json.loads(self.catalog.read_text())['models']}
        self.assertEqual(models['vendor/GLM-5']['visibility'], 'hide')
        self.invoke('pin', '--clear-exclusions')
        models = {m['slug']: m for m in json.loads(self.catalog.read_text())['models']}
        self.assertEqual(models['vendor/GLM-5']['visibility'], 'list')
        self.assertEqual(models['gpt-image-2.5']['visibility'], 'hide')

    def test_non_chat_entries_are_hidden_but_multimodal_coding_is_visible(self):
        ids = ['text-embedding-3-large', 'whisper-1', 'tts-1', 'omni-moderation-latest',
               'gpt-realtime', 'vendor/rerank-v3', 'sora-2', 'vision-coder']
        entries = [{'id': slug} for slug in ids]
        entries[-1]['input_modalities'] = ['text', 'image', 'audio']
        entries.append({'id': 'speech-alias', 'output_modalities': ['audio']})
        entries.append({'id': 'vector-alias', 'model_specialty': 'embedding'})
        self.server.state['listing'] = self.server.state['catalog'] = {'data': entries}
        self.invoke('pin')
        models = json.loads(self.catalog.read_text())['models']
        self.assertEqual([m['slug'] for m in models if m['visibility'] == 'list'], ['vision-coder'])

    def test_rich_catalog_keeps_inventory_image_evidence(self):
        self.server.state['listing'] = {'data': [{'id': 'render-alias', 'output_modalities': ['image']}]}
        self.server.state['catalog'] = {'models': [{'slug': 'render-alias'}]}
        self.invoke('pin')
        self.assertEqual(json.loads(self.catalog.read_text())['models'][0]['visibility'], 'hide')

    def test_inventory_order_is_stable(self):
        self.invoke('pin')
        first = self.catalog.read_bytes()
        self.server.state['listing']['data'].reverse()
        self.invoke('pin')
        self.assertEqual(self.catalog.read_bytes(), first)

    def test_invalid_responses_preserve_existing_files(self):
        original = copy.deepcopy(self.server.state)
        cases = [
            {'listing': {'data': []}},
            {'listing': {'data': [{'id': ''}]}},
            {'listing': {'data': [{'id': 'x'}, {'id': 'x'}]}},
            {'listing': {'data': [{'id': 'x'}], 'has_more': True}},
            {'listing': b'<html>not JSON</html>'},
            {'catalog': {'models': []}},
            {'catalog': {'models': [{'slug': 'coding-alias'}, {'slug': 'coding-alias'}]}},
            {'status': 401, 'listing': b'test-secret-only'},
            {'rich_status': 503, 'catalog': b'test-secret-only'},
            {'rich_status': 401, 'catalog': b'test-secret-only'},
            {'catalog': b'not JSON'},
            {'catalog': {'unexpected': []}},
            {'status': 302},
        ]
        before = self.config.read_bytes()
        previous = '{"models": [{"slug": "previous", "visibility": "list"}]}'
        self.catalog.write_text(previous)
        for case in cases:
            with self.subTest(case=list(case)):
                self.server.state = {**copy.deepcopy(original), **case}
                self.invoke('pin', ok=False)
                self.assertEqual(self.catalog.read_text(), previous)
                self.assertEqual(self.config.read_bytes(), before)
                self.assertEqual(len(list(self.home.iterdir())), 2)
                self.assertFalse(any(path == '/redirected' for path, _ in self.server.state['requests']))

    def test_codex_rejection_keeps_previous_files(self):
        previous = '{"models": [{"slug": "previous", "visibility": "list"}]}'
        self.catalog.write_text(previous)
        self.env['CODEX_POLICY_REJECT_CATALOG'] = '1'
        before = self.config.read_bytes()
        for command in ('pin', 'factory'):
            with self.subTest(command=command):
                self.invoke(command, ok=False)
                self.assertEqual(self.catalog.read_text(), previous)
                self.assertEqual(self.config.read_bytes(), before)

    def test_config_multiline_value_is_not_corrupted(self):
        original = self.config.read_text()
        self.config.write_text('note = """\nmodel_catalog_json = "not a setting"\n"""\n' + original)
        before = self.config.read_bytes()
        self.invoke('pin', ok=False)
        self.assertEqual(self.config.read_bytes(), before)
        self.assertFalse(self.catalog.exists())

    def test_conflicting_catalog_override_is_refused(self):
        before = self.config.read_bytes()
        for command in ('pin', 'factory', 'live'):
            with self.subTest(command=command):
                self.invoke(command, '-c', 'model_catalog_json="/other/catalog.json"', ok=False)
                self.assertEqual(self.config.read_bytes(), before)
                self.assertFalse(self.catalog.exists())
        self.assertEqual(self.server.state['requests'], [])

    # --- factory and live ----------------------------------------------------

    def test_factory_restores_bundled_models_and_preserves_provider(self):
        self.config.write_text('model_reasoning_effort = "low"\n' + self.config.read_text())
        before = tomllib.loads(self.config.read_text())
        auth = self.home / 'auth.json'
        auth.write_text('{"auth_mode": "chatgpt", "tokens": {"fixture": "unchanged"}}')
        auth_before = auth.read_bytes()
        self.invoke('pin', '--exclude', '*glm*')
        cache = self.home / 'models_cache.json'
        cache.write_text('{"models": [{"slug": "old-proxy-model"}]}')
        self.server.state['requests'].clear()
        result = self.invoke('factory')
        after = tomllib.loads(self.config.read_text())
        after.pop('model_catalog_json')
        self.assertEqual(after, before)
        self.assertEqual(auth.read_bytes(), auth_before)
        bundled = json.loads((ROOT / 'tests/fixtures/live-catalog.json').read_text())
        saved = json.loads(self.catalog.read_text())
        self.assertEqual(saved['models'], bundled['models'])
        self.assertEqual(saved['_model_picker'], {'source': 'bundled', 'exclude': []})
        self.assertFalse(cache.exists())
        self.assertEqual(len(list(self.home.glob('model-catalog.json.bak.*'))), 1)
        self.assertEqual(self.server.state['requests'], [])
        self.assertIn('Restart Codex', result.stdout)

    def test_factory_dry_run_changes_nothing(self):
        before = self.config.read_bytes()
        cache = self.home / 'models_cache.json'
        cache.write_text('old cache')
        self.invoke('factory', '--dry-run')
        self.assertEqual(self.config.read_bytes(), before)
        self.assertEqual(cache.read_text(), 'old cache')
        self.assertEqual(sorted(p.name for p in self.home.iterdir()), ['config.toml', 'models_cache.json'])

    def test_live_removes_only_the_managed_pin_and_clears_the_cache(self):
        self.use_dynamic_discovery([self.prompt_model('coding-alias')])
        original = self.config.read_text()
        self.invoke('pin', '--no-daemon-restart')
        cache = self.home / 'models_cache.json'
        cache.write_text('old cache')
        result = self.invoke('live')
        self.assertEqual(self.config.read_text(), original)
        self.assertFalse(cache.exists())
        self.assertEqual([p.read_text() for p in self.home.glob('models_cache.json.bak.*')], ['old cache'])
        self.assertIn('Codex now reads the model list from provider "proxy"', result.stdout)
        backups = sorted(self.home.glob('config.toml.bak.*'))
        self.assertEqual(len(backups), 2)  # One from pin, one from live.
        self.invoke('live')
        self.assertEqual(self.config.read_text(), original)
        self.assertEqual(sorted(self.home.glob('config.toml.bak.*')), backups)
        self.assertIn('Mode: live', self.invoke('local').stdout)

    def test_live_leaves_a_foreign_pin_and_says_so(self):
        self.config.write_text('model_catalog_json = "/old/catalog.json"\n' + self.config.read_text())
        before = self.config.read_bytes()
        result = self.invoke('live')
        self.assertEqual(self.config.read_bytes(), before)
        self.assertIn('model_catalog_json still points to "/old/catalog.json". `live` removes only', result.stdout)

    def test_live_without_model_catalog_url_explains_built_in_mode(self):
        result = self.invoke('live')
        self.assertIn('provider "proxy" has no model_catalog_url', result.stdout)

    def test_disabled_discovery_is_named_as_the_reason_for_built_in_mode(self):
        self.use_dynamic_discovery([self.prompt_model('coding-alias')])
        self.config.write_text(self.config.read_text() + '\n[features]\napi_key_model_discovery = false\n')
        self.assertIn('because api_key_model_discovery is off', self.invoke('local').stdout)
        self.assertIn('because api_key_model_discovery is off', self.invoke('live').stdout)

    # --- daemon --------------------------------------------------------------

    def test_switches_restart_a_running_daemon(self):
        log = self.home / 'daemon-restarts.log'
        self.env['CODEX_POLICY_DAEMON_STATUS'] = 'running'
        self.env['CODEX_POLICY_DAEMON_LOG'] = str(log)
        result = self.invoke('pin')
        self.assertIn('Restarted the local app-server daemon', result.stdout)
        self.invoke('factory')
        self.invoke('live')
        self.assertEqual(log.read_text(), 'restart\nrestart\nrestart\n')

    def test_no_daemon_restart_leaves_running_daemon_alone(self):
        log = self.home / 'daemon-restarts.log'
        self.env['CODEX_POLICY_DAEMON_STATUS'] = 'running'
        self.env['CODEX_POLICY_DAEMON_LOG'] = str(log)
        result = self.invoke('pin', '--no-daemon-restart')
        self.assertIn('Restart Codex', result.stdout)
        self.assertFalse(log.exists())

    def test_stopped_daemon_keeps_restart_instruction(self):
        self.env['CODEX_POLICY_DAEMON_STATUS'] = 'stopped'
        self.assertIn('Restart Codex', self.invoke('pin').stdout)

    def test_daemon_restart_failure_is_reported_without_failing(self):
        self.env['CODEX_POLICY_DAEMON_STATUS'] = 'running'
        self.env['CODEX_POLICY_DAEMON_RESTART_FAILS'] = '1'
        self.assertIn('Could not restart the local app-server daemon', self.invoke('pin').stderr)

    # --- connection and configuration ----------------------------------------

    def test_environment_auth_and_headers(self):
        self.env['TEST_PROXY_KEY'] = 'env-test-key'
        self.env['TEST_ROUTING'] = 'fixture-route'
        self.config.write_text(self.config.read_text() + '\nenv_key = "TEST_PROXY_KEY"\n'
                               '[model_providers.proxy.http_headers]\nX-Static = "fixture"\n'
                               '[model_providers.proxy.env_http_headers]\nX-Route = "TEST_ROUTING"\n')
        self.invoke('proxy')
        for _, headers in self.server.state['requests']:
            self.assertEqual(headers['Authorization'], 'Bearer env-test-key')
            self.assertEqual(headers['X-Static'], 'fixture')
            self.assertEqual(headers['X-Route'], 'fixture-route')

    def test_missing_key_fails_before_network(self):
        self.env.pop('UNSET_PROXY_TEST_KEY', None)
        self.config.write_text(self.config.read_text() + 'env_key = "UNSET_PROXY_TEST_KEY"\n')
        result = self.invoke('proxy', ok=False)
        self.assertIn('environment variable is unset', result.stderr)
        self.assertEqual(self.server.state['requests'], [])

    def test_missing_optional_environment_header_is_omitted(self):
        self.env.pop('UNSET_OPTIONAL_ROUTING_HEADER', None)
        self.config.write_text(self.config.read_text() +
                               '\n[model_providers.proxy.env_http_headers]\nX-Optional = "UNSET_OPTIONAL_ROUTING_HEADER"\n')
        self.invoke('proxy')
        self.assertTrue(all('X-Optional' not in h for _, h in self.server.state['requests']))

    def test_provider_query_parameters_are_preserved(self):
        self.config.write_text(self.config.read_text() +
                               '\n[model_providers.proxy.query_params]\napi-version = "2026-01"\nroute = "a b"\n')
        self.invoke('proxy')
        requests = self.server.state['requests']
        self.assertEqual(len(requests), 2)
        for path, _ in requests:
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(path).query)
            self.assertEqual(query['api-version'], ['2026-01'])
            self.assertEqual(query['route'], ['a b'])
        self.assertEqual(urllib.parse.parse_qs(urllib.parse.urlsplit(requests[1][0]).query)['client_version'], ['test'])

    def test_model_catalog_url_is_fetched_exactly(self):
        self.config.write_text(self.config.read_text().replace(
            'wire_api = "responses"\n', f'wire_api = "responses"\nmodel_catalog_url = "{self.url}/catalog/all"\n'))
        self.invoke('proxy')
        self.assertEqual(self.server.state['requests'][0][0], '/catalog/all')

    def test_base_url_gets_one_models_suffix(self):
        for base in (self.url, self.url + '/v1/models/'):
            with self.subTest(base=base):
                self.server.state['requests'].clear()
                self.config.write_text(self.config.read_text().replace(f'base_url = "{self.url}/v1"', f'base_url = "{base}"'))
                self.invoke('proxy')
                self.assertEqual(self.server.state['requests'][0][0], '/v1/models')
                self.config.write_text(self.config.read_text().replace(f'base_url = "{base}"', f'base_url = "{self.url}/v1"'))

    def test_built_in_openai_url_override_is_used(self):
        self.config.write_text(f'openai_base_url = "{self.url}/v1"\n')
        self.env['OPENAI_API_KEY'] = 'fixture-openai-key'
        self.invoke('proxy')
        self.assertEqual(len(self.server.state['requests']), 2)
        self.assertTrue(all(h['Authorization'] == 'Bearer fixture-openai-key' for _, h in self.server.state['requests']))

    def test_no_endpoint_is_a_clear_error(self):
        self.config.write_text('model = "x"\n')
        result = self.invoke('proxy', ok=False)
        self.assertIn('has no base_url or model_catalog_url', result.stderr)

    def test_invalid_urls_and_timeouts_fail_without_writes(self):
        for base in ('ftp://example.com', self.url + '?key=secret', 'https://user:secret@example.com'):
            with self.subTest(base=base):
                self.config.write_text(f'model_provider = "p"\n[model_providers.p]\nbase_url = "{base}"\n')
                self.invoke('pin', ok=False)
        for timeout in ('nan', '0'):
            self.invoke('pin', '--timeout', timeout, ok=False)
        self.assertFalse(self.catalog.exists())
        self.assertEqual(self.server.state['requests'], [])

    def test_file_profile_merges_provider_and_pins_only_the_profile(self):
        profile = self.home / 'work.config.toml'
        self.config.write_text(self.config.read_text().replace('model_provider = "proxy"', 'model_provider = "inactive"'))
        profile.write_text('model_provider = "proxy"\n[model_providers.proxy.http_headers]\nX-Profile = "work"\n')
        before = self.config.read_bytes()
        self.invoke('pin', '--profile', 'work')
        self.assertEqual(self.config.read_bytes(), before)
        path = self.home / 'model-catalog-work.json'
        self.assertTrue(path.exists())
        self.assertFalse(self.catalog.exists())
        self.assertEqual(tomllib.loads(profile.read_text())['model_catalog_json'], str(path))
        for _, headers in self.server.state['requests']:
            self.assertEqual(headers['X-Profile'], 'work')
            self.assertEqual(headers['Authorization'], 'Bearer test-secret-only')
        self.assertIn('Mode: pinned', self.invoke('local', '--profile', 'work').stdout)

    def test_invalid_profiles_fail_before_network(self):
        for name in ('missing', '../escape', 'work/name'):
            with self.subTest(name=name):
                self.invoke('pin', '--profile', name, ok=False)
        self.assertEqual(self.server.state['requests'], [])
        self.assertFalse(self.catalog.exists())

    def test_legacy_inline_profiles_need_migration(self):
        self.config.write_text('profile = "work"\n' + self.config.read_text() +
                               '\n[profiles.work]\nmodel_provider = "proxy"\n')
        self.invoke('proxy', ok=False)
        self.assertEqual(self.server.state['requests'], [])

    def test_config_overrides_select_provider_and_nested_values(self):
        self.config.write_text(self.config.read_text().replace('model_provider = "proxy"', 'model_provider = "inactive"'))
        self.invoke('proxy', '-c', 'model_provider=proxy', '--config',
                    'model_providers.proxy.http_headers={"X-Override"="selected"}')
        for _, headers in self.server.state['requests']:
            self.assertEqual(headers['X-Override'], 'selected')
        self.assertIn('model_provider = "inactive"', self.config.read_text())


if __name__ == '__main__':
    unittest.main()
