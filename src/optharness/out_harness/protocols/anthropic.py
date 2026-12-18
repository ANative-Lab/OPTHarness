"""Anthropic Messages ↔ canonical OpenAI-compatible text/tool messages."""
import json
import uuid
from .base import ModelRequest, ProtocolAdapter, ProtocolError


def text_blocks(content):
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        raise ProtocolError('Expected text or a list of content blocks')
    texts = []
    for block in content:
        if block.get('type') != 'text':
            raise ProtocolError(f"Unsupported content block: {block.get('type')}")
        texts.append(block['text'])
    return '\n'.join(texts)


class AnthropicProtocol(ProtocolAdapter):
    def decode_request(self, payload):
        if payload.get('thinking', {}).get('type') not in (None, 'disabled'):
            raise ProtocolError('Extended thinking is not supported by this bridge')
        # Claude Code adds effort automatically. OPTHarness owns model parameters,
        # so this one SDK field is deliberately ignored, never forwarded.
        output_config = payload.get('output_config') or {}
        if not isinstance(output_config, dict) or set(output_config) - {'effort'}:
            raise ProtocolError('Only effort may appear in output_config; it is ignored')
        if payload.get('output_format'):
            raise ProtocolError('output_format is not supported by this bridge')
        messages = []
        if payload.get('system'):
            messages.append({'role': 'system', 'content': text_blocks(payload['system'])})
        for msg in payload['messages']:
            role, content = msg['role'], msg['content']
            # Recent Claude Code versions also emit environment instructions
            # as inline system messages. Preserve their role and order.
            if role == 'system':
                messages.append({'role': role, 'content': text_blocks(content)})
                continue
            if role not in ('user', 'assistant'):
                raise ProtocolError(f'Unsupported message role: {role}')
            if isinstance(content, str):
                messages.append({'role': role, 'content': content})
                continue
            pending = []
            calls = []
            def flush():
                if pending:
                    messages.append({'role': role, 'content': '\n'.join(pending)})
                    pending.clear()
            for block in content:
                kind = block.get('type')
                if kind == 'text':
                    pending.append(block['text'])
                elif kind == 'tool_use' and role == 'assistant':
                    calls.append({'id': block['id'], 'type': 'function',
                                  'function': {'name': block['name'],
                                               'arguments': json.dumps(block['input'], ensure_ascii=False)}})
                elif kind == 'tool_result' and role == 'user':
                    flush()
                    value = text_blocks(block.get('content', ''))
                    if block.get('is_error'):
                        value = 'Tool error:\n' + value
                    messages.append({'role': 'tool', 'tool_call_id': block['tool_use_id'], 'content': value})
                else:
                    raise ProtocolError(f'Unsupported {role} content block: {kind}')
            if calls:
                messages.append({'role': role, 'content': '\n'.join(pending) or None, 'tool_calls': calls})
            else:
                flush()
        tools = []
        for tool in payload.get('tools', []):
            if tool.get('type') not in (None, 'custom'):
                raise ProtocolError(f"Unsupported server tool: {tool.get('type')}")
            tools.append({'type': 'function', 'function': {'name': tool['name'],
                          'description': tool.get('description', ''), 'parameters': tool['input_schema']}})
        choice = payload.get('tool_choice')
        if choice:
            kind = choice['type']
            if kind == 'tool':
                choice = {'type': 'function', 'function': {'name': choice['name']}}
            elif kind in ('auto', 'none', 'any'):
                choice = 'required' if kind == 'any' else kind
            else:
                raise ProtocolError(f'Unsupported tool choice: {kind}')
        return ModelRequest(messages, tools, choice, payload.get('stop_sequences', []), payload.get('stream', False))

    def encode_request(self, request):
        system = []
        messages = []
        for msg in request.messages:
            role = msg['role']
            if role == 'system':
                system.append(msg['content'])
            elif role == 'tool':
                block = {'type': 'tool_result', 'tool_use_id': msg['tool_call_id'], 'content': msg['content']}
                if messages and messages[-1]['role'] == 'user':
                    messages[-1]['content'].append(block)
                else:
                    messages.append({'role': 'user', 'content': [block]})
            else:
                blocks = []
                if msg.get('content'):
                    blocks.append({'type': 'text', 'text': msg['content']})
                for call in msg.get('tool_calls', []):
                    blocks.append({'type': 'tool_use', 'id': call['id'], 'name': call['function']['name'],
                                   'input': json.loads(call['function']['arguments'])})
                messages.append({'role': role, 'content': blocks})
        result = {'system': '\n'.join(system), 'messages': messages, 'stream': request.stream}
        if request.tools:
            result['tools'] = [{'name': t['function']['name'], 'description': t['function'].get('description', ''),
                                'input_schema': t['function']['parameters']} for t in request.tools]
        if request.tool_choice is not None:
            choice = request.tool_choice
            result['tool_choice'] = ({'type': 'tool', 'name': choice['function']['name']} if isinstance(choice, dict)
                                     else {'type': 'any' if choice == 'required' else choice})
        if request.stop:
            result['stop_sequences'] = request.stop
        return result

    def decode_response(self, payload):
        message = {'role': 'assistant', 'content': ''}
        calls = []
        for block in payload['content']:
            if block['type'] == 'text':
                message['content'] += block['text']
            elif block['type'] == 'tool_use':
                calls.append({'id': block['id'], 'type': 'function', 'function': {
                    'name': block['name'], 'arguments': json.dumps(block['input'])}})
            else:
                raise ProtocolError(f"Unsupported response block: {block['type']}")
        if calls:
            message['tool_calls'] = calls
        return message

    def encode_response(self, message, usage, model):
        content = []
        if message.get('content'):
            content.append({'type': 'text', 'text': message['content']})
        for call in message.get('tool_calls', []):
            args = json.loads(call['function']['arguments'])
            if not isinstance(args, dict):
                raise ProtocolError('Tool arguments must be a JSON object')
            content.append({'type': 'tool_use', 'id': call['id'], 'name': call['function']['name'], 'input': args})
        return {'id': 'msg_' + uuid.uuid4().hex, 'type': 'message', 'role': 'assistant',
                'model': model, 'content': content,
                'stop_reason': 'tool_use' if message.get('tool_calls') else 'end_turn', 'stop_sequence': None,
                'usage': {'input_tokens': usage.input_tokens, 'output_tokens': usage.output_tokens}}

    def stream_response(self, response):
        start = {**response, 'content': [], 'stop_reason': None,
                 'usage': {**response['usage'], 'output_tokens': 0}}
        yield {'type': 'message_start', 'message': start}
        for index, block in enumerate(response['content']):
            initial = {**block, **({'text': ''} if block['type'] == 'text' else {'input': {}})}
            yield {'type': 'content_block_start', 'index': index, 'content_block': initial}
            delta = ({'type': 'text_delta', 'text': block['text']} if block['type'] == 'text'
                     else {'type': 'input_json_delta', 'partial_json': json.dumps(block['input'], ensure_ascii=False)})
            yield {'type': 'content_block_delta', 'index': index, 'delta': delta}
            yield {'type': 'content_block_stop', 'index': index}
        yield {'type': 'message_delta', 'delta': {'stop_reason': response['stop_reason'], 'stop_sequence': None},
               'usage': {'output_tokens': response['usage']['output_tokens']}}
        yield {'type': 'message_stop'}
