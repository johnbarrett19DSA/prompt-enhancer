import json
import asyncio
from pathlib import Path
from typing import List, Dict, Any, Optional
from pydantic import BaseModel, Field
from .config import MODELS_FILE

DEFAULT_MODELS = [
    {
        "id": "meta/muse-spark-1.3-contributor",
        "name": "Muse Spark 1.3 Contributor (Default)",
        "description": "Meta Muse specialized vision-prompt synthesis with thinking",
        "supports_thinking": True,
        "supports_vision": True,
        "is_default": True
    },
    {
        "id": "z-ai/glm-5.3-flash",
        "name": "GLM 5.3 Flash",
        "description": "Fast multimodal reasoning flagship with deep thinking",
        "supports_thinking": True,
        "supports_vision": True,
        "is_default": False
    },
    {
        "id": "qwen/qwen2.5-vl-72b-instruct",
        "name": "Qwen 2.5 VL 72B Instruct",
        "description": "Top-tier open vision-language model for meticulous visual analysis",
        "supports_thinking": False,
        "supports_vision": True,
        "is_default": False
    },
    {
        "id": "deepseek/deepseek-v4-flash-vision-exp",
        "name": "DeepSeek V4 Flash Vision",
        "description": "Ultra-fast multimodal vision reasoning engine",
        "supports_thinking": False,
        "supports_vision": True,
        "is_default": False
    },
    {
        "id": "z-ai/glm-5.3-flash-uncensored",
        "name": "GLM 5.3 Flash Uncensored",
        "description": "Uncensored fast reasoning flagship",
        "supports_thinking": True,
        "supports_vision": True,
        "is_default": False
    },
    {
        "id": "z-ai/glm-5.3:thinking",
        "name": "GLM 5.3 Thinking",
        "description": "Flagship reasoning model fine-tuned for deep thinking",
        "supports_thinking": True,
        "supports_vision": True,
        "is_default": False
    },
    {
        "id": "moonshotai/kimi-k2.6:thinking",
        "name": "Kimi k2.6 (Thinking)",
        "description": "Advanced long-context reasoning with deep thought traces",
        "supports_thinking": True,
        "supports_vision": True,
        "is_default": False
    },
    {
        "id": "deepseek/deepseek-v4.1-flash-1017:thinking",
        "name": "DeepSeek V4.1 Flash (Thinking)",
        "description": "Ultra-fast reasoning model with thinking capabilities",
        "supports_thinking": True,
        "supports_vision": False,
        "is_default": False
    },
    {
        "id": "deepseek-ai/DeepSeek-R1-0528",
        "name": "DeepSeek R1",
        "description": "State-of-the-art open reasoning model",
        "supports_thinking": True,
        "supports_vision": False,
        "is_default": False
    },
    {
        "id": "qwen/qwen3.8-27b:thinking",
        "name": "Qwen 3.8 27B Thinking",
        "description": "Dense reasoning model fine-tuned for structured prompts",
        "supports_thinking": True,
        "supports_vision": False,
        "is_default": False
    },
    {
        "id": "meta/muse-glimmer-30b",
        "name": "Meta Muse Glimmer 30B",
        "description": "Large parameter prompt & creative vision architect",
        "supports_thinking": False,
        "supports_vision": False,
        "is_default": False
    }
]

THINKING_LEVELS = ["none", "low", "medium", "high", "max"]

class ModelItem(BaseModel):
    id: str
    name: str
    description: Optional[str] = ""
    supports_thinking: bool = True
    supports_vision: bool = False
    is_default: bool = False

class ModelsConfig(BaseModel):
    default_model: str = "meta/muse-spark-1.3-contributor"
    default_thinking: str = "high"
    thinking_levels: List[str] = THINKING_LEVELS
    models: List[ModelItem] = Field(default_factory=lambda: [ModelItem(**m) for m in DEFAULT_MODELS])

_lock = asyncio.Lock()

def _load_config_sync() -> ModelsConfig:
    if not MODELS_FILE.exists():
        cfg = ModelsConfig()
        _save_config_sync(cfg)
        return cfg
    try:
        with open(MODELS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            cfg = ModelsConfig(**data)
            # Ensure all DEFAULT_MODELS exist in cfg.models and update metadata if changed
            existing_map = {m.id: m for m in cfg.models}
            modified = False
            for default_m in DEFAULT_MODELS:
                m_id = default_m["id"]
                if m_id not in existing_map:
                    cfg.models.append(ModelItem(**default_m))
                    modified = True
                else:
                    item = existing_map[m_id]
                    if (item.name != default_m["name"] or
                        item.description != default_m["description"] or
                        item.supports_thinking != default_m["supports_thinking"]):
                        item.name = default_m["name"]
                        item.description = default_m["description"]
                        item.supports_thinking = default_m["supports_thinking"]
                        modified = True
            if modified:
                _save_config_sync(cfg)
            return cfg
    except Exception:
        cfg = ModelsConfig()
        _save_config_sync(cfg)
        return cfg

def _save_config_sync(cfg: ModelsConfig) -> None:
    with open(MODELS_FILE, "w", encoding="utf-8") as f:
        json.dump(cfg.model_dump(), f, indent=2)

async def get_models_config() -> ModelsConfig:
    async with _lock:
        return _load_config_sync()

async def add_or_update_model(model: ModelItem) -> ModelsConfig:
    async with _lock:
        cfg = _load_config_sync()
        existing_idx = next((i for i, m in enumerate(cfg.models) if m.id == model.id), -1)
        if existing_idx >= 0:
            cfg.models[existing_idx] = model
        else:
            cfg.models.append(model)
        _save_config_sync(cfg)
        return cfg

async def remove_model(model_id: str) -> ModelsConfig:
    async with _lock:
        cfg = _load_config_sync()
        cfg.models = [m for m in cfg.models if m.id != model_id]
        if cfg.default_model == model_id and cfg.models:
            cfg.default_model = cfg.models[0].id
        _save_config_sync(cfg)
        return cfg

async def update_settings(default_model: Optional[str] = None, default_thinking: Optional[str] = None) -> ModelsConfig:
    async with _lock:
        cfg = _load_config_sync()
        if default_model:
            cfg.default_model = default_model
        if default_thinking and default_thinking in THINKING_LEVELS:
            cfg.default_thinking = default_thinking
        _save_config_sync(cfg)
        return cfg
