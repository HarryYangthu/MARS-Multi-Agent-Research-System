from pathlib import Path

import pytest
import yaml

from mars import api, skills


def write_skill(root, name, description, text='A project-specific procedure.'):
    path = root / '.mars/skills' / name / 'SKILL.md'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('---\n' + yaml.safe_dump({'name': name, 'description': description}) + '---\n' + text)
    return path


def test_matching_top_two_is_deterministic_description_only_and_multilingual(toy):
    write_skill(toy, 'a', 'Training optimization and learning rates')
    write_skill(toy, 'b', 'Training optimization with batch schedules')
    write_skill(toy, 'c', 'Training optimization reporting')
    write_skill(toy, 'd', 'Unrelated procedure', text='Training optimization learning rates')
    write_skill(toy, 'e', '数据清洗，缺失数据处理')
    matches = skills.match('Training optimization', project_root=toy)
    assert 0 < len(matches) <= 2
    assert matches == skills.match('Training optimization', project_root=toy)
    assert 'd' not in [row['name'] for row in matches]
    assert skills.match('数据清洗', project_root=toy)[0]['name'] == 'e'
    assert skills.match('no matching topic here', project_root=toy) == []


def test_discovery_toggle_required_skills_and_project_isolation(toy, tmp_path):
    write_skill(toy, 'automatic', 'Compare measured training curves')
    write_skill(toy, 'mandatory', 'Prepare a final report')
    assert all(item['enabled'] for item in api.skills(project_root=toy))
    context = skills.context_items('training curves', ['mandatory', 'mandatory'], project_root=toy)
    assert [item['name'] for item in context] == ['mandatory', 'automatic']
    assert context[0]['required'] and not context[1]['required']
    api.set_skill_enabled('automatic', False, project_root=toy)
    assert skills.Skills(toy).match('training curves') == []
    assert not next(item for item in skills.discover(project_root=toy) if item['name'] == 'automatic')['enabled']
    assert skills.discover(project_root=tmp_path / 'other') == []
    with pytest.raises(ValueError, match='禁用'):
        skills.context_items('training', ['automatic'], project_root=toy)
    with pytest.raises(ValueError):
        api.set_skill_enabled('missing', True, project_root=toy)
    with pytest.raises(ValueError):
        api.set_skill_enabled('mandatory', 'yes', project_root=toy)
    api.set_skill_enabled('automatic', True, project_root=toy)
    assert skills.match('training curves', project_root=toy)


def test_invalid_headers_duplicates_and_external_symlinks_are_rejected(toy, tmp_path):
    path = write_skill(toy, 'a', 'Valid header')
    path.write_text('A body without metadata')
    with pytest.raises(ValueError, match='文件头'):
        skills.discover(project_root=toy)
    path.unlink()
    path = write_skill(toy, 'a', 'Valid header')
    other = write_skill(toy, 'b', 'Another header')
    other.write_text(path.read_text())
    with pytest.raises(ValueError, match='重复'):
        skills.discover(project_root=toy)
    other.unlink()
    external = tmp_path / 'outside.md'
    external.write_text(path.read_text())
    path.unlink()
    path.symlink_to(external)
    with pytest.raises(ValueError, match='项目以外'):
        skills.discover(project_root=toy)
