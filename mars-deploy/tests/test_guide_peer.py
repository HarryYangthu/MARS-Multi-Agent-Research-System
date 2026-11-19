"""Documentation's local peer uses real HTTP and the same config loader as installed MARS."""

import importlib.util
from pathlib import Path

import httpx
import yaml

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('guide_peer', ROOT / 'docs/使用指导书/loopback_upstream.py')
guide = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guide)


def test_guide_model_config_and_response(tmp_path, monkeypatch):
    from mars.llm import LLM

    monkeypatch.setenv('MARS_LOOPBACK_TEST_KEY', 'local-test-token')
    monkeypatch.setenv('MARS_HOME', str(tmp_path / 'home'))
    with guide.ResearchPeer(guide.contract()) as peer:
        guide.write_config(peer, tmp_path)
        llm = LLM(tmp_path / 'models.yaml')
        llm.preflight()
        cfg = yaml.safe_load((tmp_path / 'models.yaml').read_text())
        assert cfg['providers']['loopback']['api_base'] == peer.endpoint
        with httpx.Client(trust_env=False) as client:
            response = client.post(
                peer.endpoint + '/chat/completions',
                json={'model': 'local-strong', 'messages': [{'role': 'user', 'content': 'ping'}]},
            )
            assert response.status_code == 200
            assert response.json()['choices'][0]['message']['content']
            source = yaml.safe_load((tmp_path / 'sources.yaml').read_text())
            assert client.get(source['engines']['fixture']['url'].format(query='features')).status_code == 200
        assert yaml.safe_load((tmp_path / 'research.yaml').read_text()) == guide.contract()
        assert 'id' not in guide.contract()  # The run id is a CLI/UI argument, not a contract field.
