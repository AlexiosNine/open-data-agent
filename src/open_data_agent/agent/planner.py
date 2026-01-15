"""
Planner Agent 模块
负责根据用户意图生成执行计划
"""
import json
import logging
from typing import Any, Dict, List, Optional, TypedDict

from langchain_core.messages import BaseMessage, SystemMessage
from langchain_openai import ChatOpenAI

from ..core.config import Settings, get_settings
from ..core.llm_base import BaseLLMAgent
from ..core.prompts import PromptTemplates
from .state import AgentState, Intent, PlanStep, SchemaInfo

logger = logging.getLogger(__name__)


class PlannerOutput(TypedDict):
    """Planner 输出"""

    plan: List[PlanStep]
    reasoning: str
    human_review_required: bool


class PlannerAgent(BaseLLMAgent):
    """
    Planner Agent - 执行计划生成

    负责分析用户查询和意图，生成可执行的步骤计划

    Attributes:
        prompt_template: Planner Prompt 模板
    """

    def __init__(self, llm: Optional[ChatOpenAI] = None, settings: Optional[Settings] = None):
        """初始化 Planner Agent

        Args:
            llm: LangChain LLM 实例，如果为 None 则自动创建
            settings: 配置对象
        """
        super().__init__(llm=llm, settings=settings)
        self.prompt_template = PromptTemplates.PLANNER_SYSTEM

    def _format_schema_info(self, schema_info: SchemaInfo) -> str:
        """格式化 Schema 信息用于 Prompt

        Args:
            schema_info: Schema 信息

        Returns:
            格式化的字符串
        """
        lines = []

        for table in schema_info.get("tables", []):
            lines.append(f"\n表名: {table.get('name', 'unknown')}")
            lines.append("列信息:")
            for col in table.get("columns", []):
                col_name = col.get("name", "")
                col_type = col.get("type", "unknown")
                lines.append(f"  - {col_name}: {col_type}")

            if table.get("primary_key"):
                lines.append(f"主键: {table.get('primary_key')}")

        if schema_info.get("relationships"):
            lines.append("\n表关系:")
            for rel in schema_info.get("relationships", []):
                lines.append(f"  {rel}")

        return "\n".join(lines)

    def _build_prompt(self, user_query: str, schema_info: SchemaInfo) -> List[BaseMessage]:
        """构建 Prompt

        Args:
            user_query: 用户问题
            schema_info: Schema 信息

        Returns:
            消息列表
        """
        schema_str = self._format_schema_info(schema_info)
        prompt = self.prompt_template.format(schema_info=schema_str, query=user_query)
        return [SystemMessage(content=prompt)]

    async def create_plan(
        self,
        user_query: str,
        intent: Intent,
        schema_info: SchemaInfo,
    ) -> PlannerOutput:
        """创建执行计划

        根据意图类型生成不同的执行计划

        Args:
            user_query: 用户问题
            intent: 意图类型
            schema_info: Schema 信息

        Returns:
            计划输出，包含步骤列表、推理过程和是否需要人工审核
        """
        # 先尝试使用 LLM 生成计划
        try:
            messages = self._build_prompt(user_query, schema_info)
            response = await self.llm.ainvoke(messages)
            content = response.content

            # 解析 JSON 响应
            plan = self._parse_llm_response(content)
            if plan:
                reasoning = f"LLM 规划结果: {content[:200]}..."
                human_review_required = self._should_require_human_review(intent, plan)
                return PlannerOutput(
                    plan=plan,
                    reasoning=reasoning,
                    human_review_required=human_review_required,
                )

        except Exception as e:
            logger.warning(f"LLM 规划失败，回退到规则生成: {e}")

        # 回退到规则生成
        plan = self._generate_plan_by_rules(user_query, intent, schema_info)
        reasoning = f"规则生成计划: 基于 {intent.value} 意图"

        return PlannerOutput(
            plan=plan,
            reasoning=reasoning,
            human_review_required=False,
        )

    def _parse_llm_response(self, content: str) -> Optional[List[PlanStep]]:
        """解析 LLM 响应

        Args:
            content: LLM 响应内容

        Returns:
            计划步骤列表，解析失败返回 None
        """
        try:
            # 提取 JSON 部分
            json_str = content
            # 移除 markdown 代码块标记
            if "```json" in content:
                start = content.find("```json") + 7
                end = content.find("```", start)
                json_str = content[start:end]
            elif "```" in content:
                start = content.find("```") + 3
                end = content.find("```", start)
                json_str = content[start:end]

            # 解析 JSON
            data = json.loads(json_str.strip())
            steps_data = data.get("steps", [])

            # 转换为 PlanStep 对象
            steps = []
            for step_data in steps_data:
                step = PlanStep(
                    step_id=step_data.get("step_id", 0),
                    action=step_data.get("action", "unknown"),
                    description=step_data.get("description", ""),
                    depends_on=step_data.get("depends_on", []),
                )
                steps.append(step)

            return steps if steps else None

        except (json.JSONDecodeError, KeyError, TypeError) as e:
            logger.warning(f"解析 LLM 响应失败: {e}")
            return None

    def _should_require_human_review(self, intent: Intent, plan: List[PlanStep]) -> bool:
        """判断是否需要人工审核

        Args:
            intent: 意图类型
            plan: 计划步骤

        Returns:
            是否需要人工审核
        """
        # 修改数据或复杂分析需要审核
        sensitive_actions = {"python_analysis", "report", "data_modification"}
        has_sensitive = any(step.action in sensitive_actions for step in plan)

        # 步骤过多时需要审核
        if len(plan) > 5:
            return True

        return has_sensitive

    def _generate_plan_by_rules(
        self,
        user_query: str,
        intent: Intent,
        schema_info: SchemaInfo,
    ) -> List[PlanStep]:
        """根据规则生成计划

        Args:
            user_query: 用户问题
            intent: 意图类型
            schema_info: Schema 信息

        Returns:
            计划步骤列表
        """
        plans = {
            Intent.SQL_QUERY: self._create_sql_query_plan,
            Intent.PYTHON_ANALYSIS: self._create_python_analysis_plan,
            Intent.REPORT: self._create_report_plan,
            Intent.RAG_RETRIEVAL: self._create_rag_retrieval_plan,
            Intent.DATA_EXPLORATION: self._create_data_exploration_plan,
            Intent.GENERAL_CHAT: self._create_general_chat_plan,
        }

        plan_generator = plans.get(intent, self._create_default_plan)
        return plan_generator(user_query, schema_info)

    def _create_sql_query_plan(
        self,
        user_query: str,
        schema_info: SchemaInfo,
    ) -> List[PlanStep]:
        """生成 SQL 查询计划

        SQL 查询流程:
        1. SQL 生成
        2. SQL 验证
        3. SQL 执行
        4. 结果合成

        Args:
            user_query: 用户问题
            schema_info: Schema 信息

        Returns:
            计划步骤列表
        """
        return [
            PlanStep(
                step_id=1,
                action="sql_generation",
                description="生成 SQL 查询语句",
                depends_on=[],
            ),
            PlanStep(
                step_id=2,
                action="sql_validation",
                description="验证 SQL 语法和安全性",
                depends_on=[1],
            ),
            PlanStep(
                step_id=3,
                action="sql_execution",
                description="执行 SQL 查询并获取结果",
                depends_on=[2],
            ),
            PlanStep(
                step_id=4,
                action="result_synthesis",
                description="合成最终查询结果",
                depends_on=[3],
            ),
        ]

    def _create_python_analysis_plan(
        self,
        user_query: str,
        schema_info: SchemaInfo,
    ) -> List[PlanStep]:
        """生成 Python 分析计划

        Python 分析流程:
        1. SQL 执行获取数据
        2. Python 代码生成
        3. Python 代码执行
        4. 图表生成（如需要）

        Args:
            user_query: 用户问题
            schema_info: Schema 信息

        Returns:
            计划步骤列表
        """
        steps = [
            PlanStep(
                step_id=1,
                action="sql_execution",
                description="执行 SQL 获取分析所需数据",
                depends_on=[],
            ),
            PlanStep(
                step_id=2,
                action="python_generation",
                description="生成 Python 分析代码",
                depends_on=[1],
            ),
            PlanStep(
                step_id=3,
                action="python_execution",
                description="执行 Python 代码进行数据分析",
                depends_on=[2],
            ),
        ]

        # 如果需要图表生成，添加额外步骤
        if self._needs_chart_generation(user_query):
            steps.append(
                PlanStep(
                    step_id=4,
                    action="chart_generation",
                    description="生成数据分析图表",
                    depends_on=[3],
                )
            )

        steps.append(
            PlanStep(
                step_id=5,
                action="result_synthesis",
                description="合成最终分析结果",
                depends_on=[3 if not self._needs_chart_generation(user_query) else 4],
            ),
        )

        return steps

    def _create_report_plan(
        self,
        user_query: str,
        schema_info: SchemaInfo,
    ) -> List[PlanStep]:
        """生成报告生成计划

        报告生成流程:
        1. 数据查询
        2. 数据分析
        3. 报告生成

        Args:
            user_query: 用户问题
            schema_info: Schema 信息

        Returns:
            计划步骤列表
        """
        return [
            PlanStep(
                step_id=1,
                action="data_collection",
                description="查询报告所需数据",
                depends_on=[],
            ),
            PlanStep(
                step_id=2,
                action="data_analysis",
                description="分析数据并提取关键洞察",
                depends_on=[1],
            ),
            PlanStep(
                step_id=3,
                action="report_generation",
                description="生成分析报告",
                depends_on=[2],
            ),
        ]

    def _create_rag_retrieval_plan(
        self,
        user_query: str,
        schema_info: SchemaInfo,
    ) -> List[PlanStep]:
        """生成 RAG 检索计划

        RAG 检索流程:
        1. 查询改写
        2. 向量检索
        3. 结果返回

        Args:
            user_query: 用户问题
            schema_info: Schema 信息

        Returns:
            计划步骤列表
        """
        return [
            PlanStep(
                step_id=1,
                action="query_rewrite",
                description="改写查询以优化检索",
                depends_on=[],
            ),
            PlanStep(
                step_id=2,
                action="rag_retrieval",
                description="从知识库检索相关内容",
                depends_on=[1],
            ),
            PlanStep(
                step_id=3,
                action="result_synthesis",
                description="合成检索结果",
                depends_on=[2],
            ),
        ]

    def _create_data_exploration_plan(
        self,
        user_query: str,
        schema_info: SchemaInfo,
    ) -> List[PlanStep]:
        """生成数据探索计划

        数据探索流程:
        1. 数据查询
        2. 探索性分析
        3. 结果展示

        Args:
            user_query: 用户问题
            schema_info: Schema 信息

        Returns:
            计划步骤列表
        """
        return [
            PlanStep(
                step_id=1,
                action="data_sampling",
                description="获取数据样本",
                depends_on=[],
            ),
            PlanStep(
                step_id=2,
                action="exploratory_analysis",
                description="进行探索性数据分析",
                depends_on=[1],
            ),
            PlanStep(
                step_id=3,
                action="result_synthesis",
                description="合成分析结果",
                depends_on=[2],
            ),
        ]

    def _create_default_plan(
        self,
        user_query: str,
        schema_info: SchemaInfo,
    ) -> List[PlanStep]:
        """生成默认计划

        Args:
            user_query: 用户问题
            schema_info: Schema 信息

        Returns:
            计划步骤列表
        """
        return [
            PlanStep(
                step_id=1,
                action="result_synthesis",
                description="直接生成响应",
                depends_on=[],
            ),
        ]

    def _create_general_chat_plan(
        self,
        user_query: str,
        schema_info: SchemaInfo,
    ) -> List[PlanStep]:
        """生成通用对话计划

        Args:
            user_query: 用户问题
            schema_info: Schema 信息

        Returns:
            计划步骤列表
        """
        return [
            PlanStep(
                step_id=1,
                action="intent_analysis",
                description="理解用户意图并生成响应",
                depends_on=[],
            ),
            PlanStep(
                step_id=2,
                action="result_synthesis",
                description="生成最终响应",
                depends_on=[1],
            ),
        ]

    def _needs_chart_generation(self, user_query: str) -> bool:
        """判断是否需要生成图表

        Args:
            user_query: 用户问题

        Returns:
            是否需要图表生成
        """
        chart_keywords = [
            "图表", "可视化", "趋势", "分布", "柱状图", "折线图",
            "饼图", "散点图", "图形", "plot", "chart", "visualize",
        ]
        query_lower = user_query.lower()
        return any(kw.lower() in query_lower for kw in chart_keywords)


def create_planner_agent(
    llm: Optional[ChatOpenAI] = None,
    settings: Optional[Settings] = None,
) -> PlannerAgent:
    """创建 Planner Agent 实例

    Args:
        llm: LangChain LLM 实例
        settings: 配置对象

    Returns:
        PlannerAgent 实例
    """
    return PlannerAgent(llm=llm, settings=settings)


async def planner_node(state: AgentState) -> Dict[str, Any]:
    """
    LangGraph Planner 节点

    从状态中获取用户查询、意图和 Schema 信息，
    生成执行计划并更新状态

    Args:
        state: 当前状态

    Returns:
        新状态字典
    """
    user_query = state.get("user_query", "")
    intent = state.get("intent", Intent.GENERAL_CHAT)
    schema_info = state.get("schema_info", {"tables": [], "relationships": [], "datasource_id": ""})

    # 创建 Planner Agent
    agent = create_planner_agent()

    try:
        # 生成计划
        result = await agent.create_plan(user_query, intent, schema_info)

        # 构建消息
        new_messages = list(state.get("messages", []))
        new_messages.append({
            "role": "system",
            "content": f"规划决策: 生成 {len(result['plan'])} 个步骤, 需要人工审核: {result['human_review_required']}",
        })

        return {
            "plan": result["plan"],
            "current_step": 0,
            "human_review_required": result["human_review_required"],
            "reasoning": result["reasoning"],
            "messages": new_messages,
        }

    except Exception as e:
        logger.error(f"Planner 节点执行失败: {e}")

        # 返回错误状态
        new_messages = list(state.get("messages", []))
        new_messages.append({
            "role": "system",
            "content": f"规划失败: {str(e)}",
        })

        return {
            "plan": [],
            "current_step": 0,
            "human_review_required": True,
            "reasoning": f"规划失败: {str(e)}",
            "intent": intent,  # 保留 intent 字段供下游使用
            "errors": list(state.get("errors", [])) + [f"Planner error: {str(e)}"],
            "messages": new_messages,
        }