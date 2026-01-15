"""
LLM 基础模块
提供 LLM 相关的基类和工具函数

Classes:
    BaseLLMAgent: LLM Agent 基类，避免重复的 LLM 创建逻辑
"""
from typing import Any, Dict, Optional

from langchain_openai import ChatOpenAI

from ..core.config import Settings, get_settings


class BaseLLMAgent:
    """LLM Agent 基类

    提供统一的 LLM 初始化和配置管理

    Attributes:
        settings: 配置对象
        llm: LangChain LLM 实例
    """

    def __init__(
        self,
        llm: Optional[ChatOpenAI] = None,
        settings: Optional[Settings] = None,
    ) -> None:
        """初始化 LLM Agent

        Args:
            llm: LangChain LLM 实例，如果为 None 则自动创建
            settings: 配置对象
        """
        self.settings = settings or get_settings()
        self.llm = llm or self._create_llm()

    def _get_provider(self) -> Any:
        """获取 LLM 提供商配置

        Returns:
            提供商配置

        Raises:
            ValueError: 未配置 LLM 提供商
        """
        if not self.settings.llm_providers:
            raise ValueError("未配置 LLM 提供商")
        return self.settings.llm_providers[0]

    def _create_llm(self, provider: Optional[Any] = None) -> ChatOpenAI:
        """创建 LLM 实例

        Args:
            provider: 可选的提供商配置

        Returns:
            ChatOpenAI 实例
        """
        provider = provider or self._get_provider()
        return ChatOpenAI(
            api_key=provider.api_key,
            base_url=provider.base_url,
            model=provider.model,
            temperature=provider.temperature,
        )


def create_llm(settings: Optional[Settings] = None) -> ChatOpenAI:
    """创建默认 LLM 实例

    Args:
        settings: 配置对象

    Returns:
        ChatOpenAI 实例
    """
    agent = BaseLLMAgent(settings=settings)
    return agent.llm
