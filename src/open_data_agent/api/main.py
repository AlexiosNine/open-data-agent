"""
FastAPI 主应用模块
提供 REST API 接口和 LangGraph 集成

Features:
    - 健康检查和就绪检查
    - 同步/流式查询接口
    - 人工反馈接口
    - 数据源和 Agent 列表
    - LangGraph 工作流集成
    - SSE 流式输出

Routes:
    GET  /health                    - 健康检查
    GET  /ready                     - 就绪检查
    POST /api/v1/query              - 同步查询
    POST /api/v1/stream             - 流式查询 (SSE)
    POST /api/v1/feedback           - 人工反馈
    GET  /api/v1/datasources        - 数据源列表
    GET  /api/v1/agents             - Agent 列表
"""
import asyncio
import logging
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any, AsyncGenerator, Dict, List, Optional

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from langgraph.graph import END, StateGraph

from .models import (
    AgentInfo,
    DatasourceInfo,
    FeedbackRequest,
    HealthResponse,
    QueryRequest,
    QueryResponse,
    StreamEvent,
)
from ..agent.state import AgentState, Intent, NodeName
from ..agent.router import router_node
from ..agent.planner import planner_node
from ..agent.sql_agent import SQLExecutorNode, SQLGeneratorNode, SQLValidatorNode
from ..core.config import DatasourceConfig, Settings, get_settings
from ..core.prompts import PromptTemplates
from ..storage.metadata_store import MetadataStore
from ..tools.sql_tool import SQLTool, create_sql_tool

# 配置日志
logger = logging.getLogger(__name__)

# 全局状态
_app_state: Dict[str, Any] = {
    "settings": None,
    "sql_tools": {},  # datasource_id -> SQLTool
    "metadata_store": None,
    "graph": None,
}


def _get_llm_provider(settings: Settings) -> Any:
    """获取 LLM 提供商配置

    Args:
        settings: 应用设置

    Returns:
        LLM 提供商配置
    """
    if not settings.llm_providers:
        raise ValueError("未配置 LLM 提供商")
    return settings.llm_providers[0]


def _create_sql_tool_for_datasource(
    datasource: DatasourceConfig, settings: Settings
) -> Optional[SQLTool]:
    """为数据源创建 SQL Tool

    Args:
        datasource: 数据源配置
        settings: 应用设置

    Returns:
        SQLTool 实例，失败返回 None
    """
    try:
        return create_sql_tool(
            connection_string=datasource.connection_string,
            pool_size=settings.management_db.pool_size,
            max_overflow=10,
        )
    except Exception as e:
        logger.error(f"创建数据源 SQL Tool 失败: {e}")
        return None


async def _get_sql_tool(datasource_id: str) -> Optional[SQLTool]:
    """获取或创建 SQL Tool

    Args:
        datasource_id: 数据源 ID

    Returns:
        SQLTool 实例
    """
    if datasource_id in _app_state["sql_tools"]:
        return _app_state["sql_tools"][datasource_id]

    settings = _app_state["settings"]
    if not settings:
        return None

    # 查找数据源配置
    for ds in settings.datasources:
        if ds.id == datasource_id:
            sql_tool = _create_sql_tool_for_datasource(ds, settings)
            if sql_tool:
                _app_state["sql_tools"][datasource_id] = sql_tool
            return sql_tool

    return None


async def _get_schema_info(datasource_id: str) -> Dict[str, Any]:
    """获取数据库 Schema 信息

    Args:
        datasource_id: 数据源 ID

    Returns:
        Schema 信息
    """
    sql_tool = await _get_sql_tool(datasource_id)
    if sql_tool:
        return await sql_tool.get_schema(datasource_id)
    return {"tables": [], "relationships": [], "datasource_id": datasource_id}


def _build_graph() -> StateGraph:
    """构建 LangGraph 工作流

    Returns:
        编译后的 StateGraph
    """
    # 定义图结构
    workflow = StateGraph(AgentState)

    # 添加节点
    workflow.add_node(NodeName.ROUTER.value, router_node)
    workflow.add_node(NodeName.PLANNER.value, planner_node)
    workflow.add_node(NodeName.SQL_GENERATOR.value, SQLGeneratorNode)
    workflow.add_node(NodeName.SQL_VALIDATOR.value, SQLValidatorNode)
    workflow.add_node(NodeName.SQL_EXECUTOR.value, SQLExecutorNode)

    # 设置入口点
    workflow.set_entry_point(NodeName.ROUTER.value)

    # 定义边
    workflow.add_edge(NodeName.ROUTER.value, NodeName.PLANNER.value)

    # SQL 查询分支
    workflow.add_edge(NodeName.SQL_GENERATOR.value, NodeName.SQL_VALIDATOR.value)
    workflow.add_edge(NodeName.SQL_VALIDATOR.value, NodeName.SQL_EXECUTOR.value)
    workflow.add_edge(NodeName.SQL_EXECUTOR.value, END)

    # 编译图
    return workflow.compile()


def _route_after_validator(state: AgentState) -> str:
    """验证后路由决策

    Args:
        state: 当前状态

    Returns:
        下一个节点名称
    """
    if state.get("sql_valid", False):
        return NodeName.SQL_EXECUTOR.value
    else:
        # 验证失败，结束流程
        return END


def _route_after_router(state: AgentState) -> str:
    """路由后决策

    Args:
        state: 当前状态

    Returns:
        下一个节点名称
    """
    intent = state.get("intent", Intent.GENERAL_CHAT)

    if intent == Intent.SQL_QUERY:
        return NodeName.PLANNER.value
    else:
        # 其他意图直接结束
        return END


async def _execute_graph(
    request: QueryRequest,
    conversation_id: str,
) -> Dict[str, Any]:
    """执行 LangGraph 工作流

    Args:
        request: 查询请求
        conversation_id: 对话 ID

    Returns:
        执行结果
    """
    start_time = time.time()

    # 获取 Schema 信息
    schema_info = await _get_schema_info(request.datasource_id or "default")

    # 初始化状态
    initial_state: AgentState = {
        "conversation_id": conversation_id,
        "user_query": request.query,
        "messages": [],
        "intent": Intent.GENERAL_CHAT,
        "plan": None,
        "current_step": 0,
        "retrieved_context": [],
        "schema_info": schema_info,
        "sql_query": None,
        "sql_result": None,
        "sql_error": None,
        "sql_valid": False,
        "sql_tool": None,
        "python_code": None,
        "python_result": None,
        "python_error": None,
        "report_html": None,
        "report_markdown": None,
        "chart_config": None,
        "human_review_required": False,
        "human_feedback": None,
        "errors": [],
        "retry_count": 0,
        "final_response": "",
        "sources": [],
    }

    # 注入 SQL Tool
    sql_tool = await _get_sql_tool(request.datasource_id or "default")
    if sql_tool:
        initial_state["sql_tool"] = sql_tool

    # 执行图
    graph = _app_state.get("graph")
    if not graph:
        # 确保 graph 已构建
        try:
            graph = _build_graph()
            _app_state["graph"] = graph
        except Exception as e:
            logger.error(f"LangGraph 构建失败: {e}")
            raise HTTPException(status_code=500, detail="系统初始化失败")

    final_state = await graph.ainvoke(initial_state)

    # 计算执行时间
    execution_time_ms = int((time.time() - start_time) * 1000)

    # 安全获取 intent 值
    intent = final_state.get("intent")
    if isinstance(intent, str):
        intent_value = intent
    elif hasattr(intent, "value"):
        intent_value = intent.value
    else:
        intent_value = Intent.GENERAL_CHAT.value

    # 构建响应
    return {
        "conversation_id": conversation_id,
        "intent": intent_value,
        "sql": final_state.get("sql_query"),
        "result": final_state.get("sql_result"),
        "execution_time_ms": execution_time_ms,
    }


async def _stream_graph(
    request: QueryRequest,
    conversation_id: str,
) -> AsyncGenerator[str, None]:
    """流式执行 LangGraph 工作流

    Args:
        request: 查询请求
        conversation_id: 对话 ID

    Yields:
        SSE 事件数据
    """
    start_time = time.time()
    settings = _app_state["settings"]
    datasource_id = request.datasource_id or "default"

    # 发送开始事件
    yield _format_sse_event(
        StreamEvent(
            event_type="start",
            data={
                "conversation_id": conversation_id,
                "query": request.query,
            },
        )
    )

    try:
        # 获取 Schema 信息
        schema_info = await _get_schema_info(datasource_id)

        # 初始化状态
        initial_state: AgentState = {
            "conversation_id": conversation_id,
            "user_query": request.query,
            "messages": [],
            "intent": Intent.GENERAL_CHAT,
            "plan": None,
            "current_step": 0,
            "retrieved_context": [],
            "schema_info": schema_info,
            "sql_query": None,
            "sql_result": None,
            "sql_error": None,
            "sql_valid": False,
            "sql_tool": None,
            "python_code": None,
            "python_result": None,
            "python_error": None,
            "report_html": None,
            "report_markdown": None,
            "chart_config": None,
            "human_review_required": False,
            "human_feedback": None,
            "errors": [],
            "retry_count": 0,
            "final_response": "",
            "sources": [],
        }

        # 注入 SQL Tool
        sql_tool = await _get_sql_tool(datasource_id)
        if sql_tool:
            initial_state["sql_tool"] = sql_tool

        # 发送路由开始事件
        yield _format_sse_event(
            StreamEvent(
                event_type="router_start",
                data={"status": "processing"},
            )
        )

        # 执行路由节点
        router_result = await router_node(initial_state)
        yield _format_sse_event(
            StreamEvent(
                event_type="router_complete",
                data={
                    "intent": router_result.get("intent", Intent.GENERAL_CHAT).value,
                    "confidence": router_result.get("confidence", 0.0),
                },
            )
        )

        # 检查意图是否为 SQL 查询
        intent = router_result.get("intent", Intent.GENERAL_CHAT)
        if intent != Intent.SQL_QUERY:
            execution_time_ms = int((time.time() - start_time) * 1000)
            yield _format_sse_event(
                StreamEvent(
                    event_type="complete",
                    data={
                        "conversation_id": conversation_id,
                        "intent": intent.value,
                        "execution_time_ms": execution_time_ms,
                    },
                    done=True,
                )
            )
            return

        # 执行规划节点
        state_after_router = {**initial_state, **router_result}

        yield _format_sse_event(
            StreamEvent(
                event_type="planner_start",
                data={"status": "processing"},
            )
        )

        planner_result = await planner_node(state_after_router)
        plan = planner_result.get("plan", [])
        yield _format_sse_event(
            StreamEvent(
                event_type="planner_complete",
                data={"steps_count": len(plan)},
            )
        )

        # 检查是否需要人工审核
        if planner_result.get("human_review_required") and request.enable_human_review:
            yield _format_sse_event(
                StreamEvent(
                    event_type="human_review_required",
                    data={"message": "此查询需要人工审核"},
                )
            )
            return

        # 执行 SQL 生成节点
        state_after_planner = {**state_after_router, **planner_result}

        yield _format_sse_event(
            StreamEvent(
                event_type="sql_generation_start",
                data={"status": "processing"},
            )
        )

        sql_gen_result = await SQLGeneratorNode(state_after_planner)
        sql_query = sql_gen_result.get("sql_query", "")

        yield _format_sse_event(
            StreamEvent(
                event_type="sql_generation_complete",
                data={"sql": sql_query},
            )
        )

        if not sql_query:
            yield _format_sse_event(
                StreamEvent(
                    event_type="error",
                    data={"message": "SQL 生成失败"},
                )
            )
            return

        # 执行 SQL 验证节点
        state_after_gen = {**state_after_planner, **sql_gen_result}

        yield _format_sse_event(
            StreamEvent(
                event_type="sql_validation_start",
                data={"status": "processing"},
            )
        )

        sql_val_result = await SQLValidatorNode(state_after_gen)
        sql_valid = sql_val_result.get("sql_valid", False)

        yield _format_sse_event(
            StreamEvent(
                event_type="sql_validation_complete",
                data={
                    "valid": sql_valid,
                    "errors": sql_val_result.get("errors", []),
                },
            )
        )

        if not sql_valid:
            yield _format_sse_event(
                StreamEvent(
                    event_type="error",
                    data={"message": "SQL 验证失败", "errors": sql_val_result.get("errors", [])},
                )
            )
            return

        # 执行 SQL 执行节点
        state_after_val = {**state_after_gen, **sql_val_result}

        yield _format_sse_event(
            StreamEvent(
                event_type="sql_execution_start",
                data={"status": "processing"},
            )
        )

        sql_exec_result = await SQLExecutorNode(state_after_val)
        sql_result = sql_exec_result.get("sql_result", [])

        yield _format_sse_event(
            StreamEvent(
                event_type="sql_execution_complete",
                data={"rows_count": len(sql_result)},
            )
        )

        # 完成
        execution_time_ms = int((time.time() - start_time) * 1000)
        yield _format_sse_event(
            StreamEvent(
                event_type="complete",
                data={
                    "conversation_id": conversation_id,
                    "intent": Intent.SQL_QUERY.value,
                    "sql": sql_query,
                    "result": sql_result,
                    "execution_time_ms": execution_time_ms,
                },
                done=True,
            )
        )

    except Exception as e:
        logger.error(f"流式执行出错: {e}", exc_info=True)
        yield _format_sse_event(
            StreamEvent(
                event_type="error",
                data={"message": str(e)},
                done=True,
            )
        )


def _format_sse_event(event: StreamEvent) -> str:
    """格式化 SSE 事件

    Args:
        event: 流式事件

    Returns:
        SSE 格式字符串
    """
    import json

    data = json.dumps(event.data, ensure_ascii=False)
    lines = [f"event: {event.event_type}", f"data: {data}"]
    if event.done:
        lines.append("done: true")
    return "\n".join(lines) + "\n\n"


async def _process_feedback(
    request: FeedbackRequest,
) -> Dict[str, Any]:
    """处理人工反馈

    Args:
        request: 反馈请求

    Returns:
        处理结果
    """
    # 验证操作
    valid_actions = {"approve", "reject", "modify"}
    if request.action not in valid_actions:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"无效的操作: {request.action}，可选值: {valid_actions}",
        )

    # TODO: 实现反馈处理逻辑
    # 1. 更新对话状态
    # 2. 如果是 modify，重新生成 SQL
    # 3. 记录反馈到存储

    return {
        "conversation_id": request.conversation_id,
        "action": request.action,
        "status": "processed",
        "timestamp": datetime.utcnow().isoformat(),
    }


# ============== 生命周期管理 ==============

@asynccontextmanager
async def lifespan(app: FastAPI):
    """应用生命周期管理

    Args:
        app: FastAPI 应用实例
    """
    global _app_state

    logger.info("正在启动 Open Data Agent API...")

    # 加载配置
    settings = get_settings()
    _app_state["settings"] = settings
    logger.info(f"配置加载完成，调试模式: {settings.debug}")

    # 初始化数据源 SQL Tools
    for datasource in settings.datasources:
        if datasource.enabled:
            sql_tool = _create_sql_tool_for_datasource(datasource, settings)
            if sql_tool:
                _app_state["sql_tools"][datasource.id] = sql_tool
                logger.info(f"数据源 '{datasource.id}' SQL Tool 初始化完成")
            else:
                logger.warning(f"数据源 '{datasource.id}' SQL Tool 初始化失败")

    # 初始化元数据存储
    try:
        metadata_store = MetadataStore(settings.management_db.connection_string)
        _app_state["metadata_store"] = metadata_store
        logger.info("元数据存储初始化完成")
    except Exception as e:
        logger.warning(f"元数据存储初始化失败: {e}")

    # 构建 LangGraph
    try:
        graph = _build_graph()
        _app_state["graph"] = graph
        logger.info("LangGraph 工作流构建完成")
    except Exception as e:
        logger.warning(f"LangGraph 工作流构建失败: {e}")

    logger.info("Open Data Agent API 启动完成")

    yield

    # 清理资源
    logger.info("正在关闭 Open Data Agent API...")

    # 关闭所有 SQL Tools (异步)
    if "sql_tools" in _app_state:
        close_tasks = [
            sql_tool.close()
            for sql_tool in _app_state["sql_tools"].values()
        ]
        # 等待所有连接关闭
        results = await asyncio.gather(*close_tasks, return_exceptions=True)
        for i, result in enumerate(results):
            if isinstance(result, Exception):
                logger.error(f"关闭 SQL Tool 失败: {result}")

        _app_state["sql_tools"].clear()
        logger.info("所有 SQL Tools 已关闭")

    logger.info("Open Data Agent API 已关闭")


# ============== FastAPI 应用 ==============

app = FastAPI(
    title="Open Data Agent API",
    description="智能数据查询 Agent，支持自然语言转 SQL 和数据分析",
    version="1.0.0",
    lifespan=lifespan,
)

# 添加 CORS 中间件 - 从环境变量读取允许的域名
import os
ALLOWED_ORIGINS = os.getenv("ALLOWED_ORIGINS", "").split(",") if os.getenv("ALLOWED_ORIGINS") else ["*"]

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS if ALLOWED_ORIGINS != ["*"] else ["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ============== 请求日志中间件 ==============

@app.middleware("http")
async def log_requests(request: Request, call_next):
    """请求日志中间件

    Args:
        request: 请求对象
        call_next: 下一个处理函数

    Returns:
        响应对象
    """
    start_time = time.time()

    # 记录请求
    logger.info(f"请求: {request.method} {request.url.path}")

    # 处理请求
    response = await call_next(request)

    # 记录响应
    process_time = time.time() - start_time
    logger.info(
        f"响应: {request.method} {request.url.path} - "
        f"状态码: {response.status_code} - "
        f"耗时: {process_time*1000:.2f}ms"
    )

    return response


# ============== 健康检查路由 ==============

@app.get("/health", response_model=HealthResponse, tags=["Health"])
async def health_check() -> HealthResponse:
    """健康检查

    Returns:
        健康状态响应
    """
    settings = _app_state.get("settings")
    llm_provider = "unknown"
    if settings and settings.llm_providers:
        llm_provider = settings.llm_providers[0].name

    return HealthResponse(
        status="healthy",
        version="1.0.0",
        llm_provider=llm_provider,
    )


@app.get("/ready", tags=["Health"])
async def readiness_check() -> Dict[str, Any]:
    """就绪检查

    Returns:
        就绪状态
    """
    settings = _app_state.get("settings")
    checks = {
        "settings": settings is not None,
        "sql_tools": len(_app_state.get("sql_tools", {})) > 0,
        "graph": _app_state.get("graph") is not None,
    }

    all_ready = all(checks.values())

    return {
        "ready": all_ready,
        "checks": checks,
    }


# ============== API 路由 ==============

@app.post("/api/v1/query", response_model=QueryResponse, tags=["Query"])
async def query(request: QueryRequest) -> QueryResponse:
    """同步查询接口

    Args:
        request: 查询请求

    Returns:
        查询响应
    """
    # 生成对话 ID
    conversation_id = str(uuid.uuid4())

    # 执行查询
    result = await _execute_graph(request, conversation_id)

    return QueryResponse(
        conversation_id=result["conversation_id"],
        intent=result["intent"],
        sql=result.get("sql"),
        result=result.get("result"),
        execution_time_ms=result["execution_time_ms"],
    )


@app.post("/api/v1/stream", tags=["Query"])
async def stream_query(request: QueryRequest) -> StreamingResponse:
    """流式查询接口 (SSE)

    Args:
        request: 查询请求

    Returns:
        SSE 流式响应
    """
    conversation_id = str(uuid.uuid4())

    async def event_generator():
        async for event_data in _stream_graph(request, conversation_id):
            yield event_data

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.post("/api/v1/feedback", tags=["Feedback"])
async def feedback(request: FeedbackRequest) -> Dict[str, Any]:
    """人工反馈接口

    Args:
        request: 反馈请求

    Returns:
        处理结果
    """
    return await _process_feedback(request)


@app.get("/api/v1/datasources", response_model=List[DatasourceInfo], tags=["Data"])
async def list_datasources() -> List[DatasourceInfo]:
    """列出数据源

    Returns:
        数据源列表
    """
    settings = _app_state.get("settings")
    if not settings:
        return []

    datasources = []
    for ds in settings.datasources:
        datasources.append(
            DatasourceInfo(
                id=ds.id,
                name=ds.name,
                driver=ds.driver,
                host=ds.host,
                port=ds.port,
                database=ds.database_name,
                enabled=ds.enabled,
            )
        )

    return datasources


@app.get("/api/v1/agents", response_model=List[AgentInfo], tags=["Agent"])
async def list_agents() -> List[AgentInfo]:
    """列出 Agents

    Returns:
        Agent 列表
    """
    metadata_store = _app_state.get("metadata_store")
    if not metadata_store:
        return []

    agents = await metadata_store.list_agents()

    return [
        AgentInfo(
            id=agent["id"],
            name=agent.get("name", "Unknown"),
            description=agent.get("description"),
            datasource_count=agent.get("datasource_count", 0),
            created_at=agent.get("created_at", datetime.utcnow().isoformat()),
        )
        for agent in agents
    ]


# ============== 异常处理 ==============

@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    """全局异常处理器

    Args:
        request: 请求对象
        exc: 异常

    Returns:
        JSON 响应
    """
    logger.error(f"未处理的异常: {exc}", exc_info=True)

    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={
            "detail": "内部服务器错误",
            "type": type(exc).__name__,
        },
    )


# ============== 导出 ==============

__all__ = [
    "app",
]
