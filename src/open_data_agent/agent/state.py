"""
Agent 状态定义模块
定义 LangGraph 状态结构和相关类型
"""
from enum import Enum
from typing import Dict, List, Optional, Any, TypedDict


class Intent(str, Enum):
    """用户意图分类"""

    SQL_QUERY = "sql_query"  # SQL 查询
    PYTHON_ANALYSIS = "python_analysis"  # Python 分析
    GENERAL_CHAT = "general_chat"  # 通用对话
    REPORT = "report"  # 生成报告
    RAG_RETRIEVAL = "rag_retrieval"  # 知识库检索
    DATA_EXPLORATION = "data_exploration"  # 数据探索


class NodeName(str, Enum):
    """节点名称"""

    ROUTER = "router"
    PLANNER = "planner"
    SQL_GENERATOR = "sql_generator"
    SQL_VALIDATOR = "sql_validator"
    SQL_EXECUTOR = "sql_executor"
    PYTHON_GENERATOR = "python_generator"
    PYTHON_EXECUTOR_NODE = "python_executor"
    REPORT_GENERATOR = "report_generator"
    HUMAN_REVIEW = "human_review"
    RESULT_SYNTHESIZER = "result_synthesizer"


class Message(TypedDict):
    """消息结构"""

    role: str  # user, assistant, system
    content: str


class PlanStep(TypedDict):
    """计划步骤结构"""

    step_id: int
    action: str  # sql_query, python_analysis, rag_retrieval, etc.
    description: str
    depends_on: List[int]  # 依赖的步骤 ID


class TableInfo(TypedDict):
    """表信息"""

    name: str
    columns: List[Dict[str, str]]
    primary_key: List[str]


class SchemaInfo(TypedDict):
    """数据库 Schema 信息"""

    tables: List[TableInfo]
    relationships: List[Dict[str, str]]
    datasource_id: str


class ChartConfig(TypedDict):
    """图表配置"""

    type: str  # bar, line, pie, scatter
    title: str
    x_axis: str
    y_axis: str
    data_source: str
    options: Optional[Dict[str, Any]]


class Source(TypedDict):
    """数据来源"""

    type: str  # sql, python, rag
    id: str
    description: str
    content: str


class AgentState(TypedDict):
    """
    Agent 核心状态定义

    用于 LangGraph 状态管理，包含整个对话生命周期所有状态
    """

    # === 对话上下文 ===
    conversation_id: str  # 对话 ID
    user_query: str  # 用户问题
    messages: List[Message]  # 历史消息

    # === 意图分类 ===
    intent: Intent  # 识别的用户意图

    # === 规划阶段 ===
    plan: Optional[List[PlanStep]]  # 执行计划
    current_step: int  # 当前步骤索引

    # === RAG 检索 ===
    retrieved_context: List[Dict[str, Any]]  # 检索到的知识库上下文
    schema_info: SchemaInfo  # 数据库 Schema 信息

    # === SQL 相关 ===
    sql_query: Optional[str]  # 生成的 SQL
    sql_result: Optional[List[Dict]]  # SQL 执行结果
    sql_error: Optional[str]  # SQL 错误信息
    sql_valid: bool  # SQL 是否通过验证
    sql_tool: Any  # SQL 工具实例 (用于验证和执行节点)

    # === Python 相关 ===
    python_code: Optional[str]  # 生成的 Python 代码
    python_result: Optional[Dict]  # Python 执行结果
    python_error: Optional[str]  # Python 错误信息

    # === 报告生成 ===
    report_html: Optional[str]  # 生成的 HTML 报告
    report_markdown: Optional[str]  # 生成的 Markdown 报告
    chart_config: Optional[ChartConfig]  # 图表配置

    # === 人工审核 ===
    human_review_required: bool  # 是否需要人工审核
    human_feedback: Optional[str]  # 人工反馈: approve, reject, modify

    # === 错误处理 ===
    errors: List[str]  # 错误列表
    retry_count: int  # 重试次数

    # === 输出 ===
    final_response: str  # 最终响应
    sources: List[Source]  # 数据来源
