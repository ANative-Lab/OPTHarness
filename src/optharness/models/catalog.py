"""Public model metadata and server-only credential routing for the AOK gateway."""
import os

MODELS = (
    ('glm-5.3-flash', '智谱 GLM', 'zhipu-color.svg', 'OPTHARNESS_API_KEY'),
    ('deepseek-v4.1-flash', 'DeepSeek', 'deepseek-color.svg', 'OPTHARNESS_API_KEY'),
    ('qwen3.8-flash', '通义千问', 'qwen-color.svg', 'OPTHARNESS_API_KEY'),
    ('kimi-k3.1-pro', 'Kimi', 'kimi-color.svg', 'OPTHARNESS_API_KEY'),
    ('claude-sonnet-5', 'Anthropic', 'claude-color.svg', 'OPTHARNESS_CLAUDE_API_KEY'),
    ('gemini-3.8-flash', 'Google', 'gemini-color.svg', 'OPTHARNESS_GEMINI_API_KEY'),
    ('gpt-6.1-sol', 'OpenAI', 'openai.svg', 'OPTHARNESS_CODEX_API_KEY'),
)
MODEL_IDS = frozenset(row[0] for row in MODELS)


def credential_env(model):
    return next((row[3] for row in MODELS if row[0] == model), 'OPTHARNESS_API_KEY')


def model_api_key(model):
    # A missing family key must never fall back to another family's credential.
    return os.getenv(credential_env(model), '')


def public_models():
    # Explicit allowlist: credentials and their environment variables stay private.
    return [dict(id=model, provider=provider, icon=icon)
            for model, provider, icon, _ in MODELS]
