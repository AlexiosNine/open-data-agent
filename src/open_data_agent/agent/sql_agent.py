"""
SQL Agent 模块
负责 SQL 生成、验证和执行的 LangGraph 节点

Classes:
    SQLGenerator: SQL 生成器，使用 LLM 生成 SQL 语句

Functions:
    SQLGeneratorNode: SQL 生成节点
    SQLValidatorNode: SQL 验证节点
    SQLExecutorNode: SQL 执行节点
    create_sql_generator: SQLGenerator 工厂函数

__all__:
    SQLGenerator, SQLGeneratorNode, SQLValidatorNode, SQLExecutorNode,
    create_sql_generator
"""
import asyncio
import json
import logging
from typing import Any, Dict, List, Optional, TypedDict

from langchain_core.messages import BaseMessage, SystemMessage
from langchain_openai import ChatOpenAI

from ..core.config import Settings, get_settings
from ..core.llm_base import BaseLLMAgent
from ..core.prompts import PromptTemplates
from ..tools.sql_tool import SQLTool
from .state import AgentState, Message, SchemaInfo

logger = logging.getLogger(__name__)


class SQLGeneratorOutput(TypedDict):
    """SQL Generator 输出"""

    sql: str
    description: str
    parameters: Dict[str, Any]


class SQLGenerator(BaseLLMAgent):
    """
    SQL 生成器 - 使用 LLM 生成 SQL 语句

    根据用户查询和数据库 Schema 信息生成准确、有效的 SQL 语句

    Attributes:
        prompt_template: SQL 生成 Prompt 模板
    """

    def __init__(
        self,
        llm: Optional[ChatOpenAI] = None,
        settings: Optional[Settings] = None,
    ) -> None:
        """初始化 SQL 生成器

        Args:
            llm: LangChain LLM 实例，如果为 None 则自动创建
            settings: 配置对象
        """
        super().__init__(llm=llm, settings=settings)
        self.prompt_template = PromptTemplates.SQL_GENERATOR_SYSTEM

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
                nullable = col.get("nullable", False)
                lines.append(f"  - {col_name}: {col_type} {'(nullable)' if nullable else ''}")

            if table.get("primary_key"):
                lines.append(f"主键: {table.get('primary_key')}")

        if schema_info.get("relationships"):
            lines.append("\n表关系:")
            for rel in schema_info.get("relationships", []):
                lines.append(f"  {rel.get('from_table')}.{rel.get('from_column')} -> "
                           f"{rel.get('to_table')}.{rel.get('to_column')}")

        return "\n".join(lines)

    def _format_context(self, context: List[Dict]) -> str:
        """格式化业务上下文用于 Prompt

        Args:
            context: 上下文列表

        Returns:
            格式化的字符串
        """
        if not context:
            return "无额外业务知识"

        lines = []
        for i, ctx in enumerate(context):
            if isinstance(ctx, dict):
                lines.append(f"\n[知识 {i + 1}]")
                for key, value in ctx.items():
                    lines.append(f"  {key}: {value}")
            else:
                lines.append(f"\n[知识 {i + 1}] {ctx}")

        return "\n".join(lines)

    def _build_prompt(
        self,
        user_query: str,
        schema_info: SchemaInfo,
        context: List[Dict],
    ) -> List[BaseMessage]:
        """构建 SQL 生成 Prompt

        Args:
            user_query: 用户问题
            schema_info: Schema 信息
            context: 业务上下文

        Returns:
            消息列表
        """
        schema_str = self._format_schema_info(schema_info)
        context_str = self._format_context(context)

        prompt = self.prompt_template.format(
            schema_info=schema_str,
            context=context_str,
            query=user_query,
        )
        return [SystemMessage(content=prompt)]

    def _parse_response(self, content: str) -> SQLGeneratorOutput:
        """解析 LLM 响应

        Args:
            content: LLM 响应内容

        Returns:
            SQL 生成结果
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

            return SQLGeneratorOutput(
                sql=data.get("sql", ""),
                description=data.get("description", ""),
                parameters=data.get("parameters", {}),
            )

        except (json.JSONDecodeError, KeyError, TypeError) as e:
            logger.warning(f"解析 SQL 生成响应失败: {e}")
            # 返回默认值
            return SQLGeneratorOutput(
                sql="",
                description=f"解析失败: {str(e)}",
                parameters={},
            )

    async def generate_sql(
        self,
        user_query: str,
        schema_info: SchemaInfo,
        context: Optional[List[Dict[str, Any]]] = None,
    ) -> SQLGeneratorOutput:
        """生成 SQL 语句

        根据用户查询、Schema 信息和业务上下文生成 SQL 语句

        Args:
            user_query: 用户问题
            schema_info: 数据库 Schema 信息
            context: 业务上下文列表

        Returns:
            SQL 生成结果，包含 SQL 语句、描述和参数
        """
        if context is None:
            context = []

        try:
            # 构建 Prompt
            messages = self._build_prompt(user_query, schema_info, context)

            # 调用 LLM 生成 SQL
            response = await self.llm.ainvoke(messages)
            content = response.content

            # 解析响应
            result = self._parse_response(content)

            logger.info(f"SQL 生成成功: {result['sql'][:100]}...")
            return result

        except Exception as e:
            logger.error(f"SQL 生成失败: {e}")
            return SQLGeneratorOutput(
                sql="",
                description=f"SQL 生成失败: {str(e)}",
                parameters={},
            )


def create_sql_generator(
    llm: Optional[ChatOpenAI] = None,
    settings: Optional[Settings] = None,
) -> SQLGenerator:
    """创建 SQL 生成器实例

    Args:
        llm: LangChain LLM 实例
        settings: 配置对象

    Returns:
        SQLGenerator 实例
    """
    return SQLGenerator(llm=llm, settings=settings)


async def SQLGeneratorNode(state: AgentState) -> Dict[str, Any]:
    """
    LangGraph SQL 生成节点

    从状态中获取用户查询、Schema 信息和上下文，
    生成 SQL 语句并更新状态

    Args:
        state: 当前状态

    Returns:
        新状态字典，包含 sql_query 和 messages
    """
    user_query = state.get("user_query", "")
    schema_info = state.get("schema_info", {"tables": [], "relationships": [], "datasource_id": ""})
    plan = state.get("plan", [])
    context = state.get("retrieved_context", [])

    # 创建 SQL 生成器
    generator = create_sql_generator()

    try:
        # 生成 SQL
        result = await generator.generate_sql(user_query, schema_info, context)

        # 构建消息
        new_messages = list(state.get("messages", []))
        new_messages.append({
            "role": "system",
            "content": f"SQL 生成: {result['description']}",
        })

        # 添加生成的消息
        new_messages.append({
            "role": "assistant",
            "content": f"生成的 SQL:\n```sql\n{result['sql']}\n```",
        })

        return {
            "sql_query": result["sql"],
            "messages": new_messages,
        }

    except Exception as e:
        logger.error(f"SQL Generator 节点执行失败: {e}")

        # 返回错误状态
        new_messages = list(state.get("messages", []))
        new_messages.append({
            "role": "system",
            "content": f"SQL 生成失败: {str(e)}",
        })

        return {
            "sql_query": "",
            "sql_error": f"SQL generation error: {str(e)}",
            "errors": list(state.get("errors", [])) + [f"SQLGenerator error: {str(e)}"],
            "messages": new_messages,
        }


async def SQLValidatorNode(state: AgentState) -> Dict[str, Any]:
    """
    LangGraph SQL 验证节点

    从状态中获取 SQL 查询和 sql_tool，调用 SQLTool.validate() 验证，
    返回验证结果并更新状态

    Args:
        state: 当前状态，包含 sql_query 和 sql_tool

    Returns:
        新状态字典，包含 sql_valid 和 errors
    """
    sql_query = state.get("sql_query", "")
    sql_tool = state.get("sql_tool")

    if not sql_tool:
        return {
            "sql_valid": False,
            "errors": list(state.get("errors", [])) + ["SQL tool not available"],
        }

    if not sql_query:
        return {
            "sql_valid": False,
            "errors": list(state.get("errors", [])) + ["SQL query is empty"],
        }

    try:
        # 调用验证器
        validation_result = await sql_tool.validate(sql_query)

        # 构建消息
        new_messages = list(state.get("messages", []))
        if validation_result["valid"]:
            new_messages.append({
                "role": "system",
                "content": "SQL 验证通过",
            })
        else:
            new_messages.append({
                "role": "system",
                "content": f"SQL 验证失败: {', '.join(validation_result['errors'])}",
            })

        return {
            "sql_valid": validation_result["valid"],
            "errors": validation_result["errors"],
            "messages": new_messages,
        }

    except Exception as e:
        logger.error(f"SQL Validator 节点执行失败: {e}")

        return {
            "sql_valid": False,
            "errors": list(state.get("errors", [])) + [f"SQL validation error: {str(e)}"],
        }


async def SQLExecutorNode(
    state: AgentState,
    max_retries: int = 3,
) -> Dict[str, Any]:
    """
    LangGraph SQL 执行节点

    从状态中获取 SQL 查询、验证结果和 sql_tool，
    如果 valid 则执行 SQL，支持重试机制

    Args:
        state: 当前状态，包含 sql_query, sql_valid, sql_tool
        max_retries: 最大重试次数，默认为 3

    Returns:
        新状态字典，包含 sql_result 或 sql_error
    """
    sql_query = state.get("sql_query", "")
    sql_valid = state.get("sql_valid", False)
    sql_tool = state.get("sql_tool")

    if not sql_tool:
        return {
            "sql_result": None,
            "sql_error": "SQL tool not available",
            "retry_count": 0,
        }

    if not sql_valid:
        return {
            "sql_result": None,
            "sql_error": "SQL validation failed, skipping execution",
            "retry_count": 0,
        }

    if not sql_query:
        return {
            "sql_result": None,
            "sql_error": "SQL query is empty",
            "retry_count": 0,
        }

    retry_count = 0
    last_error = ""

    while retry_count < max_retries:
        try:
            # 执行 SQL
            result = await sql_tool.execute(sql_query)

            # 构建消息
            new_messages = list(state.get("messages", []))
            new_messages.append({
                "role": "system",
                "content": f"SQL 执行成功，返回 {len(result)} 行数据",
            })

            return {
                "sql_result": result,
                "sql_error": None,
                "messages": new_messages,
            }

        except Exception as e:
            last_error = str(e)
            retry_count += 1

            logger.warning(f"SQL 执行失败 (尝试 {retry_count}/{max_retries}): {e}")

            if retry_count < max_retries:
                # 短暂等待后重试
                await asyncio.sleep(1 * retry_count)  # 递增等待时间

    # 所有重试都失败了
    logger.error(f"SQL 执行最终失败 after {max_retries} attempts: {last_error}")

    # 构建消息
    new_messages = list(state.get("messages", []))
    new_messages.append({
        "role": "system",
        "content": f"SQL 执行失败 (已重试 {max_retries} 次): {last_error}",
    })

    return {
        "sql_result": None,
        "sql_error": f"SQL execution failed after {max_retries} retries: {last_error}",
        "retry_count": retry_count,
        "messages": new_messages,
    }
