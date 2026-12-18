from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from yaml import safe_load


@dataclass(frozen=True)
class SkillInfo:
    id: str
    name: str
    description: str


@dataclass(frozen=True)
class Skill(SkillInfo):
    content: str
    directory: Path


class SkillStore:
    def __init__(self, root: str | Path):
        self._root = Path(root).resolve()

    def list_skills(self) -> list[SkillInfo]:
        return [
            self.get_skill_info(directory.name)
            for directory in sorted(self._root.iterdir())
            if directory.is_dir() and (directory / "SKILL.md").is_file()
        ]

    def get_skill_info(self, skill_id: str) -> SkillInfo:
        return self._read_skill(skill_id, full=False)

    def get_skill(self, skill_id: str) -> Skill:
        return self._read_skill(skill_id, full=True)

    def _read_skill(self, skill_id: str, *, full: bool) -> SkillInfo | Skill:
        if skill_id in ("", ".", "..") or "/" in skill_id or "\\" in skill_id:
            raise KeyError(skill_id)
        path = (self._root / skill_id / "SKILL.md").resolve()
        if not path.is_relative_to(self._root) or not path.is_file():
            raise KeyError(skill_id)

        with path.open(encoding="utf-8") as source:
            if source.readline().strip() != "---":
                raise ValueError(f"Missing YAML header in {path}")
            header = []
            for line in source:
                if line.strip() == "---":
                    break
                header.append(line)
            else:
                raise ValueError(f"Unterminated YAML header in {path}")

            metadata = safe_load("".join(header))
            if not isinstance(metadata, dict) or any(
                not isinstance(metadata.get(key), str) or not metadata[key].strip()
                for key in ("name", "description")
            ):
                raise ValueError(f"Expected non-empty name and description in {path}")
            fields = (skill_id, metadata["name"], metadata["description"])
            if full:
                return Skill(*fields, content=source.read(), directory=self._root / skill_id)
            return SkillInfo(*fields)
