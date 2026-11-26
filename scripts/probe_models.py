#!/usr/bin/env python3
"""探测当前 .env 配置的 OpenAI 兼容网关中所有可用模型列表，并保存候选模型清单。"""
from __future__ import annotations

import json
import os
from pathlib import Path

import httpx

from ehs_eval.config import WORKSPACE_DIR, load_dotenv_file


def main() -> None:
    load_dotenv_file()
    base_url = os.environ["EHS_LLM_BASE_URL"].rstrip("/")
    key = os.environ["EHS_LLM_API_KEY"]
    resp = httpx.get(
        f"{base_url}/models",
        headers={"Authorization": f"Bearer {key}"},
        timeout=20.0,
    )
    resp.raise_for_status()
    models = sorted({m.get("id", "") for m in resp.json().get("data", []) if m.get("id")})
    print(f"Total models available: {len(models)}")
    families = ("deepseek", "kimi", "moonshot", "glm", "qwen", "doubao", "claude", "gpt", "gemini")
    grouped: dict[str, list[str]] = {}
    for fam in families:
        matched = [m for m in models if fam in m.lower()]
        if matched:
            grouped[fam] = matched
            print(f"  [{fam}] ({len(matched)}): {matched}")

    WORKSPACE_DIR.mkdir(parents=True, exist_ok=True)
    out = WORKSPACE_DIR / "available_models.json"
    out.write_text(
        json.dumps({"total": len(models), "by_family": grouped, "all_models": models}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"Saved model catalog to {out}")


if __name__ == "__main__":
    main()
