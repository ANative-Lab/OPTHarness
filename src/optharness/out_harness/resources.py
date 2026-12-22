"""Expose project Skills and the two Skill readers to Claude Code."""
from dataclasses import asdict
import json
from pathlib import Path
import shutil

from optharness.storage.skill import SkillStore
from optharness.tools.skill import get_skill, get_skill_info

SERVER_NAME = 'optharness_skills'
TOOL_NAMES = ('get_skill_info', 'get_skill')
ALLOWED_TOOLS = tuple(f'mcp__{SERVER_NAME}__{name}' for name in TOOL_NAMES)
SKILLS_PATH = Path(__file__).resolve().parents[1] / 'skills'


def prepare_resources(api, directory):
    """Copy only project Skill resources into the task's private workspace."""
    destination = Path(directory) / '.claude' / 'skills'
    destination.mkdir(parents=True)
    source = SkillStore(SKILLS_PATH)
    skills = source.list_skills()
    for info in skills:
        shutil.copytree(SKILLS_PATH / info.id, destination / info.id)
    store = SkillStore(destination)
    schema = {'type': 'object', 'properties': {'skill_id': {'type': 'string'}},
              'required': ['skill_id'], 'additionalProperties': False}

    def reader(name, function, description):
        async def handle(arguments):
            try:
                result = function(store, arguments['skill_id'])
                return {'content': [{'type': 'text', 'text': json.dumps(result, ensure_ascii=False)}]}
            except (KeyError, ValueError, TypeError) as exc:
                return {'isError': True, 'content': [{'type': 'text', 'text': str(exc)}]}
        return api.tool(name, description, schema)(handle)

    tools = [
        reader('get_skill_info', get_skill_info, 'Read project Skill metadata by skill_id.'),
        reader('get_skill', get_skill, 'Read the complete project Skill instructions by skill_id.'),
    ]
    server = api.create_sdk_mcp_server(name=SERVER_NAME, version='1.0.0', tools=tools)
    return server, [asdict(info) for info in skills]
