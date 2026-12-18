"""Credential isolation, public metadata, and comparison-to-client routing."""
import json
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from optharness.models import OpenAICompatibleClient, ModelError
from optharness.models.catalog import MODELS, MODEL_IDS
from optharness.experiments.runner import load_config, make_client, make_worker
from optharness.storage import Storage


@pytest.fixture
def credentials(monkeypatch):
    values = {row[3]: 'test-secret-' + row[3] for row in MODELS}
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    return values


@pytest.mark.parametrize('model,provider,icon,key_env', MODELS)
def test_target_and_worker_select_their_model_key(model, provider, icon, key_env, credentials):
    cfg = load_config(overrides={'model': model})
    assert cfg['worker_model'] == model
    for client in (make_client(cfg), make_worker(cfg)):
        assert client.model == model and not client.local
        assert client.api_key == credentials[key_env]
    # A mixed target/worker configuration must also resolve each role separately.
    other = make_worker(load_config(overrides={'model': 'glm-5.3-flash', 'worker_model': model}))
    assert other.api_key == credentials[key_env]
    assert not any(secret in json.dumps(cfg) for secret in credentials.values())


@pytest.mark.parametrize('model,key_env', [(r[0], r[3]) for r in MODELS if r[3] != 'OPTHARNESS_API_KEY'])
def test_missing_family_key_does_not_send_domestic_key(model, key_env, monkeypatch, credentials):
    monkeypatch.delenv(key_env)
    client = OpenAICompatibleClient(model=model)
    with pytest.raises(ModelError, match=key_env):
        client.complete([{'role': 'user', 'content': 'test'}])
    assert OpenAICompatibleClient(model=model, api_key='explicit').api_key == 'explicit'


def test_public_catalog_has_icons_and_no_secrets(credentials):
    from optharness.api.app import app, WEB_ROOT
    response = TestClient(app).get('/api/catalog')
    models = response.json()['models']
    assert {m['id'] for m in models} == MODEL_IDS
    for model in models:
        assert set(model) == {'id', 'provider', 'icon'}
        assert (WEB_ROOT / 'assets' / 'model-icons' / model['icon']).is_file()
    assert all(secret not in response.text for secret in credentials.values())


@pytest.mark.parametrize('model', sorted(MODEL_IDS))
@pytest.mark.parametrize('benchmark', ['gsm8k', 'searchqa', 'hotpotqa', 'triviaqa', 'musique', 'math'])
def test_comparison_persists_selected_model_for_all_algorithms(model, benchmark, tmp_path, monkeypatch, credentials):
    import optharness.api.app as api
    monkeypatch.setattr(api, 'DB_PATH', str(tmp_path / 'models.db'))
    monkeypatch.setattr(api, 'native_manifest', lambda *args, **kw: {'optimizer_pool': 100, 'evaluation_count': 100})
    response = TestClient(api.app).post('/api/comparisons', json=dict(
        mode='pilot', benchmark=benchmark, model=model,
        algorithms=['skillopt', 'gepa', 'opro', 'evoprompt', 'reasoningbank'],
        train_samples=1, dev_samples=1, test_samples=1, optimization_rounds=1,
        max_optimizer_calls=16))
    assert response.status_code == 202, response.text
    assert all(secret not in response.text for secret in credentials.values())
    with Storage(api.DB_PATH) as db:
        for run in response.json()['runs']:
            cfg = db.get(run['run_id'])['config']
            assert cfg['model'] == cfg['worker_model'] == model
            assert cfg['algorithm_adapter_version']=='independent-v0.5'
            assert cfg['executor_version']=='miniagent-resources-v1'
            assert make_client(cfg).api_key == make_worker(cfg).api_key
        assert all(secret not in '\n'.join(db.conn.iterdump()) for secret in credentials.values())


@pytest.mark.parametrize('model', ['local-heuristic', ' local-heuristic ', 'unknown-model'])
def test_comparison_rejects_non_catalog_models(model):
    from optharness.api.app import app
    assert TestClient(app).post('/api/comparisons', json={'model': model}).status_code == 422


def test_env_loader_ignores_unrelated_working_directory(tmp_path):
    (tmp_path / '.env').write_text('OPTHARNESS_UNRELATED_SENTINEL=wrong-project\n')
    command = 'import os; import optharness.models.client; assert "OPTHARNESS_UNRELATED_SENTINEL" not in os.environ'
    subprocess.run([sys.executable, '-c', command], cwd=tmp_path, check=True)
