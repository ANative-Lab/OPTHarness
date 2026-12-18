"""OpenAI Chat Completions representation used by the existing model client."""
from .base import ModelRequest, ProtocolAdapter, ProtocolError


class OpenAIProtocol(ProtocolAdapter):
    def decode_request(self, payload):
        messages = []
        for message in payload['messages']:
            message = dict(message)
            content = message.get('content')
            if isinstance(content, list):
                if any(block.get('type') != 'text' for block in content):
                    raise ProtocolError('Only text content is supported')
                message['content'] = '\n'.join(block['text'] for block in content)
            messages.append(message)
        return ModelRequest(messages, payload.get('tools', []),
                            payload.get('tool_choice'), payload.get('stop', []),
                            payload.get('stream', False))

    def encode_request(self, request):
        result = {'messages': request.messages}
        if request.tools:
            result['tools'] = request.tools
        if request.tool_choice is not None:
            result['tool_choice'] = request.tool_choice
        if request.stop:
            result['stop'] = request.stop
        return result

    def decode_response(self, payload):
        if 'choices' in payload:
            return payload['choices'][0]['message']
        if payload.get('role') == 'assistant':
            return payload
        raise ProtocolError('Expected an OpenAI assistant message')

    def encode_response(self, message, usage, model):
        return {'id': 'chatcmpl-optharness', 'object': 'chat.completion', 'model': model, 'choices': [{'index': 0, 'message': message,
                'finish_reason': 'tool_calls' if message.get('tool_calls') else 'stop'}],
                'usage': {'prompt_tokens': usage.input_tokens,
                          'completion_tokens': usage.output_tokens}}

    def stream_response(self, response):
        message = response['choices'][0]['message']
        base = {'id': response['id'], 'object': 'chat.completion.chunk', 'model': response['model']}
        yield {**base, 'choices': [{'index': 0, 'delta': {'role': 'assistant'}, 'finish_reason': None}]}
        if message.get('content'):
            yield {**base, 'choices': [{'index': 0, 'delta': {'content': message['content']}, 'finish_reason': None}]}
        for index, call in enumerate(message.get('tool_calls', [])):
            yield {**base, 'choices': [{'index': 0, 'delta': {'tool_calls': [{**call, 'index': index}]}, 'finish_reason': None}]}
        yield {**base, 'choices': [{'index': 0, 'delta': {}, 'finish_reason': response['choices'][0]['finish_reason']}], 'usage': response['usage']}
