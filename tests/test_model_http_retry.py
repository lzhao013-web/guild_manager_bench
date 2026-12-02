"""通过默认 HTTP 传输验证同一步骤的重发，不访问外部服务。"""
from email.utils import formatdate
from http.client import IncompleteRead, RemoteDisconnected
import io
import json
import socket
import ssl
from urllib.error import HTTPError, URLError

import pytest

from guild_manager_bench.bench.llm import (
    AnthropicMessagesAgent, AnthropicMessagesConfig, GoogleGenerateContentAgent, GoogleGenerateContentConfig,
    OpenAIChatCompletionsAgent, OpenAIChatCompletionsConfig, OpenAIResponsesAgent, OpenAIResponsesConfig,
    run_llm_turn,
)
from guild_manager_bench.bench.llm.openai_compat import OpenAICompatibleError
from guild_manager_bench.bench.llm.tools import GuildManagerTools


@pytest.fixture
def wire(monkeypatch):
    requests, sleeps = [], []
    monkeypatch.setattr('time.sleep', sleeps.append)

    def serve(*responses):
        replies = iter(responses)

        def urlopen(request, timeout):
            requests.append((request.full_url, request.header_items(), request.data))
            reply = next(replies)
            if isinstance(reply, BaseException):
                raise reply
            return io.BytesIO(reply) if isinstance(reply, bytes) else reply

        monkeypatch.setattr('urllib.request.urlopen', urlopen)
        return requests, sleeps
    return serve


def http_error(status, detail='gateway error', retry_after=None):
    return HTTPError('https://model.test', status, 'error', {'Retry-After': retry_after}, io.BytesIO(detail.encode()))


def sse(*events):
    return b''.join(b'data: ' + json.dumps(event).encode() + b'\n\n' for event in events)


def chat():
    return OpenAIChatCompletionsAgent(OpenAIChatCompletionsConfig(model='m'))


@pytest.mark.parametrize('client,config,native,terminal', [
    (OpenAIChatCompletionsAgent, OpenAIChatCompletionsConfig, {'choices': [{'message': {'content': 'ok'}}]},
     {'choices': [{'delta': {'content': 'ok'}, 'finish_reason': 'stop'}]}),
    (OpenAIResponsesAgent, OpenAIResponsesConfig, {'output_text': 'ok'},
     {'type': 'response.completed', 'response': {'output_text': 'ok'}}),
    (AnthropicMessagesAgent, AnthropicMessagesConfig, {'content': [{'type': 'text', 'text': 'ok'}]},
     {'type': 'message_stop'}),
    (GoogleGenerateContentAgent, GoogleGenerateContentConfig, {'candidates': [{'content': {'parts': [{'text': 'ok'}]}}]},
     {'candidates': [{'content': {'parts': [{'text': 'ok'}]}, 'finishReason': 'STOP'}]}),
])
@pytest.mark.parametrize('stream', [False, True])
def test_each_provider_retries_the_same_request(wire, client, config, native, terminal, stream):
    body = sse(terminal) if stream else json.dumps(native).encode()
    requests, sleeps = wire(http_error(503, 'auth_unavailable', '7'), body)
    agent = client(config(model='m'))
    events = []
    response = (agent.respond_stream if stream else agent.respond)(messages=[], tools=[], event_sink=events.append)
    assert len(requests) == 2 and requests[0] == requests[1]
    assert sleeps == [7] and events[0]['scope'] == 'model_request'
    assert events[0]['reason'] == 'HTTP 503' and events[0]['retry_count'] == 1
    assert response.text == ('' if stream and client is AnthropicMessagesAgent else 'ok')


@pytest.mark.parametrize('failure', [
    RemoteDisconnected('no response'), URLError(socket.gaierror(socket.EAI_AGAIN, 'temporary DNS failure')),
    ConnectionResetError('connection reset'), TimeoutError('read timed out'), IncompleteRead(b'incomplete'),
    *(http_error(status) for status in (408, 429, 500, 502, 504)),
])
def test_transient_errors_recover_with_backoff(wire, failure):
    class LostBody(io.BytesIO):
        def read(self):
            raise IncompleteRead(b'not the final JSON')

    requests, sleeps = wire(failure, LostBody(), b'{"choices":[{"message":{"content":"ok"}}]}')
    assert chat().respond(messages=[], tools=[]).text == 'ok'
    assert requests[0] == requests[1] == requests[2]
    assert 5 <= sleeps[0] <= 6.3 and 10 <= sleeps[1] <= 12.5


@pytest.mark.parametrize('failure, expected', [
    (http_error(401), 'HTTP 401: gateway error'), (http_error(403), 'HTTP 403'), (http_error(400), 'HTTP 400'),
    (URLError(ssl.SSLCertVerificationError('invalid certificate')), 'invalid certificate'),
    (URLError(socket.gaierror(socket.EAI_NONAME, 'unknown host')), 'unknown host'),
    (b'{broken}', 'not valid JSON'),
])
def test_permanent_error_not_retried(wire, failure, expected):
    requests, sleeps = wire(failure)
    with pytest.raises(OpenAICompatibleError, match=expected):
        chat().respond(messages=[], tools=[])
    assert len(requests) == 1 and not sleeps


def test_stream_error_frames_use_codes_not_error_message_text(wire):
    def stream_error(code):
        return sse({'error': {'code': code, 'message': 'same gateway message'}})

    requests, sleeps = wire(stream_error('rate_limit_exceeded'), stream_error('invalid_api_key'))
    with pytest.raises(OpenAICompatibleError, match='same gateway message'):
        chat().respond_stream(messages=[], tools=[])
    assert len(requests) == 2 and len(sleeps) == 1


def test_retry_limits_preserve_last_error(wire):
    requests, sleeps = wire(*(http_error(503, f'upstream {i}', 'invalid date') for i in range(5)))
    with pytest.raises(OpenAICompatibleError, match='HTTP 503: upstream 4'):
        chat().respond_stream(messages=[], tools=[])
    assert len(requests) == 5 and len(sleeps) == 4


def test_retry_after_date_and_cumulative_wait_limit(wire, monkeypatch):
    monkeypatch.setattr('time.time', lambda: 1000)
    requests, sleeps = wire(http_error(429, retry_after=formatdate(1090, usegmt=True)), http_error(503, 'still busy', '31'))
    with pytest.raises(OpenAICompatibleError, match='HTTP 503: still busy'):
        chat().respond(messages=[], tools=[])
    assert len(requests) == 2 and sleeps == [90]


def test_cancelling_during_backoff_prevents_another_request(wire):
    requests, sleeps = wire(http_error(503))
    agent = chat()

    def cancel(delay):
        raise KeyboardInterrupt

    agent.wait_before_retry = cancel
    with pytest.raises(KeyboardInterrupt):
        agent.respond_stream(messages=[], tools=[])
    assert len(requests) == 1 and not sleeps


def tool_delta(name, arguments, **extra):
    return {'choices': [{'delta': {**extra, 'tool_calls': [{'index': 0, 'id': 'call-' + name,
            'function': {'name': name, 'arguments': json.dumps(arguments)}}]}}]}


@pytest.mark.parametrize('error_on_read', [False, True], ids=['premature-eof', 'connection-reset'])
def test_stream_restarts_only_failed_step_and_executes_only_completed_calls(wire, error_on_read):
    class BrokenStream(io.BytesIO):
        def __iter__(self):
            yield from self.readlines()
            raise ConnectionResetError('reset while reading')

    done = b'data: [DONE]\n\n'
    first = sse(tool_delta('write_memo', {'operations': [{'op': 'add', 'key': 'plan', 'content': 'keep'}]})) + done
    partial = sse(tool_delta('get_inventory', {}, content='discard me', reasoning_content='discard too'))
    last = sse(tool_delta('end_turn', {'hunts': []}, content='complete')) + done
    requests, sleeps = wire(first, BrokenStream(partial) if error_on_read else partial, last)
    events = []
    tools = GuildManagerTools.from_data_dir()
    tools.start_session('network-retry')
    trace = run_llm_turn(chat(), tools, 'network-retry', event_sink=events.append)
    assert trace.status == 'completed' and len(trace.model_responses) == 2
    assert requests[0] != requests[1] == requests[2] and len(sleeps) == 1
    assert [(c.name, c.ok) for c in trace.tool_calls] == [('write_memo', True), ('end_turn', True)]
    assert trace.model_responses[-1].text == 'complete' and not trace.model_responses[-1].assistant_metadata
    assert [e['type'] for e in events].count('model_request') == 2
    assert [e['type'] for e in events].count('retry') == 1
