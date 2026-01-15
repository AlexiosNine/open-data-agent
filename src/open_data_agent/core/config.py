"""
配置管理模块
支持环境变量覆盖的 YAML 配置
"""
import os
from pathlib import Path
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings


class DatabaseConfig(BaseModel):
    """数据库配置"""

    driver: str = "postgresql"
    host: str = "localhost"
    port: int = 5432
    username: str = "postgres"
    password: str = "postgres"
    name: str = "postgres"
    pool_size: int = 10

    @property
    def connection_string(self) -> str:
        return f"{self.driver}://{self.username}:{self.password}@{self.host}:{self.port}/{self.name}"

    @property
    def masked_connection_string(self) -> str:
        """安全的连接字符串 (密码用掩码替换)"""
        return f"{self.driver}://{self.username}:****@{self.host}:{self.port}/{self.name}"


class DatasourceConfig(BaseModel):
    """业务数据源配置"""

    id: str
    name: str
    driver: str = "postgresql"
    host: str
    port: int = 5432
    username: str
    password: str
    database_name: str
    schema: str = "public"
    enabled: bool = True

    @property
    def connection_string(self) -> str:
        return f"{self.driver}://{self.username}:{self.password}@{self.host}:{self.port}/{self.database_name}"

    @property
    def masked_connection_string(self) -> str:
        """安全的连接字符串 (密码用掩码替换)"""
        return f"{self.driver}://{self.username}:****@{self.host}:{self.port}/{self.database_name}"


class LLMProviderConfig(BaseModel):
    """LLM 提供商配置"""

    name: str
    api_key: str = ""
    base_url: str = "https://api.openai.com/v1"
    model: str = "gpt-4o"
    temperature: float = 0.1


class VectorStoreConfig(BaseModel):
    """向量存储配置"""

    provider: str = "pgvector"
    connection_string: str = ""
    dimension: int = 1536
    top_k: int = 5
    similarity_threshold: float = 0.7


class PythonExecutorConfig(BaseModel):
    """Python 执行器配置"""

    enabled: bool = True
    mode: str = "docker"
    memory_limit: str = "2g"
    cpu_limit: int = 2
    timeout: int = 120


class Settings(BaseSettings):
    """应用设置"""

    # App
    app_host: str = "0.0.0.0"
    app_port: int = 8000
    debug: bool = False

    # LLM
    llm_providers: List[LLMProviderConfig] = Field(default_factory=list)
    default_provider: str = "openai"
    embedding_model: str = "text-embedding-3-small"

    # Database
    management_db: DatabaseConfig = Field(default_factory=DatabaseConfig)
    datasources: List[DatasourceConfig] = Field(default_factory=list)

    # Vector Store
    vector_store: VectorStoreConfig = Field(default_factory=VectorStoreConfig)

    # Knowledge Base
    hybrid_search: bool = True
    reranker_enabled: bool = True

    # Python Executor
    python_executor: PythonExecutorConfig = Field(default_factory=PythonExecutorConfig)

    # Agent
    human_review_enabled: bool = False
    max_retries: int = 3
    streaming_enabled: bool = True

    # API Key
    api_key_enabled: bool = False
    api_key_header: str = "X-API-Key"

    # MCP
    mcp_enabled: bool = False
    mcp_port: int = 3000

    class Config:
        env_prefix = "OPEN_DATA_AGENT_"
        env_nested_delimiter = "__"

    @classmethod
    def from_yaml(cls, config_path: str) -> "Settings":
        """从 YAML 文件加载配置"""
        import yaml

        path = Path(config_path)
        if not path.exists():
            return cls()

        with open(path, "r", encoding="utf-8") as f:
            raw_config = yaml.safe_load(f)

        # 解析环境变量
        raw_config = cls._parse_env_vars(raw_config)

        return cls(**raw_config)

    @staticmethod
    def _parse_env_vars(config: Dict) -> Dict:
        """递归解析配置中的环境变量"""
        if isinstance(config, dict):
            return {k: Settings._parse_env_vars(v) for k, v in config.items()}
        elif isinstance(config, list):
            return [Settings._parse_env_vars(item) for item in config]
        elif isinstance(config, str) and config.startswith("${") and config.endswith("}"):
            env_var = config[2:-1]
            default_value = env_var.split(":")[-1] if ":" in env_var else ""
            env_key = env_var.split(":")[0]
            return os.getenv(env_key, default_value)
        return config


# 全局设置实例
_settings: Optional[Settings] = None


def get_settings(config_path: str | None = None) -> Settings:
    """获取全局设置实例"""
    global _settings
    if _settings is None:
        if config_path is None:
            config_path = os.getenv(
                "OPEN_DATA_AGENT_CONFIG_PATH",
                str(Path(__file__).parent.parent.parent / "config.yaml")
            )
        _settings = Settings.from_yaml(config_path)
    return _settings


def reload_settings(config_path: str) -> Settings:
    """重新加载配置"""
    global _settings
    _settings = Settings.from_yaml(config_path)
    return _settings
