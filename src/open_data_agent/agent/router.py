"""
Router Agent 模块
负责用户意图分类和路由决策
"""
from typing import Any, Dict, List, Optional, TypedDict

from langchain_core.messages import BaseMessage, SystemMessage
from langchain_openai import ChatOpenAI

from ..core.config import Settings, get_settings
from ..core.llm_base import BaseLLMAgent
from ..core.prompts import PromptTemplates
from .state import AgentState, Intent


class RouterOutput(TypedDict):
    """Router 输出"""

    intent: Intent
    confidence: float
    reasoning: str


class RouterAgent(BaseLLMAgent):
    """
    Router Agent - 意图分类与路由

    负责分析用户查询，判断用户意图，并决定后续处理路径

    Attributes:
        prompt_template: Router Prompt 模板
    """

    def __init__(self, settings: Optional[Settings] = None, llm: Optional[ChatOpenAI] = None):
        """初始化 Router Agent

        Args:
            settings: 配置对象
            llm: 可选的 LLM 实例
        """
        super().__init__(llm=llm, settings=settings)
        self.prompt_template = PromptTemplates.ROUTER_SYSTEM

    def _build_prompt(self, user_query: str, history: Optional[List[Dict]] = None) -> List[BaseMessage]:
        """构建 Prompt

        Args:
            user_query: 用户问题
            history: 对话历史

        Returns:
            消息列表
        """
        context = ""
        if history:
            context = f"\n对话历史:\n{history}"

        prompt = self.prompt_template.format(query=user_query) + context
        return [SystemMessage(content=prompt)]

    async def classify(
        self,
        user_query: str,
        conversation_history: Optional[List[Dict]] = None,
    ) -> RouterOutput:
        """
        意图分类

        Args:
            user_query: 用户问题
            conversation_history: 对话历史

        Returns:
            分类结果
        """
        messages = self._build_prompt(user_query, conversation_history)

        try:
            # 调用 LLM
            response = await self.llm.ainvoke(messages)
            content = response.content.strip().lower()

            # 解析结果
            intent = self._parse_intent(content)
            confidence = self._calculate_confidence(content)
            reasoning = f"LLM 分类结果: {content}"

        except Exception as e:
            # 异常时回退到关键词匹配
            intent = self._keyword_match(user_query)
            confidence = 0.5
            reasoning = f"分类失败，回退到关键词匹配: {str(e)}"

        return RouterOutput(
            intent=intent,
            confidence=confidence,
            reasoning=reasoning,
        )

    def _parse_intent(self, content: str) -> Intent:
        """解析意图

        Args:
            content: LLM 响应内容

        Returns:
            意图类型
        """
        # 直接匹配
        for intent in Intent:
            if intent.value in content:
                return intent

        # 回退到关键词匹配
        return Intent.GENERAL_CHAT

    def _calculate_confidence(self, content: str) -> float:
        """计算置信度

        Args:
            content: LLM 响应内容

        Returns:
            置信度 (0-1)
        """
        # 基于响应清晰度估算
        if len(content) < 20:
            return 0.6
        elif len(content) < 50:
            return 0.75
        return 0.9

    def _keyword_match(self, query: str) -> Intent:
        """关键词匹配

        Args:
            query: 用户查询

        Returns:
            意图类型
        """
        query_lower = query.lower()

        sql_keywords = ["查询", "统计", "多少", "总和", "平均", "select", "count", "sql"]
        python_keywords = ["分析", "预测", "趋势", "回归", "机器学习"]
        report_keywords = ["报告", "总结", "汇总", "报表"]
        rag_keywords = ["知识", "定义", "规则", "业务"]

        if any(kw in query_lower for kw in sql_keywords):
            return Intent.SQL_QUERY
        elif any(kw in query_lower for kw in python_keywords):
            return Intent.PYTHON_ANALYSIS
        elif any(kw in query_lower for kw in report_keywords):
            return Intent.REPORT
        elif any(kw in query_lower for kw in rag_keywords):
            return Intent.RAG_RETRIEVAL

        return Intent.GENERAL_CHAT


def create_router_agent(settings: Optional[Settings] = None) -> RouterAgent:
    """创建 Router Agent 实例

    Args:
        settings: 配置对象

    Returns:
        RouterAgent 实例
    """
    return RouterAgent(settings)


async def router_node(state: AgentState) -> Dict[str, Any]:
    """
    LangGraph Router 节点

    Args:
        state: 当前状态

    Returns:
        新状态字典
    """
    user_query = state.get("user_query", "")
    conversation_history = state.get("messages", [])

    agent = create_router_agent()
    result = await agent.classify(user_query, conversation_history)

    # 构建新状态，不修改输入
    new_messages = state.get("messages", [])
    new_messages.append({
        "role": "system",
        "content": f"路由决策: 意图={result['intent'].value}, 置信度={result['confidence']:.2f}",
    })

    return {
        "intent": result["intent"],
        "confidence": result["confidence"],
        "reasoning": result["reasoning"],
        "messages": new_messages,
    }
