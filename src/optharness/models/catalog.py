"""Curated model metadata and server-side provider credential/endpoint routing."""
import os

MODELS = (
    ('glm-5.3-flash', 'Zhipu GLM', 'zhipu-color.svg', 'OPTHARNESS_API_KEY'),
    ('deepseek-v4.1-flash', 'DeepSeek', 'deepseek-color.svg', 'OPTHARNESS_API_KEY'),
    ('qwen3.8-flash', 'Qwen', 'qwen-color.svg', 'OPTHARNESS_API_KEY'),
    ('kimi-k3.1-pro', 'Kimi', 'kimi-color.svg', 'OPTHARNESS_API_KEY'),
    ('claude-sonnet-5', 'Anthropic', 'claude-color.svg', 'OPTHARNESS_CLAUDE_API_KEY'),
    ('gemini-3.8-flash', 'Google', 'gemini-color.svg', 'OPTHARNESS_GEMINI_API_KEY'),
    ('gpt-6.1-sol', 'OpenAI', 'openai.svg', 'OPTHARNESS_CODEX_API_KEY'),
)
MODEL_IDS = frozenset(row[0] for row in MODELS)

BASE_URL_ENVS = {
    'OPTHARNESS_CLAUDE_API_KEY': 'OPTHARNESS_CLAUDE_BASE_URL',
    'OPTHARNESS_GEMINI_API_KEY': 'OPTHARNESS_GEMINI_BASE_URL',
    'OPTHARNESS_CODEX_API_KEY': 'OPTHARNESS_CODEX_BASE_URL',
}


def credential_env(model):
    return next((row[3] for row in MODELS if row[0] == model), 'OPTHARNESS_API_KEY')


def base_url_env(model):
    return BASE_URL_ENVS.get(credential_env(model), 'OPTHARNESS_BASE_URL')


def model_api_key(model):
    # A missing family key must never fall back to another family's credential.
    return os.getenv(credential_env(model), '')


def model_base_url(model):
    # Allow family-specific endpoint overrides while falling back to OPTHARNESS_BASE_URL.
    family_env = base_url_env(model)
    if family_env != 'OPTHARNESS_BASE_URL':
        family_url = os.getenv(family_env, '').strip()
        if family_url:
            return family_url.rstrip('/')
    return os.getenv('OPTHARNESS_BASE_URL', '').strip().rstrip('/')


def public_models():
    # Explicit allowlist: credentials and their environment variables stay private.
    return [dict(id=model, provider=provider, icon=icon)
            for model, provider, icon, _ in MODELS]
