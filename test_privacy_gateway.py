import json
import unittest
from unittest.mock import Mock, patch

import privacy_gateway as gateway


PRIVATE = (
    'For project Orchid Lantern, at C:\\synthetic\\orchid\\worker.py, '
    'with password=synthetic-only and owner vivian@example.test, '
    'how can two Python workers avoid processing the same database job?'
)
GENERAL = 'How can two Python workers avoid processing the same database job?'


def abstraction(question=GENERAL):
    return json.dumps({'question': question})


class PrivacyGatewayTests(unittest.TestCase):
    def setUp(self):
        patcher = patch.object(gateway, '_local_completion')
        self.complete = patcher.start()
        self.addCleanup(patcher.stop)
        self.complete.side_effect = [abstraction(), 'PASS']

    def test_local_model_selection_and_review(self):
        for target in gateway.MODELS:
            with self.subTest(target=target):
                self.complete.reset_mock()
                self.complete.side_effect = [abstraction(), 'PASS']
                review = gateway.prepare_review(PRIVATE, target)
                self.assertEqual(review.original, PRIVATE)
                self.assertEqual(review.abstracted, GENERAL)
                first, second = self.complete.call_args_list
                self.assertEqual(first.args[0], gateway.MODELS[target])
                self.assertEqual(second.args[0], gateway.MODELS[target])
                self.assertEqual(first.args[2], {'original': PRIVATE})
                self.assertEqual(second.args[2], {'original': PRIVATE, 'candidate': GENERAL})
                self.assertEqual(first.kwargs['max_tokens'], 256)
                self.assertEqual(second.kwargs['max_tokens'], 128)
                self.assertNotIn(PRIVATE, repr(review))

    def test_comparison_precedes_explicit_approval(self):
        review = gateway.prepare_review(PRIVATE)
        output = []

        def approve(_):
            self.assertEqual([json.loads(line.split(': ', 1)[1]) for line in output],
                             [PRIVATE, GENERAL])
            return 'APPROVE'

        self.assertEqual(review.request_approval(display=output.append, read=approve), GENERAL)
        for response in ('', 'yes', 'approve', 'APPROVE '):
            with self.subTest(response=response), self.assertRaises(gateway.PrivacyBlocked):
                review.request_approval(display=Mock(), read=Mock(return_value=response))
        with self.assertRaisesRegex(gateway.PrivacyBlocked, 'interrupted'):
            review.request_approval(display=Mock(), read=Mock(side_effect=EOFError))

    def test_local_patterns_block_leaks_before_model_inspection(self):
        for leak in ('vivian@example.test', 'password=synthetic-only',
                     'C:\\synthetic\\orchid\\worker.py', '/private/orchid/app.py',
                     'src/worker.py', '192.0.2.10', 'https://projects.example.test/',
                     '```python\nproprietary_call()\n```'):
            with self.subTest(leak=leak):
                self.complete.reset_mock()
                self.complete.side_effect = [abstraction(f'{GENERAL} {leak}'), 'PASS']
                with self.assertRaisesRegex(gateway.PrivacyBlocked, 'potential leak'):
                    gateway.prepare_review(PRIVATE)
                self.assertEqual(self.complete.call_count, 1)

    def test_known_project_name_blocked_case_insensitively(self):
        self.complete.side_effect = [abstraction(f'{GENERAL} ORCHID LANTERN'), 'PASS']
        with self.assertRaisesRegex(gateway.PrivacyBlocked, 'potential leak'):
            gateway.prepare_review(PRIVATE, sensitive_terms=['Orchid Lantern'])

    def test_failed_abstraction_blocks_review(self):
        for result in (RuntimeError(PRIVATE), 'malformed', '{"question": null}',
                       abstraction('  '), abstraction(PRIVATE)):
            with self.subTest(result=type(result)):
                self.complete.reset_mock()
                self.complete.side_effect = [result]
                with self.assertRaisesRegex(gateway.PrivacyBlocked, '^Local abstraction failed'):
                    gateway.prepare_review(PRIVATE)
                self.assertEqual(self.complete.call_count, 1)

    def test_inspection_must_explicitly_pass(self):
        for verdict in ('BLOCK', 'PASS with caveats', '', None, TimeoutError(PRIVATE)):
            with self.subTest(verdict=type(verdict)):
                self.complete.side_effect = [abstraction(), verdict]
                with self.assertRaises(gateway.PrivacyBlocked) as error:
                    gateway.prepare_review(PRIVATE)
                self.assertNotIn(PRIVATE, str(error.exception))

    def test_cli_does_not_offer_approval_when_inspection_blocks(self):
        self.complete.side_effect = [abstraction(), 'BLOCK']
        with patch('sys.argv', ['privacy_gateway.py']), patch('builtins.print') as display:
            with patch('builtins.input', side_effect=[PRIVATE, '.']) as read:
                self.assertEqual(gateway.main(), 1)
        self.assertEqual(read.call_count, 2)
        messages = [call.args[0] for call in display.call_args_list]
        self.assertNotIn(PRIVATE, str(messages))
        self.assertRegex(messages[-2], r'^Inspection: stopped after \d+\.\d{2}s\.$')

    def test_cli_displays_comparison_and_accepts_approval(self):
        with patch('sys.argv', ['privacy_gateway.py', '--target', 'gemma']):
            with patch('builtins.print') as display:
                with patch('builtins.input', side_effect=[PRIVATE, '.', 'APPROVE']) as read:
                    self.assertEqual(gateway.main(), 0)
        self.assertEqual(read.call_count, 3)
        messages = [call.args[0] for call in display.call_args_list]
        self.assertEqual(messages[1::2][:3], [
            'Abstraction: started.', 'Inspection: started.', 'Manual approval: started.',
        ])
        for index, stage in [(2, 'Abstraction'), (4, 'Inspection'), (8, 'Manual approval')]:
            self.assertRegex(messages[index], rf'^{stage}: completed in \d+\.\d{{2}}s\.$')
        self.assertEqual(messages[6:8], [
            'Original (private): ' + json.dumps(PRIVATE),
            'Abstracted: ' + json.dumps(GENERAL),
        ])
        self.assertEqual(messages[-1], 'Abstracted request approved locally.')


class LocalTransportTests(unittest.TestCase):
    @patch.object(gateway.http.client, 'HTTPConnection')
    def test_non_loopback_configuration_is_rejected(self, connect):
        with patch.object(gateway, 'LM_URL', 'http://example.test:1234/v1/chat/completions'):
            with self.assertRaises(gateway.PrivacyBlocked):
                gateway._local_completion(gateway.MODELS['qwen'], 'rewrite',
                                          {'original': PRIVATE}, max_tokens=256)
        connect.assert_not_called()

    @patch.object(gateway.http.client, 'HTTPConnection')
    def test_gemma_checks_capabilities_before_sending_private_input(self, connect):
        model = gateway.MODELS['gemma']
        connection = connect.return_value
        response = connection.getresponse.return_value.__enter__.return_value
        completion = {
            'stats': {'total_output_tokens': 1, 'reasoning_output_tokens': 0},
            'output': [{'type': 'message', 'content': 'PASS'}],
        }
        for status, options, allowed in [(200, ['on', 'off'], True),
                                         (200, ['on'], False),
                                         (200, 'off', False),
                                         (200, None, False),
                                         (302, ['off'], False)]:
            with self.subTest(status=status, options=options):
                connection.reset_mock()
                response.status = status
                response.read.side_effect = [
                    json.dumps({'models': [{
                        'type': 'llm', 'key': model,
                        'capabilities': {'reasoning': {'allowed_options': options}},
                    }]}).encode(),
                    json.dumps(completion).encode(),
                ]
                args = (model, 'inspect', {'original': PRIVATE})
                if allowed:
                    self.assertEqual(gateway._local_completion(*args, max_tokens=128), 'PASS')
                    first, second = connection.request.call_args_list
                    self.assertEqual(first.args, ('GET', '/api/v1/models'))
                    method, path, body, _ = second.args
                    self.assertEqual((method, path), ('POST', '/api/v1/chat'))
                    self.assertEqual(json.loads(body), {
                        'model': model, 'system_prompt': 'inspect',
                        'input': json.dumps({'original': PRIVATE}),
                        'reasoning': 'off', 'max_output_tokens': 128, 'store': False,
                        'temperature': 0, 'stream': False,
                    })
                else:
                    with self.assertRaises(gateway.PrivacyBlocked):
                        gateway._local_completion(*args, max_tokens=128)
                    connection.request.assert_called_once_with('GET', '/api/v1/models')
                connection.close.assert_called_once()

    @patch.object(gateway.http.client, 'HTTPConnection')
    def test_qwen_disables_thinking_and_blocks_incomplete_output(self, connect):
        connection = connect.return_value
        response = connection.getresponse.return_value.__enter__.return_value
        response.status = 200
        for generated, reasoning, allowed in [(1, 0, True), (128, 0, False), (2, 1, False),
                                              (1, None, False), (1, False, False)]:
            with self.subTest(generated=generated, reasoning=reasoning):
                response.read.return_value = json.dumps({
                    'stats': {'total_output_tokens': generated, 'reasoning_output_tokens': reasoning},
                    'output': [{'type': 'message', 'content': 'PASS'}],
                }).encode()
                args = (gateway.MODELS['qwen'], 'inspect', {'original': PRIVATE})
                if allowed:
                    self.assertEqual(gateway._local_completion(*args, max_tokens=128), 'PASS')
                else:
                    with self.assertRaises(gateway.PrivacyBlocked):
                        gateway._local_completion(*args, max_tokens=128)
                method, path, body, _ = connection.request.call_args.args
                self.assertEqual((method, path), ('POST', '/api/v1/chat'))
                self.assertEqual(json.loads(body), {
                    'model': gateway.MODELS['qwen'], 'system_prompt': 'inspect',
                    'input': json.dumps({'original': PRIVATE}),
                    'reasoning': 'off', 'max_output_tokens': 128, 'store': False,
                    'temperature': 0, 'stream': False,
                })
