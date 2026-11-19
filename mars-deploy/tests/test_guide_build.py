"""The offline guide embeds its actual local images and rejects external or escaping sources."""

import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / 'docs/使用指导书/build.py'
spec = importlib.util.spec_from_file_location('guide_build', SCRIPT)
guide = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guide)


def test_html_embeds_local_svg_and_preserves_chinese(tmp_path):
    (tmp_path / '研究.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"><text>研究</text></svg>')
    markdown = tmp_path / 'guide.md'
    markdown.write_text('# 指导书\n\n![研究](研究.svg)\n\n```sh\nmars jobs list\n```\n')
    document = guide.embedded_html(markdown)
    assert '<html lang="zh-CN">' in document
    assert 'src="data:image/svg+xml;base64,' in document
    assert 'mars jobs list' in document
    assert '<h1>指导书</h1>' in document


@pytest.mark.parametrize('source', ['https://example.org/figure.svg', '../outside.svg'])
def test_html_rejects_nonlocal_images(tmp_path, source):
    markdown = tmp_path / 'guide.md'
    markdown.write_text(f'![figure]({source})')
    with pytest.raises(ValueError):
        guide.embedded_html(markdown)
