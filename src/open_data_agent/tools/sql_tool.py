"""
SQL 工具模块
提供 SQL 执行、验证和 Schema 提取功能

Classes:
    SQLExecutor: 异步 SQL 执行器，支持连接池管理
    SQLValidator: SQL 语法和安全验证器
    SchemaFetcher: 数据库 Schema 信息提取器
    SQLTool: 统一的 SQL 工具接口
    create_sql_tool: SQLTool 工厂函数

__all__:
    SQLToolConfig, SQLExecutor, SQLValidator, SchemaFetcher, SQLTool,
    create_sql_tool, SQLToolError, SQLExecutionError, SQLValidationError
"""
import asyncio
import re
from typing import Any, Dict, List, Optional, Tuple, TYPE_CHECKING
from dataclasses import dataclass
from contextlib import asynccontextmanager

from sqlalchemy import text, inspect, MetaData
from sqlalchemy.ext.asyncio import (
    create_async_engine,
    AsyncSession,
    async_sessionmaker,
    AsyncEngine,
)
from sqlalchemy.pool import AsyncAdaptedQueuePool

if TYPE_CHECKING:
    from open_data_agent.agent.state import TableInfo, SchemaInfo


# ============== 配置类 ==============

@dataclass
class SQLToolConfig:
    """SQL 工具配置"""

    connection_string: str
    pool_size: int = 5
    max_overflow: int = 10
    pool_timeout: int = 30
    pool_recycle: int = 3600
    echo: bool = False


# ============== SQL 执行器 ==============

class SQLExecutor:
    """异步 SQL 执行器，支持连接池管理"""

    def __init__(self, config: SQLToolConfig) -> None:
        """初始化 SQL 执行器

        Args:
            config: SQL 工具配置
        """
        self.config = config
        self._engine: Optional[AsyncEngine] = None
        self._session_factory: Optional[async_sessionmaker[AsyncSession]] = None
        self._lock = asyncio.Lock()  # 保护初始化竞态条件

    async def initialize(self) -> None:
        """初始化连接池（线程安全）"""
        async with self._lock:
            if self._engine is None:
                self._engine = create_async_engine(
                    self.config.connection_string,
                    poolclass=AsyncAdaptedQueuePool,
                    pool_size=self.config.pool_size,
                    max_overflow=self.config.max_overflow,
                    pool_timeout=self.config.pool_timeout,
                    pool_recycle=self.config.pool_recycle,
                    echo=self.config.echo,
                )
                self._session_factory = async_sessionmaker(
                    bind=self._engine,
                    class_=AsyncSession,
                    expire_on_commit=False,
                )

    async def execute(
        self, sql: str, params: Optional[Dict[str, Any]] = None
    ) -> List[Dict[str, Any]]:
        """执行 SQL 查询

        Args:
            sql: SQL 语句
            params: 查询参数

        Returns:
            查询结果列表，每行一个字典

        Raises:
            SQLExecutionError: SQL 执行错误
        """
        await self.initialize()

        if self._session_factory is None:
            raise SQLExecutionError("Executor not initialized")

        async with self._session_factory() as session:
            try:
                # 将参数转换为 SQLAlchemy 兼容格式
                if params:
                    # 处理参数中的 None 值
                    cleaned_params = {k: v for k, v in params.items() if v is not None}
                    result = await session.execute(
                        text(sql), cleaned_params
                    )
                else:
                    result = await session.execute(text(sql))

                # 获取列名
                if result.returns_rows:
                    columns = result.keys()
                    rows = result.fetchall()
                    return [dict(zip(columns, row)) for row in rows]
                else:
                    # INSERT, UPDATE, DELETE 等操作
                    await session.commit()
                    return [{"rows_affected": result.rowcount}]

            except Exception as e:
                await session.rollback()
                raise SQLExecutionError(f"SQL execution failed: {str(e)}") from e

    async def execute_many(
        self, sql: str, params_list: List[Dict[str, Any]]
    ) -> List[List[Dict[str, Any]]]:
        """批量执行 SQL

        Args:
            sql: SQL 语句模板
            params_list: 参数列表

        Returns:
            每组参数执行的结果列表
        """
        await self.initialize()

        if self._session_factory is None:
            raise SQLExecutionError("Executor not initialized")

        results: List[List[Dict[str, Any]]] = []

        async with self._session_factory() as session:
            for params in params_list:
                try:
                    if params:
                        cleaned_params = {
                            k: v for k, v in params.items() if v is not None
                        }
                        result = await session.execute(
                            text(sql), cleaned_params
                        )
                    else:
                        result = await session.execute(text(sql))

                    if result.returns_rows:
                        columns = result.keys()
                        rows = result.fetchall()
                        results.append([dict(zip(columns, row)) for row in rows])
                    else:
                        await session.commit()
                        results.append([{"rows_affected": result.rowcount}])

                except Exception as e:
                    await session.rollback()
                    raise SQLExecutionError(
                        f"Batch execution failed at index: {len(results)}, "
                        f"error: {str(e)}"
                    ) from e

        return results

    async def execute_one(
        self, sql: str, params: Optional[Dict[str, Any]] = None
    ) -> Optional[Dict[str, Any]]:
        """执行 SQL 并返回单行结果

        Args:
            sql: SQL 语句
            params: 查询参数

        Returns:
            单行结果字典，无结果时返回 None
        """
        results = await self.execute(sql, params)
        return results[0] if results else None

    @asynccontextmanager
    async def transaction(self):
        """事务上下文管理器

        Yields:
            事务会话对象
        """
        if self._session_factory is None:
            await self.initialize()

        async with self._session_factory() as session:
            async with session.begin():
                yield session

    async def close(self) -> None:
        """关闭连接池"""
        if self._engine:
            await self._engine.dispose()
            self._engine = None
            self._session_factory = None


# ============== SQL 验证器 ==============

class SQLValidator:
    """SQL 语法和安全验证器"""

    # 危险操作的 SQL 模式（不区分大小写）
    DANGEROUS_PATTERNS: List[Tuple[re.Pattern, str]] = [
        (re.compile(r"\bDROP\b", re.IGNORECASE), "DROP operation is not allowed"),
        (re.compile(r"\bTRUNCATE\b", re.IGNORECASE), "TRUNCATE operation is not allowed"),
        (re.compile(r"\bDELETE\b\s+\bFROM\b", re.IGNORECASE), "DELETE without WHERE is not allowed"),
        (re.compile(r"\bALTER\b.*\bTABLE\b", re.IGNORECASE), "ALTER TABLE is not allowed"),
        (re.compile(r"\bCREATE\b.*\bDATABASE\b", re.IGNORECASE), "CREATE DATABASE is not allowed"),
        (re.compile(r"\bDROP\b.*\bDATABASE\b", re.IGNORECASE), "DROP DATABASE is not allowed"),
        (re.compile(r"\bGRANT\b", re.IGNORECASE), "GRANT operation is not allowed"),
        (re.compile(r"\bREVOKE\b", re.IGNORECASE), "REVOKE operation is not allowed"),
        (re.compile(r"\bEXECUTE\b", re.IGNORECASE), "EXECUTE is not allowed"),
        (re.compile(r"\bEXEC\b", re.IGNORECASE), "EXEC is not allowed"),
        (re.compile(r"--.*$", re.MULTILINE), "Inline comments are not allowed"),
        (re.compile(r"\/\*.*?\*\/", re.DOTALL), "Block comments are not allowed"),
    ]

    # 只读操作关键词
    READONLY_KEYWORDS = {"SELECT", "SHOW", "DESCRIBE", "EXPLAIN", "HELP"}

    def __init__(self, executor: Optional[SQLExecutor] = None) -> None:
        """初始化验证器

        Args:
            executor: 可选的 SQL 执行器，用于验证表名和列名
        """
        self.executor = executor
        self._cached_schema: Optional[SchemaInfo] = None

    async def validate(self, sql: str) -> Dict[str, Any]:
        """验证 SQL 语法、安全性和语义

        Args:
            sql: SQL 语句

        Returns:
            验证结果字典，包含:
                - valid: bool, 是否通过验证
                - errors: List[str], 错误列表
                - warnings: List[str], 警告列表
                - is_readonly: bool, 是否为只读操作
        """
        errors: List[str] = []
        warnings: List[str] = []

        # 1. 基本语法检查
        sql_stripped = sql.strip()
        if not sql_stripped:
            errors.append("SQL statement is empty")
            return self._format_result(False, errors, warnings)

        # 2. 安全性检查
        security_errors = self._check_security(sql)
        errors.extend(security_errors)

        # 3. 检查是否为只读操作
        is_readonly = self._is_readonly(sql)

        if not is_readonly:
            warnings.append("This is a write operation")

        # 4. 语义检查（如果提供了执行器）
        if self.executor and not errors:
            semantic_errors = await self._check_semantics(sql)
            errors.extend(semantic_errors)

        valid = len(errors) == 0
        return self._format_result(valid, errors, warnings, is_readonly)

    def _check_security(self, sql: str) -> List[str]:
        """检查 SQL 安全性

        Args:
            sql: SQL 语句

        Returns:
            安全错误列表
        """
        errors: List[str] = []

        for pattern, message in self.DANGEROUS_PATTERNS:
            if pattern.search(sql):
                errors.append(message)

        # 检查 DELETE 是否包含 WHERE
        if re.search(r"\bDELETE\b", sql, re.IGNORECASE):
            if not re.search(r"\bWHERE\b", sql, re.IGNORECASE):
                errors.append("DELETE must have a WHERE clause")

        # 检查多个语句（分号分隔）
        statements = sql.split(";")
        if len(statements) > 2:
            errors.append("Multiple statements are not allowed")

        # 检查 UNION 注入 - 限制结果数量
        if re.search(r"\bUNION\b.*\bSELECT\b", sql, re.IGNORECASE | re.DOTALL):
            if not re.search(r"\bLIMIT\s+\d+", sql, re.IGNORECASE):
                errors.append("UNION queries must include LIMIT clause for security")

        # 检查堆叠查询 (如 SELECT ...; DROP ...)
        if re.search(r";\s*\w", sql, re.IGNORECASE):
            # 排除常见的单语句模式
            if re.search(r";\s*(SELECT|INSERT|UPDATE|DELETE)\s+", sql, re.IGNORECASE):
                pass  # 允许多表操作
            elif re.search(r";\s*(DROP|TRUNCATE|ALTER|GRANT|REVOKE|CREATE)", sql, re.IGNORECASE):
                errors.append("Stacked queries with dangerous operations are not allowed")

        # 检查 UPDATE 无 WHERE
        if re.search(r"\bUPDATE\b", sql, re.IGNORECASE):
            if not re.search(r"\bWHERE\b", sql, re.IGNORECASE):
                errors.append("UPDATE must have a WHERE clause")

        # 检查 INSERT 值
        if re.search(r"\bINSERT\b.*\bINTO\b", sql, re.IGNORECASE):
            # 允许 INSERT 但记录警告
            pass

        return errors

    def _is_readonly(self, sql: str) -> bool:
        """检查是否为只读操作

        Args:
            sql: SQL 语句

        Returns:
            是否为只读操作
        """
        first_word = sql.strip().split()[0].upper()
        return first_word in self.READONLY_KEYWORDS

    async def _check_semantics(self, sql: str) -> List[str]:
        """检查 SQL 语义正确性

        Args:
            sql: SQL 语句

        Returns:
            语义错误列表
        """
        errors: List[str] = []

        if self._cached_schema is None and self.executor:
            try:
                schema_fetcher = SchemaFetcher(self.executor)
                self._cached_schema = await schema_fetcher.get_schema()
            except Exception:
                # 如果无法获取 schema，跳过语义检查
                return errors

        if self._cached_schema is None:
            return errors

        tables_in_schema = {table["name"] for table in self._cached_schema["tables"]}

        # 提取 SQL 中的表名（简单实现）
        table_names = self._extract_table_names(sql)

        for table_name in table_names:
            if table_name not in tables_in_schema:
                errors.append(f"Table '{table_name}' does not exist")

        return errors

    def _extract_table_names(self, sql: str) -> List[str]:
        """从 SQL 中提取表名

        Args:
            sql: SQL 语句

        Returns:
            表名列表
        """
        tables: List[str] = []

        # 匹配 FROM 和 JOIN 后面的表名
        from_pattern = re.compile(
            r"\b(FROM|JOIN|UPDATE|INTO)\s+[`\"']?(\w+)[`\"']?",
            re.IGNORECASE,
        )

        for match in from_pattern.finditer(sql):
            table_name = match.group(2)
            if table_name.upper() not in ("SELECT", "DISTINCT"):
                tables.append(table_name)

        # 去重
        return list(set(tables))

    def _format_result(
        self,
        valid: bool,
        errors: List[str],
        warnings: List[str],
        is_readonly: bool = True,
    ) -> Dict[str, Any]:
        """格式化验证结果

        Args:
            valid: 是否通过验证
            errors: 错误列表
            warnings: 警告列表
            is_readonly: 是否为只读操作

        Returns:
            格式化的验证结果
        """
        return {
            "valid": valid,
            "errors": errors,
            "warnings": warnings,
            "is_readonly": is_readonly,
        }

    def clear_cache(self) -> None:
        """清除缓存的 schema 信息"""
        self._cached_schema = None


# ============== Schema 提取器 ==============

class SchemaFetcher:
    """数据库 Schema 信息提取器"""

    def __init__(self, executor: SQLExecutor) -> None:
        """初始化 Schema 提取器

        Args:
            executor: SQL 执行器
        """
        self.executor = executor

    async def get_tables(self, schema: str = "public") -> List[Dict[str, Any]]:
        """获取所有表信息

        Args:
            schema: 数据库 schema 名称，默认为 'public'

        Returns:
            表信息列表
        """
        await self.executor.initialize()

        sql = """
            SELECT
                table_name,
                table_type,
                table_schema
            FROM information_schema.tables
            WHERE table_schema = :schema_name
            ORDER BY table_name
        """

        result = await self.executor.execute(sql, {"schema_name": schema})

        tables = []
        for row in result:
            tables.append({
                "name": row["table_name"],
                "type": row["table_type"],
                "schema": row["table_schema"],
            })

        return tables

    async def get_columns(self, table_name: str) -> List[Dict[str, Any]]:
        """获取表的列信息

        Args:
            table_name: 表名

        Returns:
            列信息列表
        """
        await self.executor.initialize()

        sql = """
            SELECT
                column_name,
                data_type,
                is_nullable,
                column_default,
                character_maximum_length,
                numeric_precision,
                numeric_scale,
                is_primary_key
            FROM information_schema.columns
            WHERE table_name = :table_name
            ORDER BY ordinal_position
        """

        result = await self.executor.execute(sql, {"table_name": table_name})

        columns = []
        for row in result:
            columns.append({
                "name": row["column_name"],
                "type": row["data_type"],
                "nullable": row["is_nullable"] == "YES",
                "default": row["column_default"],
                "max_length": row["character_maximum_length"],
                "precision": row["numeric_precision"],
                "scale": row["numeric_scale"],
                "primary_key": row["is_primary_key"] == "YES",
            })

        return columns

    async def get_primary_keys(self, table_name: str) -> List[str]:
        """获取表的主键列名

        Args:
            table_name: 表名

        Returns:
            主键列名列表
        """
        await self.executor.initialize()

        sql = """
            SELECT
                a.attname as column_name
            FROM
                pg_index i
            JOIN
                pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = ANY(i.indkey)
            JOIN
                pg_class c ON c.oid = i.indrelid
            JOIN
                pg_namespace n ON n.oid = c.relnamespace
            WHERE
                c.relname = :table_name
                AND i.indisprimary = true
            ORDER BY
                a.attnum
        """

        result = await self.executor.execute(sql, {"table_name": table_name})

        return [row["column_name"] for row in result]

    async def get_relationships(self) -> List[Dict[str, str]]:
        """获取表关系信息

        Returns:
            关系信息列表，每项包含 from_table, from_column, to_table, to_column
        """
        await self.executor.initialize()

        sql = """
            SELECT
                tc.table_name as from_table,
                kcu.column_name as from_column,
                ccu.table_name as to_table,
                ccu.column_name as to_column,
                tc.constraint_name as constraint_name
            FROM
                information_schema.table_constraints AS tc
            JOIN
                information_schema.key_column_usage AS kcu
                ON tc.constraint_name = kcu.constraint_name
                AND tc.table_schema = kcu.table_schema
            JOIN
                information_schema.constraint_column_usage AS ccu
                ON ccu.constraint_name = tc.constraint_name
            WHERE
                tc.constraint_type = 'FOREIGN KEY'
                AND tc.table_schema = 'public'
            ORDER BY
                tc.table_name,
                kcu.column_name
        """

        result = await self.executor.execute(sql)

        relationships = []
        for row in result:
            relationships.append({
                "from_table": row["from_table"],
                "from_column": row["from_column"],
                "to_table": row["to_table"],
                "to_column": row["to_column"],
                "constraint_name": row["constraint_name"],
            })

        return relationships

    async def get_schema(self, datasource_id: str = "default") -> SchemaInfo:
        """获取完整的数据库 Schema 信息

        Args:
            datasource_id: 数据源 ID

        Returns:
            SchemaInfo 结构
        """
        tables_info: List[TableInfo] = []

        # 获取所有表
        tables = await self.get_tables()

        for table in tables:
            table_name = table["name"]

            # 获取列信息
            columns = await self.get_columns(table_name)

            # 获取主键
            primary_keys = await self.get_primary_keys(table_name)

            # 格式化列信息
            formatted_columns = []
            for col in columns:
                formatted_columns.append({
                    "name": col["name"],
                    "type": col["type"],
                    "nullable": col["nullable"],
                    "default": col["default"],
                    "primary_key": col["primary_key"],
                })

            tables_info.append({
                "name": table_name,
                "columns": formatted_columns,
                "primary_key": primary_keys,
            })

        # 获取关系信息
        relationships = await self.get_relationships()

        # 格式化关系（简化版本）
        formatted_relationships = []
        for rel in relationships:
            formatted_relationships.append({
                "from_table": rel["from_table"],
                "from_column": rel["from_column"],
                "to_table": rel["to_table"],
                "to_column": rel["to_column"],
            })

        return {
            "tables": tables_info,
            "relationships": formatted_relationships,
            "datasource_id": datasource_id,
        }

    async def get_table_info(self, table_name: str) -> Optional[TableInfo]:
        """获取单个表的完整信息

        Args:
            table_name: 表名

        Returns:
            表信息，不存在返回 None
        """
        tables = await self.get_tables()

        for table in tables:
            if table["name"] == table_name:
                columns = await self.get_columns(table_name)
                primary_keys = await self.get_primary_keys(table_name)

                formatted_columns = []
                for col in columns:
                    formatted_columns.append({
                        "name": col["name"],
                        "type": col["type"],
                        "nullable": col["nullable"],
                        "default": col["default"],
                        "primary_key": col["primary_key"],
                    })

                return {
                    "name": table_name,
                    "columns": formatted_columns,
                    "primary_key": primary_keys,
                }

        return None


# ============== SQL 工具主类 ==============

class SQLTool:
    """统一的 SQL 工具接口"""

    def __init__(
        self,
        connection_string: str,
        pool_size: int = 5,
        max_overflow: int = 10,
    ) -> None:
        """初始化 SQL 工具

        Args:
            connection_string: 数据库连接字符串
            pool_size: 连接池大小
            max_overflow: 最大溢出连接数
        """
        config = SQLToolConfig(
            connection_string=connection_string,
            pool_size=pool_size,
            max_overflow=max_overflow,
        )

        self.executor = SQLExecutor(config)
        self.validator = SQLValidator(self.executor)
        self.schema_fetcher = SchemaFetcher(self.executor)

    async def execute(
        self, sql: str, params: Optional[Dict[str, Any]] = None
    ) -> List[Dict[str, Any]]:
        """执行 SQL 查询

        Args:
            sql: SQL 语句
            params: 查询参数

        Returns:
            查询结果
        """
        return await self.executor.execute(sql, params)

    async def execute_many(
        self, sql: str, params_list: List[Dict[str, Any]]
    ) -> List[List[Dict[str, Any]]]:
        """批量执行 SQL

        Args:
            sql: SQL 语句模板
            params_list: 参数列表

        Returns:
            执行结果列表
        """
        return await self.executor.execute_many(sql, params_list)

    async def validate(self, sql: str) -> Dict[str, Any]:
        """验证 SQL

        Args:
            sql: SQL 语句

        Returns:
            验证结果
        """
        return await self.validator.validate(sql)

    async def get_schema(self, datasource_id: str = "default") -> SchemaInfo:
        """获取 Schema 信息

        Args:
            datasource_id: 数据源 ID

        Returns:
            Schema 信息
        """
        return await self.schema_fetcher.get_schema(datasource_id)

    async def get_tables(self) -> List[Dict[str, Any]]:
        """获取所有表

        Returns:
            表信息列表
        """
        return await self.schema_fetcher.get_tables()

    async def get_columns(self, table_name: str) -> List[Dict[str, Any]]:
        """获取表列信息

        Args:
            table_name: 表名

        Returns:
            列信息列表
        """
        return await self.schema_fetcher.get_columns(table_name)

    async def get_relationships(self) -> List[Dict[str, str]]:
        """获取表关系

        Returns:
            关系信息列表
        """
        return await self.schema_fetcher.get_relationships()

    async def close(self) -> None:
        """关闭工具，释放资源"""
        await self.executor.close()

    async def __aenter__(self) -> "SQLTool":
        """异步上下文管理器入口"""
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb) -> None:
        """异步上下文管理器退出"""
        await self.close()


# ============== 工厂函数 ==============

def create_sql_tool(
    connection_string: str,
    pool_size: int = 5,
    max_overflow: int = 10,
) -> SQLTool:
    """创建 SQL 工具实例

    Args:
        connection_string: 数据库连接字符串
        pool_size: 连接池大小
        max_overflow: 最大溢出连接数

    Returns:
        SQLTool 实例
    """
    return SQLTool(
        connection_string=connection_string,
        pool_size=pool_size,
        max_overflow=max_overflow,
    )


# ============== 异常类 ==============

class SQLToolError(Exception):
    """SQL 工具基类异常"""

    def __init__(self, message: str) -> None:
        """初始化异常

        Args:
            message: 错误消息
        """
        super().__init__(message)
        self.message = message


class SQLExecutionError(SQLToolError):
    """SQL 执行异常"""

    pass


class SQLValidationError(SQLToolError):
    """SQL 验证异常"""

    pass
