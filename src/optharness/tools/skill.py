"""Built-in ReAct actions for reading skills."""

from dataclasses import asdict

from optharness.storage.skill import SkillStore


def get_skill_info(store: SkillStore, skill_id: str) -> dict[str, str]:
    return asdict(store.get_skill_info(skill_id))


def get_skill(store: SkillStore, skill_id: str) -> dict[str, str]:
    skill = store.get_skill(skill_id)
    return {
        "id": skill.id,
        "name": skill.name,
        "description": skill.description,
        "content": skill.content,
    }
