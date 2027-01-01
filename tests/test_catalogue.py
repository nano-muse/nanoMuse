"""The provider catalogue (contract C11): the packaged file, who covers what, the sentences."""

from __future__ import annotations

from pathlib import Path

from nanomuse.config import LLMSettings, check_provider, resolve_provider
from nanomuse.llm import catalogue
from nanomuse.llm.factory import create_llm


def test_the_packaged_file_is_read_once_and_has_the_expected_providers():
    cat = catalogue.load()
    assert cat.source.endswith("providers.json")
    assert len(cat.providers) == 38
    assert cat.get("bailian").capabilities == ["chat", "vision", "image", "video"]
    assert cat.get("nowhere") is None
    # the same object on every call
    assert catalogue.load() is cat


def test_api_route_uses_openai_chat_without_advertising_unverified_capabilities():
    cat = catalogue.load()
    provider = cat.get("api-route")
    assert provider is not None
    assert provider.auth == ["key"]
    assert provider.key_url == "https://www.api-route.com/api-keys"
    assert provider.capabilities == ["chat"]
    assert provider.defaults == {"chat": "gpt-6.1-sol"}
    assert provider in cat.providers_for("chat", "global")
    for capability in ("vision", "image", "video"):
        assert provider not in cat.providers_for(capability, "global")
    assert check_provider("api-route") == "api-route"
    assert resolve_provider("api-route", None) == (
        "openai",
        "https://global.api-route.com/v1",
    )
    settings = LLMSettings(provider="api-route")
    assert settings.protocol == "openai"
    assert settings.endpoint == provider.base_url
    assert settings.model == "gpt-6.1-sol"
    assert LLMSettings(provider="api-route", model="custom-model").model == "custom-model"


def test_opper_uses_openai_chat_without_advertising_unverified_capabilities():
    cat = catalogue.load()
    provider = cat.get("opper")
    assert provider is not None
    assert provider.auth == ["key"]
    assert provider.key_url == "https://platform.opper.ai"
    assert provider.capabilities == ["chat"]
    assert provider.defaults == {"chat": "claude-sonnet-4-6"}
    assert provider in cat.providers_for("chat", "global")
    for capability in ("vision", "image", "video"):
        assert provider not in cat.providers_for(capability, "global")
    assert check_provider("opper") == "opper"
    assert resolve_provider("opper", None) == (
        "openai",
        "https://api.opper.ai/v3/compat",
    )
    settings = LLMSettings(provider="opper")
    assert settings.protocol == "openai"
    assert settings.endpoint == provider.base_url
    assert settings.model == "claude-sonnet-4-6"
    assert LLMSettings(provider="opper", model="gpt-5.4-mini").model == "gpt-5.4-mini"


def test_atmorouter_uses_openai_chat_without_advertising_unverified_capabilities():
    cat = catalogue.load()
    provider = cat.get("atmorouter")
    assert provider is not None
    assert provider.auth == ["key"]
    assert provider.key_url == "https://atmorouter.dev/dashboard/keys"
    assert provider.capabilities == ["chat"]
    assert provider.defaults == {"chat": "cc/claude-sonnet-4-6"}
    assert provider in cat.providers_for("chat", "global")
    for capability in ("vision", "image", "video"):
        assert provider not in cat.providers_for(capability, "global")
    assert check_provider("atmorouter") == "atmorouter"
    assert resolve_provider("atmorouter", None) == (
        "openai",
        "https://atmorouter.dev/v1",
    )
    settings = LLMSettings(provider="atmorouter")
    assert settings.protocol == "openai"
    assert settings.endpoint == provider.base_url
    assert settings.model == "cc/claude-sonnet-4-6"
    assert LLMSettings(provider="atmorouter", model="zai/glm-5.3").model == "zai/glm-5.3"


def test_uberllm_uses_openai_chat_without_advertising_unverified_capabilities():
    cat = catalogue.load()
    provider = cat.get("uberllm")
    assert provider is not None
    assert provider.name == "MartLLM"
    assert provider.auth == ["key"]
    assert provider.key_url == "https://martllm.com/signup"
    assert provider.capabilities == ["chat"]
    assert provider.defaults == {"chat": "deepseek/deepseek-v4.1-flash"}
    assert provider in cat.providers_for("chat", "global")
    for capability in ("vision", "image", "video"):
        assert provider not in cat.providers_for(capability, "global")
    assert check_provider("uberllm") == "uberllm"
    # Existing profiles can resolve the saved key by provider ID without storing a URL.
    assert resolve_provider("uberllm", None) == (
        "openai",
        "https://api.uberllm.dev/v1",
    )
    settings = LLMSettings(provider="uberllm")
    assert settings.protocol == "openai"
    assert settings.endpoint == provider.base_url
    assert settings.model == "deepseek/deepseek-v4.1-flash"
    assert LLMSettings(provider="uberllm", model="qwen/qwen3-32b").model == "qwen/qwen3-32b"


def test_trustedrouter_uses_openai_chat_without_advertising_unverified_capabilities():
    cat = catalogue.load()
    provider = cat.get("trustedrouter")
    assert provider is not None
    assert provider.auth == ["key"]
    assert provider.key_url == "https://trustedrouter.com/console/api-keys"
    assert provider.capabilities == ["chat"]
    assert provider.defaults == {"chat": "deepseek/deepseek-v4-flash"}
    assert provider in cat.providers_for("chat", "global")
    for capability in ("vision", "image", "video"):
        assert provider not in cat.providers_for(capability, "global")
    assert check_provider("trustedrouter") == "trustedrouter"
    assert resolve_provider("trustedrouter", None) == (
        "openai",
        "https://api.trustedrouter.com/v1",
    )
    settings = LLMSettings(provider="trustedrouter")
    assert settings.protocol == "openai"
    assert settings.endpoint == provider.base_url
    assert settings.model == "deepseek/deepseek-v4-flash"
    assert (
        LLMSettings(provider="trustedrouter", model="anthropic/claude-sonnet-4.5").model
        == "anthropic/claude-sonnet-4.5"
    )


def test_synap_uses_openai_chat_without_advertising_unverified_capabilities():
    cat = catalogue.load()
    provider = cat.get("synap")
    assert provider is not None
    assert provider.auth == ["key"]
    assert provider.key_url == "https://synap402.com/account.html#keys"
    assert provider.capabilities == ["chat"]
    assert provider.defaults == {"chat": "qwen3-coder-30b"}
    assert provider in cat.providers_for("chat", "global")
    for capability in ("vision", "image", "video"):
        assert provider not in cat.providers_for(capability, "global")
    assert check_provider("synap") == "synap"
    assert resolve_provider("synap", None) == (
        "openai",
        "https://synap402.com/v1",
    )
    settings = LLMSettings(provider="synap")
    assert settings.protocol == "openai"
    assert settings.endpoint == provider.base_url
    assert settings.model == "qwen3-coder-30b"
    assert LLMSettings(provider="synap", model="gpt-oss-20b").model == "gpt-oss-20b"


def test_llmtr_uses_openai_chat_without_advertising_unverified_capabilities():
    cat = catalogue.load()
    provider = cat.get("llmtr")
    assert provider is not None
    assert provider.auth == ["key"]
    assert provider.key_url == "https://llmtr.com/dashboard/keys"
    assert provider.capabilities == ["chat"]
    assert provider.defaults == {"chat": "qwen/qwen3.8-flash"}
    assert provider in cat.providers_for("chat", "global")
    for capability in ("vision", "image", "video"):
        assert provider not in cat.providers_for(capability, "global")
    assert check_provider("llmtr") == "llmtr"
    assert resolve_provider("llmtr", None) == (
        "openai",
        "https://llmtr.com/v1",
    )
    settings = LLMSettings(provider="llmtr")
    assert settings.protocol == "openai"
    assert settings.endpoint == provider.base_url
    assert settings.model == "qwen/qwen3.8-flash"
    assert LLMSettings(provider="llmtr", model="mistral/devstral-medium-latest").model == (
        "mistral/devstral-medium-latest"
    )


def test_worldrouter_uses_openai_chat_without_advertising_unverified_capabilities():
    cat = catalogue.load()
    provider = cat.get("worldrouter")
    assert provider is not None
    assert provider.auth == ["key"]
    assert provider.key_url == "https://www.worldrouter.ai/dashboard/api-keys"
    assert provider.capabilities == ["chat"]
    assert provider.defaults == {"chat": "deepseek-v4-flash"}
    assert provider in cat.providers_for("chat", "global")
    for capability in ("vision", "image", "video"):
        assert provider not in cat.providers_for(capability, "global")
    assert check_provider("worldrouter") == "worldrouter"
    assert resolve_provider("worldrouter", None) == (
        "openai",
        "https://inference-api.worldrouter.ai/v1",
    )
    settings = LLMSettings(provider="worldrouter")
    assert settings.protocol == "openai"
    assert settings.endpoint == provider.base_url
    assert settings.model == "deepseek-v4-flash"
    assert LLMSettings(provider="worldrouter", model="claude-sonnet-5-5").model == (
        "claude-sonnet-5-5"
    )


def test_aimlapi_uses_openai_chat_without_advertising_unverified_capabilities():
    cat = catalogue.load()
    provider = cat.get("aimlapi")
    assert provider is not None
    assert provider.name == "AI/ML API"
    assert provider.auth == ["key"]
    assert provider.key_url == "https://aimlapi.com/app/keys"
    assert provider.capabilities == ["chat"]
    assert provider.defaults == {"chat": "deepseek/deepseek-v4-flash"}
    assert provider in cat.providers_for("chat", "global")
    for capability in ("vision", "image", "video"):
        assert provider not in cat.providers_for(capability, "global")
    assert check_provider("aimlapi") == "aimlapi"
    assert resolve_provider("aimlapi", None) == ("openai", "https://api.aimlapi.com/v1")
    settings = LLMSettings(provider="aimlapi")
    assert settings.protocol == "openai"
    assert settings.endpoint == provider.base_url
    assert settings.model == "deepseek/deepseek-v4-flash"
    assert LLMSettings(provider="aimlapi", model="openai/gpt-4.1-mini").model == (
        "openai/gpt-4.1-mini"
    )


def test_hopscotch_uses_openai_chat_without_advertising_unverified_capabilities():
    cat = catalogue.load()
    provider = cat.get("hopscotch")
    assert provider is not None
    assert provider.name == "Hopscotch"
    assert provider.auth == ["key"]
    assert provider.key_url == "https://platform.hopscotchlabs.ai/keys"
    assert provider.capabilities == ["chat"]
    assert provider.defaults == {"chat": "z-ai/glm-5.3"}
    assert provider in cat.providers_for("chat", "global")
    for capability in ("vision", "image", "video"):
        assert provider not in cat.providers_for(capability, "global")
    assert check_provider("hopscotch") == "hopscotch"
    assert resolve_provider("hopscotch", None) == ("openai", "https://api.hopscotchlabs.ai/v1")
    settings = LLMSettings(provider="hopscotch")
    assert settings.protocol == "openai"
    assert settings.endpoint == provider.base_url
    assert settings.model == "z-ai/glm-5.3"
    assert LLMSettings(provider="hopscotch", model="google-aistudio/gemini-4-neon").model == (
        "google-aistudio/gemini-4-neon"
    )


def test_ainestra_uses_openai_chat_without_advertising_unverified_capabilities():
    cat = catalogue.load()
    provider = cat.get("ainestra")
    assert provider is not None
    assert provider.name == "Ainestra Cloud"
    assert provider.auth == ["key"]
    assert provider.key_url == "https://ainestracloud.com"
    assert provider.capabilities == ["chat"]
    assert provider.defaults == {"chat": "deepseek-v4-pro"}
    assert provider in cat.providers_for("chat", "global")
    for capability in ("vision", "image", "video"):
        assert provider not in cat.providers_for(capability, "global")
    assert check_provider("ainestra") == "ainestra"
    assert resolve_provider("ainestra", None) == ("openai", "https://api.ainestracloud.com/v1")
    settings = LLMSettings(provider="ainestra")
    assert settings.protocol == "openai"
    assert settings.endpoint == provider.base_url
    assert settings.model == "deepseek-v4-pro"
    assert LLMSettings(provider="ainestra", model="glm/glm-5.2").model == "glm/glm-5.2"


def test_haryai_uses_openai_chat_without_advertising_unverified_capabilities():
    cat = catalogue.load()
    provider = cat.get("haryai")
    assert provider is not None
    assert provider.name == "HaryAI"
    assert provider.auth == ["key"]
    assert provider.key_url == "https://haryai.com/en/dashboard"
    assert provider.capabilities == ["chat"]
    assert provider.defaults == {"chat": "deepseek-flash"}
    assert provider in cat.providers_for("chat", "global")
    for capability in ("vision", "image", "video"):
        assert provider not in cat.providers_for(capability, "global")
    assert check_provider("haryai") == "haryai"
    assert resolve_provider("haryai", None) == ("openai", "https://api.haryai.com/v1")
    settings = LLMSettings(provider="haryai")
    assert settings.protocol == "openai"
    assert settings.endpoint == provider.base_url
    assert settings.model == "deepseek-flash"
    assert LLMSettings(provider="haryai", model="kimi-k3.1-pro").model == "kimi-k3.1-pro"


def test_voight_uses_openai_chat_without_advertising_unverified_capabilities():
    cat = catalogue.load()
    provider = cat.get("voight")
    assert provider is not None
    assert provider.name == "Voight"
    assert provider.auth == ["key"]
    assert provider.key_url == "https://dashboard.voight.xyz/keys"
    assert provider.capabilities == ["chat"]
    assert provider.defaults == {"chat": "qwen/qwen4-35b-a3b"}
    assert provider in cat.providers_for("chat", "global")
    for capability in ("vision", "image", "video"):
        assert provider not in cat.providers_for(capability, "global")
    assert check_provider("voight") == "voight"
    assert resolve_provider("voight", None) == ("openai", "https://gateway.voight.xyz/v1")
    settings = LLMSettings(provider="voight")
    assert settings.protocol == "openai"
    assert settings.endpoint == provider.base_url
    assert settings.model == "qwen/qwen4-35b-a3b"
    assert LLMSettings(provider="voight", model="qwen/qwen3.8-27b").model == "qwen/qwen3.8-27b"


def test_aiapi_network_uses_openai_chat_without_advertising_unverified_capabilities():
    cat = catalogue.load()
    provider = cat.get("aiapi-network")
    assert provider is not None
    assert provider.name == "AI API (aiapi.network)"
    assert provider.auth == ["key"]
    assert provider.key_url == "https://aiapi.network/keys"
    assert provider.capabilities == ["chat"]
    assert provider.defaults == {"chat": "deepseek-v4.1-flash"}
    assert provider in cat.providers_for("chat", "global")
    for capability in ("vision", "image", "video"):
        assert provider not in cat.providers_for(capability, "global")
    assert check_provider("aiapi-network") == "aiapi-network"
    assert resolve_provider("aiapi-network", None) == ("openai", "https://api.aiapi.network/v1")
    settings = LLMSettings(provider="aiapi-network")
    assert settings.protocol == "openai"
    assert settings.endpoint == provider.base_url
    assert settings.model == "deepseek-v4.1-flash"
    assert LLMSettings(provider="aiapi-network", model="glm-5.3-flash").model == "glm-5.3-flash"


def test_quicksilverpro_uses_openai_chat_without_advertising_unverified_capabilities():
    cat = catalogue.load()
    provider = cat.get("quicksilverpro")
    assert provider is not None
    assert provider.name == "QuickSilver Pro"
    assert provider.auth == ["key"]
    assert provider.key_url == "https://quicksilverpro.io/dashboard/"
    assert provider.capabilities == ["chat"]
    assert provider.defaults == {"chat": "deepseek-v4.1-flash-1214"}
    assert provider in cat.providers_for("chat", "global")
    for capability in ("vision", "image", "video"):
        assert provider not in cat.providers_for(capability, "global")
    assert check_provider("quicksilverpro") == "quicksilverpro"
    assert resolve_provider("quicksilverpro", None) == (
        "openai",
        "https://api.quicksilverpro.io/v1",
    )
    settings = LLMSettings(provider="quicksilverpro")
    assert settings.protocol == "openai"
    assert settings.endpoint == provider.base_url
    assert settings.model == "deepseek-v4.1-flash-1214"
    assert LLMSettings(provider="quicksilverpro", model="glm-5.4").model == "glm-5.4"


def test_aigrow_uses_openai_chat_without_advertising_unverified_capabilities():
    cat = catalogue.load()
    provider = cat.get("aigrow")
    assert provider is not None
    assert provider.name == "AIGROW"
    assert provider.auth == ["key"]
    assert provider.key_url == "https://aigrow.gg/dashboard/api?ref=nanomuse"
    assert provider.capabilities == ["chat"]
    assert provider.defaults == {"chat": "gpt-6.2-sol"}
    assert provider in cat.providers_for("chat", "global")
    for capability in ("vision", "image", "video"):
        assert provider not in cat.providers_for(capability, "global")
    assert check_provider("aigrow") == "aigrow"
    assert resolve_provider("aigrow", None) == ("openai", "https://aigrow.gg/v1")
    settings = LLMSettings(provider="aigrow")
    assert settings.protocol == "openai"
    assert settings.endpoint == provider.base_url
    assert settings.model == "gpt-6.2-sol"
    assert (
        LLMSettings(provider="aigrow", model="deepseek-v4.1-flash").model == "deepseek-v4.1-flash"
    )


def test_providers_for_a_capability_in_a_region_keeps_the_catalogue_order():
    cat = catalogue.load()
    assert [p.id for p in cat.providers_for("image", "cn")] == [
        "bailian",
        "zhipu",
        "siliconflow",
        "volcengine",
    ]
    assert [p.id for p in cat.providers_for("video", "global")] == []
    # local servers and the custom row never stand in for a provider
    assert all(
        p.id not in ("ollama", "lm-studio", "vllm", "custom") for p in cat.providers_for("chat")
    )


def test_the_unavailable_sentence_in_english_and_chinese():
    cat = catalogue.load()
    assert cat.unavailable_sentence("image", "global", "en") == (
        "Pictures need a provider with image models: OpenRouter, OpenAI, Google Gemini or "
        "xAI Grok (how: docs/own-key.md)."
    )
    assert cat.unavailable_sentence("image", "cn", "zh") == (
        "生成图片需要有图像模型的服务商：阿里云百炼、智谱 GLM、硅基流动或火山方舟（豆包）"
        "（方法见 docs/own-key.md）。"
    )
    # one provider: no "or"
    assert cat.unavailable_sentence("video", "global", "en") == (
        "Clips need a provider with video models: Alibaba Cloud Bailian (how: docs/own-key.md)."
    )
    # a region with nobody falls back to every region rather than naming no one
    assert "Bailian" in cat.unavailable_sentence("video", "global", "en")
    # zh-CN, zh_TW and the like are Chinese
    assert cat.unavailable_sentence("vision", "", "zh-CN").startswith("手需要")


def test_by_base_url_finds_the_entry_for_a_host_or_nothing():
    cat = catalogue.load()
    assert cat.by_base_url("https://api.deepseek.com").id == "deepseek"
    assert cat.by_base_url("https://dashscope.aliyuncs.com/compatible-mode/v1").id == "bailian"
    assert cat.by_base_url("https://gateway.example.net/v1") is None
    # a vendor on a domain of its own never stands for its whole top-level domain
    assert cat.by_base_url("https://gateway.example.com/v1") is None
    assert cat.by_base_url("https://gateway.example.ai/v1") is None
    assert cat.by_base_url("https://gateway.example.dev/v1") is None
    assert cat.by_base_url("https://eu.openrouter.ai/api/v1").id == "openrouter"
    assert cat.by_base_url("https://llmtr.com/v1").id == "llmtr"
    assert cat.by_base_url("https://inference-api.worldrouter.ai/v1").id == "worldrouter"
    assert cat.by_base_url("https://api.aimlapi.com/v1").id == "aimlapi"
    assert cat.by_base_url("https://api.aimlapi.com.example.net/v1") is None
    assert cat.by_base_url("https://api.hopscotchlabs.ai/v1").id == "hopscotch"
    assert cat.by_base_url("https://api.ainestracloud.com/v1").id == "ainestra"
    assert cat.by_base_url("https://api.haryai.com/v1").id == "haryai"
    assert cat.by_base_url("https://gateway.voight.xyz/v1").id == "voight"
    assert cat.by_base_url("https://api.aiapi.network/v1").id == "aiapi-network"
    assert cat.by_base_url("https://api.quicksilverpro.io/v1").id == "quicksilverpro"
    assert cat.by_base_url("https://aigrow.gg/v1").id == "aigrow"
    assert cat.by_base_url("") is None
    # two editions on one host are told apart by the whole address, the host is only the fallback
    assert cat.by_base_url("https://opencode.ai/zen/v1").id == "opencode-zen"
    assert cat.by_base_url("https://opencode.ai/zen/v1/").id == "opencode-zen"
    assert cat.by_base_url("https://opencode.ai").id == "opencode-zen"
    assert cat.by_base_url("https://opencode.ai/zen/go/v1").id == "opencode-go"


def test_the_chatgpt_sign_in_maps_to_the_chatgpt_provider_with_chat_and_vision(tmp_path: Path):
    cat = catalogue.load()
    openai = cat.get("openai")
    assert catalogue.CHATGPT_AUTH in openai.auth
    assert openai.capabilities_with(catalogue.CHATGPT_AUTH) == ["chat", "vision"]
    assert cat.capabilities([catalogue.CHATGPT_PROVIDER]) == {"chat", "vision"}
    assert cat.capabilities(["openai"]) == {"chat", "vision", "image"}
    # the config accepts it as a provider, with no endpoint of its own and Codex's model
    assert check_provider("chatgpt") == "chatgpt"
    assert resolve_provider("chatgpt", None) == ("chatgpt", None)
    settings = LLMSettings(provider="chatgpt")
    assert settings.base_url is None and settings.model == ""
    llm = create_llm(settings, data_dir=tmp_path)
    # tool_mode "auto" wraps the client in the prompt-tools adapter, as for every provider
    inner = getattr(llm, "inner", llm)
    assert type(inner).__name__ == "CodexLLM"
    assert inner.model == "gpt-5.6-sol"


def test_a_catalogue_id_as_provider_brings_its_protocol_and_endpoint():
    assert check_provider("bailian") == "bailian"
    assert resolve_provider("bailian", None) == (
        "openai",
        "https://dashscope.aliyuncs.com/compatible-mode/v1",
    )
    settings = LLMSettings(provider="bailian")
    assert settings.protocol == "openai"
    assert settings.endpoint == "https://dashscope.aliyuncs.com/compatible-mode/v1"
    assert settings.model == catalogue.load().get("bailian").defaults["chat"]


def test_a_missing_file_falls_back_to_the_built_in_table(tmp_path: Path):
    cat = catalogue.load_file(tmp_path / "nothing.json")
    assert cat.source == "built-in"
    assert cat.get("bailian") is not None
    assert cat.get("openai").capabilities_with(catalogue.CHATGPT_AUTH) == ["chat", "vision"]
    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    assert catalogue.load_file(broken).source == "built-in"
