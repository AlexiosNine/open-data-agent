"""
API 请求/响应模型定义
"""
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field


class QueryRequest(BaseModel):
    """查询请求"""

    agent_id: Optional[str] = Field(default=None, description="Agent ID")
    query: str = Field(..., description="用户问题")
    datasource_id: Optional[str] = Field(default="default", description="数据源 ID")
    enable_human_review: bool = Field(default=False, description="是否启用人工审核")
    stream: bool = Field(default=True, description="是否流式输出")


class QueryResponse(BaseModel):
    """查询响应"""

    conversation_id: str = Field(..., description="对话 ID")
    intent: str = Field(..., description="意图类型")
    sql: Optional[str] = Field(default=None, description="生成的 SQL")
    result: Optional[List[Dict]] = Field(default=None, description="查询结果")
    insights: Optional[str] = Field(default=None, description="数据洞察")
    report: Optional[str] = Field(default=None, description="生成的报告")
    chart_config: Optional[Dict] = Field(default=None, description="图表配置")
    execution_time_ms: int = Field(..., description="执行时间(ms)")


class StreamEvent(BaseModel):
    """流式事件"""

    event_type: str = Field(..., description="事件类型")
    data: Dict[str, Any] = Field(default_factory=dict, description="事件数据")
    done: bool = Field(default=False, description="是否结束")


class HealthResponse(BaseModel):
    """健康检查响应"""

    status: str = Field(..., description="服务状态")
    version: str = Field(..., description="版本号")
    llm_provider: str = Field(..., description="LLM 提供商")


class DatasourceInfo(BaseModel):
    """数据源信息"""

    id: str
    name: str
    driver: str
    host: str
    port: int
    database: str
    enabled: bool


class AgentInfo(BaseModel):
    """Agent 信息"""

    id: str
    name: str
    description: Optional[str]
    datasource_count: int
    created_at: str


class FeedbackRequest(BaseModel):
    """人工反馈请求"""

    conversation_id: str = Field(..., description="对话 ID")
    action: str = Field(..., description="操作: approve, reject, modify")
    comment: Optional[str] = Field(default=None, description="反馈说明")
    modified_query: Optional[str] = Field(default=None, description="修改后的查询")
