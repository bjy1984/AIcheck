from __future__ import annotations

import json

import httpx

from libs.model_capabilities import apply_model_capabilities, capabilities_for, pricing_for
from libs.model_usage import model_cost_cny
from libs.qwen_runtime import QwenRuntimeClient, qwen_runtime_config
from tests.test_qwen_runtime import write_config


def test_capability_table_matches_longest_prefix_and_provider_label() -> None:
    assert capabilities_for("qwen3-8b")["maxOutputTokens"] == 8192
    assert capabilities_for("qwen3-30b-a3b-instruct-2507")["maxOutputTokens"] == 32768
    assert capabilities_for("official_api:qwen-plus")["maxOutputTokens"] == 32768
    assert capabilities_for("qwen3.8-max")["needsThinkingOff"] is False
    assert capabilities_for("some-unknown-model") is None


def test_the_vision_model_has_its_own_entry_not_the_generic_qwen3_prefix() -> None:
    """视觉模型落到 "qwen3-" 前缀会被注入 enable_thinking=false、输出上限也变；要单列。"""
    caps = capabilities_for("qwen3-vl-plus")
    assert caps["matchedPrefix"] == "qwen3-vl-plus"
    assert caps["needsThinkingOff"] is False
    adjusted, changes = apply_model_capabilities("qwen3-vl-plus", {"max_tokens": 4000})
    assert "enable_thinking" not in adjusted and changes == {}


def test_apply_model_capabilities_clamps_and_injects_thinking_flag() -> None:
    adjusted, changes = apply_model_capabilities(
        "qwen-plus", {"max_tokens": 48000, "temperature": 0.1}
    )
    assert adjusted["max_tokens"] == 32768
    assert adjusted["temperature"] == 0.1
    assert changes["maxTokens"] == {"requested": 48000, "applied": 32768}

    adjusted, changes = apply_model_capabilities("qwen3-8b", {"max_tokens": 4000})
    assert adjusted["enable_thinking"] is False
    assert "maxTokens" not in changes
    assert changes["enableThinking"]["applied"] is False

    # 流式请求不注入 enable_thinking；调用方显式给了的也不覆盖
    adjusted, changes = apply_model_capabilities("qwen3-8b", {"max_tokens": 4000}, streaming=True)
    assert "enable_thinking" not in adjusted
    adjusted, _ = apply_model_capabilities("qwen3-8b", {"enable_thinking": True})
    assert adjusted["enable_thinking"] is True

    # 表里没有的模型原样放行
    adjusted, changes = apply_model_capabilities("gpt-x", {"max_tokens": 999999})
    assert adjusted["max_tokens"] == 999999
    assert changes == {}


def test_qwen4_max_reserves_room_for_thinking_inside_max_tokens() -> None:
    """qwen4-max 的 max_tokens 把思考也算进去：不预留，思考长一点正文就被截断。"""
    adjust = lambda **kwargs: apply_model_capabilities("qwen4-max", kwargs)[0]
    assert adjust(max_tokens=8000)["max_tokens"] == 24000
    assert adjust(max_tokens=600, reasoning_effort="low")["max_tokens"] == 16600
    assert adjust(max_tokens=1024, enable_thinking=False)["max_tokens"] == 1024, "关了思考就不用预留"
    assert adjust(max_tokens=1)["max_tokens"] == 1, "探活不放大"
    assert adjust(max_tokens=130000)["max_tokens"] == 131072
    assert "thinking_budget" not in adjust(max_tokens=8000, reasoning_effort="low"), "两个一起给会 400"
    assert apply_model_capabilities("qwen3.7-plus", {"max_tokens": 8000})[1] == {}, "旧模型的思考不占 max_tokens"


def test_official_chat_clamps_request_and_records_change(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("QWEN_API_KEY", "sk-qwen-test")
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.read().decode("utf-8"))
        return httpx.Response(200, json={"id": "x", "choices": [{"message": {"content": "ok"}}]})

    config = qwen_runtime_config(
        write_config(tmp_path),
        env={
            "AICHECK_QWEN_CALL_MODE": "official_api",
            "QWEN_API_BASE": "http://qwen/v1",
            "QWEN_API_KEY": "sk-qwen-test",
        },
    )
    client = QwenRuntimeClient(config=config, transport=httpx.MockTransport(handler))
    response = client.chat_sync(
        [{"role": "user", "content": "ping"}], model="qwen3-8b", max_tokens=48000
    )

    assert seen["body"]["model"] == "qwen3-8b"
    assert seen["body"]["max_tokens"] == 8192
    assert seen["body"]["enable_thinking"] is False
    assert response["modelCapabilities"]["maxTokens"] == {"requested": 48000, "applied": 8192}


def test_model_cost_uses_per_model_pricing_when_known(monkeypatch) -> None:
    usage = {"prompt_tokens": 1_000_000, "completion_tokens": 1_000_000}
    default = model_cost_cny(usage)
    assert default["priceSource"] == "default"
    assert default["priceVersion"] == "env-configured-model-pricing-2026-07"

    priced = model_cost_cny(usage, model="qwen-flash")
    assert priced["priceSource"] == "table"
    assert priced["priceVersion"] == "per-model-pricing-2026-12"
    assert priced["model"] == "qwen-flash"
    assert priced["total"] == round(0.15 + 1.5, 6)

    monkeypatch.setenv(
        "AICHECK_MODEL_PRICING_JSON", json.dumps({"qwen-flash": {"input": 1, "output": 1}})
    )
    overridden = model_cost_cny(usage, model="official_api:qwen-flash")
    assert overridden["total"] == 2.0
    assert pricing_for("qwen-flash")["input"] == 1.0


def test_every_capability_model_is_either_priced_or_explicitly_unpriced():
    """能力表里的模型要么有单价，要么写清为什么没有——不许悄悄漏掉。

    2026-09-07 线上审计：deepseek-v4-pro 占历史模型调用 55%，一直按 qwen 全局单价计费，
    而 priceSource=default 这一个字段看不出「金额是错的」。
    """
    from libs.model_capabilities import (
        MODEL_CAPABILITIES,
        UNPRICED_MODELS,
        pricing_for,
        unpriced_reason,
    )

    missing = [m for m in MODEL_CAPABILITIES if not pricing_for(m) and not unpriced_reason(m)]
    assert missing == [], f"这些模型既没单价也没写明原因：{missing}"

    silent = [m for m in MODEL_CAPABILITIES if not pricing_for(m) and unpriced_reason(m) == "不在能力表与价目表里"]
    assert silent == [], f"能力表里有却没在 UNPRICED_MODELS 里说明：{silent}"

    # 说明本身要有内容，不能是空串占位
    assert all(str(reason).strip() for reason in UNPRICED_MODELS.values())


def test_cost_record_says_why_a_model_has_no_price():
    """回退到全局单价时，成本记录要带原因；命中价目表时不带。"""
    from libs.model_usage import model_cost_cny

    usage = {"prompt_tokens": 10000, "completion_tokens": 1000}
    priced = model_cost_cny(usage, model="qwen3.8-max")
    assert priced["priceSource"] == "table" and priced["unpricedReason"] is None
    assert priced["total"] == 0.156  # 官方现价 12／36（2026-12-23 核对；此前按 6／24 记，少算一半）

    fallback = model_cost_cny(usage, model="deepseek-v4-pro")
    assert fallback["priceSource"] == "default"
    assert "未核实" in fallback["unpricedReason"]

    unknown = model_cost_cny(usage, model="brand-new-model")
    assert unknown["unpricedReason"] == "不在能力表与价目表里"
